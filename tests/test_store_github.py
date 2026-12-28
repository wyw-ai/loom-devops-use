"""Exercise the real PostgreSQL journal and planner with fixture GitHub and Docker."""
import unittest

from executor.jobs import drain
from manager import intake, interaction, store, store_github, store_sources
from manager.options import Catalog
from manager.state import Grant
from sdk.contract import Refusal, compact, loads
from tests import test_intake


class StoreGithub(unittest.TestCase):
    def setUp(self):
        self.fixture = t = test_intake.Intake()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.db = t.db
        self.entry = dict(id="catalog-alias", source=dict(repository=t.item["repository"]))

    def plan(self, *, env="team", manifest=None, context=None, entry=None):
        site = self.db.site()
        catalog = Catalog(self.db, site, Grant(site, "operator"))
        entry = entry or self.entry
        if manifest:
            entry = dict(entry, source=dict(entry["source"], manifest=manifest))
        step = dict(id=entry["id"])
        store_github.plan(catalog, env, entry, step, context if context is not None else {})
        self.assertEqual(step["state"], "install")
        return loads(compact(step))

    def publish(self, step, env="team"):
        with self.db.atomic():
            op = store_github.submit(self.db, "operator", env, step, "test")
        drain(self.db)
        self.assertEqual(self.db.get("operation", op)["status"], "succeeded")

    def roundtrip(self, items):
        def ask(action, **args):
            return interaction.interact(self.db, "operator", action, args)

        def preview():
            choice, = ask("options", intent="install", environment="team", item="other/pair")["items"]
            return ask("preview", ref=choice["ref"])

        common = dict(category="Tools", platforms=["linux"], version="1", description="Test")
        entries = [dict(common, id=name, name=name, kind="app", source=source)
                   for name, source in items.items()]
        entries.append(dict(common, id="pair", name="Pair", kind="suite", members=list(items)))
        url = "https://github.com/example/tools"
        data = store_sources.validate(dict(version=1, id="other", name="Other", items=entries), url)
        self.db.put("store_source", "other", store_sources.snapshot(data, url, "a" * 40))
        first = preview()
        self.assertEqual(first["state"], "ready", first)
        self.assertNotIn("_github", compact(first))
        self.assertNotIn(str(self.db.path), compact(first))
        self.assertFalse(self.db.all("deployment"))
        self.assertFalse(self.db.all("catalog"))
        submitted = ask("apply", plan_ref=first["plan_ref"], confirm=True)
        self.assertEqual(submitted["status"], "queued")
        for _ in range(8):
            store.tick(self.db)
            drain(self.db)
            result = ask("get_operation", operation_id=submitted["operation_id"])
            if result["status"] not in ("queued", "running"):
                break
        self.assertEqual(result["status"], "succeeded", result)
        self.assertEqual(len(self.db.all("deployment")), len(items))
        self.assertEqual(preview()["state"], "no_change")
        self.assertEqual(self.fixture.fetch.call_count, sum("repository" in s for s in items.values()))

    def test_store_launches_and_recognizes_inferred_application(self):
        self.roundtrip({"site-alias": self.entry["source"]})

    def test_store_launches_multiple_applications_from_one_repository(self):
        self.fixture.monorepo()
        self.roundtrip({name + "-alias": dict(self.entry["source"], manifest=f"deploy/{name}/deployment.yaml")
                        for name in ("shop", "jobs")})

    def test_new_image_placement_is_visible_to_github_and_executor(self):
        t = self.fixture
        t.grant.update(projects=["*"], sources=["*"])
        t.fixture.trial.write()
        pin = "sha256:" + "a" * 64
        owner = {}

        def docker(*args, **kwargs):
            self.assertFalse(self.db.in_transaction)
            if args[:2] == ("image", "inspect"):
                return pin + (' {"8080/tcp":{}}' if "ExposedPorts" in args[-2] else "")
            if args[:2] == ("network", "ls"):
                return ""
            if args[:2] == ("network", "create"):
                owner[args[-1]] = args[-2].split("=")[1]
                return args[-1]
            if args[:2] == ("network", "inspect"):
                return "true bridge " + owner[args[-1]]
            self.fail(args)

        t.fixture.mock("providers.runtime.docker", side_effect=docker)
        t.build.side_effect = lambda site, release: {
            name: pin for name in release["spec"]["document"]["artifacts"]}
        self.roundtrip({"image": dict(image="example/widget:1"), "web": self.entry["source"]})

    def test_store_ambiguous_monorepo_uses_commit_bound_choices(self):
        self.fixture.monorepo()
        entry = dict(self.entry, kind="app", name="Alias", version="1", category="Web",
                     platforms=["linux"], description="Test")
        url = "https://github.com/example/tools"
        data = store_sources.validate(dict(version=1, id="other", name="Other", items=[entry]), url)
        self.db.put("store_source", "other", store_sources.snapshot(data, url, "a" * 40))
        choice, = interaction.interact(self.db, "operator", "options", dict(
            intent="install", environment="team", item="other/catalog-alias"))["items"]

        def preview(selected=None):
            selections = {"catalog-alias": selected} if selected else {}
            return interaction.interact(self.db, "operator", "preview",
                                        dict(ref=choice["ref"], changes=dict(selections=selections)))

        blocked = preview()
        self.assertEqual(blocked["code"], "application_selection_required")
        rows = blocked["steps"][0]["candidates"]
        self.assertEqual(len(rows), 2)
        selected = next(r["ref"] for r in rows if "deploy/jobs/" in r["name"])
        chosen = preview(selected)
        self.assertEqual(chosen["state"], "ready", chosen)
        self.assertEqual(chosen["steps"][0]["application"], "jobs")
        self.assertEqual(chosen["steps"][0]["selected"], selected)
        self.fixture.commit = "9" * 40
        self.assertEqual(preview(selected)["code"], "stale_option")
        self.assertFalse(self.db.all("catalog"))

    def test_from_empty_pool_to_registered_source_in_another_environment(self):
        t = self.fixture
        step = self.plan()
        self.assertEqual(step["revision"], t.commit)
        self.assertIsNone(self.db.get("catalog", "github", False))
        self.assertEqual(self.db.all("deployment"), {})
        t.commit = "2" * 40
        self.publish(step)
        self.assertEqual(self.db.get("deployment", step["deployment"])["version"], "1" * 40)
        intake.configure(self.db, "operator", t.env)
        another = self.plan(env="staging")
        self.assertEqual(step["revision"], another["revision"])
        self.assertEqual(t.fetch.call_count, 1)
        self.publish(another, "staging")
        with self.assertRaisesRegex(Refusal, "deployment_review_required"):
            self.plan()

    def test_same_repo_manifests_have_independent_pinned_locations(self):
        self.fixture.monorepo()
        context = {}
        shop = self.plan(manifest="deploy/shop/deployment.yaml", context=context)
        jobs = self.plan(manifest="deploy/jobs/deployment.yaml", context=context)
        self.assertEqual(shop["application"], "shop")
        self.assertEqual(jobs["application"], "jobs")
        self.assertEqual(context["reserved"], {("team", 0), ("team", 1)})
        self.publish(jobs)
        self.publish(shop)
        self.assertEqual(len(self.db.all("deployment")), 2)
        self.assertEqual(self.fixture.fetch.call_count, 2)

    def test_no_silent_fallback_to_a_different_manifest_or_project(self):
        self.fixture.monorepo()
        with self.assertRaisesRegex(Refusal, "store_manifest_mismatch"):
            self.plan(manifest="deploy/other/deployment.yaml")
        with self.assertRaisesRegex(Refusal, "application_selection_required"):
            self.plan()
        self.assertFalse(self.db.all("deployment"))

    def test_no_fetch_on_denied_host(self):
        self.fixture.grant["github_hosts"] = []
        self.fixture.fixture.trial.write()
        with self.assertRaisesRegex(Refusal, "denied"):
            self.plan()
        self.fixture.fetch.assert_not_called()

    def test_preview_cannot_oversubscribe_a_logical_environment(self):
        self.fixture.monorepo()
        intake.configure(self.db, "operator", self.fixture.env)
        context = {}
        self.plan(manifest="deploy/shop/deployment.yaml", env="staging", context=context)
        with self.assertRaisesRegex(Refusal, "pool_full"):
            self.plan(manifest="deploy/jobs/deployment.yaml", env="staging", context=context)
        self.assertEqual(intake._catalog(self.db)["slots"], {})

    def test_reject_changed_location_or_grants_at_submit(self):
        self.fixture.monorepo()
        shop = self.plan(manifest="deploy/shop/deployment.yaml")
        jobs = self.plan(manifest="deploy/jobs/deployment.yaml")
        self.publish(shop)
        with self.assertRaisesRegex(Refusal, "stale_plan"):
            self.publish(jobs)
        jobs = self.plan(manifest="deploy/jobs/deployment.yaml")
        self.fixture.grant["approvals"] = []
        self.fixture.fixture.trial.write()
        with self.assertRaisesRegex(Refusal, "stale_plan"):
            self.publish(jobs)
        self.assertEqual(len(self.db.all("deployment")), 1)
