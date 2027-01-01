"""Mixed store graph using real store plans and a PostgreSQL journal."""
import copy
import unittest
from unittest.mock import patch

from executor.jobs import drain
from manager import store, store_sources, store_workers
from sdk.contract import Refusal
from tests import test_store_install as install

REPO = "https://github.com/example/telemetry"


class MixedStore(unittest.TestCase):
    def setUp(self):
        t = self.t = install.TestInstall()
        self.addCleanup(t.doCleanups)
        t.setUp()
        t.grant["store_nodes"] = ["lab"]
        self.target = dict(local=dict(channel="tools", host="box"), arch="amd64", platform="linux",
                           reader="local", packages={})
        t.env["store_oic"] = {"lab": self.target}
        for name, dep in [("listener", "sample"), ("alert", "listener")]:
            bindings = {"peer": dep} if name == "alert" else {}
            inputs = {"recipient": "Notify"} if name == "alert" else {}
            t.items[name] = dict(install.app(name), source=dict(package_kind="app", repository=REPO),
                                 requires=[dep], platforms=["linux"], bindings=bindings, inputs=inputs)
            self.target["packages"]["private/" + name] = dict(
                package=name, registry="stable", repository=REPO, requires=[dep],
                config={"path": "/local/only"}, inputs=list(inputs), bindings=bindings)
        t.items["stack"] = install.suite("alert", "sample", "listener")
        t.t.write()

        def delivery(db, actor, entry, step):
            step.update(state="reuse", registry="stable", application=entry["id"], repository=REPO,
                        delivery_action="reuse", package_kind="app", release_id="release",
                        distribution_version="1.0.0")

        self.workers = {}
        def inventory(target, step, settings, release):
            if step["id"] in self.workers:
                self.assertEqual(settings, self.workers[step["id"]])
                step.update(instance_ref=step["_expected"], registered=True)
                return True
            return False

        def apply(target, step, release, settings):
            self.assertNotIn(step["id"], self.workers)
            self.workers[step["id"]] = settings

        for obj, key, fn in [(store_workers.store_delivery, "plan", delivery),
                             (store_workers.store_delivery, "verify", lambda *args: None),
                             (store_workers, "_inventory", inventory), (store_workers, "_install", apply)]:
            patched = patch.object(obj, key, fn)
            patched.start()
            self.addCleanup(patched.stop)

    def preview(self, **kw):
        return self.t.preview("stack", inputs={"alert": {"recipient": "test"}}, **kw)

    def test_full_install_and_reuse(self):
        p = self.preview()
        self.assertEqual(p["state"], "ready", p)
        self.assertEqual([s["id"] for s in p["steps"]],
                         ["sample", "registry/listener", "listener", "registry/alert", "alert"])
        self.assertNotIn("/local/only", str(store._steps(p["steps"])))
        self.assertFalse(self.workers)
        for _ in range(8):
            result = self.t.advance(p["steps"])
            if result["status"] != "running":
                break
            drain(self.t.db)
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(self.workers["alert"]["peer"], p["steps"][2]["instance_ref"])
        self.assertEqual(self.workers["alert"]["recipient"], "test")
        self.assertEqual(self.preview()["state"], "no_change")

    def test_no_click_does_not_apply_and_inputs_are_scoped(self):
        p = self.t.preview("alert")
        self.assertEqual(p["state"], "blocked")
        self.assertEqual(p["steps"][-1]["code"], "store_input_required")
        self.assertEqual(p["steps"][-1]["inputs"][0]["key"], "recipient")
        for value in ({"alert":{"path":"x"}}, {"sample":{}}, {"alert":{"recipient":"../a"}}):
            with self.assertRaises(Refusal):
                self.t.preview("alert", inputs=value)
        self.assertFalse(self.workers)

    def test_unavailable_parent_blocks_dependents_even_with_partial(self):
        del self.target["packages"]["private/listener"]
        self.t.t.write()
        steps = self.preview(allow_partial=True)["steps"]
        self.assertEqual([s["state"] for s in steps if s["kind"] == "oiapp"], ["skipped", "skipped"])
        self.assertEqual(steps[-1]["code"], "store_dependency_failed")

    def test_worker_must_bind_to_chosen_service_before_install(self):
        from manager.plan import deployment_ref
        self.t.finish_placement(self.t.preview(), "first")
        self.t.env["slots"]["independent"] = dict(self.t.t.slot, data={})
        request = dict(sample=dict(strategy="new"))
        listener = self.target["packages"]["private/listener"]
        listener["services"] = dict(sample=dict(deployment=deployment_ref("team", "primary"), config={"db": "old"}))
        self.t.t.write()
        blocked = self.preview(placement=request, allow_partial=True)
        self.assertEqual(blocked["state"], "blocked")
        self.assertEqual(blocked["steps"][2]["code"], "store_binding_unconfirmed")
        self.assertFalse(self.workers)
        listener["services"]["sample"].update(deployment=deployment_ref("team", "independent"), config={"db": "new"})
        self.t.t.write()
        self.t.finish_placement(self.preview(placement=request), "second")
        self.assertEqual(self.workers["listener"]["db"], "new")

    def test_change_in_host_policy_invalidates_plan(self):
        self.t.advance(self.t.preview()["steps"])
        drain(self.t.db)
        plan = self.preview()
        self.target["packages"]["private/listener"]["config"]["path"] = "changed"
        self.t.t.write()
        self.assertEqual(self.t.advance(plan["steps"])["code"], "stale_plan")
        self.assertFalse(self.workers)

    def test_cycle_and_foreign_source_rejected(self):
        row = dict(id="alarm", kind="app", name="Notify", category="test", version="1",
                   description="relay", platforms=["linux"], source=dict(repository=REPO, package_kind="app"))
        for deps in (["ext/app"], ["alarm"], ["missing"]):
            data = dict(version=1, id="private", name="Demo", items=[dict(row, requires=deps)])
            with self.assertRaises(Refusal):
                store_sources.validate(data, REPO)

    def test_select_target_by_reference(self):
        self.t.grant["store_nodes"].append("other")
        self.t.env["store_oic"]["other"] = copy.deepcopy(self.target)
        self.t.t.write()
        listener = self.preview()["steps"][2]
        self.assertEqual(listener["code"], "store_oic_select")
        self.assertEqual(len(listener["candidates"]), 2)
        selected = self.preview(selections={"listener": listener["candidates"][0]["ref"]})
        self.assertEqual(selected["steps"][2]["state"], "install")
