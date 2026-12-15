"""Synchronize the shared SDK files with a local OpenBitFun Git checkout."""
import argparse
from functools import partial
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
from typing import NamedTuple

try:
    import tomllib
except ModuleNotFoundError:  # Python < 3.11
    import tomli as tomllib

run = partial(subprocess.run, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

SDK = Path(__file__).resolve().parents[1]
ANCHOR = Path("tools/product-revision")
GENERATED = {Path("Cargo.toml"), Path("Cargo.lock")}
VENDOR = Path("third_party/agent-sdk")
HOST = Path("src/crates/interfaces/sdk-host")
CRATES = [Path("src/crates") / name for name in ("core", "providers", "runtime")]
# Each checkout owns its Host, Rust export script and checkout-specific README.
SHARED = [Path(name) for name in (".cargo/config.toml", "sdk/rust/smoke", "sdk/rust/verify.py",
                                  "sdk/typescript", "src/crates/adapters/transport/typescript")]
EMBEDDED = [*CRATES, Path("LICENSE")]
SCOPES = [*EMBEDDED, *SHARED]


def product_path(path):
    if any(path.is_relative_to(root) for root in EMBEDDED):
        return VENDOR / path
    return path


def git(root, *args, **kwargs):
    return run(["git", "-C", str(root), *map(str, args)],
               stdout=subprocess.PIPE, check=True, **kwargs).stdout


class File(NamedTuple):
    data: bytes
    executable: bool = False


def safe_path(root, path):
    if path.is_absolute() or not path.parts or any(
        part.lower() in (".git", "..") for part in path.parts
    ):
        raise ValueError(f"invalid repository path: {path}")
    result = root
    for part in path.parts:
        result /= part
        if result.is_symlink():
            raise ValueError(f"symbolic link in shared path: {result}")
    return result


def read(root, path):
    file = safe_path(root, path)
    if not file.exists():
        return None
    if not file.is_file():
        raise ValueError(f"expected a regular file at {file}")
    return File(file.read_bytes(), bool(file.stat().st_mode & stat.S_IXUSR))


def write(root, path, file):
    dest = safe_path(root, path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(file.data)
    dest.chmod(0o755 if file.executable else 0o644)


def archive_files(repo, revision, paths):
    archive = git(repo, "archive", "--format=tar", revision, "--", *paths)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for entry in tar:
            if entry.isdir():
                continue
            if not entry.isfile():
                raise ValueError(f"unsupported Git entry: {entry.name}")
            yield Path(entry.name), File(tar.extractfile(entry).read(), bool(entry.mode & 0o111))


def include_host(files, temp, offline):
    """Resolve the private SDK Host against the embedded workspace in isolation."""
    manifest, lock = Path("Cargo.toml"), Path("Cargo.lock")
    text = files[manifest].data.decode()
    workspace = tomllib.loads(text)
    members = workspace["workspace"]["members"]
    if set(members) != {crate.as_posix() for crate in CRATES}:
        raise ValueError(f"review embedded SDK workspace members: {members}")
    members.append(HOST.as_posix())
    # Preserve dependency formatting and comments outside the members array.
    text = re.sub(r'(?m)^(\s*"?members"?\s*=\s*)\[[^\]]*\]',
                  lambda match: match[1] + json.dumps(members), text, count=1)
    if tomllib.loads(text) != workspace:
        raise ValueError("cannot add the SDK Host to the embedded workspace")
    files[manifest] = File(text.encode())
    for path, file in files.items():
        write(temp, path, file)
    for path, file in archive_files(SDK, "HEAD", [HOST]):
        write(temp, path, file)
    command = ["cargo", "metadata", "--format-version", "1"]
    if offline:
        command.append("--offline")
    run(command, cwd=temp, check=True, stdout=subprocess.DEVNULL)
    # Adding the Host must not silently re-resolve shared dependencies.
    resolved = read(temp, lock)
    original = tomllib.loads(files[lock].data.decode())["package"]
    packages = tomllib.loads(resolved.data.decode())["package"]
    if [p for p in packages if p["name"] != "openbitfun-sdk-host"] != original:
        raise ValueError("SDK Host changes the embedded Cargo.lock dependency graph")
    files[lock] = resolved


def projection(product, revision, temp, offline):
    """Read committed SDK sources only. Never run the product's exporter."""
    tree = f"{revision}:{VENDOR.as_posix()}"
    files = dict(archive_files(product, tree, [*EMBEDDED, *GENERATED]))
    # An empty checkout can bootstrap the three libraries without a private Host.
    if run(["git", "-C", SDK, "cat-file", "-e", f"HEAD:{HOST.as_posix()}/Cargo.toml"],
           stderr=subprocess.DEVNULL).returncode == 0:
        include_host(files, temp, offline)
    files.update(archive_files(product, revision, SHARED))
    return files


def work_paths(root):
    paths = git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z",
                "--", *SCOPES).split(b"\0")
    return {Path(os.fsdecode(p)) for p in paths if p}


def merge(base, incoming, current):
    if incoming == base or current == incoming:
        return current
    if current == base:
        return incoming
    if None in (base, incoming, current):
        raise ValueError("add/delete conflict")
    if any(b"\0" in f.data for f in (base, incoming, current)):
        raise ValueError("binary conflict")
    with tempfile.TemporaryDirectory() as directory:
        temp = Path(directory)
        for name, file in [("ours", current), ("base", base), ("theirs", incoming)]:
            write(temp, Path(name), file)
        result = run(["git", "merge-file", "-p", "ours", "base", "theirs"],
                                cwd=temp, stdout=subprocess.PIPE)
    if result.returncode:
        raise ValueError("overlapping edits")
    mode = current.executable if incoming.executable == base.executable else incoming.executable
    return File(result.stdout, mode)


def apply(root, changes, temp):
    # Git preflights the complete binary patch before applying it. It leaves
    # the destination index, commit history, and unrelated working files alone.
    for name in ("before", "after"):
        (temp / name).mkdir()
    for path, (old, new) in changes.items():
        if read(root, path) != old:
            raise ValueError(f"{path} changed during sync; retry")
        if old is not None:
            write(temp / "before", path, old)
        if new is not None:
            write(temp / "after", path, new)
    diff = run(["git", "-c", "core.fileMode=true", "diff", "--no-index",
                           "--binary", "--no-renames", "--no-ext-diff", "--no-textconv",
                           "--src-prefix=a/", "--dst-prefix=b/", "before", "after"],
                          cwd=temp, stdout=subprocess.PIPE)
    if diff.returncode != 1:
        raise ValueError(f"cannot generate sync patch (git diff exit {diff.returncode})")
    git(root, "apply", "--binary", "-p2", "--whitespace=nowarn", "-", input=diff.stdout)


def synchronize(args, temp):
    product = args.product.resolve()
    for root in (product, SDK):
        if Path(os.fsdecode(git(root, "rev-parse", "--show-toplevel")).strip()).resolve() != root:
            raise ValueError(f"expected repository root: {root}")
    if SDK == product:
        raise ValueError("the two repositories must be distinct")
    head = git(product, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    anchor = read(SDK, ANCHOR)
    if (args.action == "init") != (anchor is None):
        raise ValueError("init requires a new checkout; other actions require tools/product-revision")
    previous = anchor.data.decode().strip() if anchor else None
    if anchor is not None and (len(previous) != 40 or any(c not in "0123456789abcdef" for c in previous)):
        raise ValueError("invalid product revision")
    if previous and previous != head and args.action == "from-product":
        ancestry = run(["git", "-C", str(product), "merge-base", "--is-ancestor", previous, head])
        if ancestry.returncode == 1 and not args.allow_rebased:
            raise ValueError("product HEAD does not descend from the baseline; inspect status before using --allow-rebased")
        if ancestry.returncode not in (0, 1):
            raise ValueError("baseline commit unavailable; fetch the recorded product revision first")
    upstream = projection(product, head, temp / "head", args.offline)
    if previous == head:
        base = upstream
    elif previous:
        base = projection(product, previous, temp / "base", args.offline)
    else:
        base = {}
    reverse = args.action == "to-product"
    if reverse and upstream != base:
        raise ValueError("new shared product changes; run from-product first")
    destination = product if reverse else SDK
    staged = set()
    if reverse:
        paths = git(product, "diff", "--cached", "--no-renames", "--name-only", "-z")
        staged = {Path(os.fsdecode(p)) for p in paths.split(b"\0") if p}
    accepted = set(args.resolved)
    used = set()
    changes, conflicts, differences = {}, [], 0
    for path in sorted(set(base) | set(upstream) | work_paths(SDK)):
        old, new, local = base.get(path), upstream.get(path), read(SDK, path)
        if old == new == local:
            continue
        differences += 1
        if local == new:
            state = "already shared"
        elif local == old:
            state = "product"
        elif new == old:
            state = "sdk"
        else:
            state = "both"
        try:
            if path in GENERATED and local not in (old, new):
                raise ValueError("derived Cargo file; edit the product workspace dependencies and regenerate")
            target = product_path(path) if reverse else path
            if reverse:
                if path in GENERATED:
                    continue
                current = read(product, target)
                if current == local:
                    continue
                if current != old or target in staged:
                    raise ValueError("destination has uncommitted changes")
                proposed = local
            else:
                current = local
                try:
                    proposed = merge(old, new, current)
                except ValueError:
                    if path not in accepted:
                        raise
                    proposed = current
                    used.add(path)
            if current != proposed:
                changes[target] = (current, proposed)
            if args.action == "status" or args.dry_run:
                print(f"{state:15} {path}")
        except ValueError as error:
            conflicts.append(f"{path}: {error}")
    if accepted != used:
        conflicts.append("paths listed as resolved must have a current source conflict: " +
                         ", ".join(map(str, sorted(accepted - used))))
    if conflicts:
        raise ValueError("sync conflicts (no files written):\n" + "\n".join(conflicts))
    if args.action in ("init", "from-product") and previous != head:
        changes[ANCHOR] = (anchor, File((head + "\n").encode()))
    if args.action == "status":
        print(f"{differences} differing paths; product {head[:12]}, baseline {previous[:12]}")
        return
    if changes and not args.dry_run:
        if read(SDK, ANCHOR) != anchor or git(product, "rev-parse", "HEAD").decode().strip() != head:
            raise ValueError("checkout or baseline changed during sync; retry")
        apply(destination, changes, temp)
    print(f"{len(changes)} path(s) {'planned for' if args.dry_run else 'applied to'} {destination}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["init", "status", "from-product", "to-product"])
    parser.add_argument("--product", type=Path, default=SDK.parent / "OpenBitFun")
    parser.add_argument("--offline", action="store_true", help="use the cached Cargo registry")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--resolved", action="append", type=Path, default=[], metavar="PATH",
                        help="keep a manually merged SDK file on from-product; repeat per conflict")
    parser.add_argument("--allow-rebased", action="store_true",
                        help="accept a reviewed non-fast-forward product revision on from-product")
    args = parser.parse_args()
    if (args.resolved or args.allow_rebased) and args.action != "from-product":
        parser.error("--resolved and --allow-rebased apply only to from-product")
    try:
        with tempfile.TemporaryDirectory(prefix="openbitfun-sync-") as directory:
            synchronize(args, Path(directory).resolve())
    except (ValueError, OSError, subprocess.CalledProcessError, ImportError) as error:
        sys.exit(str(error))
