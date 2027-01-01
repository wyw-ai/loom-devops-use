"""Promote a standalone observed service through the same journal as a normal deployment."""
from unittest import TestCase
from unittest.mock import patch

from executor import jobs
from manager import api, compose_promotion
from manager.state import Grant, Store
from providers import runtime
from sdk.contract import Refusal, compact, digest
from tests import test_compose_handoff


class ComposePromotion(TestCase):
    def mock(self, target, **kwargs):
        guard = patch(target, **kwargs)
        self.addCleanup(guard.stop)
        return guard.start()

    def setUp(self):
        # Generate the original image receipt and its snapshot using the real handoff.
        # The standalone site has no parent, transfer, other service, or bindings.
        action, build = runtime.action, runtime.build
        fixture = test_compose_handoff.ComposeHandoff()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.request = dict(repository="https://github.com/test/example", host="production",
                            actor="@local", branch="main")
        fixture.services["gateway"].update(repository=self.request["repository"], resources=[])
        fixture.services["worker"].pop("peer")
        fixture.services["worker"].pop("needs")
        fixture.req.pop("resources")
        self.fact = fixture.facts["gateway"]
        self.fact["container"] = dict(target=digest("gateway"), instance=digest("old"))
        self.original = self.fact["digest"]
        self.key = fixture.transfer(fixture.transfer()["fingerprint"])["deployments"]["gateway"]
        parent = fixture.db
        self.db = db = Store(parent.path.parent / "standalone")
        self.addCleanup(db.close)
        self.rid = parent.get("deployment", self.key)["release_id"]
        for kind, ref in (("project", "gateway"), ("release", self.rid), ("deployment", self.key),
                          ("adoption", self.key)):
            db.put(kind, ref, parent.get(kind, ref))
        site = parent.site()
        old = db.get("project", "gateway")["source"]
        site["sources"] = {old: site["sources"][old]}
        slots = site["environments"]["production"]["slots"]
        site["environments"]["production"]["slots"] = {"gateway": slots["gateway"]}
        site["github"] = dict(production=dict(slots=[], static_image="nginx:1.28-alpine",
                                              allow_dockerfile=True))
        site["grants"] = dict(other=dict(github_hosts=["production"], environments=["production"]))
        self.site_file = db.path / "site.json"
        self.site_file.write_text(compact(site))

        self.commit = "1" * 40
        self.unit = "gateway"
        self.base = "scratch"
        self.fetch = self.mock("providers.github.fetch", side_effect=self.checkout)
        baseline = dict(image=self.original, hash=digest("config"), instance=self.fact["container"]["instance"])
        self.conf = dict(project="physical", service="gateway", baseline=baseline,
                         directory="/private/stack", files=["/private/stack/compose.yaml"], env_files=[],
                         sha256={"/private/stack/compose.yaml": digest("recipe")},
                         state_dir="/private/state", shape=digest("shape"),
                         source_files=[], source_sha256=[], wait=90, url=None)
        self.mock("providers.managed_compose.capture", return_value=self.conf)
        self.mock("providers.managed_compose.validate", return_value=None)
        self.mock("providers.managed_compose.observe", side_effect=self.observe)
        self.run = self.mock("providers.managed_compose.action", side_effect=self.reconcile)
        self.image = self.original
        self.next_image = "sha256:" + digest("new")
        # The handoff fixture guards all runtime calls. Restore the real dispatch
        # and build logic, keeping its command guard and faking only Docker.
        self.mock("providers.runtime.action", new=action)
        self.build = self.mock("providers.runtime.build", wraps=build)
        self.docker = self.mock("providers.runtime.docker", return_value=self.next_image)

    def checkout(self, repo, path, *, branch, actor, **kwargs):
        self.assertFalse(self.db.in_transaction)
        self.assertEqual((repo, branch, actor), (self.request["repository"], "main", "@local"))
        path.mkdir()
        (path / "Dockerfile").write_text(f"FROM {self.base}\nCOPY app /app\n")
        (path / "app").write_text(self.commit)
        unit = dict(dockerfile=dict(file="Dockerfile", context="."))
        (path / "deployment.yaml").write_text(compact(dict(version=2, project="gateway", units={self.unit: unit})))
        return self.commit

    def observe(self, conf, service, expected):
        self.assertEqual((service, expected), ("gateway", self.image))
        return dict(self.fact, digest=self.image, rollback_verified=True)

    def reconcile(self, conf, service, image, intent, key):
        self.assertEqual(service, "gateway")
        if intent == "apply":
            self.image = image
        self.assertEqual(image, self.image)

    def promote(self, apply=None):
        return compose_promotion.promote(self.db, self.key, self.request, apply=apply)

    def ask(self, action, **args):
        return api.call(self.db, "@local", action, args)

    def inspect(self, **kwargs):
        return self.ask("inspect", deployment=self.key, **kwargs)

    def change(self, intent, *, status="succeeded", **kwargs):
        item, = self.ask("options", intent=intent, deployment=self.key)["items"]
        self.assertFalse(item.get("readonly"), item)
        preview = self.ask("preview", ref=item["ref"], **kwargs)
        self.assertEqual(preview["state"], "ready", preview)
        op = self.ask("apply", plan_ref=preview["plan_ref"], confirm=True)
        jobs.drain(self.db)
        result = self.ask("get_operation", operation_id=op["operation_id"])
        self.assertEqual(result["status"], status, result)
        return result

    def test_preview_rechecks_source_and_recipe_without_altering_observation(self):
        before = self.db.site()
        dep = self.db.get("deployment", self.key)
        preview = self.promote()
        self.assertFalse(preview["recorded"])
        self.assertEqual(self.db.site(), before)
        with patch.dict(self.conf["sha256"], {self.conf["files"][0]: digest("different")}):
            with self.assertRaisesRegex(Refusal, "stale_observation"):
                self.promote(preview["fingerprint"])
        self.commit = "2" * 40
        with self.assertRaisesRegex(Refusal, "stale_observation"):
            self.promote(preview["fingerprint"])
        self.assertEqual(self.db.site(), before)
        self.assertEqual(self.db.get("deployment", self.key), dep)
        self.assertIn("observed_container", self.inspect()["consistency"]["blockers"])
        self.run.assert_not_called()
        self.build.assert_not_called()

    def test_other_repository_cannot_replace_the_observed_source(self):
        self.request["repository"] = "https://github.com/test/other"
        with self.assertRaisesRegex(Refusal, "provenance_conflict"):
            self.promote()
        self.fetch.assert_not_called()
        self.run.assert_not_called()

    def test_refresh_cannot_replace_the_service_or_broaden_project_access(self):
        self.promote(self.promote()["fingerprint"])
        before = self.db.site()
        source = self.db.get("project", "gateway")["source"]
        grant = Grant(before, "other")
        self.assertFalse(grant.has("projects", "gateway"))
        self.assertFalse(grant.has("sources", source))
        self.unit, self.commit = "different", "2" * 40
        update = self.inspect(updates=True)
        self.assertEqual(update["update_state"], "unavailable", update)
        self.assertEqual(self.db.site(), before)
        self.run.assert_not_called()

    def test_cannot_bypass_review_by_replacing_the_only_observed_slot(self):
        self.promote(self.promote()["fingerprint"])
        site = self.db.base_site()
        slot = site["environments"]["production"]["slots"]["gateway"]
        slot["units"]["gateway"] = dict(provider="docker", port=8080, container_port=80,
                                        url="http://127.0.0.1:8080/")
        self.site_file.write_text(compact(site))
        with self.assertRaisesRegex(Refusal, "handoff_conflict"):
            self.db.site()
        self.run.assert_not_called()

    def test_original_release_can_stop_and_start_without_a_build(self):
        self.promote(self.promote()["fingerprint"])
        for intent, state in (("stop", "stopped"), ("start", "running")):
            self.change(intent)
            current = self.inspect()
            self.assertEqual((current["state"], current["release_id"]), (state, self.rid))
            self.assertEqual(self.run.call_args.args[2:4], (self.original, intent))
        self.build.assert_not_called()

    def test_base_image_must_match_at_promotion_and_before_build(self):
        self.base = self.request["base_image"] = "test/example:original"
        image_id = self.mock("providers.runtime.image_id", return_value=self.next_image)
        with self.assertRaisesRegex(Refusal, "image_changed"):
            self.promote()
        image_id.assert_called_once_with(self.request["base_image"])
        image_id.return_value = self.original
        self.promote(self.promote()["fingerprint"])
        update = self.inspect(updates=True)
        image_id.reset_mock()
        image_id.return_value = self.next_image
        failed = self.change("update", status="failed", revision=update["candidate"])
        self.assertEqual(failed["code"], "image_changed")
        image_id.assert_called_once_with(self.request["base_image"])
        self.docker.assert_not_called()
        self.run.assert_not_called()
        self.assertEqual(self.inspect()["release_id"], self.rid)

    def test_changed_dockerfile_base_rejected_even_when_original_tag_still_matches(self):
        self.base = self.request["base_image"] = "test/example:original"
        self.mock("providers.runtime.image_id", return_value=self.original)
        preview = self.promote()
        self.commit = "2" * 40
        self.base = "test/example:other"
        with self.assertRaisesRegex(Refusal, "image_changed"):
            self.promote(preview["fingerprint"])
        self.assertIn("observed_container", self.inspect()["consistency"]["blockers"])
        self.build.assert_not_called()
        self.run.assert_not_called()

    def test_promote_in_place_then_update_restart_and_rollback_original_image(self):
        original = self.site_file.read_bytes()
        release = self.db.get("release", self.rid)
        preview = self.promote()
        result = self.promote(preview["fingerprint"])
        self.assertTrue(result["recorded"])
        self.run.assert_not_called()
        self.build.assert_not_called()
        self.assertEqual(self.site_file.read_bytes(), original)
        self.db = self.db.reopen()
        self.addCleanup(self.db.close)
        current = self.inspect()
        self.assertEqual(current["release_id"], self.rid)
        self.assertEqual(current["state"], "running")
        self.assertFalse(current.get("consistency", {}).get("blockers"))
        self.assertNotIn("/private/", compact(current))
        self.commit = "2" * 40
        update = self.inspect(updates=True)
        self.assertEqual(update["update_state"], "available", update)
        self.assertEqual(update["candidate_origin"]["commit"], self.commit)
        self.assertEqual(update["update_source"]["repository"], self.request["repository"])
        self.run.assert_not_called()
        published = self.change("update", revision=update["candidate"])
        self.assertNotEqual(published["release_id"], self.rid)
        self.assertEqual(self.image, self.next_image)
        self.assertEqual(self.inspect(updates=True)["update_state"], "current")
        self.change("restart")
        self.assertEqual(self.run.call_args.args[2:4], (self.next_image, "restart"))
        self.change("rollback")
        self.assertEqual(self.image, self.original)
        self.assertEqual(self.inspect()["release_id"], self.rid)
        self.assertEqual(self.db.get("release", self.rid), release)
        self.build.assert_called_once()
        self.assertEqual(self.docker.call_args_list[0].args[:2], ("build", "--network=none"))

    def test_failed_first_update_restores_and_probes_the_original_image(self):
        self.promote(self.promote()["fingerprint"])
        update = self.inspect(updates=True)

        def unhealthy(conf, service, image, intent, key):
            self.reconcile(conf, service, image, intent, key)
            if image == self.next_image and intent == "apply":
                raise Refusal("health_failed")

        self.run.side_effect = unhealthy
        failed = self.change("update", status="failed", revision=update["candidate"])
        self.assertEqual((failed["code"], failed["recovery"]), ("health_failed", "restored"))
        self.assertEqual([c.args[2:4] for c in self.run.call_args_list], [
            (self.next_image, "apply"), (self.original, "apply"), (self.original, "probe")])
        self.assertEqual(self.image, self.original)
        self.assertEqual(self.inspect()["release_id"], self.rid)
