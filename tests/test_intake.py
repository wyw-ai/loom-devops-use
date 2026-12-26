"""Real PostgreSQL and gateway files. No GitHub account, Docker or internet needed."""
import unittest
from contextlib import closing
from unittest.mock import patch

from executor.jobs import drain
from manager import intake
from manager.api import call
from sdk.contract import Refusal, compact
from tests import test_ingress_integration as integration


class Intake(unittest.TestCase):
    def setUp(self):
        t = self.fixture = integration.IngressIntegration()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.db = t.db
        self.site = t.trial.site
        self.site["network"]["namespace"] = "team"
        self.grant = self.site["grants"]["operator"]
        self.grant.update(github_hosts=["team"], manage_environments=True)
        self.site["github"] = dict(team=dict(
            domains=["*-b.example.com"], static_image="nginx:1.28-alpine",
            slots=[dict(network="team-1"),
                   dict(network="team-2")]))
        t.trial.write()
        self.item = dict(repository="https://github.com/test/My.Site.git", environment="team",
                         domain="git-demo-b.example.com")
        self.env = dict(environment="staging", base="team", capacity=1, paused=False,
                        expected_revision=0, purpose="验证")
        self.commit = "1" * 40

        def github(repo, path):
            self.assertFalse(self.db.in_transaction)
            path.mkdir()
            (path / "index.html").write_text(self.commit)
            return self.commit

        self.fetch = t.mock("providers.github.fetch", side_effect=github)
        self.build = t.mock("providers.runtime.build", return_value={"web": "sha256:" + "a" * 64})
        self.run = t.mock("providers.replicas.action")
        t.mock("providers.replicas.verify")

    def preview(self, **changes):
        return intake.preview(self.db, "operator", dict(self.item, **changes))

    def submit(self, preview):
        return intake.publish(self.db, "operator", dict(plan_ref=preview["plan_ref"]))

    def execute(self, preview):
        op = self.submit(preview)
        self.assertEqual(op["status"], "queued")
        drain(self.db)
        final = self.fixture.ask("get_operation", dict(operation_id=op["operation_id"]))
        self.assertEqual(final["status"], "succeeded", final.get("code"))
        return final

    def catalog(self):
        return self.fixture.ask("discover", dict(include_choices=True))["choices"]["onboarding"]

    def test_public_onboarding_uses_common_preview_and_apply(self):
        ask = self.fixture.ask
        options = ask("options", dict(intent="connect", environment="team"))
        item, = options["items"]
        self.assertEqual(item["required"], ["repository"])
        self.assertIn("domain", item["optional"])
        args = dict(ref=item["ref"], repository=self.item["repository"], domain=self.item["domain"])
        draft = ask("preview", args)
        self.assertEqual(draft["application"], "my-site")
        self.assertEqual(draft["next"], "apply")
        self.assertFalse(self.db.get("project", "my-site", False))
        submit = dict(plan_ref=draft["plan_ref"], confirm=True)
        op = ask("apply", submit)
        drain(self.db)
        final = ask("apply", submit)
        self.assertEqual(op["operation_id"], final["operation_id"])
        self.assertEqual(final["status"], "succeeded")
        self.fetch.assert_called_once()
        with self.assertRaises(Refusal):
            ask("preview", args)

    def test_two_replicas_pinned_commit_repeat_and_reopen(self):
        self.assertEqual(self.catalog()["environments"][0]["used"], 0)
        old = self.db.site()
        p = self.preview()
        self.assertEqual(self.db.site(), old)
        self.assertFalse(p["updating"])
        self.assertEqual(p["project"], "my-site")
        self.assertNotIn("my-site", self.db.all("project"))
        self.assertNotIn(str(self.db.path), compact(p))
        self.build.assert_not_called()
        self.commit = "2" * 40
        op = self.execute(p)
        self.assertEqual(self.fetch.call_count, 1)
        self.assertEqual(self.submit(p)["operation_id"], op["operation_id"])
        with closing(self.db.reopen()) as db:
            info = call(db, "operator", "status", dict(target=dict(deployment=p["deployment"])))
            self.assertEqual(info["version"], "1" * 40)
            self.assertEqual(info["routes"][0]["url"], "https://" + self.item["domain"] + "/")
            self.assertEqual(info["routes"][0]["members"], ["blue", "green"])
        updated = self.preview()
        self.assertTrue(updated["updating"])
        self.execute(updated)
        self.assertEqual(self.catalog()["projects"][0]["commit"], self.commit)
        self.assertEqual(self.catalog()["environments"][0]["used"], 1)
        slot = self.db.site()["environments"]["team"]["slots"][p["name"]]
        self.assertEqual(slot["units"]["web"]["network"], "team-1")
        self.assertTrue(slot["units"]["web"]["internal"])
        self.assertEqual(len(self.db.all("release")), 2)
        self.fixture.change("rollback", deployment=p["deployment"], release_id=op["release_id"])
        self.assertEqual(self.db.get("deployment", p["deployment"])["version"], "1" * 40)
        self.fixture.change("undeploy", deployment=p["deployment"])
        self.assertEqual(self.catalog()["environments"][0]["used"], 0)

    def test_existing_environment_inherits_host_executor(self):
        intake.configure(self.db, "operator", self.env)
        self.assertNotIn("executor", self.db.site()["environments"]["staging"])
        self.site["environments"]["team"]["executor"] = "b"
        self.fixture.trial.write()
        with closing(self.db.reopen()) as db:
            self.assertEqual(db.site()["environments"]["staging"]["executor"], "b")
            self.assertNotIn("staging", db.base_site()["environments"])

    def test_register_without_slot_then_build_launch_promote_and_connect(self):
        ask = self.fixture.ask
        option, = ask("options", dict(intent="github_register"))["items"]
        plan = ask("preview", dict(ref=option["ref"], changes=dict(repository=self.item["repository"])))
        self.assertEqual(plan["state"], "ready")
        self.assertNotIn("environment", plan)
        self.assertEqual(self.catalog()["projects"], [])
        approved = dict(plan_ref=plan["plan_ref"], confirm=True)
        saved = ask("apply", approved)
        self.assertEqual(saved["status"], "succeeded")
        self.assertEqual(saved["application"], "my-site")
        self.assertEqual(ask("apply", approved), saved)
        receipt = ask("get_operation", dict(plan_ref=plan["plan_ref"]))
        self.assertEqual(receipt["operation_id"], saved["operation_id"])
        self.assertNotIn("deployment", receipt)
        self.assertEqual(self.catalog()["environments"][0]["used"], 0)
        self.assertFalse(self.db.all("release"))
        self.build.assert_not_called()
        self.run.assert_not_called()

        edit, = ask("options", dict(intent="app_edit", application="my-site"))["items"]
        draft = ask("preview", dict(ref=edit["ref"], changes=dict(
            display_name="My Site", description="My description")))
        ask("apply", dict(plan_ref=draft["plan_ref"], confirm=True))
        commit = self.commit
        self.commit = "2" * 40
        build, = ask("options", dict(intent="build", application="my-site"))["items"]
        build_plan = ask("preview", dict(ref=build["ref"]))
        ask("apply", dict(plan_ref=build_plan["plan_ref"], confirm=True))
        drain(self.db)
        op = ask("get_operation", dict(plan_ref=build_plan["plan_ref"]))
        self.assertEqual(op["status"], "succeeded")
        self.assertEqual(self.catalog()["environments"][0]["used"], 0)
        option, = ask("options", dict(application="my-site", environment="team", intent="launch"))["items"]
        internal = ask("preview", dict(ref=option["ref"]))
        self.assertNotIn("domain", internal)
        self.assertEqual(internal["commit"], commit)
        ask("apply", dict(plan_ref=internal["plan_ref"], confirm=True))
        drain(self.db)
        self.assertEqual(ask("get_operation", dict(plan_ref=internal["plan_ref"]))["status"], "succeeded")
        self.assertFalse(self.db.get("deployment", internal["deployment"]).get("ingress"))
        self.fetch.assert_called_once()
        self.execute(self.preview(project="my-site"))
        before = self.build.call_count
        intake.configure(self.db, "operator", self.env)
        options = ask("options", dict(application="my-site", environment="staging", intent="reuse"))
        picked, = [row for row in options["items"] if row["release_id"] == op["release_id"]]
        promote = ask("preview", dict(ref=picked["ref"]))
        self.assertEqual(promote["commit"], commit)
        ask("apply", dict(plan_ref=promote["plan_ref"], confirm=True))
        drain(self.db)
        self.assertEqual(ask("get_operation", dict(plan_ref=promote["plan_ref"]))["status"], "succeeded")
        self.assertEqual(self.build.call_count, before)
        self.assertEqual(self.db.get("deployment", promote["deployment"])["release_id"], op["release_id"])
        self.assertEqual(self.catalog()["projects"][0]["commit"], self.commit)
        self.assertEqual(self.db.get("project", "my-site")["display_name"], "My Site")
        self.assertEqual(self.db.get("project", "my-site")["description"], "My description")

    def test_registration_expiry_reauthorization_and_snapshot(self):
        operations = self.db.all("operation")
        changes = dict(repository=self.item["repository"])
        p = intake.preview_registration(self.db, "operator", changes)
        approve = dict(plan_ref=p["plan_ref"], confirm=True)
        with self.assertRaisesRegex(Refusal, "denied"):
            intake.register(self.db, "readonly", approve)
        with self.assertRaisesRegex(Refusal, "confirmation_required"):
            intake.register(self.db, "operator", dict(approve, confirm=False))
        with patch("manager.intake.now", return_value=p["expires_at"] + 1):
            with self.assertRaisesRegex(Refusal, "plan_expired"):
                intake.register(self.db, "operator", approve)
        for f in self.db.path.glob("github/*/index.html"):
            f.write_text("changed")
        with self.assertRaisesRegex(Refusal, "source_changed"):
            intake.register(self.db, "operator", approve)
        self.assertNotIn("my-site", self.db.all("project"))
        self.assertEqual(self.db.all("operation"), operations)

    def test_internal_only_connect_without_network_permissions(self):
        self.grant["actions"].remove("set_ingress")
        self.site.pop("network")
        self.site["github"]["team"].pop("domains")
        self.site["environments"]["team"].pop("ingress")
        self.fixture.trial.write()
        preview = intake.preview(self.db, "operator", dict(repository=self.item["repository"],
                                                          environment="team"))
        self.execute(preview)
        self.assertFalse(self.db.get("deployment", preview["deployment"]).get("ingress"))
        self.fixture.probe.assert_not_called()

    def test_new_environment_capacity_and_admission(self):
        env = intake.configure(self.db, "operator", self.env)
        self.assertFalse(env["base"])
        self.assertEqual(env["revision"], 1)
        with self.assertRaisesRegex(Refusal, "stale_revision"):
            intake.configure(self.db, "operator", self.env)
        first = self.preview(environment="staging")
        self.execute(first)
        with self.assertRaisesRegex(Refusal, "pool_full"):
            self.preview(environment="staging", project="more", domain="more-b.example.com")
        self.execute(self.preview(domain="other-b.example.com"))
        self.assertEqual(self.catalog()["environments"][0]["remaining"], 0)
        intake.configure(self.db, "operator", dict(self.env, paused=True, expected_revision=1))
        with self.assertRaisesRegex(Refusal, "admissions_paused"):
            self.preview(environment="staging")
        self.assertEqual(self.db.get("deployment", first["deployment"])["state"], "running")
        with self.assertRaisesRegex(Refusal, "invalid_capacity"):
            intake.configure(self.db, "operator", dict(self.env, expected_revision=2, capacity=3))

    def test_stale_parallel_preview_and_failed_first_publish(self):
        p = self.preview()
        other = self.preview(project="other", domain="other-b.example.com")
        self.execute(p)
        with self.assertRaisesRegex(Refusal, "stale_plan"):
            self.submit(other)
        self.assertNotIn("other", self.db.all("project"))
        self.build.side_effect = Refusal("provider_failed")
        queued = self.submit(self.preview(project="other", domain="other-b.example.com"))
        drain(self.db)
        self.assertEqual(self.db.get("operation", queued["operation_id"])["status"], "failed")
        self.assertEqual(self.catalog()["environments"][0]["used"], 1)
        self.assertEqual(self.db.get("deployment", p["deployment"])["state"], "running")

    def test_scope_and_snapshot(self):
        with self.assertRaisesRegex(Refusal, "denied"):
            intake.preview(self.db, "readonly", self.item)
        with self.assertRaisesRegex(Refusal, "denied"):
            intake.configure(self.db, "readonly", self.env)
        with self.assertRaisesRegex(Refusal, "domain_denied"):
            self.preview(domain="x-a.example.com")
        with self.assertRaisesRegex(Refusal, "domain_denied"):
            self.preview(domain="x.dev-b.example.com")
        self.fetch.assert_not_called()
        with self.assertRaisesRegex(Refusal, "project_conflict"):
            self.preview(project="demo")
        p = self.preview()
        with self.assertRaisesRegex(Refusal, "denied"):
            intake.publish(self.db, "readonly", dict(plan_ref=p["plan_ref"]))
        for f in self.db.path.glob("github/*/index.html"):
            f.write_text("changed")
        with self.assertRaisesRegex(Refusal, "source_changed"):
            self.submit(p)
        self.assertNotIn("my-site", self.db.all("project"))
        self.assertFalse(self.db.pending())

    def test_existing_domain_reserved_and_role_not_promoted(self):
        self.site["environments"]["team"]["ingress"]["projects"]["demo"]["domains"].append(
            self.item["domain"])
        self.fixture.trial.write()
        with self.assertRaisesRegex(Refusal, "domain_conflict"):
            self.preview()
        self.execute(self.preview(domain="second-b.example.com"))
        rows = self.fixture.ask("discover", dict(include_choices=True), actor="readonly")
        self.assertNotIn("my-site", compact(rows))
        self.assertNotIn("onboarding", rows["choices"])
        self.assertNotIn("github", compact(self.db.site()["grants"]["readonly"]))

    def test_expiration_and_policy_revocation(self):
        p = self.preview()
        with patch("manager.intake.now", return_value=p["expires_at"] + 1):
            with self.assertRaisesRegex(Refusal, "plan_expired"):
                self.submit(p)
        self.grant.pop("github_hosts")
        self.fixture.trial.write()
        with self.assertRaisesRegex(Refusal, "stale_plan"):
            self.submit(p)
        self.assertNotIn("onboarding", self.fixture.ask("discover", dict(include_choices=True))["choices"])
        with self.assertRaisesRegex(Refusal, "denied"):
            self.preview()
