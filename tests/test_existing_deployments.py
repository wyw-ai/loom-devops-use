"""Postgres-backed handoff, approval and release guards."""
from copy import deepcopy
from unittest import TestCase
from unittest.mock import patch

from executor.jobs import drain
from manager import adoption, api
from manager.state import Store
from sdk.contract import Refusal, compact
from sdk.manifest import snapshot
from tests import test_management, test_unit_handoff


class Takeover(TestCase):
    def setUp(self):
        self.t = t = test_management.Trial()
        self.addCleanup(t.doCleanups)
        t.setUp()
        t.start()
        self.key = t.target["deployment"]
        self.rid = t.job["release_id"]
        self.db = t.db
        self.mock = patch.object(adoption.live_inventory, "observe")
        self.observe = self.mock.start()
        self.addCleanup(self.mock.stop)
        self.row = dict(state="match", ready=True, rollback_verified=True, reason="verified",
                        identity="before", digest=t.db.get("release", self.rid)["artifacts"]["app"])
        self.observe.return_value = dict(units=dict(server=self.row))

    def record(self, **kw):
        preview = adoption.capture(self.db, self.key, **kw)
        return adoption.capture(self.db, self.key, apply=preview["fingerprint"], **kw)

    def inspect(self):
        return self.t.ask("interaction.inspect", self.t.target)

    def test_dry_run_cas_rejects_replacement_and_replay(self):
        cmd = adoption.capture(self.db, self.key)
        self.assertIsNone(self.db.get("adoption", self.key, False))
        self.row["identity"] = "other"
        with self.assertRaisesRegex(Refusal, "stale_observation"):
            adoption.capture(self.db, self.key, apply=cmd["fingerprint"])
        cmd = self.record()
        with self.assertRaisesRegex(Refusal, "stale_observation"):
            adoption.capture(self.db, self.key, apply=cmd["fingerprint"])
        self.assertEqual(self.inspect()["consistency"]["state"], "verified")
        self.assertEqual(len(self.db.all("adoption_history")), 1)

    def test_drift_blocks_direct_action_and_options_without_touching_data(self):
        self.row.update(state="drift", ready=False, reason="revision_changed")
        self.record()
        op = self.t.ask("preflight", dict(action="change_runtime",
                        input=dict(self.t.target, intent="restart")))
        self.assertEqual(op["code"], "adoption_blocked")
        options = self.t.ask("interaction.options", dict(self.t.target, intent="update"))["items"]
        self.assertTrue(options[0]["readonly"])
        checked = self.t.ask("interaction.inspect", dict(self.t.target, updates=True))
        self.assertFalse(checked["change"])
        self.assertEqual(checked["update_state"], "blocked")
        self.assertIsNone(self.inspect()["running_replicas"])
        self.assertEqual((self.t.data / "file").read_text(), "kept")

    def test_drift_clears_registered_health_even_without_replica_projection(self):
        from manager.state import Grant
        self.row.update(state="drift", ready=False, reason="network_changed")
        self.record()
        site = self.db.site()
        result = {"health": "healthy"}
        api.add_consistency(self.db, site, Grant(site, "@local"), self.db.get("deployment", self.key), result)
        self.assertEqual(result["health"], "unknown")
        self.assertEqual(result["registered_health"], "healthy")

    def test_page_size_can_change_without_changing_scope(self):
        from manager.state import page
        rows = [1, 2, 3]
        cursor = page(rows, "operator", dict(limit=1))["cursor"]
        self.assertEqual(page(rows, "operator", dict(limit=5, cursor=cursor))["items"], [2, 3])
        with self.assertRaisesRegex(Refusal, "stale_cursor"):
            page(rows, "other", dict(limit=5, cursor=cursor))

    def test_no_stop_without_a_restartable_baseline(self):
        self.record()
        op = self.t.ask("preflight", dict(action="change_runtime",
                        input=dict(self.t.target, intent="stop")))
        self.assertEqual(op["code"], "adoption_blocked")
        opts = self.t.ask("interaction.options", dict(self.t.target, intent="stop"))["items"]
        self.assertTrue(opts[0]["readonly"])
        self.assertEqual(self.inspect()["state"], "running")

    def test_stale_observation_is_never_reused(self):
        self.record()
        with patch.object(adoption, "now", return_value=adoption.now() + 1000000):
            self.assertIn("observation_stale", self.inspect()["consistency"]["blockers"])
        self.row.update(state="match", digest="0" * 64)
        with self.assertRaisesRegex(Refusal, "invalid_observation"):
            self.record()

    def test_refresh_only_tracks_enrolled_targets(self):
        with self.assertRaisesRegex(Refusal, "not_found"):
            adoption.refresh(self.db, self.key)
        self.record()
        self.assertFalse(adoption.refresh(self.db, self.key)["changed"])
        self.row.update(state="drift", reason="revision_changed")
        self.assertTrue(adoption.refresh(self.db, self.key)["changed"])
        self.assertEqual(self.inspect()["health"], "unknown")
        self.assertEqual(self.inspect()["registered_health"], "healthy")

    def test_idle_refresh_is_scoped_and_preserves_unchanged_fingerprint(self):
        recorded = self.record()
        with patch.object(adoption, "now", return_value=adoption.now() + 500000), \
                patch("manager.fabric.executor_pool", return_value=["a", "b"]), \
                patch("manager.fabric.live_executors", return_value={"b", "a"}):
            self.assertIsNone(adoption.renew_one(self.db, "b"))
            self.assertFalse(adoption.renew_one(self.db, "a")["changed"])
            self.assertIsNone(adoption.renew_one(self.db, "a"))
        self.assertEqual(self.db.get("adoption", self.key)["fingerprint"], recorded["fingerprint"])

    def test_executor_rechecks_physical_identity_after_acceptance(self):
        self.record()
        plan = self.t.plan("change_runtime", intent="restart", **self.t.target)
        self.t.ask("change_runtime", plan)
        self.row.update(identity="switched")
        drain(self.db)
        outcome = self.t.ask("change_runtime", plan)
        self.assertEqual(outcome["code"], "live_state_changed")
        self.assertEqual(self.inspect()["release_id"], self.rid)

    def test_reconcile_known_release_never_restarts(self):
        self.t.change("publish", revision="two", **self.t.target)
        before = (self.t.root / "events").read_bytes()
        with self.assertRaisesRegex(Refusal, "binding_change_requires_handoff"):
            self.record(release_id="absent")
        self.record(release_id=self.rid)
        self.assertEqual(self.inspect()["version"], "one")
        self.assertEqual(before, (self.t.root / "events").read_bytes())

    def test_switch_verified_source_keeps_release_and_rejects_other_choices(self):
        t = self.t
        cfg = deepcopy(t.site["sources"]["source"])
        cfg["upstream"] = dict(kind="workspace", workspace=str(t.root))
        for row in cfg["revisions"].values():
            row["origin"] = dict(kind="workspace", verified=True, sha256=row["digest"])
        t.site["sources"]["feed"] = cfg
        t.site["grants"]["operator"]["sources"].append("feed")
        t.write()
        self.record()
        self.assertEqual(self.inspect()["consistency"]["source_binding"]["source"], "feed")
        t.change("save_project", mode="update", project="demo", source="feed",
                 manifest="app.json", expected_revision=1)
        self.assertEqual(self.inspect()["release_id"], self.rid)
        self.assertEqual(self.inspect()["consistency"]["source_binding"]["state"], "bound")
        self.assertFalse(self.inspect()["consistency"]["blockers"])


class IndependentUnits(TestCase):
    def test_split_is_atomic_and_parent_cannot_write(self):
        f = test_unit_handoff.UnitHandoff()
        self.addCleanup(f.doCleanups)
        f.setUp()
        db = Store(f.root / "db")
        self.addCleanup(db.close)
        root = f.root / "source"
        root.mkdir()
        (root / "deployment.json").write_text(compact(f.doc))
        f.rel.update(digest=snapshot(root), manifest="deployment.json")
        f.dep.update(revision=1, versions={"rel-2": {}}, policy_revision=0, health="healthy")
        f.source.update(revisions=dict(r2=dict(path=str(root), digest=f.rel["digest"])))
        f.site.update(version=1)
        (db.path / "site.json").write_text(compact(f.site))
        key = f.dep["deployment"]
        db.put("deployment", key, f.dep)
        db.put("project", "mixed", dict(project="mixed", source="old", revision=1, manifest="deployment.json"))
        db.put("release", "rel-2", f.rel)
        with patch.object(adoption.live_inventory, "observe", return_value=dict(units=f.facts)):
            plan = adoption.separate(db, key, ["reader", "writer"])
            self.assertEqual(len(db.all("deployment")), 1)
            with self.assertRaisesRegex(Refusal, "stale_observation"):
                adoption.separate(db, key, ["reader"], apply=plan["fingerprint"])
            adoption.separate(db, key, ["reader", "writer"], apply=plan["fingerprint"])
        self.assertEqual(len(db.all("deployment")), 3)
        self.assertEqual(len(db.site()["sources"]), 3)
        self.assertEqual(len(db.base_site()["sources"]), 1)
        from manager import intake
        f.site["github"] = {"pool": {}}
        (db.path / "site.json").write_text(compact(f.site))
        expected = intake.materialize(db.before_intake(), intake._catalog(db))
        self.assertEqual(expected, db.site())
        self.assertEqual(len(expected["sources"]), 3)
        info = api.call(db, "@local", "interaction.inspect", dict(deployment=key))
        self.assertEqual(info["services"], ["legacy"])
        self.assertEqual(info["consistency"]["blockers"][0], "group_frozen")
        blocked = api.call(db, "@local", "preflight",
                           dict(action="change_runtime", input=dict(deployment=key, intent="restart")))
        self.assertEqual(blocked["code"], "group_frozen")
        for k in set(db.all("deployment")) - {key}:
            info = api.call(db, "@local", "interaction.inspect", dict(deployment=k))
            self.assertEqual(info["consistency"]["state"], "verified")
            self.assertEqual(info["running_replicas"], 1)
            args = dict(deployment=k, updates=True)
            with patch("providers.github_app.reader", return_value=object()) as reader, \
                    patch("providers.github_access.metadata") as metadata:
                self.assertNotIn("repository_check", api.call(db, "@local", "interaction.inspect", args))
                reader.assert_not_called()
                with patch("providers.github_managed.read_scope", return_value=f.root):
                    metadata.side_effect = [dict(repository="demo/notes", commit=c * 40) for c in "ba"]
                    result = api.call(db, "@local", "interaction.inspect", args)
                    self.assertTrue(result["repository_check"]["different"])
                    self.assertFalse(result["repository_check"]["artifact_verified"])
                    self.assertEqual(result["update_state"], "blocked")
                    self.assertFalse(result["change"])
                    metadata.side_effect = [dict(repository="other/notes", commit="a" * 40)]
                    bad = api.call(db, "@local", "interaction.inspect", args)
                    self.assertEqual(bad["repository_check"], dict(state="unavailable"))
