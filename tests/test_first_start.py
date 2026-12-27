"""The local launcher must work from an unpacked manager, not only from a developer shell."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile
from unittest.mock import Mock, patch

from app.worker import invoke
from release import build
from sdk.generate import TOOLS

ROOT = Path(__file__).resolve().parents[1]


class LocalStart(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "my site"
        self.cli = ROOT / "start.py"
        self.env = dict(os.environ, LOOM_DEVOPS_HOME=str(self.home))
        self.env.pop("PYTHONPATH", None)
        self.env.pop("LOOM_DEVOPS_DATABASE_URL", None)

    def cli_result(self, *args, error=None, data=None):
        cmd = [sys.executable, "-I", "-B", str(self.cli), *args]
        p = subprocess.run(cmd, cwd=self.root, env=self.env, capture_output=True,
                           input=data, encoding="utf8", timeout=300)
        self.assertEqual(p.returncode, int(error is not None), args)
        out = json.loads(p.stdout)
        if error:
            self.assertEqual(out["code"], error)
        for filename in ("console.token", "oi.token"):
            path = self.home / filename
            if path.is_file():
                self.assertFalse(path.read_text(encoding="ascii") in p.stdout + p.stderr)
        return out

    def test_cold_start_reports_progress_before_the_manager_listens(self):
        from start import lock
        self.home.mkdir(mode=0o700)
        with lock(self.home / ".startup.lock"):
            result = self.cli_result("status")
            self.assertEqual((result["status"], result["phase"]), ("starting", "dependencies"))
            with lock(self.home / ".service.lock"):
                self.assertEqual(self.cli_result("status")["phase"], "database_and_site")
                (self.home / "stop").touch()
                self.assertEqual(self.cli_result("status")["status"], "stopping")

    def test_live_management_listener_is_exclusive_and_falls_back_only_by_default(self):
        from manager.local_site import bind
        from sdk.contract import Refusal
        from web.server import server_at

        with server_at(Mock(), 0) as first:
            with self.assertRaisesRegex(Refusal, "port_busy"):
                bind(Mock(), first.server_port)
            # Simulate 8850 being occupied without claiming any fixed port in CI.
            def using_default(db, wanted):
                return server_at(db, first.server_port if wanted == 8850 else wanted)
            with patch("manager.local_site.server_at", using_default), bind(Mock(), None) as second:
                self.assertNotEqual(second.server_port, first.server_port)

    def test_read_only_commands_and_schemas_from_zip(self):
        build(self.root / "out")
        with ZipFile(self.root / "out/manager.zip") as archive:
            archive.extractall(self.root / "dist")
        self.cli = self.root / "dist/start.py"
        self.assertEqual(self.cli_result("status")["status"], "stopped")
        self.assertFalse(self.cli_result("doctor")["initialized"])
        self.assertEqual(set(self.cli_result("schema")), set(TOOLS))
        self.assertEqual(self.cli_result("schema", "options"), TOOLS["options"])
        index = self.cli_result("call", "docs")
        self.assertEqual(index["source"], "local_package")
        self.assertIn("deployment", [item["doc"] for item in index["items"]])
        page = self.cli_result("call", "docs", '{"query":"loom.events","doc":"sharing"}')
        self.assertIn("loom.events", page["items"][0]["text"])
        self.cli_result("call", "inspect", error="site_not_running")
        self.cli_result("--port", "65536", error="invalid_port")
        self.assertFalse(self.home.exists())

    def test_preserve_unknown_files_and_explicit_external_configuration(self):
        self.home.mkdir(mode=0o700)
        marker = self.home / "site.id"
        marker.write_bytes(b"pre-existing")
        self.cli_result(error="reserved_for_existing_site")
        self.assertEqual(marker.read_bytes(), b"pre-existing")
        self.assertEqual(list(self.home.iterdir()), [marker])
        self.cli_result("--home", str(ROOT), error="private_home_required")
        self.cli_result("--home", str(self.root / "new"), "--external",
                        error="postgres_external_required")
        self.assertFalse((self.root / "new/local.json").exists())

    @unittest.skipUnless(os.getenv("LOOM_DEVOPS_WHEELS") and os.getenv("LOOM_PG_BIN"),
                         "provide local wheels and PostgreSQL to test isolated installation")
    def test_unpacked_first_publish_restart_and_stop(self):
        build(self.root / "out")
        with ZipFile(self.root / "out/manager.zip") as archive:
            archive.extractall(self.root / "dist")
        self.cli = self.root / "dist/start.py"
        self.addCleanup(self.cli_result, "down")
        # A database in the parent shell is not permission to use it.
        self.env["LOOM_DEVOPS_DATABASE_URL"] = "invalid"
        ready = self.cli_result("up", "--port", "0", "--offline")
        self.assertTrue(ready["created"])
        self.assertEqual(ready["database"], "local")
        self.assertEqual(ready["example"]["status"], "available")
        self.assertNotIn("url", ready["example"])
        self.assertNotEqual((self.home / "console.token").read_bytes(), (self.home / "oi.token").read_bytes())
        self.cli_result("up", "--empty", error="configuration_changed")
        self.assertEqual(self.cli_result("status")["url"], ready["url"])
        options = self.cli_result("call", "options", "-", data='{"intent":"launch","application":"hello"}')
        self.assertEqual(options["total"], 1)
        trial = self.cli_result("demo", "--offline")
        self.assertTrue(trial["example"]["operation_id"])
        self.assertEqual(trial["example"]["status"], "verified")
        self.assertTrue(trial["example"]["url"].startswith("http://127.0.0.1:"))
        self.assertTrue(self.cli_result("demo")["example"]["reused"])
        # Read the real release through the separately granted OIApp.
        oi = trial["oi"]
        cfg = dict(port=oi["port"], allowed_callers=[dict(instance_ref="dev", identity="agent",
                   actions=["inspect"], grant_file=oi["grant_file"])])
        frame = dict(context=dict(instance_ref="dev", access_identity="agent"), handler="inspect",
                     input=dict(deployment=trial["example"]["deployment"]), call_id="smoke-lookup")
        self.assertEqual(invoke(cfg, frame)["release_id"], trial["example"]["release_id"])
        self.assertEqual(self.cli_result("down")["status"], "stopped")
        self.assertEqual(self.cli_result("status")["status"], "stopped")
        self.env.pop("LOOM_PG_BIN")
        self.env.pop("LOOM_DEVOPS_WHEELS")
        resumed = self.cli_result("demo", "--offline")
        self.assertTrue(resumed["example"]["reused"])
        self.assertEqual(resumed["site_id"], ready["site_id"])
        for field in ("artifact", "release_id", "version"):
            self.assertEqual(resumed["example"][field], trial["example"][field])
        self.cli_result("down")
        (self.home / "site/site.id").unlink()
        self.cli_result("--offline", error="site_incomplete")
        self.assertFalse((self.home / "site/site.id").exists())

    @unittest.skipUnless(os.getenv("LOOM_DEVOPS_WHEELS") and os.getenv("LOOM_DEVOPS_DATABASE_URL"),
                         "provide local wheels and a disposable integration database")
    def test_empty_external_site_respects_port_and_never_adopts_a_listener(self):
        self.env["LOOM_DEVOPS_DATABASE_URL"] = os.environ["LOOM_DEVOPS_DATABASE_URL"]
        self.addCleanup(self.cli_result, "down")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen()
            self.cli_result("--offline", "--external", "--empty", "--port",
                            str(sock.getsockname()[1]), error="port_busy")
            self.assertFalse((self.home / "running.json").exists())
        ready = self.cli_result("--offline", "--port", "0")
        self.assertNotIn("example", ready)
        self.assertEqual(ready["database"], "external")
        self.assertFalse((self.home / "pg").exists())
        self.cli_result("demo", error="example_unavailable")
        self.cli_result("down")
        self.env.pop("LOOM_DEVOPS_DATABASE_URL")
        self.cli_result("--offline", error="postgres_external_required")
