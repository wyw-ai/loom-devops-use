"""PostgreSQL registration of an independent, initially read-only Compose service."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from manager import api, compose_handoff, compose_promotion, compose_registration, plan
from manager.state import Store
from sdk.contract import Refusal, compact, digest


class ComposeRegistration(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Store(Path(tmp.name) / "site")
        self.addCleanup(self.db.close)
        self.site = dict(version=1, sources={}, environments=dict(prod=dict(slots={})),
                         github=dict(prod=dict(slots=[], static_image="nginx:1.28-alpine", allow_dockerfile=True)),
                         grants=dict(reader=dict(environments=["prod"], github_hosts=["prod"])))
        self.config = self.db.path / "site.json"
        self.config.write_text(compact(self.site))
        self.request = dict(environment="prod", application="billing", compose="physical", service="worker",
                            repository="https://github.com/test/billing", commit="a" * 40,
                            image="sha256:" + digest("old image"))
        self.fact = dict(state="match", reason="verified", ready=True, digest=self.request["image"],
                         files=[], identity=digest("first"), rollback_verified=False,
                         container=dict(target=digest("name"), instance=digest("id")))
        capture = patch("providers.live_inventory.capture_container", return_value=self.fact)
        self.capture = capture.start()
        self.addCleanup(capture.stop)
        guard = patch("providers.runtime.command", side_effect=AssertionError("unexpected host mutation"))
        guard.start()
        self.addCleanup(guard.stop)

    def observe(self, apply=None, **changes):
        return compose_registration.observe(self.db, dict(self.request, **changes), apply=apply)

    def test_observation_survives_reopen_and_is_ready_for_separate_promotion(self):
        preview = self.observe()
        self.assertFalse(preview["recorded"])
        self.assertFalse(self.db.all("project"))
        self.assertFalse((self.db.path / "handoff").exists())
        result = self.observe(preview["fingerprint"])
        self.assertTrue(result["recorded"])
        self.assertEqual(self.capture.call_count, 2)
        self.capture.assert_called_with("physical", "worker")
        key = result["deployment"]
        self.assertEqual(key, plan.deployment_ref("prod", "billing"))
        db = self.db.reopen()
        self.addCleanup(db.close)
        self.assertEqual(db.base_site(), self.site)
        self.assertEqual(db.site()["grants"], self.site["grants"])
        info = api.call(db, "@local", "inspect", dict(deployment=key))
        self.assertEqual(info["consistency"]["units"][0]["name"], "worker")
        self.assertIn("observed_container", info["consistency"]["blockers"])
        self.assertFalse(info["origin"]["verified"])
        self.assertEqual(info["origin"]["commit"], self.request["commit"])
        self.assertNotIn(self.fact["identity"], compact(info))

        def fetch(repo, path, **kwargs):
            path.mkdir()
            (path / "Dockerfile").write_text("FROM scratch\n")
            (path / "deployment.yaml").write_text(compact(dict(version=2, project="billing",
                units=dict(worker=dict(dockerfile=dict(file="Dockerfile", context="."))))))
            return "b" * 40

        request = dict(host="prod", repository=self.request["repository"])
        with patch("providers.github.fetch", side_effect=fetch), \
             patch("providers.managed_compose.capture", return_value=dict(service="worker")), \
             patch("providers.managed_compose.validate"):
            proposal = compose_promotion.promote(db, key, request)
        self.assertEqual(proposal["rollback"], info["release_id"])
        self.assertFalse(proposal["recorded"])

    def test_refuse_stale_observations_and_wrong_images(self):
        preview = self.observe()
        self.fact["identity"] = digest("replacement")
        with self.assertRaisesRegex(Refusal, "stale_observation"):
            self.observe(preview["fingerprint"])
        with self.assertRaisesRegex(Refusal, "image_changed"):
            self.observe(image="sha256:" + digest("another"))
        self.assertFalse(self.db.all("compose_registration"))
        self.assertFalse(self.db.all("deployment"))

    def test_replacement_review_preserves_the_registered_observation(self):
        key = self.observe(self.observe()["fingerprint"])["deployment"]
        original = self.db.get("compose_registration", key)
        self.fact["identity"] = digest("replacement")
        self.fact["container"]["instance"] = digest("new-id")
        review = compose_handoff.review_container(self.db, key)
        compose_handoff.review_container(self.db, key, apply=review["fingerprint"])
        slot = self.db.site()["environments"]["prod"]["slots"]["billing"]
        self.assertEqual(slot["units"]["worker"]["observation"]["identity"], self.fact["identity"])
        self.assertEqual(self.db.get("compose_registration", key), original)

    def test_cannot_register_an_existing_owner_under_a_second_name(self):
        for slot in (dict(compose="physical", services=["worker"]),
                     dict(units=dict(worker=dict(managed_compose=dict(project="physical", service="worker"))))):
            self.site["environments"]["prod"]["slots"] = dict(existing=slot)
            self.config.write_text(compact(self.site))
            with self.assertRaisesRegex(Refusal, "duplicate_owner"):
                self.observe()
        self.capture.assert_not_called()
        self.site["environments"]["prod"]["slots"] = {}
        self.config.write_text(compact(self.site))
        self.observe(self.observe()["fingerprint"])
        with self.assertRaisesRegex(Refusal, "duplicate_owner"):
            self.observe(application="alias")
        with self.assertRaisesRegex(Refusal, "handoff_conflict"):
            self.observe(service="other")
        self.assertEqual(len(self.db.all("deployment")), 1)

    def test_site_race_cannot_publish_an_old_review(self):
        first = self.observe()

        def raced(*args):
            self.site["grants"]["reader"]["projects"] = ["another"]
            self.config.write_text(compact(self.site))
            return self.fact

        self.capture.side_effect = raced
        with self.assertRaisesRegex(Refusal, "stale_observation"):
            self.observe(first["fingerprint"])
        self.assertFalse(self.db.all("project"))
        self.assertFalse(self.db.all("adoption"))
