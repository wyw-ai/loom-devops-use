"""Public change selection, submission and reads against an isolated site."""

from unittest import TestCase

from executor.jobs import drain
from manager.plan import deployment_ref
from sdk.contract import Refusal, compact
from sdk.manifest import snapshot
from tests import test_management as fixture


class Interaction(TestCase):
    def setUp(self):
        t = self.trial = fixture.Trial()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.db, self.site = t.db, t.site
        self.source = self.site["sources"]["source"]
        self.operator = self.site["grants"]["operator"]

    def call(self, action, actor="operator", **args):
        result = self.trial.ask("interaction." + action, args, actor)
        self.assertNotIn("project", result)
        for item in result.get("items", []):
            self.assertNotIn("project", item)
        return result

    def option(self, intent, **filters):
        page = self.call("options", intent=intent, **filters)
        self.assertEqual(page["total"], 1, page)
        item = page["items"][0]
        self.assertEqual((item["application"], item["intent"]), ("demo", intent))
        return item

    def blocked(self, item, code, **args):
        result = self.call("preview", ref=item["ref"], **args)
        self.assertEqual((result["state"], result["code"]), ("blocked", code), result)
        self.assertNotIn("plan_ref", result)
        return result

    def plan(self, item, **args):
        result = self.call("preview", ref=item["ref"], **args)
        self.assertEqual(result["state"], "ready", result)
        self.assertEqual(result["application"], "demo")
        self.assertEqual((result["approval"], result["next"]), ("approved", "apply"))
        return dict(plan_ref=result["plan_ref"], confirm=True)

    def execute(self, item, **args):
        job = self.call("apply", **self.plan(item, **args))
        self.assertEqual(job["application"], "demo")
        drain(self.db)
        final = self.call("get_operation", operation_id=job["operation_id"])
        self.assertEqual(final["status"], "succeeded", final)
        return final

    def remove_registration(self):
        self.source["manifest"] = "app.json"
        self.trial.write()
        self.trial.change("remove_project", project="demo", expected_revision=1)

    def test_readonly_and_actor_bound_references(self):
        self.site["grants"]["peer"] = dict(self.operator, audit=[])
        self.trial.write()
        item = self.option("launch")
        read = self.option("launch", actor="readonly")
        self.assertTrue(read["readonly"])
        before = self.db.all("plan")
        self.blocked(read, "read_only", actor="readonly")
        self.blocked(item, "stale_option", actor="peer")
        self.assertEqual(self.db.all("plan"), before)
        submission = self.plan(item)
        with self.assertRaisesRegex(Refusal, "denied"):
            self.call("apply", actor="peer", **submission)
        with self.assertRaisesRegex(Refusal, "not_found"):
            self.call("get_operation", actor="peer", plan_ref=submission["plan_ref"])
        self.assertFalse(self.db.pending())

    def test_no_scope_or_matching_object_does_not_select_a_default(self):
        self.site["grants"]["empty"] = dict(self.operator, projects=[], environments=[])
        self.trial.write()
        self.assertEqual(self.call("options")["items"], [self.option("launch")])
        for query in (dict(actor="empty"), dict(query="unknown"),
                      dict(environment="other"), dict(application="unknown")):
            with self.subTest(query=query):
                result = self.call("options", **query)
                self.assertEqual((result["items"], result["total"]), ([], 0))
                self.assertTrue(result["hint"])
        self.assertEqual(self.call("inspect", actor="empty")["items"], [])
        with self.assertRaisesRegex(Refusal, "denied"):
            self.call("inspect", actor="empty", application="demo")

    def test_cursor_and_option_expire_when_choices_change(self):
        self.site["environments"]["team"]["slots"]["secondary"] = self.trial.slot
        self.trial.write()
        args = dict(intent="launch", query="DEMO", limit=1)
        first = self.call("options", **args)
        self.assertEqual(len(first["items"]), 1)
        self.assertTrue(first["hint"])
        args["cursor"] = first["cursor"]
        second = self.call("options", **args)
        self.assertNotIn("cursor", second)
        self.assertCountEqual([r["name"] for r in first["items"] + second["items"]],
                              ["primary", "secondary"])
        for change in (dict(actor="readonly"), dict(query="source")):
            with self.assertRaisesRegex(Refusal, "stale_cursor"):
                self.call("options", **dict(args, **change))
        self.source["current"] = "three"
        self.trial.write()
        with self.assertRaisesRegex(Refusal, "stale_cursor"):
            self.call("options", **args)
        self.assertTrue(self.blocked(first["items"][0], "stale_option")["hint"])

    def test_revision_override_is_selected_from_allowed_snapshots(self):
        self.source["retired"] = ["three"]
        self.trial.write()
        item = self.option("launch", environment="team", query="PriMaRy")
        self.assertEqual(item["revision"], "two")
        self.assertCountEqual(item["revisions"], ["one", "two"])
        self.assertNotIn("builder", compact(item))
        self.assertNotIn("path", compact(item))
        self.blocked(item, "unknown_revision", revision="three")
        job = self.execute(item, revision="one")
        self.assertEqual(self.call("inspect", deployment=job["deployment"])["version"], "one")
        self.assertEqual(self.source["current"], "two")
        self.blocked(item, "stale_option")

    def test_same_source_can_change_manifest_without_redeploying(self):
        root = self.trial.root / "two"
        (root / "alternate.json").write_text(compact(self.trial.doc))
        self.source["revisions"]["two"]["digest"] = snapshot(root)
        self.trial.write()
        self.trial.start()
        item = self.option("switch_source", query="source")
        self.assertTrue(item["same_source"])
        self.assertEqual(item["source"], item["previous_source"])
        self.assertEqual(item["manifest"], "app.json")
        self.blocked(item, "invalid_path", manifest="absent.json")
        self.execute(item, manifest="alternate.json")
        update = self.call("inspect", updates=True, **self.trial.target)
        self.assertEqual(update["candidate_manifest"], "alternate.json")
        self.assertEqual(update["current_manifest"], "app.json")
        self.assertEqual(update["current_release_id"], self.trial.job["release_id"])

    def test_first_launch_is_atomic_and_idempotent(self):
        self.remove_registration()
        item = self.option("launch")
        self.assertTrue(item["registration"])
        self.assertEqual(item["manifest"], "app.json")
        submission = self.plan(item)
        ref = submission["plan_ref"]
        removed = self.db.get("project", "demo")
        self.assertTrue(removed["removed"])
        plan = self.db.get("plan", ref)
        operations = self.db.all("operation")
        with self.assertRaisesRegex(Refusal, "denied"):
            self.trial.ask("publish", submission)
        for approvals in (["publish"], ["save_project"]):
            with self.subTest(approvals=approvals):
                self.operator["approvals"] = approvals
                self.trial.write()
                with self.assertRaisesRegex(Refusal, "approval_required"):
                    self.call("apply", **submission)
                self.assertEqual(self.db.get("project", "demo"), removed)
                self.assertEqual(self.db.get("plan", ref), plan)
                self.assertEqual(self.db.all("operation"), operations)
        self.operator["approvals"] = ["*"]
        self.trial.write()
        job = self.call("apply", **submission)
        self.assertEqual(job["status"], "queued")
        self.assertEqual(job["application"], "demo")
        self.assertEqual(self.call("apply", **submission), job)
        record = self.db.get("project", "demo")
        self.assertFalse(record.get("removed"))
        self.assertEqual(record["manifest"], "app.json")
        drain(self.db)
        result = self.call("get_operation", plan_ref=ref)
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(self.call("apply", **submission), result)
        self.assertEqual(set(self.db.all("operation")) - operations.keys(), {job["operation_id"]})
        self.assertEqual(self.call("inspect", deployment=result["deployment"])["version"], "two")

    def test_registration_only_and_pending_launch(self):
        self.remove_registration()
        self.operator["approvals"] = ["save_project"]
        self.trial.write()
        self.execute(self.option("register"))
        self.assertFalse(self.db.all("deployment"))
        item = self.option("launch")
        self.assertFalse(item.get("registration"))
        result = self.call("preview", ref=item["ref"])
        self.assertEqual((result["approval"], result["next"]), ("pending", "await_approval"))
        with self.assertRaisesRegex(Refusal, "approval_required"):
            self.call("apply", plan_ref=result["plan_ref"], confirm=True)
        self.assertFalse(self.db.pending())

    def test_reuse_selects_available_releases_and_rollback_only_prior_versions(self):
        self.trial.start()
        target = self.trial.target
        old = self.trial.job["release_id"]
        built = self.execute(self.option("build"))["release_id"]
        self.assertFalse(self.call("options", intent="rollback", **target)["items"])
        reuse = self.option("reuse", **target)
        self.assertEqual((reuse["release_id"], reuse["current_release"]), (built, old))
        self.assertEqual(self.execute(reuse)["actual"], built)
        self.execute(self.option("build"), revision="three")
        rollback = self.option("rollback", **target)
        self.assertTrue(rollback["previous"])
        self.assertEqual(rollback["release_id"], old)
        self.assertEqual(self.execute(rollback)["actual"], old)
        self.source["retired"] = ["two"]
        self.trial.write()
        self.assertFalse(self.call("options", intent="rollback", **target)["items"])
        self.assertEqual(self.option("reuse", **target)["revision"], "three")

    def test_reuse_consumer_list_respects_deployment_scope(self):
        self.trial.start()
        self.site["environments"]["team"]["slots"]["secondary"] = self.trial.slot
        self.trial.write()
        item = self.option("reuse", query="secondary")
        self.assertEqual(item["used_by"], [dict(environment="team", name="primary",
                                                 **self.trial.target)])
        self.operator["deployments"] = [deployment_ref("team", "secondary")]
        self.trial.write()
        self.assertEqual(self.option("reuse", query="secondary")["used_by"], [])
        self.blocked(item, "stale_option")

    def test_digest_review_does_not_report_a_live_deployment(self):
        self.source["approve_digest"] = True
        self.trial.write()
        op = self.call("apply", **self.plan(self.option("launch")))
        drain(self.db)
        result = self.call("get_operation", operation_id=op["operation_id"])
        self.assertEqual(result["status"], "succeeded")
        self.assertFalse(result["deployed"])
        self.assertEqual(result["next"], "await_digest_approval")
        self.assertIn("reuse", result["hint"])
        self.assertEqual(self.option("reuse")["release_id"], result["release_id"])
        self.assertFalse(self.db.all("deployment"))

    def test_inspect_managed_deployment_without_host_and_respect_scope(self):
        self.trial.start()
        key = self.trial.target["deployment"]
        self.assertEqual(self.call("inspect",view="manager")["state"], "not_visible")
        self.site["self_deployment_ref"] = key
        self.trial.write()
        result = self.call("inspect",view="manager")
        self.assertEqual(result["self_deployment"],key)
        self.assertEqual(result["application"], "demo")
        self.operator["deployments"] = []
        self.trial.write()
        self.assertNotIn("self_deployment", self.call("inspect",view="manager"))

    def test_inspect_history_and_operation(self):
        self.trial.start()
        target = self.trial.target
        rows = self.call("inspect")["items"]
        self.assertCountEqual([r["kind"] for r in rows], ["application", "environment", "deployment"])
        self.assertEqual(self.call("inspect", query="primary")["items"][0]["application"], "demo")
        self.assertEqual(self.call("inspect", application="demo")["source"], "source")
        self.assertEqual(self.call("inspect", environment="team")["environment"], "team")
        self.assertEqual(self.call("inspect", **target)["application"], "demo")
        self.assertTrue(self.call("inspect", updates=True, **target)["change"])
        release = self.call("history", application="demo", kind="release")["items"][0]
        self.assertEqual(release["application"], "demo")
        self.assertNotIn("spec", release)
        self.assertEqual(self.call("history", kind="release", ref=release["release_id"], **target),
                         release)
        op = self.call("history", environment="team")["items"][0]
        self.assertEqual(op["application"], "demo")
        self.assertEqual(self.call("get_operation", operation_id=op["operation_id"]), op)
        self.assertTrue(self.call("diagnose", **target)["steps"])

    def test_malformed_targets_parameters_and_missing_fields(self):
        for action, args in (
            ("options", dict(intent="publish")),
            ("options", dict(limit=True)),
            ("options", dict(limit=51)),
            ("options", dict(project="demo")),
            ("inspect", dict(application="demo", environment="team")),
            ("inspect", dict(query="primary", application="demo")),
            ("inspect", dict(application="demo", updates=True)),
            ("history", {}),
            ("history", dict(application="demo", deployment="primary")),
            ("get_operation", dict(operation_id="op", plan_ref="plan")),
            ("apply", dict(plan_ref="plan", confirm=1)),
            ("preview", dict(ref="ref", deployment="primary")),
            ("publish", {}),
        ):
            with self.subTest(action=action, args=args), self.assertRaises(Refusal):
                self.call(action, **args)
        for action, missing in (("preview", ["ref"]), ("apply", ["confirm", "plan_ref"])):
            with self.assertRaisesRegex(Refusal, "invalid_fields") as failure:
                self.call(action)
            self.assertEqual(failure.exception.details["missing"], missing)

    def test_preview_rejects_unrelated_or_incomplete_edits(self):
        item = self.option("launch")
        with self.assertRaisesRegex(Refusal, "invalid_fields") as failure:
            self.call("preview", ref=item["ref"], **{"untrusted-key": "untrusted-value"})
        result = failure.exception.details
        self.assertEqual(result["unexpected_count"], 1)
        self.assertNotIn("untrusted", str(result))
        self.assertNotIn("extra", result)
        blocked = self.blocked(item, "invalid_fields", manifest="app.json")
        self.assertEqual(blocked["unexpected_count"], 1)
        self.assertNotIn("app.json", str(blocked))
        self.blocked(item, "invalid_fields", domain="demo.test", ingress=[dict(domain="demo.test")])
        self.trial.start()
        before = self.db.all("plan")
        restore = self.option("restore")
        self.assertEqual(restore["data_keys"], ["db"])
        result = self.blocked(restore, "invalid_fields", data="db")
        self.assertEqual(result["missing"], ["backup_id", "destination"])
        self.assertTrue(result["hint"])
        self.blocked(self.option("ingress"), "invalid_fields", domain="demo.test", add=[{}])
        self.blocked(self.option("stop"), "invalid_input", replicas=2)
        scale = self.option("scale")
        self.assertEqual(scale["required"], ["replicas"])
        self.blocked(scale, "invalid_input")
        self.blocked(scale, "scale_unsupported", replicas=4)
        self.assertEqual(self.db.all("plan"), before)
        self.execute(scale, replicas=2)
        self.assertEqual(self.call("inspect", **self.trial.target)["replicas"], 2)

    def test_agent_scales_an_approved_pool_and_keeps_policy(self):
        from unittest.mock import patch
        from providers import runtime
        self.trial.start()
        target = self.trial.target
        slot = self.trial.slot
        dep = self.db.get("deployment", target["deployment"])
        release = self.db.get("release", dep["release_id"])
        spec = release["spec"]
        spec["document"]["units"] = dict(server=dict(provider="oic", artifact="app"))
        pin = "b"*64
        spec["document"]["artifacts"]["app"] = dict(kind="oiapp", source="offline", package="sample", version=pin)
        release["artifacts"]["app"] = pin
        # A different runtime and binary must be represented by a separate Release.
        rid = "rel-" + pin[:32]
        dep["versions"][rid] = dep["versions"][dep["release_id"]]
        dep["release_id"] = rid
        self.db.put("release", rid, dict(release, release_id=rid))
        self.db.put("deployment", target["deployment"], dep)
        root = self.trial.root
        slot["units"]["server"] = dict(provider="oic", instance="demo", package="sample",
            releases={pin: str(root / "app.yaml")}, local=dict(host="lab", channel="local",
            binary=str(root / "oic"), config=str(root / "oic.yaml")))
        self.trial.write()
        scale = self.option("scale", **target)
        self.assertEqual(scale["runtime"], "oic")
        self.assertEqual(scale["max_replicas"], 3)
        self.blocked(scale, "invalid_rolling", replicas=3, rolling=dict(max_unavailable=3))
        self.blocked(scale, "invalid_rolling", replicas=3, rolling=dict(max_surge=0))
        self.blocked(scale, "invalid_rolling", replicas=3, rolling=dict(drain_timeout=True))
        self.blocked(scale, "invalid_rolling", replicas=3, rolling=dict(host="other"))
        with patch.object(runtime, "action") as action:
            self.execute(scale, replicas=3, rolling=dict(min_ready_seconds=4))
            changed = action.call_args.args[2]
            self.assertEqual(changed["replicas"], 3)
            self.assertEqual(changed["rolling"]["min_ready_seconds"], 4)
            self.execute(self.option("scale", **target), replicas=2)
        observed = self.call("inspect", view="replicas", **target)
        self.assertEqual(len(observed["items"]), 2)
        self.assertEqual(observed["rolling"], dict(scale["defaults"], min_ready_seconds=4))
