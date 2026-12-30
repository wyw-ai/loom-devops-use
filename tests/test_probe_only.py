"""A native health adapter does not provide a deployment recipe."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from executor import jobs
from manager import api, plan, units
from manager.state import Grant, Store
from providers import runtime
from sdk.contract import Refusal, compact, digest


class ProbeOnly(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = db = Store(Path(temp.name) / "db")
        self.addCleanup(db.close)
        self.key = plan.deployment_ref("production", "service")
        self.slot = dict(project="orders", adopt_only=True, checks={},
                         units=dict(api=dict(provider="native", argv=["operator-probe"])))
        manifest = "deploy/deployment.yaml"
        source = dict(project="orders", current="r1", upstream=dict(kind="manual", label="Snapshot"),
                      revisions=dict(r1=dict(path="/snapshot", digest=digest("files"))))
        self.site = dict(version=1, environments=dict(production=dict(slots=dict(service=self.slot))),
                         sources=dict(src=source))
        (db.path / "site.json").write_text(compact(self.site))
        db.put("project", "orders", dict(project="orders", revision=1, source="src", manifest=manifest))
        self.artifact = dict(kind="binary", source="offline", binary="orders", version="snapshot")
        doc = dict(units=dict(api=dict(provider="native", artifact="server")), artifacts=dict(server=self.artifact))
        self.release = dict(project="orders", release_id="rel-orders", revision="r1", source="src",
                            digest=digest("files"), manifest=manifest, artifacts=dict(server=digest("identity")),
                            spec=dict(sequence=["api"], document=doc))
        db.put("release", "rel-orders", self.release)
        self.dep = dict(project="orders", deployment=self.key, name="service", environment="production",
                        state="running", release_id="rel-orders", revision=1, version="r1",
                        health="healthy", bindings={}, reservations={}, versions={"rel-orders": {}}, policy={})
        db.put("deployment", self.key, self.dep)

    def test_probe_retains_health_without_promising_updates(self):
        before = api.call(self.db, "@local", "inspect", dict(deployment=self.key))
        self.assertTrue(before["stale"])
        with patch("providers.runtime.adapter") as adapter:
            op = api.call(self.db, "@local", "healthcheck", dict(deployment=self.key))
            jobs.drain(self.db)
            result = api.call(self.db, "@local", "get_operation", dict(operation_id=op["operation_id"]))
            self.assertEqual(result["status"], "succeeded")
            self.assertEqual(adapter.call_args.args[1], "probe")
        info = api.call(self.db, "@local", "inspect", dict(deployment=self.key))
        self.assertEqual(info["health"], "healthy")
        self.assertEqual(info["consistency"]["state"], "probe_only")
        self.assertNotIn("operator-probe", compact(info))
        update = api.call(self.db, "@local", "inspect", dict(deployment=self.key, updates=True))
        self.assertEqual(update["update_state"], "blocked")
        self.assertFalse(update["change"])
        grant = Grant(self.site, "@local")
        member, = units.inventory(self.db, self.site, grant, self.key)["items"]
        self.assertNotIn("restart", member["actions"])
        self.assertEqual(member["health"], "healthy")
        for intent in ["restart", "stop", "undeploy", "update", "switch_source"]:
            args = dict(application="orders") if intent == "switch_source" else dict(deployment=self.key)
            choice, = api.call(self.db, "@local", "options", dict(intent=intent, **args))["items"]
            self.assertTrue(choice["readonly"])
        blocked = api.call(self.db, "@local", "preflight", dict(
            action="change_runtime", input=dict(deployment=self.key, intent="restart")))
        self.assertEqual(blocked["code"], "adoption_blocked")
        for intent in ("start", "restart", "stop", "undeploy"):
            with self.assertRaisesRegex(Refusal, "adoption_blocked"):
                runtime.action(self.site, self.slot, self.dep, self.release, "api", intent, "test")

    def test_remaining_native_slots_and_other_providers_respect_their_own_contract(self):
        self.assertTrue(runtime.probe_only(self.slot, self.release))
        self.slot["adopt_only"] = False
        self.assertFalse(runtime.probe_only(self.slot, self.release))
        self.slot["adopt_only"] = True
        self.artifact["version"] = "v1"
        self.assertFalse(runtime.probe_only(self.slot, self.release))
        self.slot["units"]["api"]["probe_only"] = True
        self.assertTrue(runtime.probe_only(self.slot, self.release))
        self.slot["units"]["api"]["provider"] = "oic"
        self.assertFalse(runtime.probe_only(self.slot, self.release))
