"""PostgreSQL integration for a live Compose group with a shared network namespace."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from manager import adoption, api, compose_handoff, plan
from manager.state import Store
from sdk.contract import Refusal, compact, digest


class ComposeHandoff(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = db = Store(Path(tmp.name) / "db")
        self.addCleanup(db.close)
        self.key = plan.deployment_ref("production", "stack")
        self.names = ["gateway", "worker"]
        slot = dict(project="bundle", compose="physical", services=self.names, adopt_only=True)
        env = dict(slots=dict(stack=slot), modes=["shared", "external"])
        self.site = dict(version=1, environments=dict(production=env),
                         sources=dict(old=dict(project="bundle", format="compose")))
        (db.path / "site.json").write_text(compact(self.site))
        db.put("project", "bundle", dict(project="bundle", revision=1, source="old", manifest="rollout.json"))
        db.put("release", "rel-old", dict(project="bundle", release_id="rel-old", revision="r1",
               source="old", spec=dict(sequence=self.names, compose=dict(project="physical"))))
        db.put("deployment", self.key, dict(project="bundle", deployment=self.key, name="stack",
               environment="production", state="running", release_id="rel-old", revision=1, version="r1",
               health="unknown", bindings={}, reservations={}, versions={"rel-old": {}}, policy={}))
        self.facts = {n: dict(state="match", reason="verified", ready=True, identity=digest(n),
                              files=[], digest="sha256:" + digest("image-" + n), rollback_verified=False)
                      for n in self.names}
        self.services = {n: dict(image=f["digest"], repository="https://github.com/example/" + n)
                         for n, f in self.facts.items()}
        self.services["gateway"].update(resources=["database"], commit="c" * 40)
        self.services["worker"].update(needs=["gateway"], peer="gateway")
        self.req = dict(services=self.services, resources={"database": "postgresql"})
        for target in ("action", "build", "command"):
            guard = patch("providers.runtime." + target, side_effect=AssertionError("unexpected runtime access"))
            guard.start()
            self.addCleanup(guard.stop)
        capture = patch("providers.live_inventory.capture_container", side_effect=self.capture)
        capture.start()
        self.addCleanup(capture.stop)

    def capture(self, project, name, **kwargs):
        self.assertEqual(project, "physical")
        self.assertEqual(kwargs.get("peer"), self.services[name].get("peer"))
        return dict(self.facts[name])

    def transfer(self, apply=None):
        return compose_handoff.transfer(self.db, self.key, self.req, apply=apply)

    def inspect(self, key):
        return api.call(self.db, "@local", "interaction.inspect", dict(deployment=key))

    def test_commit_archives_parent_and_preserves_consumers_across_reopen(self):
        preview = self.transfer()
        self.assertFalse(preview["recorded"])
        self.assertEqual(set(self.db.all("deployment")), {self.key})
        self.assertFalse(self.db.all("compose_handoff"))
        result = self.transfer(preview["fingerprint"])
        self.assertTrue(result["recorded"])
        refs = result["deployments"]
        db = self.db.reopen()
        self.addCleanup(db.close)
        self.assertEqual(db.base_site(), self.site)
        self.assertEqual(len(db.site()["sources"]), 3)
        self.assertEqual(set(plan.active(db)), set(refs.values()))
        parent = db.get("deployment", self.key)
        self.assertEqual(parent["state"], "removed")
        self.assertEqual(parent["transferred_to"], refs)
        self.assertEqual(parent["handed_off"], self.names)
        self.assertTrue(db.get("project", "bundle")["removed"])
        self.assertEqual(db.get("release", parent["release_id"])["revision"], "r1")
        gateway = self.inspect(refs["gateway"])
        self.assertEqual(gateway["consumers"], [refs["worker"]])
        self.assertEqual(gateway["bindings"]["database"], dict(mode="external", ref="database"))
        self.assertEqual(gateway["origin"]["commit"], "c" * 40)
        self.assertFalse(gateway["origin"]["verified"])
        self.assertFalse(db.all("allocation"))
        worker = db.get("deployment", refs["worker"])
        self.assertEqual(worker["bindings"], dict(gateway=dict(mode="shared", ref=refs["gateway"])))
        self.assertEqual(worker["versions"][worker["release_id"]], worker["bindings"])
        child = db.get("release", worker["release_id"])
        self.assertEqual(child["artifacts"]["worker"], self.facts["worker"]["digest"])
        self.assertEqual(child["spec"]["document"]["dependencies"]["gateway"]["project"], "gateway")
        self.assertFalse(db.all("operation"))

    def test_observation_blocks_restart_and_refresh_reports_drift(self):
        refs = self.transfer(self.transfer()["fingerprint"])["deployments"]
        key = refs["worker"]
        view = self.inspect(key)["consistency"]
        self.assertEqual(view["state"], "verified")
        self.assertIn("observed_container", view["blockers"])
        self.assertIn("rollback_unverified", view["blockers"])
        for intent in ("stop", "restart"):
            result = api.call(self.db, "@local", "preflight", dict(
                action="change_runtime", input=dict(deployment=key, intent=intent)))
            self.assertEqual(result["code"], "adoption_blocked")
        self.assertFalse(adoption.refresh(self.db, key)["changed"])
        self.facts["worker"]["identity"] = digest("different")
        self.assertTrue(adoption.refresh(self.db, key)["changed"])
        info = self.inspect(key)
        self.assertEqual(info["health"], "unknown")
        self.assertEqual(info["consistency"]["state"], "drift")
        self.assertFalse(self.db.all("operation"))

    def test_resample_rejects_changed_identity_image_or_mounted_file(self):
        fingerprint = self.transfer()["fingerprint"]
        for change, code in ((dict(identity=digest("new")), "stale_observation"),
                             (dict(digest="sha256:" + digest("new")), "source_changed"),
                             (dict(files=[digest("other")]), "source_changed")):
            with self.subTest(change=change), patch.dict(self.facts["worker"], change):
                with self.assertRaisesRegex(Refusal, code):
                    self.transfer(fingerprint)
        self.assertEqual(set(plan.active(self.db)), {self.key})
        self.assertFalse(self.db.all("compose_handoff"))

    def test_never_overwrite_existing_project(self):
        fingerprint = self.transfer()["fingerprint"]
        current = dict(project="worker", source="someone-else", revision=7)
        self.db.put("project", "worker", current)
        with self.assertRaisesRegex(Refusal, "handoff_conflict"):
            self.transfer(fingerprint)
        self.assertEqual(self.db.get("project", "worker"), current)
        self.assertFalse(self.db.get("project", "bundle").get("removed"))
        self.assertFalse(self.db.all("compose_handoff"))

    def test_never_overwrite_existing_resource(self):
        config = deepcopy(self.site)
        config["environments"]["production"]["resources"] = {"database": {"health": "healthy"}}
        (self.db.path / "site.json").write_text(compact(config))
        with self.assertRaisesRegex(Refusal, "handoff_conflict"):
            self.transfer()
        self.assertEqual(self.db.site(), config)

    def test_partial_database_failure_rolls_back_whole_transfer(self):
        preview = self.transfer()
        put = self.db.put

        def interrupted(kind, key, value):
            if kind == "deployment" and key == preview["deployments"]["worker"]:
                raise OSError("simulated interruption")
            put(kind, key, value)

        with patch.object(self.db, "put", side_effect=interrupted), self.assertRaises(OSError):
            self.transfer(preview["fingerprint"])
        self.assertFalse(self.db.all("compose_handoff"))
        self.assertEqual(set(plan.active(self.db)), {self.key})
        self.assertEqual(set(self.db.all("project")), {"bundle"})
        self.assertEqual(set(self.db.all("release")), {"rel-old"})
        self.assertFalse(self.db.all("adoption"))
        self.assertTrue(self.transfer(preview["fingerprint"])["recorded"])

    def test_reject_partial_transfer_cycles_and_network_without_owner(self):
        with patch.dict(self.services, {"gateway": self.services["gateway"]}, clear=True):
            with self.assertRaisesRegex(Refusal, "topology_changed"):
                self.transfer()
        with patch.dict(self.services["gateway"], needs=["worker"]):
            with self.assertRaisesRegex(Refusal, "invalid_dependency"):
                self.transfer()
        with patch.dict(self.services["worker"], needs=[]):
            with self.assertRaisesRegex(Refusal, "unknown_network_owner"):
                self.transfer()
        self.assertFalse(self.db.all("compose_handoff"))
