"""A standard single-machine site, with a real DB, worker and native application."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from host.local_executor import LocalExecutor
from manager import machine
from manager.api import call
from manager.plan import deployment_ref
from manager.state import Store
from sdk.contract import Refusal
from tests import ra_site
from web import server


class LocalExecutorTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, LOOM_CLUSTER_NODES=""))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = Store(self.root / "site")
        self.addCleanup(self.db.close)
        # Windows venv launchers spawn a second process. The native provider
        # verifies the PID of the executable it starts against its HTTP reply.
        with patch.object(sys, "executable", getattr(sys, "_base_executable", sys.executable)):
            self.ports = ra_site.setup(self.root, self.db)
        self.profile = self.db.path / "site.json"
        self.site = self.db.base_site()
        self.site["standard_oi"] = dict(version=1, environment="prod")
        grant = self.site["grants"]["lab"]
        grant["environments"] = ["prod"]
        self.assertNotIn("manage_hosts", grant["actions"])
        self.save()

    def save(self):
        self.profile.write_text(json.dumps(self.site), encoding="utf8")

    def inspect(self, view, actor="lab", **args):
        return call(self.db, actor, "interaction.inspect", dict(view=view, **args))

    def test_durable_membership_not_a_second_worker_or_an_invitation(self):
        before = self.profile.read_bytes()
        old = LocalExecutor(self.db, self.site)
        self.assertTrue(old.pulse(self.db))
        row, = self.inspect("hosts")["items"]
        self.assertTrue(row["online"])
        self.assertEqual(row["capabilities"], ["native", "deploy", "build"])
        self.assertEqual(row["environments"], ["prod"])
        self.assertEqual(row["host"], self.inspect("hosts", "@local")["items"][0]["host"])
        self.assertEqual(self.db.all("fleet_host"), {})
        self.assertNotIn("machine", row)
        self.assertEqual(self.inspect("hosts", query="other")["items"], [])
        with self.assertRaisesRegex(Refusal, "denied"):
            call(self.db, "lab", "interaction.options", dict(intent="host_join"))
        node, = self.inspect("builds")["nodes"]
        self.assertTrue(node["enabled"])
        self.assertEqual((node["host"], node["target"]), (row["host"], "deployment"))
        self.assertNotIn("docker", node["tools"])
        self.db.db.execute("UPDATE loom_devops.executor_members SET seen_at=clock_timestamp()"
                           " - interval '10 seconds' WHERE site_id=%s", (self.db.site_id,))
        self.assertFalse(self.inspect("builds")["nodes"][0]["enabled"])
        self.assertEqual(self.inspect("hosts")["items"][0]["status"], "offline")
        current = LocalExecutor(self.db, self.site)
        self.assertFalse(old.pulse(self.db))
        self.assertTrue(current.pulse(self.db))
        self.assertTrue(self.inspect("builds")["nodes"][0]["enabled"])
        self.assertEqual(len(self.db.all("executor_machine")), 1)
        self.assertEqual(before, self.profile.read_bytes())

    def test_scoped_read_does_not_cross_environments_or_change_existing_sites(self):
        other = self.site["grants"]["lab"]
        other["environments"] = ["test"]
        self.save()
        local = LocalExecutor(self.db, self.site)
        local.pulse(self.db)
        self.assertEqual(self.inspect("builds")["nodes"], [])
        with self.assertRaisesRegex(Refusal, "denied"):
            self.inspect("hosts")
        other["environments"] = ["prod"]
        del self.site["standard_oi"]
        self.save()
        self.assertIsNone(machine.local_environment(self.site))
        self.assertEqual(self.inspect("builds")["nodes"], [])
        with self.assertRaisesRegex(Refusal, "denied"):
            self.inspect("hosts")

    def test_missing_native_builder_does_not_report_build(self):
        for source in self.site["sources"].values():
            source["builder"]["argv"] = [str(self.root / "missing")]
        self.save()
        LocalExecutor(self.db, self.site).pulse(self.db)
        self.assertEqual(self.inspect("builds")["nodes"], [])
        self.assertEqual(self.inspect("hosts")["items"][0]["capabilities"], ["native", "deploy"])

    def test_server_runs_the_automatic_worker_and_real_native_build(self):
        stopping = threading.Event()
        db = self.db.reopen()
        web = server.server_at(db, 0)
        http = threading.Thread(target=server.serve, args=(db, web.server_port),
                                kwargs=dict(server=web, stopping=stopping.is_set), daemon=True)
        http.start()
        dep = deployment_ref("prod", "worker")
        port = self.ports[dep]
        (self.root / "heartbeat").touch()

        def submit(action, **args):
            pre = call(self.db, "lab", "preflight", dict(action=action, input=args))
            self.assertEqual(pre["state"], "ready", pre)
            op = call(self.db, "lab", action, dict(plan_ref=pre["plan_ref"], confirm=True))
            web.signal.set()
            def complete():
                row = self.db.get("operation", op["operation_id"])
                return row if row["status"] not in ("queued", "running") else None
            result = ra_site.wait(complete, action, 18)
            self.assertEqual(result["status"], "succeeded", result.get("code"))

        try:
            ra_site.wait(lambda: self.inspect("hosts")["items"][0]["online"], "heartbeat")
            seen = self.inspect("builds")["nodes"][0]["last_seen"]
            submit("save_project", mode="create", project="nova", source="ci-blue")
            submit("publish", project="nova", environment="prod", name="worker", revision="s3")
            self.assertEqual(ra_site.get(port)["application"], "nova")
            self.assertEqual(self.inspect("hosts")["items"][0]["instances"][0]["deployment"], dep)
            ra_site.wait(lambda: self.inspect("builds")["nodes"][0]["last_seen"] > seen, "next pulse")
        finally:
            stopping.set()
            http.join(timeout=12)
            (self.root / f"{port}.live").unlink(missing_ok=True)
            ra_site.wait(lambda: not ra_site.get(port), "stop app")
        self.assertFalse(http.is_alive())
