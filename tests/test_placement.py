"""Use the public interaction API to deploy a separate provider, then bind by ref."""
from unittest import TestCase

from executor.jobs import drain
from tests import test_resource_assembly as fixtures


class Placement(TestCase):
    def setUp(self):
        self.fixture = f = fixtures.Assembly()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.t = f.t
        self.ask = f.t.ask

    def preview(self, **binding):
        items = self.ask("options", dict(intent="launch", environment="team"))["items"]
        ref = next(i["ref"] for i in items if i["name"] == "web")
        return self.ask("preview", dict(ref=ref, revision="two", bindings={"db": binding}))

    def apply(self, p):
        self.assertEqual(p["state"], "ready", p)
        args = dict(plan_ref=p["plan_ref"], confirm=True)
        self.ask("apply", args)
        drain(self.t.db)
        result = self.ask("apply", args)
        self.assertEqual(result["status"], "succeeded", result)
        return result

    def test_reuse_never_falls_back_or_guesses(self):
        auto = self.preview(strategy="auto")
        reuse = self.preview(strategy="reuse")
        self.assertEqual(auto["state"], "ready", auto)
        self.assertEqual(reuse["state"], "ready", reuse)
        self.assertEqual(auto["assembly"], reuse["assembly"])
        self.assertEqual(reuse["dependency_choices"][0]["candidates"][0]["provider_name"], "primary")
        missing = self.preview(strategy="reuse", ref="missing")
        self.assertEqual(missing["code"], "reuse_unavailable")
        self.assertNotIn("plan_ref", missing)
        self.assertNotIn("supply_options", missing)
        self.assertEqual(self.preview(strategy="new", ref="missing")["code"], "invalid_strategy")
        unavailable = self.preview(strategy="new")
        self.assertEqual(unavailable["code"], "new_provider_required")
        self.assertEqual(unavailable["next"], "stop")
        self.assertFalse(self.t.db.all("allocation"))

    def test_independent_provider_uses_empty_slot_then_binds_exact_consumer(self):
        self.fixture.env["slots"]["alias"] = self.t.slot
        self.fixture.env["slots"]["extra"] = dict(self.t.slot, data={})
        self.t.write()
        start = self.t.db.all("deployment")
        needs = self.preview(strategy="new")
        self.assertEqual(needs["next"], "confirm_provider", needs)
        self.assertNotIn("plan_ref", needs)
        provider, = needs["supply_options"]
        self.assertEqual(provider["name"], "extra")
        self.assertEqual(self.t.db.all("deployment"), start)
        self.apply(self.ask("preview", dict(ref=provider["ref"], revision="one")))
        self.assertEqual(self.preview(strategy="reuse")["code"], "binding_required")
        plan = self.preview(**provider["binding"])
        op = self.apply(plan)
        deployment = self.t.db.get("deployment", op["deployment"])
        self.assertEqual(deployment["bindings"]["db"]["ref"], provider["binding"]["ref"])
        original = self.t.db.get("deployment", self.t.job["deployment"])
        self.assertEqual(original, start[original["deployment"]])
        update = self.ask("preflight", dict(action="publish", input=dict(
            deployment=op["deployment"], revision="three", bindings={"db": {"strategy": "new"}})))
        self.assertEqual(update["code"], "independent_unavailable", update)
