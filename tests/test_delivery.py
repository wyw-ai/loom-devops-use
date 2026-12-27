import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import subprocess
import sys
from zipfile import ZipFile

from bundle import maintenance_delta
from release import build
from sdk.generate import TOOLS
from providers.oic import approved
from sdk.contract import Refusal


class Delivery(unittest.TestCase):
    def test_install_without_checkout(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            hashes = build(base / "out")
            self.assertEqual(hashes, build(base / "again"))
            self.assertEqual(
                (base / "out" / "SHA256SUMS").read_bytes(),
                b"".join(f"{digest}  {name}\n".encode("ascii") for name, digest in hashes.items()),
            )
            with ZipFile(base / "out" / "manager.zip") as z:
                self.assertNotIn("site.json", z.namelist())
                from sdk.documentation import DOCUMENTS
                self.assertIn("sdk/documentation.py", z.namelist())
                for _, path in DOCUMENTS.values():
                    self.assertIn(path, z.namelist())
                self.assertIn("manager/import_sqlite.py", z.namelist())
                self.assertTrue({"manager/assembly.py", "manager/sharing.py", "catalog/loom.yaml",
                                "sdk/applications.py", "sdk/discovery.py",
                                "sdk/discovery_compose.py"} <= set(z.namelist()))
                self.assertIn(b"psycopg[binary]==", z.read("requirements.txt"))
                z.extractall(base / "package")
            subprocess.run(
                [
                    sys.executable,
                    "-B",
                    "devops.py",
                    "--state",
                    str(base / "state"),
                    "init",
                ],
                cwd=base / "package",
                check=True,
            )
            result = subprocess.check_output(
                [
                    sys.executable,
                    "-B",
                    "devops.py",
                    "--state",
                    str(base / "state"),
                    "call",
                    "discover",
                    "{}",
                ],
                cwd=base / "package",
            )
            self.assertEqual(json.loads(result), {"items": []})
            self.assertFalse((base / "state" / "manager.sqlite").exists())
            self.assertEqual(
                json.loads(subprocess.check_output(
                    [sys.executable, "-B", "devops.py", "--state", str(base / "state"), "supervise"],
                    cwd=base / "package",
                )), []
            )
            with ZipFile(base / "out" / "loom-devops.zip") as z:
                self.assertEqual(
                    set(z.namelist()), {"app.yaml", "worker.py"}
                )
                self.assertEqual(json.loads(z.read("app.yaml"))["actions"], TOOLS)
                z.extractall(base / "app")
            # The OIApp remains usable with only the Python standard library.
            ready = subprocess.check_output(
                [sys.executable, "-I", "-S", "-B", "worker.py"],
                input=b'{"type":"start","protocol":1,"config":{}}\n',
                cwd=base / "app",
                env={k: v for k, v in os.environ.items() if k != "LOOM_DEVOPS_DATABASE_URL"},
                timeout=10,
            )
            self.assertEqual(set(json.loads(ready)["handlers"]), set(TOOLS))

    def test_offline_epoch(self):
        old = {
            "services": {
                "writer": dict(image="a", volumes=["one"]),
                "replica": dict(image="r"),
            }
        }
        changed = {
            "services": {
                "writer": dict(image="b", volumes=["one"]),
                "replica": dict(image="r"),
            }
        }
        maintenance_delta(old, changed, ["writer"], ["replica"])
        for key in ("replica", "unverified"):
            with self.assertRaises(Refusal):
                maintenance_delta(old, changed, [key], ["replica"])
        changed["services"]["writer"]["volumes"] = ["two"]
        with self.assertRaises(Refusal):
            maintenance_delta(old, changed, ["writer"], ["replica"])

    def test_app_package_scope(self):
        digest = "a" * 64
        target = dict(
            url="http://127.0.0.1:9999",
            host="lab",
            channel="lab",
            token_env="MANAGE",
            instance="instance",
            package="app",
            releases={digest: "/reviewed/app.zip"},
            exports={"actions": ["count"]},
        )
        approved(target, "app", digest)
        for conf, name, sha in [
            (target, "other", digest),
            (target, "app", "f" * 64),
            (dict(target, url="http://outside.example"), "app", digest),
        ]:
            with self.assertRaises(Refusal):
                approved(conf, name, sha)
