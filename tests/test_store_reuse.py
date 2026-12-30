"""Store reconciliation against visible records, with host status batched in memory."""
import unittest
from unittest.mock import Mock, patch

from manager import adoption, catalog, store, store_install, store_reuse
from manager.options import Catalog
from manager.state import Grant
from manager.store_sources import default
from sdk.contract import Refusal, compact, digest


REPO = "https://github.com/acme/demo"
PATH = "deploy/api/deployment.yaml"


class StoreReuse(unittest.TestCase):
    def setUp(self):
        self.db = Mock(site_id="site")
        self.tables = dict(project={}, deployment={}, release={}, adoption={})
        self.db.all.side_effect = self.tables.__getitem__
        self.db.get.side_effect = lambda kind, name, required=True: self.tables[kind].get(name)
        self.access = dict(actions=["status", "discover", "preflight"], projects=["*"],
                           deployments=["*"], sources=["*"], environments=["lab"],
                           catalog_links=["lab"], resources=["*"])
        self.env = dict(slots={}, catalog_links={}, resources={})
        self.site = dict(grants=dict(user=self.access), sources={}, environments=dict(lab=self.env))
        self.db.site.return_value = self.site
        self.grant = Grant(self.site, "user")
        self.items = store._items(default())
        self.items["front"] = dict(id="front", key="custom/front", name="Front", kind="app", official=False,
                                   source=dict(repository=REPO, manifest=PATH))
        self.state = {}
        status = patch.object(catalog, "official_status", return_value=dict(states=self.state))
        self.probe = status.start()
        self.addCleanup(status.stop)

    def resolve(self, *ids, mode="install", **selections):
        cat = Catalog(self.db, self.site, self.grant)
        return store_reuse.resolve(cat, "lab", [self.items[i] for i in ids], mode, selections)

    def verify(self, step, cache=None):
        store_reuse.verify(self.db, self.site, self.grant, "lab", step, cache=cache)

    def managed(self, name="blue"):
        self.site["sources"]["src"] = dict(project="orders", current="r1", github=True,
                                           upstream=dict(kind="github", repository=REPO))
        self.tables["project"]["orders"] = dict(source="src", manifest=PATH)
        self.env["slots"][name] = dict(project="orders")
        self.tables["release"]["R"] = dict(revision="r1", project="orders", source="src")
        self.tables["deployment"][name] = dict(project="orders", environment="lab", name=name,
                                               deployment=name, state="running", health="healthy", release_id="R")
        return self.tables["deployment"][name]

    def linked(self, key, official, name):
        self.env["catalog_links"][key] = dict(official=official, name=name, container="private-" + key)
        self.state[key] = "running"

    def test_absent_source_evidence_is_never_a_match(self):
        self.assertFalse(store_reuse._same_repo(None, None))
        self.assertFalse(store_reuse.matches({}, {"id": "same"}, None))
        self.managed()
        self.items["front"].pop("source")
        self.assertEqual(self.resolve("front"), {})

    def test_exact_github_and_manifest_not_a_matching_name(self):
        dep = self.managed()
        self.items["front"]["source"]["repository"] = REPO.upper() + ".git"
        step = self.resolve("front")["front"]
        self.assertEqual((step["application"], step["state"]), ("orders", "reuse"))
        self.verify(step)
        self.assertFalse(self.resolve("front", mode="update"))
        self.assertFalse(self.resolve("front", mode="repair"))
        self.items["front"]["source"]["manifest"] = "deploy/other/deployment.yaml"
        self.assertFalse(self.resolve("front"))
        self.env["store_bindings"] = {"custom/front": "src"}
        self.assertEqual(self.resolve("front")["front"]["state"], "reuse")
        dep["health"] = "unhealthy"
        self.assertEqual(self.resolve("front")["front"]["state"], "blocked")
        with self.assertRaisesRegex(Refusal, "store_verification_failed"):
            self.verify(step)
        self.access["sources"] = []
        self.assertFalse(self.resolve("front"))

    def test_images_and_no_official_spoofing(self):
        self.managed()
        self.items["front"]["source"] = dict(image="example/app:1.2")
        src = self.site["sources"]["src"] = dict(project="orders", store_key="custom/front",
                                                  store_image="example/app:1.2", current="r1")
        self.assertEqual(self.resolve("front")["front"]["state"], "reuse")
        src["store_image"] = "example/app:12"
        self.assertFalse(self.resolve("front"))
        del src["store_key"]
        src.update(official="postgres", github=True)
        self.assertFalse(self.resolve("postgres"))
        del src["github"]
        self.assertEqual(self.resolve("postgres")["postgres"]["state"], "reuse")

    def test_third_party_data_adapter_is_scoped_to_its_own_catalog(self):
        self.managed()
        image = self.items["postgres"]["source"]["image"]
        self.site["sources"]["src"] = dict(project="orders", store_key="custom/front",
                                             store_image=image, current="r1", official="postgres")
        self.items["front"]["source"] = dict(image=image)
        rows = self.resolve("postgres", "front")
        self.assertEqual(list(rows), ["front"])
        self.assertEqual(rows["front"]["state"], "reuse")
        self.items["front"]["key"] = "another/front"
        self.assertFalse(self.resolve("front"))

    def observed(self):
        dep = self.managed()
        entry = self.items["ra"]
        repo, pin = entry["source"]["repository"], "sha256:" + "7" * 64
        self.tables["project"]["orders"].update(project="orders", revision=1)
        self.site["sources"]["src"] = dict(project="orders", current="r1",
            upstream=dict(kind="manual", repository=repo),
            revisions=dict(r1=dict(path="/snapshots/orders", digest="a" * 64)),
            provenance={pin: dict(unit="ra", digest=pin, repository=repo)})
        self.env["slots"]["blue"].update(adopt_only=True, units={"ra": dict(observation={})})
        rel = self.tables["release"]["R"]
        rel.update(artifacts={"ra": pin}, digest="a" * 64, manifest=PATH, release_id="R")
        self.tables["adoption"]["blue"] = dict(at=adoption.now(), scope=adoption.scope(self.site, dep, rel),
            units=[dict(name="ra", ready=True, state="match", rollback_verified=False)])
        return dep

    def test_compose_reconciliation_requires_unit_image_and_repo(self):
        dep = self.observed()
        pin = self.tables["release"]["R"]["artifacts"]["ra"]
        self.assertEqual(self.resolve("ra")["ra"]["state"], "reuse")
        self.assertEqual(self.resolve("ra", mode="update")["ra"]["state"], "blocked")
        self.tables["release"]["R"]["artifacts"]["ra"] = "sha256:" + "8" * 64
        self.assertFalse(self.resolve("ra"))
        self.tables["release"]["R"]["artifacts"]["ra"] = pin
        dep["health"] = "unhealthy"
        self.assertEqual(self.resolve("ra")["ra"]["state"], "blocked")
        self.linked("live", "ra", "RA")
        row = self.resolve("ra")["ra"]
        self.assertEqual((row["state"], row["_reuse"]["kind"]), ("reuse", "link"))
        self.assertIn("记录", row["hint"])
        self.assertNotIn("deployment", row)
        self.db.put.assert_not_called()

    def test_live_identity_must_remain_verified_even_with_healthy_registration(self):
        dep = self.observed()
        receipt = self.tables["adoption"]["blue"]
        row = self.resolve("ra")["ra"]
        self.assertEqual(row["deployment"], "blue")
        self.verify(row)
        for change in (dict(at=adoption.now() - adoption.MAX_AGE_MS - 1), dict(scope="other"),
                       dict(units=[dict(receipt["units"][0], state="drift")]),
                       dict(units=[dict(receipt["units"][0], state="unknown")])):
            with self.subTest(change=change), patch.dict(receipt, change):
                self.assertEqual(self.resolve("ra")["ra"]["code"], "deployment_review_required")
                with self.assertRaisesRegex(Refusal, "store_verification_failed"):
                    self.verify(row)
        with patch.dict(self.site["sources"]["src"]["revisions"]["r1"], digest="b" * 64):
            self.assertEqual(self.resolve("ra")["ra"]["state"], "blocked")
        self.tables["adoption"].clear()
        self.assertEqual(self.resolve("ra")["ra"]["state"], "blocked")
        self.linked("verified", "ra", "Independent")
        fallback = self.resolve("ra")["ra"]
        self.assertEqual(fallback["_reuse"]["kind"], "link")
        self.assertIn("记录", fallback["hint"])
        self.assertNotIn("deployment", fallback)
        self.assertEqual(dep["health"], "healthy")
        self.db.put.assert_not_called()

    def test_resource_alias_cannot_bypass_a_provider_identity_mismatch(self):
        self.observed()
        self.env["resources"]["cache"] = dict(capabilities=["redis"], deployment="blue")
        self.env["slots"]["blue"]["provides"] = dict(database=dict(capabilities=["postgres"]))
        self.tables["adoption"]["blue"]["scope"] = "prior"
        steps = self.resolve("redis", "postgres")
        for key in ("redis", "postgres"):
            self.assertEqual(steps[key]["code"], "deployment_review_required")

    def test_linked_services_are_not_managed_or_rebound(self):
        self.linked("control", "postgres", "管理库")
        self.linked("main", "postgres", "业务库")
        self.linked("cache", "redis", "缓存")
        rows = self.resolve("postgres", "redis")
        self.probe.assert_called_once()
        self.assertTrue(all(r["state"] == "reuse" for r in rows.values()))
        self.assertNotIn("private-", compact(list(rows.values())))
        self.assertNotIn("deployment", rows["postgres"])
        self.assertNotIn("assembly", rows["postgres"])
        self.assertEqual(self.resolve("postgres", mode="update")["postgres"]["state"], "blocked")
        self.probe.reset_mock()
        cache = {}
        for step in rows.values():
            self.verify(step, cache)
        self.probe.assert_called_once()
        options = {r["name"]: r["ref"] for r in rows["postgres"]["candidates"]}
        selected = self.resolve("postgres", postgres=options["业务库"])["postgres"]
        self.assertEqual(selected["selected"], options["业务库"])
        self.state["control"] = "stopped"
        self.verify(selected)
        with self.assertRaisesRegex(Refusal, "store_verification_failed"):
            self.verify(rows["postgres"])
        self.env["catalog_links"]["main"]["container"] = "replacement"
        with self.assertRaisesRegex(Refusal, "store_verification_failed"):
            self.verify(selected)
        self.assertEqual(self.resolve("postgres", postgres=options["业务库"])["postgres"]["code"], "stale_option")

    def test_revocation_and_unreachable_links_do_not_fall_through(self):
        self.linked("ops", "oic", "Ops")
        row = self.resolve("oic")["oic"]
        self.state.clear()
        self.assertEqual(self.resolve("oic")["oic"]["code"], "deployment_review_required")
        self.probe.reset_mock()
        self.access["catalog_links"] = []
        self.assertFalse(self.resolve("oic"))
        with self.assertRaisesRegex(Refusal, "store_verification_failed"):
            self.verify(row)
        self.probe.assert_not_called()

    def test_shared_resources_are_scoped_to_healthy_visible_providers(self):
        resource = dict(capabilities=["redis"], health="healthy", private="private value")
        self.env["resources"]["cache"] = resource
        row = self.resolve("redis")["redis"]
        self.assertEqual((row["state"], row["_reuse"]["kind"]), ("reuse", "resource"))
        self.assertNotIn("private value", compact(row))
        self.access["resources"] = []
        self.assertFalse(self.resolve("redis"))
        with self.assertRaisesRegex(Refusal, "store_verification_failed"):
            self.verify(row)
        self.access["resources"] = ["*"]
        self.assertFalse(self.resolve("front"))
        resource.update(store_key="custom/front", deployment="blue")
        self.assertFalse(self.resolve("front"))
        dep = self.managed()
        self.env["slots"]["blue"]["provides"] = dict(database=dict(capabilities=["postgres"]))
        self.assertEqual(self.resolve("postgres")["postgres"]["state"], "reuse")
        dep["state"] = "stopped"
        self.assertEqual(self.resolve("postgres")["postgres"]["state"], "blocked")
        self.access["deployments"] = []
        self.assertFalse(self.resolve("front", "postgres"))

    def test_multiple_managed_deployments_need_an_explicit_choice(self):
        self.managed()
        self.managed("green")
        step = self.resolve("front")["front"]
        self.assertEqual(step["code"], "select_existing_service")
        candidate = step["candidates"][0]
        row = self.resolve("front", front=candidate["ref"])["front"]
        self.assertEqual(row["state"], "reuse")
        self.verify(row)
        self.tables["deployment"][row["deployment"]]["state"] = "removed"
        with self.assertRaisesRegex(Refusal, "store_verification_failed"):
            self.verify(row)

    def _observed_link(self):
        dep = self.observed()
        self.linked("db", "postgres", "Data")
        target = digest("private-db")
        instance = digest("x" * 64)
        self.tables["adoption"]["blue"]["container"] = dict(target=target, instance=instance)
        self.instances = {target: instance}
        def probe(*args, instances):
            instances.update(self.instances)
            return dict(states=self.state)
        self.probe.side_effect = probe
        return dep

    def test_same_instance_has_one_deployment_identity_not_two_candidates(self):
        self._observed_link()
        self.env["catalog_links"]["alias"] = dict(self.env["catalog_links"]["db"])
        self.state["alias"] = "running"
        step = self.resolve("postgres")["postgres"]
        self.assertEqual((step["state"], step["deployment"], step["_reuse"]["kind"]),
                         ("reuse", "blue", "deployment"))
        self.assertNotIn("candidates", step)
        public, = store._steps([step])
        self.assertEqual(public["management"], "observe")
        self.assertIn("仅可观测", public["hint"])
        self.assertNotIn("private-db", compact(step))
        self.assertNotIn(digest("private-db"), compact(step))
        self.assertEqual(self.resolve("postgres", mode="update")["postgres"]["state"], "blocked")
        self.assertEqual(self.resolve("postgres", mode="repair")["postgres"]["state"], "blocked")
        self.verify(step)
        self.instances[digest("private-db")] = digest("replacement")
        self.assertEqual(self.resolve("postgres")["postgres"]["state"], "blocked")
        with self.assertRaisesRegex(Refusal, "store_verification_failed"):
            self.verify(step)
        self.db.put.assert_not_called()

    def test_stale_or_changed_receipt_cannot_be_reused_as_external_link(self):
        dep = self._observed_link()
        step = self.resolve("postgres")["postgres"]
        receipt = self.tables["adoption"]["blue"]
        for patch_items in [dict(at=0), dict(scope="changed"),
                            dict(units=[dict(state="drift", ready=False, rollback_verified=False)])]:
            with patch.dict(receipt, patch_items):
                self.assertEqual(self.resolve("postgres")["postgres"]["state"], "blocked")
                with self.assertRaisesRegex(Refusal, "store_verification_failed"):
                    self.verify(step)
        dep["health"] = "unhealthy"
        self.assertEqual(self.resolve("postgres")["postgres"]["state"], "blocked")
        self.linked("other", "postgres", "Other")
        self.assertEqual(self.resolve("postgres")["postgres"]["_reuse"]["kind"], "link")

    def test_observed_link_respects_visibility_and_official_scope(self):
        self._observed_link()
        self.assertFalse(self.resolve("front"))
        self.access["catalog_links"] = []
        self.assertFalse(self.resolve("postgres"))
        self.probe.assert_not_called()
        self.access["catalog_links"] = ["lab"]
        self.access["sources"] = []
        self.assertNotIn("deployment", self.resolve("postgres")["postgres"])
        self.access["sources"] = ["*"]
        self.site["sources"]["src"]["store_key"] = "another/db"
        self.assertEqual(self.resolve("postgres")["postgres"]["state"], "blocked")

    def test_existing_environment_neither_registers_nor_publishes_from_preview(self):
        root = self.items["loom-minimal"]
        for item in root["members"]:
            self.linked(item, item, "Service " + item)
        self.linked("ops", "oic", "Operations")
        self.linked("admin", "postgres", "Management")
        result = store_install.preview(self.db, "user", root, self.items, "lab")
        self.assertEqual(result["state"], "no_change")
        self.assertTrue(all(step["state"] == "reuse" for step in result["steps"]))
        self.assertEqual(self.probe.call_count, 1)
        data = store._steps(result["steps"])
        self.assertNotIn("_reuse", compact(data))
        self.assertNotIn("private-", compact(data))
        self.assertEqual(sum("candidates" in step for step in data), 2)
        self.db.put.assert_not_called()

    def test_losing_a_reused_instance_prevents_the_next_install(self):
        self.linked("agent", "ra", "Agent")
        step = self.resolve("ra")["ra"]
        self.state["agent"] = "failed"
        steps = [step, dict(kind="app", id="notes", state="install")]
        with patch.object(store_install, "_publish") as publish:
            outcome = store_install.advance(self.db, "user", "lab", None, steps, "op")
        self.assertEqual(outcome["code"], "store_verification_failed")
        publish.assert_not_called()
