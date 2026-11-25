"""Exercise the two-checkout workflow with the real exporter and local Git commits."""
import json
import runpy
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
        self.commit(self.sdk)
        script = self.put(self.product, "sdk/rust/export.py", (ROOT / "sdk/rust/export.py").read_text())
        export = runpy.run_path(str(script))
        members = [*export["MEMBERS"], "interfaces/sdk-host"]
        self.put(self.product, "Cargo.toml", """
[workspace]
members = MEMBERS
resolver = "2"
[workspace.package]
version = "1.0.0"
[workspace.dependencies]
[workspace.lints.rust]
""".replace("MEMBERS", json.dumps(["src/crates/" + name for name in members])))
        for name in members:
            crate = Path("src/crates") / name
            self.put(self.product, crate / "Cargo.toml",
                     f'[package]\nname = "{crate.name}"\nversion.workspace = true\nedition = "2021"\n')
            self.put(self.product, crate / "src/lib.rs", "")
        for name in [*export["RESOURCES"], ".cargo/config.toml",
                     "src/crates/adapters/transport/typescript/src/index.ts"]:
            self.put(self.product, name, "")
        self.shared = "sdk/typescript/src/example.ts"
        self.put(self.product, self.shared, "one\ntwo\nthree\nfour\nfive\n")
        self.cmd(self.product, "cargo", "generate-lockfile", "--offline")
        self.commit(self.product)
        self.sync("init")
        self.commit(self.sdk)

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
