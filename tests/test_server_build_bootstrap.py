"""Rebuild the independent host, management package and trusted device catalog."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from ci import bootstrap, build, vendor_github_use
from sdk.generate import TOOLS


class Bootstrap(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.manager = self.root / "managed"
        self.commit = "a"*40
        with patch.object(build, "clean_commit", return_value=self.commit), \
             patch.dict("os.environ", GITHUB_SHA=self.commit):
            build.main(self.manager)
        self.bridge = self.root / "bridge"
        self.bridge.write_bytes(b"\x7fELF\x02\x01" + bytes(12) + b"\x3e\x00" + bytes(60))

    def dist(self, target):
        output = self.root / target
        output.mkdir()
        bootstrap.distribution(output,"1.0.7",self.commit,self.bridge,self.manager)
        return output

    def test_offline_kit_keeps_device_worker_separate_and_rebuildable(self):
        a, b = self.dist("first"), self.dist("second")
        from host import github_kit
        from sdk.contract import Refusal
        files = {k: (a/k).read_bytes() for k in (*github_kit.LIMITS, "bootstrap-SHA256SUMS")}
        self.assertEqual(github_kit._verify(files, self.commit), "1.0.7")
        with self.assertRaisesRegex(Refusal, "wrong_release"):
            github_kit._verify(files, "b" * 40)
        files[github_kit.HOST] += b"x"
        with self.assertRaisesRegex(Refusal, "bad_delivery"):
            github_kit._verify(files, self.commit)
        self.assertEqual((a/"bootstrap-SHA256SUMS").read_bytes(),(b/"bootstrap-SHA256SUMS").read_bytes())
        catalog = json.loads((a/"bootstrap.json").read_bytes())
        entry, = catalog["packages"]
        bundle = a/"loom-devops-base.zip"
        self.assertEqual(entry["sha256"],bootstrap.sha(bundle))
        self.assertIn(self.commit,entry["url"])
        with ZipFile(bundle) as z:
            self.assertEqual(len(z.namelist()),3)
            self.assertEqual(json.loads(z.read("bundle.yaml"))["instances"][0]["config"],{})
            self.assertEqual(json.loads(z.read("apps/loom-devops/app.yaml"))["actions"], TOOLS)
        with ZipFile(a/"devops-host-linux-amd64.zip") as z:
            self.assertIsNone(z.testzip())
            self.assertIn("host/lifecycle.py", z.namelist())
            self.assertIn("host/prepare.py", z.namelist())
            with ZipFile(bundle) as b:
                for name in ("app.yaml", "worker.py"):
                    self.assertEqual(z.read("app/"+name), b.read("apps/loom-devops/"+name))
            self.assertIn("web/distribution.js",z.namelist())
            self.assertIn(b"!web/distribution.js",z.read(".dockerignore"))
            self.assertEqual(z.read("dist/manager.zip"),(self.manager/"manager.zip").read_bytes())
            self.assertFalse(any(n.endswith((".token","site.json","site.id",".env",".sqlite"))
                                 for n in z.namelist()))
            for n in z.namelist():
                if n.endswith(".py"):
                    compile(z.read(n),n,"exec")

    def test_binding_cli_runs_from_extracted_host_kit(self):
        kit = self.root / "extracted"
        with ZipFile(self.dist("binding") / "devops-host-linux-amd64.zip") as archive:
            archive.extractall(kit)
        for name in ("host/oi_binding.py", "app/worker.py", "app/app.yaml"):
            self.assertTrue((kit / name).is_file(), name)
        # The checkout, PYTHONPATH and site packages must not supply missing imports.
        result = subprocess.run(
            [sys.executable, "-E", "-S", "-B", "-m", "host.oi_binding", "--help"],
            cwd=kit, env={k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR"}},
            capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        self.assertIn(b"--consumer-env", result.stdout)
        self.assertIn(b"--grant-id", result.stdout)

    def test_documentation_reader_runs_from_extracted_host_kit(self):
        kit = self.root / "extracted"
        with ZipFile(self.dist("docs") / "devops-host-linux-amd64.zip") as archive:
            archive.extractall(kit)
            rules = archive.read(".dockerignore").decode().splitlines()
            for name in ("catalog/build.py", "catalog/worker_profiles.py", "catalog/official.json", "catalog/registry.json"):
                self.assertIn(name, archive.namelist())
                self.assertIn("!" + name, rules)
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-c",
             "import sys; sys.path.insert(0,'.'); from host.seed_stack import documentation_files; "
             "from pathlib import Path; import catalog.build; "
             "assert Path(catalog.build.__file__).resolve() == Path('catalog/build.py').resolve()"],
            cwd=kit, capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))

    def test_github_use_ships_in_manager_and_offline_docker_context(self):
        directory = self.root / "generation"
        host = self.root / "host"
        prefix = "vendor/github_use/"
        files = {prefix + name for name in (*vendor_github_use.FILES, "ORIGIN.json")}
        with ZipFile(self.manager / "manager.zip") as package, \
             ZipFile(self.dist("github") / "devops-host-linux-amd64.zip") as kit:
            self.assertIn("providers/github_managed.py", package.namelist())
            origin = json.loads(package.read(prefix + "ORIGIN.json"))
            self.assertEqual(origin["repository"], vendor_github_use.REPOSITORY)
            self.assertEqual(origin["path"], vendor_github_use.SOURCE)
            self.assertRegex(origin["commit"], "^[0-9a-f]{40}$")
            self.assertEqual(origin["sha256"], {
                name: hashlib.sha256(package.read(prefix + name)).hexdigest()
                for name in vendor_github_use.FILES
            })
            self.assertEqual({n for n in package.namelist() if n.startswith(prefix)}, files)
            rules = kit.read(".dockerignore").decode().splitlines()
            for name in files:
                self.assertEqual(kit.read(name), package.read(name))
                self.assertIn("!" + name, rules)
            package.extractall(directory)
            kit.extractall(host)
        subprocess.run([sys.executable, "-E", "-S", "-B", "release.py", "rebuild"],
                       cwd=host, check=True, timeout=30, stdout=subprocess.DEVNULL)
        self.assertEqual((host / "rebuild/manager.zip").read_bytes(), (self.manager / "manager.zip").read_bytes())
        # A manager-only upgrade must work with no checkout or extra Python wheels.
        state = self.root.resolve() / "site"
        result = subprocess.run(
            [sys.executable, "-E", "-S", "-B", directory / prefix / "managed.py",
             "--state", state, "--origin", "https://devops.example.com"],
            cwd=self.root, input=b"", capture_output=True, timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        ready = json.loads(result.stdout)
        self.assertRegex(ready["base_url"], r"^http://127\.0\.0\.1:[1-9][0-9]*$")
        for field in ("read_key_file", "control_key_file"):
            path = Path(ready[field])
            self.assertEqual(path.parent, state / "manager")
            self.assertTrue(path.is_file())

    def test_rejects_wrong_cpu_and_unlinked_release(self):
        self.bridge.write_bytes(b"\x7fELF" + bytes(80))
        with self.assertRaisesRegex(ValueError,"Linux"):
            self.dist("invalid")
        (self.manager/"SHA256SUMS").write_text("mismatch")
        with self.assertRaisesRegex(ValueError,"mismatched manager"):
            self.dist("substituted")
