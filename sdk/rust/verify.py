"""Build an external Rust consumer and exercise its session against a loopback model."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

# The export is the only module loaded from the source checkout.
sys.dont_write_bytecode = True
from export import MEMBERS, ROOT, export, manifest

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("directory", type=Path, help="new directory outside the repository")
parser.add_argument("--offline", action="store_true")
parser.add_argument("--registry", action="store_true",
                    help="install the packaged crates by version from a temporary registry")
args = parser.parse_args()
directory = args.directory.resolve()
if directory.exists() or ROOT in directory.parents:
    parser.error("pass a new directory outside the repository")
directory.mkdir()
sdk = directory / "OpenBitFun-SDK"
sdk.mkdir()
export(sdk, args.offline)
app = directory / "consumer"
(app / "src").mkdir(parents=True)
flags = ["--offline"] if args.offline else []
version = manifest(sdk / "Cargo.toml")["workspace"]["package"]["version"]
dependency = 'path = "../OpenBitFun-SDK/src/crates/assembly/agent"'
if args.registry:
    package_dir = directory / "packages"
    subprocess.run(["cargo", "package", "--registry", "crates-io", "--workspace",
                    "--no-verify", "--exclude-lockfile", "--target-dir", str(package_dir), *flags],
                   cwd=sdk, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    # Cargo stages archives and their checksummed index records in dependency order.
    registry = package_dir / "package/tmp-registry"
    members = {manifest(sdk / "src/crates" / member / "Cargo.toml")["package"]["name"]
               for member in MEMBERS}
    # Relocate only SDK-to-SDK edges to this private registry. Third-party crates
    # keep their original registry and the .crate archives remain byte-for-byte intact.
    entries = [p for p in (registry / "index").rglob("*") if p.is_file() and p.name in members]
    if {p.name for p in entries} != members:
        raise ValueError("packaged registry does not contain the complete SDK closure")
    for path in entries:
        row = json.loads(path.read_text())
        for dep in row["deps"]:
            if (dep.get("package") or dep["name"]) in members:
                dep["registry"] = None
        path.write_text(json.dumps(row) + "\n")
    registry_url = (registry / "index").as_uri()
    (app / ".cargo").mkdir()
    (app / ".cargo/config.toml").write_text(
        f'[registries.rehearsal]\nindex = {json.dumps(registry_url)}\n'
        f'[source.rehearsal]\nregistry = {json.dumps(registry_url)}\nreplace-with = "archives"\n'
        f'[source.archives]\nlocal-registry = {json.dumps(str(registry))}\n')
    dependency = f'version = "={version}", registry = "rehearsal"'
(app / "Cargo.toml").write_text('''[package]
name = "export-consumer"
version = "0.1.0"
edition = "2021"

[dependencies]
openbitfun-agent = { DEPENDENCY, features = ["in-process"] }
async-trait = "0.1"
futures = "0.3"
schemars = { version = "1", features = ["derive"] }
serde = { version = "1", features = ["derive"] }
anyhow = "1"
serde_json = "1"
tokio = { version = "1", features = ["rt", "macros", "time"] }
'''.replace('DEPENDENCY', dependency))
shutil.copyfile(sdk / "Cargo.lock", app / "Cargo.lock")
smoke = Path(__file__).resolve().parent / "smoke"
for source in ("main.rs", "turn_handle.rs", "typed_output.rs"):
    shutil.copyfile(smoke / source, app / "src" / source)
shutil.copyfile(smoke / "run.mjs", app / "run.mjs")
env = os.environ.copy()
env["CARGO_TARGET_DIR"] = str(directory / "target")
# The child must not inherit an incremental target directory or compiler cache.
for var in ("RUSTC_WRAPPER", "RUSTC_WORKSPACE_WRAPPER"):
    env.pop(var, None)
# Only the registry/toolchain may be shared with the product checkout.
def sandbox_profile(runtime=False):
    if sys.platform != "darwin":
        return []
    policy = "(version 1)(allow default)"
    policy += f"(deny file-read* file-write* (subpath {json.dumps(str(ROOT))}))"
    if runtime:
        policy += '(deny network-outbound)(allow network-outbound (remote ip "localhost:*"))'
    return ["sandbox-exec", "-p", policy]


def cargo(command, *argv, capture=False):
    return subprocess.run([*sandbox_profile(), "cargo", command, *flags, *argv], cwd=app,
                          env=env, check=True, stdout=subprocess.PIPE if capture else None)

cargo("metadata", "--format-version", "1", capture=True)
metadata = json.loads(cargo("metadata", "--locked", "--format-version", "1", capture=True).stdout)
if args.registry:
    for name in members:
        sources = [p["source"] for p in metadata["packages"] if p["name"] == name]
        if sources != ["registry+" + registry_url]:
            raise ValueError(f"expected {name} from packaged registry, got {sources}")
for package in metadata["packages"]:
    if package["source"] is None:
        path = Path(package["manifest_path"]).resolve()
        if path != app / "Cargo.toml" and (args.registry or sdk not in path.parents):
            raise ValueError(f"external path in consumer graph: {path}")
cargo("build", "--locked")
exe = "export-consumer.exe" if os.name == "nt" else "export-consumer"
node = shutil.which("node")
if node is None:
    raise RuntimeError("Node.js is required to run the loopback fixture")
# The SDK has no product executable on PATH. Invoke only the fixture and the
# compiled consumer by absolute paths.
runtime_env = dict(env, PATH=str(directory / "empty-bin"))
(directory / "empty-bin").mkdir()
runtime_command = [
    *sandbox_profile(runtime=True), node, "run.mjs", directory / "target/debug" / exe,
]
# sandbox-exec itself must also be locatable after PATH is isolated.
if sys.platform == "darwin":
    runtime_command[0] = "/usr/bin/sandbox-exec"
subprocess.run(runtime_command, cwd=app, env=runtime_env, check=True)
