"""Console and OI use the same Registry build plans, visibility and receipts."""

import hashlib
import time
import unittest
from unittest.mock import patch

from manager import distribution
from manager.interaction import interact
from sdk.contract import Refusal, digest
from tests import test_management


class RegistrySourceBuild(unittest.TestCase):
    def setUp(self):
        self.t = t = test_management.Trial()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.package = dict(application="files", kind="app", publisher="office",
                            repository="https://github.com/example/packages",
                            platforms=["linux", "windows"], packages=["app/files"])
        self.option = dict(self.package, key="f"*64, commit="a"*40, version="2026.101.1")
        self.outputs = [dict(application="files", platform=p, version=self.option["version"],
                             kind="app", sha256=x*64) for p, x in (("linux", "1"), ("windows", "2"))]
        scope = ["app/files", "bundle/desktop"]
        self.config = dict(socket="/private", packages=scope)
        t.site["distributions"] = dict(office=self.config)
        self.grant = dict(actions=["distribution_read", "distribute", "status", "discover"],
                          approvals=["distribute"], registries=["office"], packages=scope.copy())
        t.site["grants"].update(publisher=self.grant, second=self.grant.copy())
        t.write()
        self.requests = self.enterContext(patch.object(distribution, "remote", side_effect=self.remote))

    def remote(self, cfg, action, **params):
        if action == "build_catalog":
            return dict(items=[self.package])
        if action == "build_options":
            self.assertEqual(params["application"], "files")
            return dict(items=[self.option])
        if action == "inventory":
            return dict(items=[], choices=[], withdrawals=[])
        self.assertRegex(params["operation_id"], r"^reg-build-op-[0-9a-f]{32}$")
        self.assertEqual(params["key"], self.option["key"])
        if action == "build_submit":
            return dict(status="queued")
        self.assertEqual(action, "build_status")
        return dict(status="succeeded", items=self.outputs)

    def call(self, action, actor="publisher", **args):
        return interact(self.t.db, actor, action, args)

    def build(self, **args):
        return self.call("options", intent="build", target="registry", **args)

    def choice(self):
        option, = self.build(registry="office", application="files", package_kind="app")["items"]
        self.assertNotIn("key", option)
        return option["ref"]

    def preview(self):
        return self.call("preview", ref=self.choice())["plan_ref"]

    def subscribe_private(self, url=None, enabled=True):
        self.config.update(recipe_sources={}, github_app_sources={"app/files": self.package["repository"]})
        self.grant["store_sources"] = ["custom"]
        self.t.write()
        self.package["github_app"] = self.option["github_app"] = True
        with self.t.db.atomic():
            self.t.db.put("store_source", "custom", dict(
                id="custom", private=True, enabled=enabled, url="https://github.com/vendor/store",
                _registry={url or self.package["repository"]: ["app/files"]}))

    def test_site_reader_private_source(self):
        self.subscribe_private()
        head = dict(repository="example/packages", commit=self.option["commit"])
        with patch("providers.github_app.reader", return_value="only-in-broker") as reader, \
                patch("providers.github_access.metadata", return_value=head), \
                patch("providers.github_access.invoke", return_value=(b"archive-body", {})) as download:
            self.assertTrue(self.build()["items"])
            reader.assert_not_called()
            plan = self.preview()
            download.assert_not_called()
            self.assertEqual(self.requests.call_args.kwargs["source_commit"], head["commit"])
            row = self.call("apply", plan_ref=plan, confirm=True)
            self.assertEqual(row["status"], "queued")
            payload = self.requests.call_args.kwargs
            self.assertEqual(payload["archive_size"], 12)
            self.assertEqual(payload["archive_sha256"], hashlib.sha256(b"archive-body").hexdigest())
            self.assertEqual(payload["source_repository"], head["repository"])
            self.assertEqual(download.call_args.args[2], head)
            self.assertNotIn("only-in-broker", str(payload))
            self.assertNotIn("archive-body", str(self.t.db.all("registry_build_operation")))
            retried = self.call("apply", plan_ref=plan, confirm=True)
            self.assertEqual(retried["operation_id"], row["operation_id"])
            self.assertEqual(retried["status"], "succeeded")
            download.assert_called_once()

    def test_requires_visible_subscription_and_exact_worker_identity(self):
        with patch("providers.github_app.reader", return_value=None) as reader:
            self.subscribe_private("https://github.com/other/packages")
            self.assertFalse(self.build(application="files")["items"])
            self.subscribe_private(enabled=False)
            self.assertFalse(self.build(application="files")["items"])
            self.subscribe_private()
            self.assertFalse(self.call("options", "second", intent="build", target="registry",
                                       application="files")["items"])
            reader.assert_not_called()
            ref = self.choice()
            reader.assert_not_called()
            with self.assertRaisesRegex(Refusal, "github_app_scope"):
                self.call("preview", ref=ref)
            self.assertEqual(reader.call_args.args[1], "example/packages")

    def test_revoked_binding_does_not_submit_or_leave_queued_operation(self):
        self.subscribe_private()
        head = dict(repository="example/packages", commit=self.option["commit"])
        with patch("providers.github_app.reader", return_value="reader") as reader, \
                patch("providers.github_access.metadata", return_value=head):
            plan = self.preview()
            reader.return_value = None
            self.requests.reset_mock()
            row = self.call("apply", plan_ref=plan, confirm=True)
            self.assertEqual((row["status"], row["code"]), ("failed", "github_app_scope"))
            self.requests.assert_not_called()

    def test_receipt_build_without_publication(self):
        before = self.t.db.all("deployment")
        empty = self.call("options", intent="distribute", target="registry", application="files")
        self.assertIn("intent=build,target=registry", empty["hint"])
        catalog = self.build(query="file")
        self.assertEqual(catalog["items"][0]["application"], "files")
        self.assertNotIn("ref", catalog["items"][0])
        plan = self.call("preview", ref=self.choice())
        self.assertEqual(plan["approval"], "approved")
        self.assertEqual(plan["commit"], "a"*40)
        self.assertNotIn("key", plan)
        args = dict(plan_ref=plan["plan_ref"], confirm=True)
        with self.assertRaisesRegex(Refusal, "denied"):
            self.call("apply", actor="second", **args)
        op = self.call("apply", **args)
        self.assertEqual(op["status"], "queued")
        row, = self.call("history", view="distribution", application="files")["items"]
        self.assertEqual(row["status"], "succeeded")
        self.assertEqual(row["items"], self.outputs)
        self.assertEqual(row["next"], "options")
        self.assertEqual(row["distribution_options"][0]["application"], "files")
        self.assertTrue(row["distribution_options"][0]["release_id"].startswith("pkg-"))
        self.assertEqual(self.call("get_operation", operation_id=op["operation_id"]), row)
        self.assertEqual(self.call("apply", **args), row)
        self.assertEqual(sum(c.args[1] == "build_submit" for c in self.requests.call_args_list), 1)
        self.assertFalse(self.t.db.all("distribution_operation"))
        self.assertEqual(before, self.t.db.all("deployment"))

    def test_scope_includes_members_and_live_subscriptions(self):
        plan = self.preview()
        self.config["build_sources"] = {"app/files":["https://github.com/other/repo"]}
        self.t.write()
        self.assertFalse(self.build(application="files")["items"])
        self.assertFalse(self.build()["items"])
        with self.assertRaisesRegex(Refusal, "stale_plan"):
            self.call("apply", plan_ref=plan, confirm=True)
        self.config["build_sources"]["app/files"] = [self.package["repository"]]
        self.t.write()
        self.choice()
        self.package["packages"].append("app/other")
        self.assertFalse(self.build(application="files")["items"])

    def test_subscription_filters_only_registry_builds_and_rechecks_plans(self):
        db = self.t.db
        url = "https://github.com/example/store"
        self.config["recipe_sources"] = {"custom": url}
        self.t.write()
        site_hash = digest(db.base_site())

        def subscribe(enabled):
            with db.atomic():
                db.put("store_source", "custom", dict(
                    enabled=enabled, url=url, _registry={self.package["repository"]: ["app/files"]}))
            # The supervisor's physical switch must see the same site as the planner.
            self.assertEqual(digest(db.site()), site_hash)

        subscribe(True)
        ref = self.choice()
        plan = self.call("preview", ref=ref)["plan_ref"]
        self.assertEqual(digest(db.site()), site_hash)
        subscribe(False)
        self.assertFalse(self.build()["items"])
        self.assertFalse(self.build(application="files")["items"])
        with self.assertRaisesRegex(Refusal, "stale_option"):
            self.call("preview", ref=ref)
        with self.assertRaisesRegex(Refusal, "stale_plan"):
            self.call("apply", plan_ref=plan, confirm=True)
        self.assertFalse(db.all("registry_build_operation"))
        subscribe(True)
        op = self.call("apply", plan_ref=self.preview(), confirm=True)
        self.assertEqual(op["status"], "queued")
        row, = self.call("history", view="distribution")["items"]
        self.assertEqual(row["status"], "succeeded")
        self.assertEqual(digest(db.site()), site_hash)

    def test_retryable_options_are_catalog_only_and_pin_once_at_preview(self):
        ref = self.choice()
        self.assertEqual([c.args[1] for c in self.requests.call_args_list], ["build_catalog"])
        self.option["commit"] = "b"*40
        plan = self.call("preview", ref=ref)
        self.assertEqual(plan["commit"], "b"*40)
        self.assertEqual([c.args[1] for c in self.requests.call_args_list].count("build_options"), 1)

    def test_stale_preview_and_revoked_access(self):
        ref = self.choice()
        self.option["repository"] = "https://github.com/other/packages"
        with self.assertRaisesRegex(Refusal, "stale_option"):
            self.call("preview", ref=ref)
        self.option["repository"] = self.package["repository"]
        plan = self.preview()
        self.grant["approvals"] = []
        self.t.write()
        with self.assertRaisesRegex(Refusal, "denied"):
            self.call("apply", plan_ref=plan, confirm=True)
        self.assertFalse(self.t.db.all("registry_build_operation"))

    def test_partial_or_out_of_scope_receipts_are_not_success(self):
        op = self.call("apply", plan_ref=self.preview(), confirm=True)
        missing = self.outputs.pop()
        with self.assertRaisesRegex(Refusal, "receipt_mismatch"):
            self.call("get_operation", operation_id=op["operation_id"])
        self.outputs.extend([missing, dict(missing, application="other")])
        with self.assertRaisesRegex(Refusal, "receipt_mismatch"):
            self.call("get_operation", plan_ref=op["plan_ref"])

    def test_ci_only_publisher(self):
        self.requests.side_effect = Refusal("invalid_candidate")
        result = self.build(application="files")
        self.assertEqual(result["items"], [])
        self.assertEqual(result["errors"], [dict(registry="office", code="build_unavailable")])

    def test_two_step_flow_against_real_publisher(self):
        from tests.test_registry_autobuild import SourceBuildTests

        fixture = SourceBuildTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        commit = fixture.source({
            "apps/obsidian/app.yaml": "app: {code: obsidian}\nruntime: {command: [python, worker.py]}",
            "apps/obsidian/worker.py": "print(4)",
        })
        self.requests.side_effect = lambda cfg, action, **args: fixture.site.request(dict(action=action, **args))
        self.config["packages"] = self.grant["packages"] = ["app/obsidian"]
        self.config["build_sources"] = {"app/obsidian": ["https://github.com/fixture/loom-oi"]}
        self.t.write()

        def run(args):
            item, = self.call("options", **args)["items"]
            plan = self.call("preview", ref=item["ref"])
            self.assertEqual(plan["commit"], commit)
            op = self.call("apply", plan_ref=plan["plan_ref"], confirm=True)
            for _ in range(200):
                if op["status"] in distribution.TERMINAL:
                    break
                time.sleep(0.05)
                op = self.call("get_operation", operation_id=op["operation_id"])
            self.assertEqual(op["status"], "succeeded", op)
            return op

        def receive(policy, row):
            return dict(row["manifest"], kind=row["kind"], source="local", deprecated=False,
                        sha256=row["sha256"], size_bytes=row["size_bytes"])

        build = run(dict(intent="build", target="registry", application="obsidian"))
        artifacts = {r["sha256"] for r in build["items"]}
        self.assertEqual(len(artifacts), 2)
        self.assertFalse(fixture.site.released())
        with patch("catalog.publish.submit", side_effect=receive):
            published = run(build["distribution_options"][0])
            self.assertEqual({r["sha256"] for r in published["items"]}, artifacts)
        self.assertEqual(set(fixture.site.released()), artifacts)
