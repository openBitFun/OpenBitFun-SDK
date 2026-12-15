"""Exercise the two-checkout workflow with an embedded Rust workspace and local Git commits."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class SyncTest(unittest.TestCase):
    def put(self, repo, name, data):
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)
        return path

    def cmd(self, repo, *args, check=True):
        result = subprocess.run(args, cwd=repo, text=True, capture_output=True,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if check:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result

    def commit(self, repo):
        self.cmd(repo, "git", "add", ".")
        self.cmd(repo, "git", "-c", "commit.gpgsign=false", "commit", "-qm", "Update fixture")

    def sync(self, action, *options, fails=False):
        result = self.cmd(self.sdk, sys.executable, "tools/sync.py", action, "--offline",
                          *options, check=False)
        self.assertEqual(result.returncode == 0, not fails, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sdk = Path(tmp.name) / "OpenBitFun-SDK"
        self.product = Path(tmp.name) / "OpenBitFun"
        for repo in (self.sdk, self.product):
            repo.mkdir()
            self.cmd(repo, "git", "init", "-q")
            self.cmd(repo, "git", "config", "user.name", "Sync Test")
            self.cmd(repo, "git", "config", "user.email", "sync@example.invalid")
        self.put(self.sdk, "tools/sync.py", (ROOT / "tools/sync.py").read_text())
        self.host = Path("src/crates/interfaces/sdk-host")
        self.put(self.sdk, self.host / "Cargo.toml", """
[package]
name = "openbitfun-sdk-host"
version.workspace = true
edition = "2021"
[dependencies]
runtime = { path = "../../runtime" }
""")
        self.put(self.sdk, self.host / "src/lib.rs", "// SDK Host")
        self.put(self.sdk, "sdk/rust/export.py", "# standalone exporter")
        self.commit(self.sdk)
        self.vendor = self.product / "third_party/agent-sdk"
        members = ["src/crates/core", "src/crates/providers", "src/crates/runtime"]
        self.put(self.vendor, "Cargo.toml", """
[workspace]
members = MEMBERS
resolver = "2"
[workspace.package]
version = "1.0.0"
""".replace("MEMBERS", json.dumps(members)))
        for name in members:
            crate = Path(name)
            self.put(self.vendor, crate / "Cargo.toml",
                     f'[package]\nname = "{crate.name}"\nversion.workspace = true\nedition = "2021"\n')
            self.put(self.vendor, crate / "src/lib.rs", "")
        self.put(self.vendor, "LICENSE", "SDK license")
        self.put(self.vendor, "SDK_REVISION", "product-owned metadata")
        self.put(self.product, "LICENSE", "product license")
        self.put(self.product, self.host / "src/lib.rs", "// product Host")
        self.put(self.product, "sdk/rust/export.py", 'raise RuntimeError("product only")')
        for name in [".cargo/config.toml", "sdk/rust/smoke/main.rs", "sdk/rust/verify.py",
                     "src/crates/adapters/transport/typescript/src/index.ts"]:
            self.put(self.product, name, "")
        self.shared = "sdk/typescript/src/example.ts"
        self.put(self.product, self.shared, "one\ntwo\nthree\nfour\nfive\n")
        self.cmd(self.vendor, "cargo", "generate-lockfile", "--offline")
        self.commit(self.product)
        self.sync("init")
        self.commit(self.sdk)

    def test_embedded_workspace(self):
        self.assertIn("src/crates/interfaces/sdk-host", (self.sdk / "Cargo.toml").read_text())
        self.assertIn("openbitfun-sdk-host", (self.sdk / "Cargo.lock").read_text())
        self.cmd(self.sdk, "cargo", "metadata", "--offline", "--locked", "--format-version", "1")
        self.assertEqual((self.sdk / "LICENSE").read_text(), "SDK license")
        self.assertFalse((self.sdk / "SDK_REVISION").exists())
        self.assertEqual((self.sdk / self.host / "src/lib.rs").read_text(), "// SDK Host")
        self.assertEqual((self.sdk / "sdk/rust/export.py").read_text(), "# standalone exporter")

        path = Path("src/crates/runtime/src/lib.rs")
        self.put(self.vendor, path, "// committed")
        self.put(self.product, "sdk/rust/smoke/main.rs", "// smoke")
        self.commit(self.product)
        self.put(self.vendor, path, "// local")
        self.sync("from-product")
        self.assertEqual((self.sdk / path).read_text(), "// committed")
        self.assertEqual((self.sdk / "sdk/rust/smoke/main.rs").read_text(), "// smoke")
        self.assertIn("0 differing paths", self.sync("status"))

        self.put(self.sdk, path, "// SDK change")
        self.put(self.sdk, "LICENSE", "updated license")
        new = Path("src/crates/providers/src/new.rs")
        self.put(self.sdk, new, "// new")
        self.assertIn("uncommitted changes", self.sync("to-product", fails=True))
        self.assertFalse((self.vendor / new).exists())
        target = self.vendor / path
        self.cmd(self.product, "git", "add", target)
        self.cmd(self.product, "git", "restore", "--source=HEAD", "--worktree", target)
        self.assertIn("uncommitted changes", self.sync("to-product", fails=True))
        self.cmd(self.product, "git", "restore", "--staged", target)
        self.sync("to-product", "--dry-run")
        self.assertFalse((self.vendor / new).exists())
        self.sync("to-product")
        self.assertEqual(target.read_text(), "// SDK change")
        self.assertEqual((self.vendor / new).read_text(), "// new")
        self.assertFalse((self.product / new).exists())
        self.assertEqual((self.vendor / "LICENSE").read_text(), "updated license")
        self.assertEqual((self.product / "LICENSE").read_text(), "product license")
        self.assertEqual((self.product / self.host / "src/lib.rs").read_text(), "// product Host")
        self.assertNotIn("sdk-host", (self.vendor / "Cargo.toml").read_text())
        self.commit(self.product)
        self.sync("from-product")
        self.assertIn("0 differing paths", self.sync("status"))

    def test_workspace_update_keeps_private_host(self):
        manifest = self.vendor / "Cargo.toml"
        manifest.write_text(manifest.read_text().replace("1.0.0", "1.1.0"))
        self.cmd(self.vendor, "cargo", "generate-lockfile", "--offline")
        self.commit(self.product)
        self.sync("from-product")
        self.assertIn('version = "1.1.0"', (self.sdk / "Cargo.toml").read_text())
        self.assertIn("openbitfun-sdk-host", (self.sdk / "Cargo.lock").read_text())
        self.cmd(self.sdk, "cargo", "metadata", "--offline", "--locked", "--format-version", "1")
        self.assertIn("0 differing paths", self.sync("status"))

    def test_round_trip_and_conflicts(self):
        anchor = self.sdk / "tools/product-revision"
        base = anchor.read_text()
        self.put(self.product, self.shared, "ONE\ntwo\nthree\nfour\nfive\n")
        self.commit(self.product)
        self.put(self.sdk, self.shared, "one\ntwo\nthree\nfour\nFIVE\n")
        self.sync("from-product", "--dry-run")
        self.assertEqual(anchor.read_text(), base)
        self.sync("from-product")
        result = "ONE\ntwo\nthree\nfour\nFIVE\n"
        self.assertEqual((self.sdk / self.shared).read_text(), result)
        new = "sdk/typescript/src/new file.ts"
        self.put(self.sdk, new, "new")
        self.put(self.product, self.shared, "local work")
        self.sync("to-product", fails=True)
        self.assertFalse((self.product / new).exists())
        self.cmd(self.product, "git", "add", self.shared)
        self.cmd(self.product, "git", "restore", "--source=HEAD", "--worktree", self.shared)
        self.sync("to-product", fails=True)
        self.assertFalse((self.product / new).exists())
        self.cmd(self.product, "git", "restore", "--staged", self.shared)
        self.sync("to-product")
        self.assertEqual((self.product / self.shared).read_text(), result)
        self.assertEqual(self.cmd(self.product, "git", "diff", "--cached").stdout, "")
        self.commit(self.product)
        self.sync("from-product")
        self.assertIn("0 differing paths", self.sync("status"))

        self.put(self.sdk, self.shared, "SDK change\n")
        self.put(self.product, self.shared, "Product change\n")
        (self.product / new).unlink()
        self.commit(self.product)
        base = anchor.read_text()
        self.sync("from-product", fails=True)
        self.assertEqual(anchor.read_text(), base)
        self.assertTrue((self.sdk / new).is_file())
        self.sync("from-product", "--resolved", self.shared)
        self.assertFalse((self.sdk / new).exists())
        self.assertEqual((self.sdk / self.shared).read_text(), "SDK change\n")
        self.put(self.sdk, "Cargo.toml", "local workspace edit")
        self.assertIn("derived Cargo file", self.sync("to-product", fails=True))


if __name__ == "__main__":
    unittest.main()
