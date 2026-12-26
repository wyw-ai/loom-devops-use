"""Exercise the UI with an existing Playwright installation, Chrome and a private site.

Set LOOM_PLAYWRIGHT_MODULE to a Node Playwright module path if not on NODE_PATH.
Set LOOM_BROWSER_EXECUTABLE for an installed browser instead of a Playwright binary.
No package or browser is downloaded. The native unit is the same temporary test
adapter used in test_management, with the real loopback API, journal and executor.
"""

import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

from executor.jobs import drain
from manager.state import Store
from sdk.manifest import snapshot
from tests import test_management
from web.server import server_at


class Portal(unittest.TestCase):
    def register_consumer(self, trial):
        # The approved adapter writes a test-only value. Neither the path nor
        # its contents belong in the browser's inventory or operation receipt.
        adapter = """
import json, os, sys
path = json.load(sys.stdin)["credential_file"]
with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
    stream.write("portal-adapter-private")
"""
        trial.slot["provides"] = dict(database=dict(
            driver="adapter", capabilities=["postgres"], capacity=2,
            argv=[sys.executable, "-I", "-c", adapter]))
        operator = trial.site["grants"]["operator"]
        operator.update(modes=["shared"], resources=["*"], allocations=["*"],
                        projects=["demo", "reports"], sources=["source", "report-source"])
        env = trial.site["environments"]["team"]
        env["modes"] = ["shared"]
        env["slots"]["reports-web"] = dict(project="reports", units=trial.slot["units"])
        path = trial.root / "reports"
        path.mkdir()
        doc = dict(trial.doc, project="reports", dependencies=dict(
            db=dict(kind="resource", allocate=True, capabilities=["postgres"])))
        doc["units"]["server"]["bindings"] = dict(database="db")
        (path / "app.json").write_text(json.dumps(doc))
        trial.site["sources"]["report-source"] = dict(
            project="reports", current="v1", builder=trial.site["sources"]["source"]["builder"],
            revisions=dict(v1=dict(path=str(path), digest=snapshot(path))))
        trial.write()
        trial.change("save_project", mode="create", project="reports", source="report-source", manifest="app.json")

    def run_browser(self, resources=False):
        node = shutil.which("node")
        if not node:
            self.skipTest("requires Node.js")
        script = Path(__file__).with_suffix(".cjs")
        if not os.getenv("LOOM_PLAYWRIGHT_MODULE") and subprocess.run(
            [node, "-e", "require.resolve('playwright')"],
            cwd=script.parent,
            stderr=subprocess.DEVNULL,
        ).returncode:
            self.skipTest("requires existing Playwright or LOOM_PLAYWRIGHT_MODULE")

        trial = test_management.Trial()
        self.addCleanup(trial.doCleanups)
        trial.setUp()
        if resources:
            self.register_consumer(trial)
        grants = trial.site["grants"]
        grants["reviewer"] = dict(grants["operator"], approvals=[])
        secrets_env = {}
        credentials = {}
        for name, grant in grants.items():
            key = "PORTAL_TEST_" + name.upper()
            grant["token_env"] = key
            secrets_env[key] = credentials[name] = secrets.token_hex(24)
        trial.write()
        trial.start()
        original = set(trial.db.all("operation"))
        server = server_at(trial.db, 0)
        stop = threading.Event()
        errors = []

        def executor():
            worker = Store(trial.db.path)
            try:
                while not stop.is_set():
                    if server.signal.wait(0.25):
                        server.signal.clear()
                        drain(worker)
            except Exception as exc:
                errors.append(exc)
            finally:
                worker.close()

        listener = threading.Thread(target=server.serve_forever, daemon=True)
        runner = threading.Thread(target=executor, daemon=True)
        env = dict(os.environ)
        env.pop("LOOM_DEVOPS_DATABASE_URL", None)
        config = {
            "origin": "http://127.0.0.1:" + str(server.server_port),
            "credentials": credentials,
            "deployment": trial.target["deployment"],
        }
        with patch.dict(os.environ, secrets_env):
            listener.start()
            runner.start()
            try:
                result = subprocess.run(
                    [node, str(script), "resources" if resources else "publish"],
                    env=env,
                    cwd=script.parent,
                    input=json.dumps(config),
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    timeout=90,
                )
            finally:
                server.shutdown()
                server.server_close()
                stop.set()
                server.signal.set()
                listener.join(5)
                runner.join(10)
        self.assertFalse(runner.is_alive())
        self.assertFalse(errors, errors)
        self.assertEqual(result.returncode, 0, result.stderr)
        operations = trial.db.all("operation")
        added = set(operations) - original
        self.assertEqual(len(added), 1)
        job = operations[added.pop()]
        self.assertEqual(job["actor"], "operator")
        self.assertEqual(job["action"], "publish")
        self.assertEqual(job["status"], "succeeded")
        self.assertEqual(job["operation_id"], result.stdout.strip())
        return trial

    def test_browser_publish_and_disconnect(self):
        trial = self.run_browser()
        self.assertEqual(trial.ask("status", {"target": trial.target})["version"], "two")

    def test_browser_resource_allocation(self):
        trial = self.run_browser(resources=True)
        record, = trial.db.all("allocation").values()
        self.assertEqual(record["state"], "active")
        self.assertEqual(record["provider"], trial.target["deployment"])
        self.assertEqual(record["project"], "reports")
        dep = trial.ask("status", {"target": {"deployment": record["consumer"]}})
        self.assertEqual(dep["bindings"]["db"]["allocation"], record["allocation"])


if __name__ == "__main__":
    unittest.main()
