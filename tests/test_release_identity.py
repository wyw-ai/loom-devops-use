"""Two sources with the same revision text, real PG journal and host adapter."""

from unittest import TestCase
from unittest.mock import patch

from manager.maintenance import tick, submit
from manager.provenance import annotate
from sdk.contract import Refusal, compact
from sdk.manifest import snapshot
from tests import test_management


class SourceChange(TestCase):
    def setUp(self):
        t = self.trial = test_management.Trial()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.db, self.ask, self.change = t.db, t.ask, t.change
        self.mirror = t.root / "mirror"
        self.mirror.mkdir()
        (self.mirror / "version").write_text("different bytes")
        (self.mirror / "app.json").write_text(compact(t.doc))
        (self.mirror / "deploy").mkdir()
        (self.mirror / "deploy" / "deployment.yaml").write_text(compact(t.doc))
        source = t.site["sources"]["source"]
        source["current"] = "one"
        t.site["sources"]["mirror"] = dict(
            source, revisions={"one": dict(path=str(self.mirror), digest=snapshot(self.mirror))}
        )
        t.site["grants"]["operator"]["sources"].append("mirror")
        t.write()
        t.start()
        self.target = t.target
        self.rid = t.job["release_id"]
        self.switch = dict(project="demo", mode="update", source="mirror", expected_revision=1)
        self.rollback = dict(self.target, release_id=self.rid)

    def preview(self, action, **params):
        return self.ask("preflight", dict(action=action, input=params))

    def test_incomplete_quarantine_identity_blocks_only_this_monitor(self):
        ref = self.target["deployment"]
        self.db.put("monitor", ref, dict(revision=self.rid, quarantine=["one"]))
        tick(self.db)
        self.assertEqual(self.db.get("monitor_error", ref)["code"], "invalid_quarantine")
        self.assertEqual(self.db.get("deployment", ref)["release_id"], self.rid)

    def test_same_revision_new_source_preserves_manifest_and_history(self):
        self.assertFalse(self.ask("check_updates", self.target)["change"])
        before = self.db.get("release", self.rid)
        p = self.preview("save_project", **self.switch)
        self.assertEqual(p["previous_registration"]["source"], "source")
        self.assertEqual(p["registration"]["source"], "mirror")
        self.assertEqual(p["registration"]["manifest"], "app.json")
        self.assertEqual(p["affected_deployments"], [self.target["deployment"]])
        self.change("save_project", **self.switch)
        update = self.ask("check_updates", self.target)
        self.assertEqual(update["current"], update["candidate"])
        self.assertNotEqual(update["current_digest"], update["candidate_digest"])
        self.assertEqual(update["current_source"], "source")
        self.assertEqual(update["source"], "mirror")
        self.assertTrue(update["change"])
        self.assertEqual(self.preview("deploy", **self.rollback)["code"], "source_denied")
        new = self.change("publish", **self.target, revision="one")
        self.assertNotEqual(new["release_id"], self.rid)
        self.assertFalse(self.ask("check_updates", self.target)["change"])
        p = self.preview("rollback", **self.rollback)
        self.assertEqual(p["candidate_release"]["source"], "source")
        self.assertEqual(self.change("rollback", **self.rollback)["actual"], self.rid)
        self.assertEqual(self.db.get("release", self.rid), before)
        self.assertTrue(self.ask("check_updates", self.target)["change"])
        self.assertEqual((self.trial.data / "file").read_text(), "kept")

    def test_public_switch_and_recovery_revalidate_the_historical_source(self):
        from executor.jobs import drain

        def select(intent, **filters):
            choices = self.ask("interaction.options", dict(intent=intent, **filters))
            self.assertEqual(len(choices["items"]), 1, choices)
            return choices["items"][0]["ref"]

        def apply(ref):
            preview = self.ask("interaction.preview", dict(ref=ref))
            self.assertEqual(preview["state"], "ready", preview)
            self.assertEqual(preview["approval"], "approved", preview)
            job = self.ask("interaction.apply", dict(plan_ref=preview["plan_ref"], confirm=True))
            drain(self.db)
            result = self.ask("interaction.get_operation", dict(operation_id=job["operation_id"]))
            self.assertEqual(result["status"], "succeeded", result)
            return result

        apply(select("switch_source", query="mirror"))
        updates = self.ask("interaction.inspect", dict(self.target, updates=True))
        self.assertTrue(updates["change"])
        self.assertEqual(updates["candidate_manifest"], "app.json")
        apply(select("update", **self.target))
        old_ref = select("rollback", **self.target)
        self.trial.site["grants"]["operator"]["sources"] = ["mirror"]
        self.trial.write()
        blocked = self.ask("interaction.preview", dict(ref=old_ref))
        self.assertEqual(blocked["state"], "blocked")
        self.assertNotIn("plan_ref", blocked)
        self.trial.site["grants"]["operator"]["sources"].append("source")
        self.trial.write()
        self.assertEqual(apply(select("rollback", **self.target))["actual"], self.rid)

    def test_update_identity_accounts_for_source_digest_and_manifest_independently(self):
        t = self.trial
        original = t.site["sources"]["source"]
        mirror = t.site["sources"]["mirror"]
        mirror["revisions"]["one"] = original["revisions"]["one"]
        t.write()
        self.change("save_project", **self.switch)
        update = self.ask("check_updates", self.target)
        self.assertTrue(update["change"])
        self.assertEqual(update["current_digest"], update["candidate_digest"])
        self.change("publish", revision="one", **self.target)
        self.assertFalse(self.ask("check_updates", self.target)["change"])
        mirror["revisions"]["one"] = dict(path=str(self.mirror), digest=snapshot(self.mirror))
        t.write()
        self.assertTrue(self.ask("check_updates", self.target)["change"])
        self.assertEqual(self.preview("publish", revision="one", **self.target)["code"],
                         "source_changed")

    def test_switching_only_the_manifest_is_a_real_update(self):
        self.change("save_project", **self.switch)
        self.change("publish", revision="one", **self.target)
        self.change("save_project", **dict(self.switch, expected_revision=2,
                                           manifest="deploy/deployment.yaml"))
        update = self.ask("check_updates", self.target)
        self.assertTrue(update["change"])
        self.assertEqual(update["current_digest"], update["candidate_digest"])
        self.assertEqual(update["current_source"], update["source"])
        self.assertEqual(update["current_manifest"], "app.json")
        self.assertEqual(update["candidate_manifest"], "deploy/deployment.yaml")

    def test_rollback_rechecks_authority_retirement_and_digest(self):
        t = self.trial
        never_deployed = self.change("build", project="demo", revision="two")["release_id"]
        self.change("save_project", **self.switch)
        self.change("publish", revision="one", **self.target)
        self.assertEqual(self.preview("rollback", release_id=never_deployed, **self.target)["code"],
                         "not_recoverable")
        plan = t.plan("rollback", **self.rollback)
        t.site["grants"]["operator"]["sources"] = ["mirror"]
        t.write()
        with self.assertRaisesRegex(Refusal, "source_denied"):
            self.ask("rollback", plan)
        self.assertEqual(self.preview("rollback", **self.rollback)["code"], "source_denied")
        t.site["grants"]["operator"]["sources"].append("source")
        original = t.site["sources"]["source"]
        for edit, value, reason in [
            ("project", "other", "source_denied"), ("retired", ["one"], "offline_restore_required"),
            ("revisions", {}, "offline_restore_required"),
            ("revisions", {"one": dict(path=str(self.mirror), digest=snapshot(self.mirror))},
             "source_changed"),
        ]:
            with self.subTest(edit=edit):
                t.site["sources"]["source"] = dict(original, **{edit: value})
                t.write()
                self.assertEqual(self.preview("rollback", **self.rollback)["code"], reason)
        del t.site["sources"]["source"]
        t.write()
        self.assertEqual(self.preview("rollback", **self.rollback)["code"], "source_denied")

    def test_same_named_quarantined_candidate_does_not_prevent_recovery(self):
        t = self.trial
        self.change("save_project", **self.switch)
        self.change("publish", revision="one", **self.target)
        self.change("set_policy", expected_revision=0, changes=dict(on_failure="rollback"),
                    **self.target)
        (t.root / "unhealthy").touch()
        for n in (1, 2, 3):
            with patch("manager.maintenance.now", return_value=10000 * n):
                tick(self.db)
        status = self.ask("status", dict(target=self.target))
        self.assertEqual(status["release_id"], self.rid)
        self.assertEqual(status["maintenance"]["quarantine"][0]["source"], "mirror")

    def test_same_snapshot_rebuilt_with_a_different_artifact_can_recover(self):
        t = self.trial
        argv = t.site["sources"]["source"]["builder"]["argv"]
        argv[2] = argv[2].replace("payload['revision'].encode()", "b'different build'")
        t.write()
        changed = self.change("publish", revision="one", **self.target)
        self.assertNotEqual(changed["release_id"], self.rid)
        self.change("set_policy", expected_revision=0, changes=dict(on_failure="rollback"),
                    **self.target)
        (t.root / "unhealthy").touch()
        for n in (1, 2, 3):
            with patch("manager.maintenance.now", return_value=10000 * n):
                tick(self.db)
        status = self.ask("status", dict(target=self.target))
        self.assertEqual(status["release_id"], self.rid)
        self.assertEqual(status["maintenance"]["quarantine"][0]["release_id"],
                         changed["release_id"])

    def test_rebuild_does_not_rewrite_existing_release_or_stamp(self):
        original = self.db.get("release", self.rid)
        again = self.change("build", project="demo", revision="one")
        self.assertEqual(again["release_id"], self.rid)
        self.assertEqual(self.db.get("release", self.rid), original)

    def test_stale_automatic_update_rejected_before_submission(self):
        original = self.db.get("release", self.rid)
        self.change("save_project", **self.switch)
        with self.assertRaisesRegex(Refusal, "stale_plan"):
            submit(self.db, "operator", "publish", expected_snapshot={
                k: original[k] for k in ("source", "revision", "digest", "manifest")
            }, revision="one", **self.target)
        self.assertFalse(self.db.pending())

    def test_provenance_follows_running_release_even_after_switch(self):
        self.change("save_project", **self.switch)
        original = self.db.get("release", self.rid)
        record = dict(digest=original["artifacts"]["app"], repository="https://github.com/a/b")
        with self.db.leader(), self.db.atomic():
            result = annotate(self.db, "demo", {"server": record})
        entry = result["annotated"][0]
        self.assertEqual(entry["source"], "source")
        self.assertEqual(entry["release_id"], self.rid)
        self.assertEqual(entry["unit"], "server")
