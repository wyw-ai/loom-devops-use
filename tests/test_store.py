"""Store actions against the shared PostgreSQL fixture, with offline GitHub snapshots."""
import copy
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from executor.jobs import drain
from manager import interaction, store, store_sources as repos
from sdk.contract import Refusal, compact
from tests import test_management as fixture


URL = "https://github.com/example/tools"
OTHER = "https://github.com/example/other"


def catalog(sid="private", key="sample"):
    item = dict(id=key, name="Shared app", kind="app", category="Test", platforms=["linux"],
                description="Store fixture", version="1.0.0", source=dict(image="example/sample:1"))
    return dict(version=1, id=sid, name="Toolbox", items=[item])


class TestStore(unittest.TestCase):
    def setUp(self):
        t = self.t = fixture.Trial()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.db = t.db
        self.grant = t.site["grants"]["operator"]
        self.grant["actions"].append("manage_store")
        t.site["environments"]["team"]["store_bindings"] = {"private/sample": "source"}
        t.write()
        self.remote = {URL: catalog(), OTHER: catalog("other")}
        self.private = {URL}
        self.commit = "a" * 40
        mock = patch.object(repos.github, "fetch", side_effect=self.checkout)
        self.fetch = mock.start()
        self.addCleanup(mock.stop)

    def checkout(self, url, root, *, revision, branch, actor, scope, provenance):
        self.assertEqual(actor, "operator")
        content = self.remote[url]
        root.mkdir()
        if content is not None:
            raw = content if isinstance(content, bytes) else compact(content).encode()
            (root / "catalog.json").write_bytes(raw)
        provenance["private"] = url in self.private
        return revision or self.commit

    def ask(self, action, actor="operator", **args):
        return interaction.interact(self.db, actor, action, args)

    def inspect(self, **args):
        return self.ask("inspect", view="store", **args)

    def choice(self, intent, **args):
        items = self.ask("options", intent=intent, **args)["items"]
        self.assertEqual(len(items), 1, items)
        return items[0]["ref"]

    def plan(self, intent, sid=None, **changes):
        ref = self.choice(intent, **({"source_id": sid} if sid else {}))
        plan = self.ask("preview", ref=ref, changes=changes)
        self.assertEqual(plan["state"], "ready", plan)
        self.assertEqual(plan["approval"], "approved")
        return plan["plan_ref"]

    def apply(self, ref, actor="operator"):
        return self.ask("apply", actor, plan_ref=ref, confirm=True)

    def change(self, *args, **kwargs):
        result = self.apply(self.plan(*args, **kwargs))
        self.assertEqual(result["status"], "succeeded", result)
        return result["source"]

    def finish(self, ref):
        for _ in range(5):
            store.tick(self.db)
            drain(self.db)
            result = self.ask("get_operation", plan_ref=ref)
            if result["status"] not in ("queued", "running"):
                return result
        self.fail(result)

    def test_inspect_paging_scope_and_offline_catalog(self):
        page = self.inspect(limit=3)
        self.assertEqual(len(page["items"]), 3)
        self.assertEqual(page["items"][0]["kind"], "suite")
        self.assertIn("toolkit", {item["kind"] for item in self.inspect()["items"]})
        self.assertIn("同一环境", page["hint"])
        choices = self.ask("options", intent="install", limit=3)
        self.assertEqual([i["item"] for i in choices["items"]], [i["key"] for i in page["items"]])
        self.assertEqual(page["environments"], ["team"])
        self.assertEqual(page["sources"][0]["url"], repos.OFFICIAL)
        self.assertNotIn("items", page["sources"][0])
        first = page["cursor"]
        entries = list(page["items"])
        while page.get("cursor"):
            page = self.inspect(limit=4, cursor=page["cursor"])
            entries.extend(page["items"])
        self.assertEqual(len({i["key"] for i in entries}), page["count"])
        self.assertEqual(entries, self.inspect(limit=50)["items"])
        self.assertEqual(sum(i["kind"] == "app" for i in entries), 13)
        full = next(i for i in entries if i["key"] == "loom/loom-full")
        self.assertEqual(full["members"], ["postgres", "redis", "ois", "oic", "registry", "ra", "chat", "devops"])
        self.assertEqual({i["kind"] for i in entries}, {"app", "toolkit", "suite"})
        self.assertEqual(self.inspect(query="LOOM/WINDOWS-BUILDER")["items"][0]["kind"], "toolkit")
        for args in (dict(actor="readonly"), dict(query="windows")):
            with self.assertRaisesRegex(Refusal, "stale_cursor"):
                self.inspect(cursor=first, **args)
        for limit in (0, 51, True):
            with self.assertRaisesRegex(Refusal, "invalid_paging"):
                self.inspect(limit=limit)
        with self.assertRaisesRegex(Refusal, "denied"):
            self.inspect(environment="other")
        self.fetch.assert_not_called()
        self.change("store_add", url=URL)
        with self.assertRaisesRegex(Refusal, "stale_cursor"):
            self.inspect(cursor=first)

    def test_large_catalog_has_matching_pages_of_choices(self):
        sample, = self.remote[URL]["items"]
        self.remote[URL]["items"] = [dict(sample, id=f"sample-{n}") for n in range(57)]
        self.change("store_add", url=URL)
        params = dict(limit=50, query="shared APP", environment="team")
        page = self.inspect(**params)
        choices = self.ask("options", intent="install", **params)
        self.assertEqual(len(page["items"]), 50)
        self.assertEqual(page["count"], 57)
        tail = self.inspect(**params, cursor=page["cursor"])
        rest = self.ask("options", intent="install", **params, cursor=choices["cursor"])
        self.assertNotIn("cursor", tail)
        self.assertNotIn("cursor", rest)
        results = choices["items"] + rest["items"]
        self.assertEqual([r["item"] for r in results], [r["key"] for r in page["items"] + tail["items"]])
        self.assertEqual(len({c["ref"] for c in results}), 57)

    def test_standard_oi_keeps_runtime_records_separate_from_included_features(self):
        self.t.site["standard_oi"] = dict(version=1, environment="team")
        self.t.write()
        self.change("store_add", url=URL)
        self.change("store_add", url=OTHER)

        def components(actor="operator"):
            data = self.inspect(actor=actor, limit=1)
            self.assertIn("唯一已授权提供方", data["hint"])
            seed = data["standard_oi"]
            self.assertEqual({c["id"] for c in seed["included"]},
                             {"workspace", "code-mode", "executor", "loom-devops"})
            self.assertTrue(all("state" not in c for c in seed["included"]))
            return {c["item"]: c["state"] for c in seed["components"]}

        self.assertEqual(components()["private/sample"], "unknown")
        self.assertNotIn("private/sample", components("readonly"))
        self.assertNotIn("loom/redis", components())
        self.assertFalse(self.db.all("deployment"))
        choice = self.choice("install", environment="team", item="private/sample")
        plan = self.ask("preview", ref=choice)["plan_ref"]
        self.apply(plan)
        self.assertEqual(self.finish(plan)["status"], "succeeded")
        self.assertEqual(components()["private/sample"], "running")
        self.assertNotIn("private/sample", components("readonly"))
        self.assertNotIn("other/sample", components())
        with self.db.atomic():
            key, deployment = next(iter(self.db.all("deployment").items()))
            self.db.put("deployment", key, dict(deployment, health="unhealthy"))
        self.assertEqual(components()["private/sample"], "review")
        self.change("store_disable", "private")
        self.assertNotIn("private/sample", components())

    def test_standard_agent_sees_enabled_subscriptions_without_composing_suites(self):
        from host import standard
        with tempfile.TemporaryDirectory() as home:
            site = standard.configure(Path(home), {}, "trial", {})
        agent = dict(site["grants"]["agent"], environments=["team"])
        self.t.site["grants"]["agent"] = agent
        self.t.write()
        def listing():
            return {row["key"]: row for row in self.inspect(actor="agent", limit=50)["items"]}
        initial = listing()
        self.assertFalse(any(i["source_id"] != "loom" for i in initial.values()))
        self.remote[URL]["items"].append(dict(id="loom-full", name="Another suite", kind="suite", category="Test",
                                               platforms=["linux"], description="Separate", version="1", members=["sample"]))
        self.change("store_add", url=URL)
        latest = listing()
        self.assertEqual(set(latest) - initial.keys(), {"private/sample", "private/loom-full"})
        self.assertEqual(latest["loom/loom-full"], initial["loom/loom-full"])
        self.assertEqual(latest["private/loom-full"]["members"], ["sample"])
        self.assertFalse(self.inspect(actor="agent")["can_manage"])
        self.assertEqual(len(self.ask("options", "agent", intent="install", item="loom-full")["items"]), 2)
        self.change("store_disable", "private")
        self.assertEqual(listing(), initial)
        self.assertEqual([s["id"] for s in self.inspect(actor="agent")["sources"]], ["loom"])
        self.change("store_enable", "private")
        self.assertEqual(listing(), latest)
        self.change("store_remove", "private")
        self.assertEqual(listing(), initial)
        self.assertFalse(self.db.all("deployment"))

    def test_private_visibility_and_same_name_choices(self):
        self.change("store_add", url=URL)
        self.change("store_add", url=OTHER)
        visible = self.inspect(actor="readonly", query="Shared app")
        self.assertFalse(visible["can_manage"])
        self.assertNotIn(URL, compact(visible))
        self.assertEqual([i["key"] for i in visible["items"]], ["other/sample"])
        args = dict(intent="install", environment="team")
        self.assertFalse(self.ask("options", "readonly", item="private/sample", **args)["items"])
        self.t.site["grants"]["readonly"]["store_sources"] = ["private"]
        self.t.write()
        keys = {"other/sample", "private/sample"}
        self.assertEqual({i["key"] for i in self.inspect(actor="readonly", query="Shared app")["items"]}, keys)
        choices = self.ask("options", "readonly", item="sample", **args)["items"]
        self.assertEqual({c["item"] for c in choices}, keys)
        self.assertEqual(len({c["ref"] for c in choices}), 2)
        for key, expected in (("private/sample", "ready"), ("other/sample", "blocked")):
            result = self.ask("preview", ref=self.choice(item=key, **args))
            self.assertEqual(result["state"], expected, result)
        self.assertFalse(self.db.all("deployment"))

    def test_management_requires_approval_and_rechecks_actor(self):
        with self.assertRaisesRegex(Refusal, "denied"):
            self.ask("options", "readonly", intent="store_add")
        choice = self.choice("store_add")
        with self.assertRaisesRegex(Refusal, "denied"):
            self.ask("preview", "readonly", ref=choice, changes=dict(url=URL))
        self.fetch.assert_not_called()
        ref = self.plan("store_add", url=URL)
        with self.assertRaisesRegex(Refusal, "denied"):
            self.apply(ref, "@local")
        self.grant["approvals"] = ["save_project"]
        self.t.write()
        self.assertFalse(self.inspect()["can_manage"])
        with self.assertRaisesRegex(Refusal, "denied"):
            self.apply(ref)
        with self.assertRaisesRegex(Refusal, "denied"):
            self.ask("options", intent="store_add")
        self.assertFalse(self.db.all("store_source"))
        self.grant["approvals"] = ["manage_store"]
        self.t.write()
        receipt = self.apply(ref)
        self.assertNotIn("items", receipt["source"])
        self.assertNotIn(str(self.t.root), compact(receipt))
        self.assertEqual(self.ask("history", view="store")["items"], [receipt])
        self.assertEqual(self.ask("history", "@local", view="store")["items"], [])
        with self.assertRaisesRegex(Refusal, "denied"):
            self.ask("get_operation", "@local", operation_id=receipt["operation_id"])

    def test_sync_pin_disable_remove_and_restore(self):
        project = self.db.all("project")
        data = self.t.data / "file"
        pin = "b" * 40
        source = self.change("store_add", url=URL + ".git", revision=pin)
        self.assertEqual(source["url"], URL)
        self.assertEqual(source["commit"], pin)
        self.assertTrue(source["private"])
        self.assertEqual(self.fetch.call_args.kwargs["revision"], pin)
        self.assertFalse(self.change("store_disable", "private")["enabled"])
        self.assertFalse(self.inspect(query="private/sample")["items"])
        self.assertFalse(self.ask("options", intent="install", item="private/sample")["items"])
        self.remote[URL]["items"][0]["version"] = "2.0.0"
        synced = self.change("store_sync", "private", revision="stable")
        self.assertFalse(synced["enabled"])
        self.assertNotEqual(synced["fingerprint"], source["fingerprint"])
        self.change("store_sync", "private")
        self.assertEqual(self.fetch.call_args.kwargs["branch"], "stable")
        self.change("store_sync", "private", revision="")
        self.assertEqual(self.fetch.call_args.kwargs["branch"], "HEAD")
        self.change("store_enable", "private")
        self.assertEqual(self.inspect(query="private/sample")["items"][0]["version"], "2.0.0")
        self.change("store_remove", "private")
        self.assertNotIn(URL, compact(self.inspect()))
        self.change("store_add", url=URL)
        self.assertEqual(self.db.all("project"), project)
        self.assertFalse(self.db.all("deployment"))
        self.assertEqual(data.read_text(), "kept")

    def test_catalog_identity_stays_bound_to_its_repository(self):
        self.change("store_add", url=URL)
        self.remote[OTHER] = catalog("private")
        duplicate = self.ask("preview", ref=self.choice("store_add"), changes=dict(url=URL + ".git"))
        self.assertEqual(duplicate["code"], "catalog_already_subscribed")
        for removed in (False, True):
            with self.subTest(removed=removed):
                if removed:
                    self.change("store_remove", "private")
                result = self.ask("preview", ref=self.choice("store_add"), changes=dict(url=OTHER))
                self.assertEqual(result["state"], "blocked", result)
                self.assertEqual(result["code"], "catalog_identity_conflict")

    def test_invalid_sync_keeps_last_snapshot(self):
        self.change("store_add", url=URL)
        before = self.db.all("store_source")
        choice = self.choice("store_sync", source_id="private")
        for broken in (None, b"{", b"\xff", b'{"id":"a","id":"b"}', {}, catalog("different")):
            with self.subTest(payload=broken):
                self.remote[URL] = broken
                result = self.ask("preview", ref=choice)
                self.assertEqual(result["state"], "blocked", result)
                self.assertNotIn("plan_ref", result)
                self.assertTrue(result["hint"])
                self.assertEqual(self.db.all("store_source"), before)
        self.assertEqual(self.inspect(query="private/sample")["count"], 1)

    def test_confirmation_expiry_and_replay(self):
        choice = self.choice("store_add")
        for changes in (dict(url="https://example.org/tools"), dict(url=URL, official=True)):
            self.assertEqual(self.ask("preview", ref=choice, changes=changes)["state"], "blocked")
        self.fetch.assert_not_called()
        ref = self.plan("store_add", url=URL)
        with self.assertRaisesRegex(Refusal, "confirmation_required"):
            self.ask("apply", plan_ref=ref, confirm=1)
        with self.assertRaisesRegex(Refusal, "invalid_fields"):
            self.ask("apply", plan_ref=ref, confirm=True, changes=dict(url=OTHER))
        with patch.object(store, "now", return_value=store.now() + store.TTL + 1):
            self.assertEqual(self.ask("preview", ref=choice, changes=dict(url=URL))["code"], "stale_option")
            with self.assertRaisesRegex(Refusal, "plan_expired"):
                self.apply(ref)
        self.assertNotIn(URL, compact(self.inspect()))
        self.remote[URL]["items"][0]["version"] = "new"
        receipt = self.apply(ref)
        with patch.object(store, "now", return_value=store.now() + store.TTL + 1):
            self.assertEqual(self.apply(ref), receipt)
            self.assertEqual(self.ask("get_operation", plan_ref=ref), receipt)
        self.assertEqual(len(self.db.all("store_op")), 1)
        self.fetch.assert_called_once()
        self.assertEqual(self.inspect(query="private/sample")["items"][0]["version"], "1.0.0")

    def test_concurrent_confirmation_once_and_disabled_source_stops_queue(self):
        self.change("store_add", url=URL)
        ref = self.choice("install", environment="team", item="private/sample")
        plan = self.ask("preview", ref=ref)["plan_ref"]

        def submit(db):
            return interaction.interact(db, "operator", "apply", dict(plan_ref=plan, confirm=True))

        with closing(self.db.reopen()) as peer, ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.map(submit, (self.db, peer))
        self.assertEqual(first["operation_id"], second["operation_id"])
        self.assertEqual(self.ask("history", view="store", environment="team")["items"], [first])
        self.change("store_disable", "private")
        result = self.finish(plan)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["code"], "catalog_disabled")
        self.assertFalse(self.db.all("deployment"))
        self.assertFalse(self.db.all("store_installation"))

    def test_partial_suite_records_only_successful_members_after_worker_handoff(self):
        sample, = self.remote[URL]["items"]
        bundle = {k: v for k, v in sample.items() if k != "source"}
        bundle.update(id="stack", kind="suite", version="2", members=["sample", "unbound"])
        self.remote[URL]["items"].extend((dict(sample, id="unbound"), bundle))
        self.change("store_add", url=URL)
        choice = self.choice("install", environment="team", item="private/stack")
        blocked = self.ask("preview", ref=choice)
        self.assertEqual(blocked["state"], "blocked")
        self.assertNotIn("plan_ref", blocked)
        plan = self.ask("preview", ref=choice, changes=dict(allow_partial=True))
        self.assertEqual([s["id"] for s in plan["steps"] if s["action"] == "skipped"], ["unbound"])
        accepted = self.apply(plan["plan_ref"])
        with closing(self.db.reopen()) as worker:
            store.tick(worker)
        self.assertEqual(self.ask("get_operation", operation_id=accepted["operation_id"])["status"], "running")
        result = self.finish(plan["plan_ref"])
        self.assertTrue(result["partial"])
        self.assertEqual(result["status"], "succeeded")
        members = {row["id"]: row["installed"] for row in self.inspect(query="private/")["items"]}
        self.assertEqual(members["stack"][0]["status"], "partial")
        self.assertFalse(members["unbound"])
        installed, = members["sample"]
        self.assertEqual(installed["status"], "succeeded")
        self.assertEqual(installed["version"], sample["version"])
        self.assertEqual(installed["via"], "private/stack")
        self.assertEqual(installed["operation_id"], result["operation_id"])

    def test_changed_snapshot_requires_repreview_and_install_records_survive_removal(self):
        self.change("store_add", url=URL)
        args = dict(intent="install", item="private/sample", environment="team")
        choice = self.choice(**args)
        original = self.ask("preview", ref=choice)
        self.commit = "b" * 40
        self.change("store_sync", "private")
        self.assertEqual(self.ask("preview", ref=choice)["code"], "stale_option")
        with self.assertRaisesRegex(Refusal, "stale_option"):
            self.apply(original["plan_ref"])
        choice = self.choice(**args)
        for changes in (dict(item="loom/chat"), dict(environment="other"), dict(allow_partial=True)):
            self.assertEqual(self.ask("preview", ref=choice, changes=changes)["state"], "blocked")
        first = self.ask("preview", ref=choice)["plan_ref"]
        second = self.ask("preview", ref=choice)["plan_ref"]
        receipt = self.apply(first)
        self.assertEqual(self.apply(first), receipt)
        self.assertEqual(receipt["status"], "queued")
        self.assertIn("同一环境", receipt["hint"])
        with self.assertRaisesRegex(Refusal, "store_target_busy"):
            self.apply(second)
        result = self.finish(first)
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(self.ask("history", view="store", environment="team")["items"], [result])
        self.assertEqual(self.ask("diagnose", operation_id=receipt["operation_id"]), result)
        installed, = self.inspect(query="private/sample")["items"][0]["installed"]
        self.assertEqual(installed["commit"], self.commit)
        self.assertEqual(installed["operation_id"], result["operation_id"])
        deployed = self.db.all("deployment")
        self.assertTrue(deployed)
        self.change("store_remove", "private")
        self.assertEqual(self.db.all("deployment"), deployed)
        self.assertEqual(list(self.db.all("store_installation").values()), [installed])
        self.assertEqual(self.ask("get_operation", plan_ref=first), result)
        self.assertEqual((self.t.data / "file").read_text(), "kept")


class TestCatalog(unittest.TestCase):
    def test_reject_malformed_catalogs_and_unsafe_fields(self):
        sample = catalog()
        item, = sample["items"]
        variants = [
            dict(sample, version=True), dict(sample, id="loom"), dict(sample, items=[]),
            dict(sample, items=[item, copy.deepcopy(item)]),
        ]
        for fields in (
            dict(kind="unknown"), dict(name=""), dict(platforms=[]), dict(argv=["command"]),
            dict(source=dict(official="sample", image="app:1")),
            dict(source=dict(repository=URL, manifest="../app.json")),
            dict(source=dict(repository=URL, image="app:1")),
        ):
            variants.append(dict(sample, items=[dict(item, **fields)]))
        group = {k: v for k, v in item.items() if k != "source"}
        for members in ([], ["sample"], ["missing"], ["loom/ra"]):
            variants.append(dict(sample, items=[dict(group, kind="suite", members=members)]))
        for doc in variants:
            with self.subTest(doc=doc), self.assertRaises(Refusal):
                repos.validate(doc, URL)
        with self.assertRaisesRegex(Refusal, "catalog_identity_conflict"):
            repos.validate(sample, repos.OFFICIAL)

    def test_catalog_size_limit(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "catalog.json"
            path.write_bytes(b" " * (repos.MAX_BYTES + 1))
            with self.assertRaisesRegex(Refusal, "catalog_file_required"):
                repos.read(path, URL)
