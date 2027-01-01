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

    def test_standard_oi_guide_is_scoped_and_does_not_claim_readiness(self):
        from manager import store, store_sources

        def inspect(**fields):
            return store.search(self.db, "operator", dict(view="store", **fields)).get("standard_oi")

        def state(item):
            return next(c["state"] for c in inspect()["components"] if c["item"] == item)

        self.assertIsNone(inspect())
        self.grant.update(environments=["team", "other"], catalog_links=["team"])
        self.t.site["standard_oi"] = dict(version=1, environment="team", private="never-return")
        self.env["catalog_links"] = dict(server=dict(name="Server", official="ois", container="lab-server"))
        self.env["store_bindings"]["loom/ra"] = "source"
        self.t.write()
        self.assertIsNone(inspect(environment="other"))
        guide = inspect()
        self.assertEqual(guide["environment"], "team")
        self.assertEqual(guide["agent_item"], "loom/ra")
        self.assertEqual(guide["suite_item"], "loom/loom-full")
        self.assertNotIn("never-return", compact(guide))
        self.assertEqual(state("loom/ra"), "unknown")
        self.assertEqual(state("loom/ois"), "linked")
        self.assertEqual(state("loom/devops"), "unknown")
        self.advance(self.preview()["steps"])
        drain(self.db)
        self.assertEqual(state("loom/ra"), "running")
        self.grant["sources"] = []
        self.t.write()
        self.assertEqual(state("loom/ra"), "unknown")
        self.grant["environments"] = ["other"]
        self.t.write()
        self.assertIsNone(inspect())
        self.grant["environments"] = ["team"]
        self.t.write()
        with self.db.atomic():
            self.db.put("store_source", "loom", dict(store_sources.default(), enabled=False))
        self.assertIsNone(inspect())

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


    def package(self, name, *capabilities, **dependencies):
        self.items[name] = app(name)
        folder = self.t.root / name
        folder.mkdir()
        doc = copy.deepcopy(self.t.doc)
        doc.update(project=name, dependencies=dependencies)
        doc["units"]["server"]["bindings"] = {key: key for key in dependencies}
        (folder / "app.json").write_text(compact(doc))
        source = "source-" + name
        self.t.site["sources"][source] = dict(
            project=name, manifest="app.json", current="v1",
            revisions=dict(v1=dict(path=str(folder), digest=snapshot(folder))),
            builder=self.t.site["sources"]["source"]["builder"])
        self.env["store_bindings"]["private/" + name] = source
        self.grant["projects"].append(name)
        self.grant["sources"].append(source)
        self.env["slots"][name] = dict(self.t.slot, project=name, data={}, capabilities=list(capabilities))

    def pipeline(self):
        from tests.test_resource_assembly import ADAPTER
        self.grant.update(resources=["*"], allocations=["*"], modes=["shared"])
        self.env["modes"] = ["shared"]
        self.package("editor", api=dict(kind="deployment", project="indexer", capabilities=["lookup"]))
        self.package("indexer", "lookup", storage=dict(kind="resource", capabilities=["db"], allocate=True))
        self.package("unrelated", "other")
        self.t.slot.update(provides=dict(database=dict(
            capabilities=["db"], capacity=2, driver="adapter",
            argv=[sys.executable, "-c", ADAPTER])))
        self.t.write()

    def test_single_app_installs_only_transitive_providers_and_reuses(self):
        self.pipeline()
        p = self.preview("editor")
        self.assertEqual(p["state"], "ready", p)
        self.assertEqual([(s["id"], s.get("requires")) for s in p["steps"]],
                         [("sample", None), ("indexer", ["sample"]), ("editor", ["indexer"])])
        self.assertFalse(self.db.all("deployment"))
        self.assertFalse(self.db.all("allocation"))
        for _ in range(8):
            result = self.advance(p["steps"])
            if result["status"] != "running":
                break
            drain(self.db)
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(self.preview("editor")["state"], "no_change")
        self.assertEqual(len(self.db.all("allocation")), 1)
        self.assertEqual(len(self.db.all("deployment")), 3)
        self.package("reader", search=dict(kind="deployment", project="indexer", capabilities=["lookup"]))
        self.t.write()
        preview = self.preview("reader")
        self.assertEqual([s["id"] for s in preview["steps"]], ["reader"])
        self.assertEqual(preview["state"], "ready", preview)

    def finish_placement(self, plan, request_id):
        self.assertEqual(plan["state"], "ready", plan)
        for _ in range(10):
            receipt = self.advance(plan["steps"], request_id)
            if receipt["status"] != "running":
                break
            drain(self.db)
        self.assertEqual(receipt["status"], "succeeded", receipt)

    def test_explicit_placement_pins_provider_and_new_consumer(self):
        self.pipeline()
        self.finish_placement(self.preview("indexer"), "old")
        original = self.db.all("deployment")
        self.items["stack"] = suite("editor", "indexer", "sample")
        self.env["slots"]["green"] = dict(self.env["slots"]["indexer"])
        self.t.write()
        result = self.preview("stack", placement=dict(indexer=dict(strategy="new"),
                                                     sample=dict(strategy="reuse")))
        self.assertEqual([(s["id"], s["state"]) for s in result["steps"]],
                         [("sample", "reuse"), ("indexer", "install"), ("editor", "waiting")], result)
        self.finish_placement(result, "new")
        for ref, prior in original.items():
            self.assertEqual(self.db.get("deployment", ref), prior)
        editor = self.db.get("deployment", deployment_ref("team", "editor"))
        self.assertEqual(editor["bindings"]["api"]["ref"], deployment_ref("team", "green"))
        ambiguous = self.preview("stack", placement=dict(indexer=dict(strategy="reuse")))
        self.assertEqual(ambiguous["code"], "select_existing_service")
        row = next(s for s in ambiguous["steps"] if s["id"] == "indexer")
        refs = {c["name"]: c["ref"] for c in row["placement"]["candidates"]}
        choose = dict(indexer=dict(strategy="reuse", ref=refs["indexer / green"]))
        self.assertEqual(self.preview("stack", placement=choose)["state"], "no_change")
        choose["indexer"]["ref"] = refs["indexer / indexer"]
        self.assertEqual(self.preview("stack", placement=choose)["code"], "store_rebind_required")

    def test_new_allocating_provider_does_not_use_existing_provider_or_data(self):
        self.pipeline()
        self.finish_placement(self.preview(), "old")
        self.items["stack"] = suite("indexer", "sample")
        self.env["slots"]["second"] = copy.deepcopy(self.t.slot)
        self.t.write()
        choice = dict(sample=dict(strategy="new"))
        self.assertEqual(self.preview("stack", placement=choice)["code"], "store_new_slot_required")
        self.env["slots"]["second"]["data"] = {}
        offers = self.env["slots"]["second"].pop("provides")
        self.t.write()
        self.assertEqual(self.preview("stack", placement=choice)["code"], "store_binding_unconfirmed")
        self.env["slots"]["second"]["provides"] = offers
        self.t.write()
        self.finish_placement(self.preview("stack", placement=choice), "fresh")
        indexer = self.db.get("deployment", deployment_ref("team", "indexer"))
        self.assertEqual(indexer["bindings"]["storage"]["provider"], deployment_ref("team", "second"))
        self.assertEqual((self.t.data/"file").read_text(), "kept")

    def test_second_instance_updates_only_selected_deployment(self):
        self.finish_placement(self.preview(), "first")
        original = self.db.get("deployment", deployment_ref("team", "primary"))
        self.env["slots"]["second"] = dict(self.t.slot, data={})
        self.t.write()
        second = self.preview(placement=dict(sample=dict(strategy="new")))
        stale = copy.deepcopy(second["steps"])
        self.finish_placement(second, "second")
        self.assertEqual(self.advance(stale, "late")["code"], "store_new_slot_required")
        self.t.site["sources"]["source"]["current"] = "three"
        self.t.write()
        options = self.preview(mode="update")
        self.assertEqual(options["code"], "select_source_or_slot")
        pick = next(c for c in options["steps"][0]["candidates"] if c["name"] == "second")
        update = self.preview(mode="update", selections=dict(sample=pick["ref"]))
        self.finish_placement(update, "update")
        self.assertEqual(self.db.get("deployment", original["deployment"]), original)
        latest = self.db.get("deployment", deployment_ref("team", "second"))
        self.assertEqual(self.db.get("release", latest["release_id"])["revision"], "three")

    def test_service_placement_does_not_choose_data_or_identity(self):
        from manager import store
        t = self.t
        t.doc["artifacts"]["app"] = dict(kind="image", source="offline", image="example/notes", version="1")
        t.doc["units"]["server"]["provider"] = "docker"
        root = t.root / "two"
        (root / "app.json").write_text(compact(t.doc))
        t.site["sources"]["source"]["revisions"]["two"]["digest"] = snapshot(root)
        t.site["pins"] = {"example/notes:1": "sha256:" + "b"*64}
        files = dict(kind="data", target="/data", new=dict(type="volume"),
                     candidates=dict(history=dict(name="Archive", source="private-volume", type="volume")))
        identity = dict(kind="identity", targets=["/etc/machine-id"], new=dict(root=str(t.root)),
                        candidates=dict(old=dict(source=str(t.root/"identity"), hostname="private-host",
                                                 mac="02:12:22:33:44:55")))
        t.slot["units"]["server"] = dict(provider="docker", port=8123, container_port=8123,
                                         url="http://127.0.0.1:8123/", state_mounts=dict(files=files, machine=identity))
        t.write()
        for strategy in ("auto", "new"):
            plan = self.preview(placement=dict(sample=dict(strategy=strategy)))
            self.assertEqual(plan["code"], "state_selection_required", plan)
            public, = store._steps(plan["steps"])
            self.assertEqual({s["kind"] for s in public["placement"]["state_choices"]}, {"data", "identity"})
            for private in (str(t.root), "private-volume", "private-host", "02:12:22:33:44:55"):
                self.assertNotIn(private, compact(public))
        mounts = dict(server=dict(files=dict(strategy="reuse", ref="history"), machine=dict(strategy="new")))
        ready = self.preview(placement=dict(sample=dict(strategy="new", state_mounts=mounts)))
        self.assertEqual(ready["state"], "ready", ready)
        public, = store._steps(ready["steps"])
        choices = {s["key"]: s["strategy"] for s in public["placement"]["state_choices"]}
        self.assertEqual(choices, dict(files="reuse", machine="new"))
        receipt = self.advance(ready["steps"])
        self.assertEqual(receipt["status"], "running", receipt)
        op = self.db.get("operation", receipt["steps"][0]["operation_id"])
        self.assertEqual(self.db.get("plan", op["plan_ref"])["args"]["state_mounts"], mounts)

    def test_select_transitive_dependency_and_reject_injection(self):
        self.pipeline()
        for choice in (dict(unrelated=dict(strategy="new")), dict(sample=dict(strategy="other")),
                       dict(sample=dict(strategy="new", ref="reuse-stale"))):
            with self.assertRaises(Refusal):
                self.preview("editor", placement=choice)
        blocked = self.preview("editor", placement=dict(sample=dict(strategy="reuse")))
        self.assertEqual(blocked["state"], "blocked", blocked)
        self.assertFalse(self.db.all("deployment"))
        self.finish_placement(self.preview("editor", placement=dict(sample=dict(strategy="new"))), "transitive")
        self.assertEqual(len(self.db.all("deployment")), 3)

    def test_ambiguous_missing_and_invisible_providers_block_before_apply(self):
        self.pipeline()
        self.package("another")
        self.env["slots"]["another"]["provides"] = self.t.slot["provides"]
        self.t.write()
        plan = self.preview("editor")
        self.assertEqual(plan["code"], "ambiguous_provider", plan)
        self.assertEqual(plan["state"], "blocked")
        self.grant["allocations"] = []
        self.t.write()
        plan = self.preview("editor")
        self.assertEqual(plan["code"], "missing_resource", plan)
        self.assertNotIn("another", compact(plan))
        self.assertFalse(self.db.all("deployment"))

    def test_cycle_in_implicit_providers_is_blocked(self):
        self.env["modes"] = self.grant["modes"] = ["shared"]
        for name, other in (("front", "back"), ("back", "front")):
            self.package(name, name, peer=dict(kind="deployment", project=other, capabilities=[other]))
        self.t.write()
        plan = self.preview("front")
        self.assertEqual(plan["code"], "dependency_cycle", plan)
        self.assertFalse(self.db.all("deployment"))

    def test_local_delivery_supports_business_packages_outside_official_source(self):
        from host import standard
        from manager import store
        root = self.t.root
        identities = {k: dict(app=k, realm="trial") for k in standard.UNITS}
        cfg = dict(packages={})
        for name in ("reader", "indexer", "unrelated"):
            folder = root / name
            folder.mkdir()
            unit = dict(native=dict(file="artifact.json"))
            doc = dict(version=2, project=name, units=dict(server=unit))
            if name == "indexer":
                doc["provides"] = dict(index=dict(unit="server", capabilities=["index"]))
            if name == "reader":
                unit["bindings"] = dict(search="lookup")
                doc["dependencies"] = dict(lookup=dict(kind="deployment", project="indexer",
                                                       capabilities=["index"]))
            (folder / "deployment.yaml").write_text(compact(doc))
            (folder / "artifact.json").write_text(compact(dict(name=name)))
            cfg["packages"][name] = dict(path=str(folder), manifest="deployment.yaml",
                                          argv=self.t.slot["units"]["server"]["argv"])
        self.t.site = standard.configure(root, cfg, "trial", identities)
        self.t.write()
        self.assertNotIn("official", self.t.site["sources"]["standard-reader"])
        result = store.search(self.db, "agent", dict(view="store", query="reader"))
        self.assertEqual([row["key"] for row in result["items"]], ["delivery/reader"])
        self.assertNotIn(str(root), compact(result))
        self.assertFalse(store.options(self.db, "console", dict(
            intent="store_sync", source_id="delivery"))["items"])
        select = dict(intent="install", item="delivery/reader", environment="local")
        for actor in ("agent", "console"):
            ref = store.options(self.db, actor, select)["items"][0]["ref"]
            plan = store.preview(self.db, actor, dict(ref=ref))
            self.assertEqual(plan["state"], "ready", plan)
            self.assertEqual([s["id"] for s in plan["steps"]], ["indexer", "reader"])
        self.assertFalse(self.db.all("deployment"))
        receipt = store.apply(self.db, "console", dict(plan_ref=plan["plan_ref"], confirm=True))
        for _ in range(8):
            store.tick(self.db)
            drain(self.db)
            result = store.interact(self.db, "console", "get_operation", dict(operation_id=receipt["operation_id"]))
            if result["status"] != "running":
                break
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(result["completion"]["installed"], ["indexer", "reader"])
        self.assertEqual({r["key"] for r in self.db.all("store_installation").values()},
                         {"delivery/reader", "delivery/indexer"})
        ref = store.options(self.db, "agent", select)["items"][0]["ref"]
        self.assertEqual(store.preview(self.db, "agent", dict(ref=ref))["state"], "no_change")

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
