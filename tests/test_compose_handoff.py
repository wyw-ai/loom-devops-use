"""PostgreSQL integration for a live Compose group with a shared network namespace."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from executor import jobs
from manager import adoption, api, compose_handoff, maintenance, plan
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

    def probe(self, key, **kwargs):
        args = dict(deployment=key, **kwargs)
        op = api.call(self.db, "@local", "healthcheck", args)
        with patch("manager.routing.apply") as apply, patch("manager.routing.record") as record:
            jobs.drain(self.db)
            apply.assert_not_called()
            record.assert_not_called()
        return api.call(self.db, "@local", "get_operation", dict(operation_id=op["operation_id"]))

    def test_read_only_probe_refreshes_evidence_and_resolves_only_requested_incident(self):
        key = self.transfer(self.transfer()["fingerprint"])["deployments"]["worker"]
        dep = self.db.get("deployment", key)
        self.db.put("deployment", key, dict(dep, health="unhealthy"))
        prior = self.db.get("adoption", key)
        self.db.put("adoption", key, dict(prior, at=0))
        for incident in ("old", "other"):
            self.db.put("incident", incident, dict(incident=incident, deployment=key,
                        state="open", code="adoption_blocked"))
        self.assertEqual(self.inspect(key)["health"], "unknown")
        with patch("providers.live_inventory.capture_container", wraps=self.capture) as sample:
            result = self.probe(key, incident="old")
            self.assertEqual(sample.call_count, 1)
        self.assertEqual((result["status"], result["health"]), ("succeeded", "healthy"))
        self.assertEqual(result["actual"], dep["release_id"])
        self.assertEqual(self.db.get("incident", "old")["resolved_by"], result["operation_id"])
        self.assertEqual(self.db.get("incident", "other")["state"], "open")
        current = self.db.get("deployment", key)
        self.assertEqual(current, dict(dep, observed_at=current["observed_at"], revision=dep["revision"] + 1))
        self.assertEqual(self.db.get("adoption", key)["at"], current["observed_at"])
        self.assertEqual(self.db.get("adoption", key)["scope"], prior["scope"])
        info = self.inspect(key)
        self.assertEqual(info["health"], "healthy")
        self.assertEqual(info["consistency"]["state"], "verified")
        self.assertIn("observed_container", info["consistency"]["blockers"])
        self.assertIn("rollback_unverified", info["consistency"]["blockers"])
        blocked = api.call(self.db, "@local", "preflight", dict(
            action="change_runtime", input=dict(deployment=key, intent="restart")))
        self.assertEqual(blocked["code"], "adoption_blocked")

    def test_probe_distinguishes_drift_unknown_and_real_failure(self):
        key = self.transfer(self.transfer()["fingerprint"])["deployments"]["worker"]
        with patch.dict(self.facts["worker"], identity=digest("replacement")):
            result = self.probe(key)
        self.assertEqual((result["status"], result["health"], result["code"]),
                         ("failed", "unknown", "observation_drift"))
        self.assertEqual(self.inspect(key)["consistency"]["state"], "drift")
        self.assertFalse(self.db.all("incident"))
        with patch("providers.live_inventory.capture_container", side_effect=Refusal("health_failed")):
            result = self.probe(key)
        self.assertEqual((result["status"], result["health"], result["code"]),
                         ("failed", "unhealthy", "health_failed"))
        self.assertEqual(self.db.get("deployment", key)["health"], "unhealthy")
        self.assertEqual(self.inspect(key)["health"], "unhealthy")
        ref = result["incident"]
        with patch("providers.live_inventory.capture_container", side_effect=Refusal("not_installed")):
            absent = self.probe(key, incident=ref)
        self.assertEqual(absent["incident"], ref)
        self.assertEqual(absent["health"], "unhealthy")
        self.assertEqual(self.inspect(key)["health"], "unhealthy")
        with patch("providers.live_inventory.capture_container", side_effect=OSError("host unavailable")):
            result = self.probe(key, incident=ref)
        self.assertEqual((result["status"], result["health"], result["code"]),
                         ("failed", "unknown", "observation_unverified"))
        self.assertEqual(self.db.get("incident", ref)["state"], "open")
        self.assertEqual(len(self.db.all("incident")), 1)
        self.assertEqual(self.db.get("deployment", key)["health"], "unknown")
        self.assertEqual(self.probe(key, incident=ref)["health"], "healthy")
        self.assertEqual(self.db.get("incident", ref)["state"], "resolved")

    def test_probe_rejected_at_commit_is_terminal_without_overwriting_status(self):
        key = self.transfer(self.transfer()["fingerprint"])["deployments"]["worker"]
        prior = self.db.get("deployment", key)
        receipt = self.db.get("adoption", key)
        newer = dict(prior, revision=prior["revision"] + 1, health="unknown")

        def concurrent_change(*args, **kwargs):
            self.db.put("deployment", key, newer)
            return self.capture(*args, **kwargs)

        with patch("providers.live_inventory.capture_container", side_effect=concurrent_change):
            result = self.probe(key)
        self.assertEqual((result["status"], result["health"], result["code"]),
                         ("failed", "unknown", "stale_observation"))
        self.assertEqual(self.db.get("deployment", key), newer)
        self.assertEqual(self.db.get("adoption", key), receipt)
        self.assertFalse(self.db.all("incident"))
        self.assertFalse(self.db.pending())

    def test_observed_slot_monitor_never_attempts_recovery_or_update(self):
        key = self.transfer(self.transfer()["fingerprint"])["deployments"]["worker"]
        grant = dict(projects=["worker"], environments=["production"], deployments=[key],
                     actions=["healthcheck", "get_operation", "check_updates"])
        self.site["grants"] = dict(watcher=grant)
        self.site["windows"] = {"always": list(range(24))}
        (self.db.path / "site.json").write_text(compact(self.site))
        dep = self.db.get("deployment", key)
        dep.update(previous="previous", policy=dict(on_failure="rollback", auto_update=["project"],
                                                   window="always"))
        self.db.put("deployment", key, dep)
        self.db.put("monitor", key, dict(revision=dep["release_id"], failures=1))
        cfg = dict(actor="watcher", seconds=10, rollback=True, update=True)
        with patch.object(maintenance, "submit") as submit, patch.object(maintenance, "call", wraps=api.call) as call:
            with patch("providers.live_inventory.capture_container", side_effect=Refusal("health_failed")):
                maintenance.observe(self.db, dep, cfg)
            watch = self.db.get("monitor", key)
            self.assertEqual(watch["failures"], 0)
            self.assertEqual(watch["quarantine"], [])
            self.assertEqual(self.db.get("incident", watch["incident"])["state"], "open")
            with patch.object(maintenance, "now", return_value=maintenance.now() + 15000):
                maintenance.observe(self.db, self.db.get("deployment", key), cfg)
            self.assertEqual(self.db.get("incident", watch["incident"])["state"], "resolved")
            self.assertNotIn("check_updates", [c.args[2] for c in call.call_args_list])
            submit.assert_not_called()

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

    def test_explicit_container_review_is_scoped_durable_and_does_not_clear_health(self):
        refs = self.transfer(self.transfer()["fingerprint"])["deployments"]
        key = refs["gateway"]
        original = self.db.all("compose_handoff")
        other = self.db.get("adoption", refs["worker"])
        self.facts["gateway"]["identity"] = digest("replacement")
        self.assertEqual(self.probe(key)["code"], "observation_drift")
        before = self.db.get("deployment", key)
        preview = compose_handoff.review_container(self.db, key)
        self.assertTrue(preview["changed"])
        self.assertFalse(self.db.all("compose_identity"))
        recorded = compose_handoff.review_container(self.db, key, apply=preview["fingerprint"])
        self.assertTrue(recorded["recorded"])
        self.assertEqual(original, self.db.all("compose_handoff"))
        self.assertEqual(other, self.db.get("adoption", refs["worker"]))
        self.assertEqual(before, self.db.get("deployment", key))
        self.assertTrue(any("container_review" in h for h in self.db.all("adoption_history").values()))
        with self.assertRaisesRegex(Refusal, "stale_observation"):
            compose_handoff.review_container(self.db, key, apply=preview["fingerprint"])
        reopened = self.db.reopen()
        self.addCleanup(reopened.close)
        self.assertFalse(adoption.refresh(reopened, key)["changed"])
        self.assertEqual(self.probe(key)["health"], "healthy")
        self.assertIn("observed_container", self.inspect(key)["consistency"]["blockers"])
        self.facts["gateway"]["identity"] = digest("third")
        self.assertEqual(self.probe(key)["code"], "observation_drift")
        again = compose_handoff.review_container(self.db, key)
        compose_handoff.review_container(self.db, key, apply=again["fingerprint"])
        self.assertEqual(self.probe(key)["health"], "healthy")

    def test_review_rechecks_identity_artifacts_and_ownership_at_confirmation(self):
        refs = self.transfer(self.transfer()["fingerprint"])["deployments"]
        key = refs["worker"]
        fact = self.facts["worker"]
        fact["identity"] = digest("replacement")
        receipt = self.db.get("adoption", key)
        preview = compose_handoff.review_container(self.db, key)
        for change, code in ((dict(identity=digest("race")), "stale_observation"),
                             (dict(files=[digest("new")]), "source_changed"),
                             (dict(digest="sha256:" + digest("new")), "image_changed"),
                             (dict(ready=False), "health_failed")):
            with self.subTest(code=code), patch.dict(fact, **change), self.assertRaisesRegex(Refusal, code):
                compose_handoff.review_container(self.db, key, apply=preview["fingerprint"])
        with patch("providers.live_inventory.capture_container", side_effect=Refusal("network_changed")):
            with self.assertRaisesRegex(Refusal, "network_changed"):
                compose_handoff.review_container(self.db, key, apply=preview["fingerprint"])
        with self.assertRaisesRegex(Refusal, "stale_observation"):
            compose_handoff.review_container(self.db, refs["gateway"], apply=preview["fingerprint"])
        self.assertEqual(receipt, self.db.get("adoption", key))
        self.assertFalse(self.db.all("compose_identity"))

    def test_standalone_observation_review_is_bound_to_the_original_static_slot(self):
        key = self.transfer(self.transfer()["fingerprint"])["deployments"]["gateway"]
        # Simulate an independently registered slot, with no group transfer.
        parent = self.db
        db = self.db = Store(parent.path.parent / "standalone")
        self.addCleanup(db.close)
        site = parent.site()
        original = compact(site)
        (db.path / "site.json").write_text(original)
        dep = parent.get("deployment", key)
        for kind, ref in (("deployment", key), ("project", dep["project"]), ("adoption", key),
                          ("release", dep["release_id"])):
            db.put(kind, ref, parent.get(kind, ref))
        self.assertFalse(db.all("compose_handoff"))
        self.facts["gateway"].update(identity=digest("replacement"),
                container=dict(target=digest("db"), instance=digest("new")))
        self.assertEqual(self.probe(key)["code"], "observation_drift")
        before = db.get("deployment", key)
        preview = compose_handoff.review_container(db, key)
        with patch.dict(self.facts["gateway"], digest="sha256:" + digest("rebuild")), \
             self.assertRaisesRegex(Refusal, "image_changed"):
            compose_handoff.review_container(db, key, apply=preview["fingerprint"])
        self.assertFalse(db.all("compose_identity"))
        compose_handoff.review_container(db, key, apply=preview["fingerprint"])
        self.assertEqual(before, db.get("deployment", key))
        self.assertEqual((db.path / "site.json").read_text(), original)
        self.assertEqual(db.get("adoption", key)["container"]["instance"], digest("new"))
        self.assertNotIn(digest("new"), compact(self.inspect(key)))
        reopened = db.reopen()
        self.addCleanup(reopened.close)
        self.assertFalse(adoption.refresh(reopened, key)["changed"])
        self.assertEqual(self.probe(key)["health"], "healthy")
        # A different configuration must not inherit a previous approval.
        slot = site["environments"]["production"]["slots"][dep["name"]]
        slot["wait"] = 999
        (db.path / "site.json").write_text(compact(site))
        self.assertEqual(self.inspect(key)["consistency"]["state"], "unknown")
        self.assertEqual(db.site()["environments"]["production"]["slots"][dep["name"]], slot)

    def test_existing_site_merges_registered_link_after_refresh_and_rechecks_replacement(self):
        from manager import store, store_reuse, store_sources
        from manager.options import Catalog
        from manager.state import Grant
        self.site["environments"]["production"]["catalog_links"] = dict(
            legacy=dict(official="redis", name="Shared cache", container="legacy-api"))
        (self.db.path / "site.json").write_text(compact(self.site))
        key = self.transfer(self.transfer()["fingerprint"])["deployments"]["gateway"]
        env = "production"
        entry = store._items(store_sources.default())["redis"]
        site = self.db.site()
        grant = Grant(site, "@local")
        def resolve():
            cat = Catalog(self.db, self.db.site(), grant)
            return store_reuse.resolve(cat, env, [entry], "install", {})["redis"]
        with patch("manager.catalog._read_states", return_value="/legacy-api healthy " + "f" * 64) as sample:
            self.assertEqual(resolve()["_reuse"]["kind"], "link")
            self.facts["gateway"]["container"] = dict(target=digest("legacy-api"), instance=digest("f" * 64))
            self.assertTrue(adoption.refresh(self.db, key)["changed"])
            row = resolve()
            self.assertEqual(row["deployment"], key)
            self.assertEqual(row["management"], "observe")
            store_reuse.verify(self.db, site, grant, env, row)
            self.assertNotIn("legacy-api", compact(row))
            sample.return_value = "/legacy-api healthy " + "b" * 64
            self.assertEqual(resolve()["state"], "blocked")
            with self.assertRaisesRegex(Refusal, "store_verification_failed"):
                store_reuse.verify(self.db, site, grant, env, row)
            self.facts["gateway"]["identity"] = digest("unreviewed")
            adoption.refresh(self.db, key)
            self.assertEqual(resolve()["state"], "blocked")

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
