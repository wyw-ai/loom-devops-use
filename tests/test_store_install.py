"""App Center uses the real PostgreSQL journal, executor and a private fixture node."""
import copy
from pathlib import Path
import sys
import unittest

from executor.jobs import drain
from manager import store_install as install
from manager.plan import deployment_ref
from sdk.contract import Refusal, compact, loads
from sdk.manifest import snapshot
from tests import test_management as fixture


PLATFORM = {"win32": "windows", "darwin": "macos"}.get(sys.platform, sys.platform)


def app(key):
    return dict(id=key, name=key.title(), key="private/" + key, kind="app", official=False)


def suite(*members):
    return dict(id="stack", name="Stack", kind="suite", members=list(members))


def kit(*caps):
    return dict(id="node", name="Node", kind="toolkit", requires=list(caps), platforms=[PLATFORM])


class TestInstall(unittest.TestCase):
    def setUp(self):
        t = self.t = fixture.Trial()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.db = t.db
        self.grant = t.site["grants"]["operator"]
        self.env = t.site["environments"]["team"]
        self.env["store_bindings"] = {"private/sample": "source"}
        self.items = {"sample": app("sample")}
        self.t.write()

    def preview(self, key="sample", **params):
        return install.preview(self.db, "operator", self.items[key], self.items, "team", **params)

    def advance(self, steps, op="parent"):
        return install.advance(self.db, "operator", "team", None, steps, op)

    def test_choose_visible_runtime_not_first_name(self):
        from manager import store
        self.grant.update(environments=["a", "team", "disabled"], catalog_links=["team"])
        self.t.site["environments"].update(a={}, disabled=dict(offline=True))
        self.env["catalog_links"] = dict(db=dict(name="DB", official="postgres", container="lab-db"))
        self.t.write()
        result = store.search(self.db, "operator", dict(view="store"))
        self.assertEqual(result["environments"], ["a", "team"])
        self.assertEqual(result["recommended_environment"], "team")
        opts = store.options(self.db, "operator", dict(intent="install", item="loom/loom-minimal"))
        self.assertEqual(opts["items"][0]["environment"], "team")
        pinned = store.options(self.db, "operator", dict(intent="install", item="loom/loom-minimal", environment="a"))
        self.assertEqual([c["environment"] for c in pinned["items"]], ["a"])

    def test_distinguish_missing_location_and_allow_explicit_selection(self):
        self.env["slots"]["other"] = copy.deepcopy(self.t.slot)
        self.t.write()
        step = self.preview()["steps"][0]
        self.assertEqual(step["code"], "select_source_or_slot")
        pick = next(c for c in step["candidates"] if c["name"] == "primary")
        p = self.preview(selections={"sample": pick["ref"]})
        self.assertEqual(p["state"], "ready", p)
        self.assertEqual(p["steps"][0]["slot"], "primary")
        self.assertEqual(self.preview(selections={"sample":"slot-missing"})["code"], "stale_option")
        self.env["slots"].clear()
        self.t.write()
        self.assertEqual(self.preview()["code"], "store_slot_required")

    def test_app_uses_registered_source_and_resumes_child(self):
        p = self.preview()
        self.assertEqual(p["state"], "ready", p)
        self.assertNotIn("argv", compact(p))
        self.assertNotIn(str(self.t.root), compact(p))
        original = copy.deepcopy(p["steps"])
        receipt = self.advance(p["steps"])
        self.assertEqual(receipt["status"], "running", receipt)
        self.assertEqual(receipt["steps"][0]["operation_id"],
                         self.advance(original)["steps"][0]["operation_id"])
        drain(self.db)
        result = self.advance(p["steps"])
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(self.preview()["state"], "no_change")
        self.assertEqual(self.preview(mode="update")["state"], "no_change")
        self.assertEqual(self.preview(mode="repair")["state"], "no_change")
        self.t.site["sources"]["source"]["current"] = "three"
        self.t.write()
        self.assertEqual(self.preview()["state"], "no_change")
        upgrade = self.preview(mode="update")
        self.assertEqual(upgrade["state"], "ready", upgrade)
        self.assertEqual(self.advance(upgrade["steps"], "upgrade")["status"], "running")
        drain(self.db)
        self.assertEqual(self.advance(upgrade["steps"], "upgrade")["status"], "succeeded")
        self.assertEqual(self.preview()["steps"][0]["revision"], "three")
        self.assertEqual((self.t.data/"file").read_text(), "kept")

    def test_official_unregistered_application_and_changed_grant(self):
        src = self.t.site["sources"]["source"]
        src.update(official="chat", manifest="app.json")
        self.items["chat"] = dict(app("chat"), official=True, source=dict(official="chat"))
        self.db.put("project", "demo", dict(removed=True))
        self.t.write()
        p = self.preview("chat")
        self.assertEqual(p["state"], "ready", p)
        self.assertTrue(self.db.get("project", "demo")["removed"])
        self.grant.update(approvals=["publish"])
        self.t.write()
        self.assertEqual(self.advance(p["steps"])["status"], "failed")
        self.assertEqual(self.preview("chat")["code"], "approval_required")
        self.assertTrue(self.db.get("project", "demo")["removed"])
        self.grant.update(approvals=["*"])
        self.t.write()
        self.advance(self.preview("chat")["steps"])
        drain(self.db)
        self.assertEqual(self.preview("chat")["state"], "no_change")

    def test_version_change_pins_old_plan(self):
        p = self.preview()
        self.t.site["sources"]["source"]["current"] = "three"
        self.t.write()
        outcome = self.advance(p["steps"])
        self.assertEqual(outcome["status"], "failed")
        self.assertFalse(self.db.all("deployment"))

    def test_partial_and_unbound_sources_and_cycle(self):
        self.items.update(unknown=app("unknown"), stack=suite("sample", "unknown"))
        p = self.preview("stack")
        self.assertEqual(p["state"], "blocked", p)
        self.assertEqual(self.advance(p["steps"])["status"], "failed")
        self.assertFalse(self.db.all("deployment"))
        p = self.preview("stack", allow_partial=True)
        self.assertEqual(p["state"], "ready")
        self.assertEqual(next(i["state"] for i in p["steps"] if i["id"] == "unknown"), "skipped")
        self.advance(p["steps"])
        drain(self.db)
        self.assertEqual(self.advance(p["steps"])["status"], "succeeded")
        self.assertEqual(self.preview("stack", allow_partial=True)["state"], "blocked")
        self.items["stack"] = suite("stack")
        with self.assertRaisesRegex(Refusal, "dependency_cycle"):
            self.preview("stack")

    def node(self):
        self.profile = self.t.root / "host.json"
        self.flag = self.t.root / "installed"
        check = [sys.executable, "-c", "import pathlib,sys;sys.exit(not pathlib.Path(sys.argv[1]).exists())",
                 str(self.flag)]
        install_cmd = [sys.executable, "-c", "import pathlib,sys;pathlib.Path(sys.argv[1]).open('x').write('ok')",
                       str(self.flag)]
        self.profile.write_text(compact(dict(version=1, platform=PLATFORM, capabilities={
            "python": {}, "runtime": dict(check=check, install=install_cmd)})))
        self.grant["store_nodes"] = ["build"]
        host = Path(install.__file__).parents[1] / "providers" / "store_host.py"
        self.env["store_nodes"] = dict(build=dict(platform=PLATFORM, capabilities=["python", "runtime"],
            argv=[sys.executable, "-I", "-B", str(host), str(self.profile)]))
        self.items["node"] = kit("python", "runtime")
        self.t.write()

    def test_kit_verifies_and_suppresses_ambiguous_replay(self):
        self.node()
        self.assertEqual(install.targets(self.db, "operator")[0]["node"], "build")
        p = self.preview("node")
        self.assertEqual([r["state"] for r in p["steps"]], ["reuse", "install"], p)
        self.assertFalse(self.flag.exists())
        replay = copy.deepcopy(p)
        self.assertEqual(self.advance(p["steps"])["status"], "succeeded")
        self.assertEqual(self.flag.read_text(), "ok")
        self.assertEqual(self.preview("node")["state"], "no_change")
        self.flag.unlink()
        self.assertEqual(self.advance(replay["steps"])["status"], "unknown")
        self.assertFalse(self.flag.exists())
        self.assertEqual(self.advance(self.preview("node")["steps"], "repair")["status"], "succeeded")

    def test_node_scope_and_stale_profile(self):
        self.node()
        self.assertEqual(install.targets(self.db, "readonly"), [])
        self.assertEqual(self.preview("node", node="absent")["state"], "blocked")
        self.items["node"]["requires"].append("foreign")
        self.assertEqual(self.preview("node")["code"], "store_capability_denied")
        self.items["node"] = kit("runtime")
        p = self.preview("node")
        data = loads(self.profile.read_text())
        data["capabilities"]["runtime"].pop("install")
        self.profile.write_text(compact(data))
        self.assertEqual(self.advance(p["steps"])["code"], "stale_plan")
        self.assertFalse(self.flag.exists())
        self.assertEqual(self.preview("node")["code"], "store_installer_required")


    def test_nested_suite_assembles_and_reuses_shared_provider(self):
        from tests.test_resource_assembly import ADAPTER
        self.grant.update(resources=["*"], allocations=["*"], modes=["shared"])
        role = dict(capability="db", same=["cluster_id"], allocate=True)
        self.env.update(modes=["shared"], contracts={"team": dict(roles=dict(store=role), required=["store"])})
        for consumer in ("a", "b"):
            self.items[consumer] = app(consumer)
            path = self.t.root / consumer
            path.mkdir()
            doc = copy.deepcopy(self.t.doc)
            doc.update(project=consumer, dependencies=dict(
                db=dict(kind="resource", capabilities=["db"], allocate=True, share="team/store")))
            doc["units"]["server"]["bindings"] = dict(database="db")
            (path / "app.json").write_text(compact(doc))
            source = "source-" + consumer
            self.t.site["sources"][source] = dict(
                project=consumer, manifest="app.json", current="v1",
                revisions=dict(v1=dict(path=str(path), digest=snapshot(path))),
                builder=self.t.site["sources"]["source"]["builder"])
            self.env["store_bindings"]["private/" + consumer] = source
            self.grant["projects"].append(consumer)
            self.grant["sources"].append(source)
            self.env["slots"][consumer] = dict(self.t.slot, project=consumer, data={})
        self.t.slot.update(provides=dict(database=dict(
            capabilities=["db"], capacity=2, driver="adapter", outputs=dict(cluster_id="private-db"),
            argv=[sys.executable, "-c", ADAPTER])))
        self.t.write()
        self.items["base"] = dict(suite("b", "sample"), id="base")
        self.items["stack"] = suite("a", "base", "sample")
        p = self.preview("stack")
        self.assertEqual(p["state"], "ready", p)
        self.assertEqual([(s["id"], s["state"]) for s in p["steps"]],
                         [("sample", "install"), ("a", "waiting"), ("b", "waiting")])
        self.assertFalse(self.db.all("shared_binding"))
        self.assertFalse(self.db.all("allocation"))
        for _ in range(8):
            result = self.advance(p["steps"])
            if result["status"] != "running":
                break
            drain(self.db)
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(self.preview("stack")["state"], "no_change")
        self.assertEqual(len(self.db.all("shared_binding")), 1)
        allocations = self.db.all("allocation")
        self.assertEqual(len(allocations), 2)
        self.assertEqual({r["provider"] for r in allocations.values()}, {deployment_ref("team", "primary")})

    def test_repair_verifies_the_previous_revision(self):
        self.t.start()
        key = self.t.target["deployment"]
        dep = self.db.get("deployment", key)
        self.db.put("deployment", key, dict(dep, health="unhealthy"))
        self.assertEqual(self.preview()["state"], "blocked")
        p = self.preview(mode="repair")
        self.assertEqual(p["state"], "ready", p)
        self.assertEqual(p["steps"][0]["revision"], "one")
        self.assertEqual(self.advance(p["steps"])["status"], "running")
        drain(self.db)
        self.assertEqual(self.advance(p["steps"])["status"], "succeeded")
        self.assertEqual(self.db.get("deployment", key)["version"], "one")
