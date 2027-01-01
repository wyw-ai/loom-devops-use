"""Offline store delivery, including an actual private Registry build and publication."""
from contextlib import nullcontext
from copy import deepcopy
import io
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

from manager import distribution, package_versions, store_delivery
from sdk.contract import Refusal, compact, require
from tests import test_registry_private_archive as private


REPO = "https://github.com/" + private.SLUG
PACKAGE = "app/obsidian"


class Journal:
    """Keep the real manager action handlers and isolate the document journal."""
    def __init__(self, site, source):
        self.data = dict(migration={package_versions.MIGRATION: True}, store_source=dict(custom=source))
        self.config = site

    def site(self):
        return deepcopy(self.config)

    base_site = site

    def all(self, kind):
        return deepcopy(self.data.get(kind, {}))

    def get(self, kind, key, must=True):
        row = self.data.get(kind, {}).get(key)
        require(not must or row is not None, "not_found")
        return deepcopy(row)

    def put(self, kind, key, value):
        self.data.setdefault(kind, {})[key] = deepcopy(value)

    def atomic(self):
        return nullcontext()


def receive(policy, row):
    return dict(row["manifest"], kind=row["kind"], source="local", deprecated=False,
                sha256=row["sha256"], size_bytes=row["size_bytes"])


class StoreDelivery(unittest.TestCase):
    def setUp(self):
        self.grant = dict(actions=["distribution_read", "distribute", "build"], approvals=["distribute"],
                          registries=["office"], packages=[PACKAGE], store_sources=["custom"])
        self.cfg = dict(socket="/private", packages=[PACKAGE], recipe_sources={},
                        github_app_sources={PACKAGE: REPO})
        self.source = dict(id="custom", url="https://github.com/example/store", private=True,
                           enabled=True, _registry={REPO: [PACKAGE]})
        console = dict(self.grant, store_sources=[], token_env="LOOM_DEVOPS_LOCAL_CONSOLE",
                       actions=self.grant["actions"] + ["save_project"],
                       approvals=self.grant["approvals"] + ["save_project"])
        site = dict(distributions=dict(office=self.cfg), grants=dict(agent=self.grant, console=console))
        self.db = Journal(site, self.source)
        self.entry = dict(id="notes", version="catalog-version", source=dict(
            package_kind="app", application="obsidian", repository=REPO, manifest="apps/obsidian/app.yaml"))
        self.row = dict(application="obsidian", kind="app", publisher="local", version="2026.101.1",
                        repository=REPO, commit=private.COMMIT, platform="linux", arch="amd64",
                        size_bytes=517, sha256="1" * 64, published=True, recommended=True, verified=True)
        self.remote = self.enterContext(patch.object(distribution, "remote"))
        self.remote.return_value = dict(items=[self.row])

    def plan(self, actor="agent"):
        step = dict(id="notes", kind="registry")
        store_delivery.plan(self.db, actor, self.entry, step)
        return step

    def test_reuses_only_verified_recommended_artifacts_and_rechecks_evidence(self):
        self.grant["approvals"] = []
        before = deepcopy(self.db.data)
        step = self.plan()
        self.assertEqual((step["state"], step["distribution_version"], step["sha256"]),
                         ("reuse", "2026.101.1", self.row["sha256"]))
        self.assertEqual(step["release_id"], package_versions.release_id("office", self.row))
        store_delivery.verify(self.db, "agent", step)
        self.assertEqual(self.db.data, before)
        self.assertEqual([call.args[1] for call in self.remote.call_args_list], ["versions", "versions"])
        self.row["sha256"] = "2" * 64
        with self.assertRaisesRegex(Refusal, "store_verification_failed"):
            store_delivery.verify(self.db, "agent", step)
        for change in (dict(verified=False), dict(withdrawn=True), dict(published=False),
                       dict(required_platforms=["linux", "windows"]), dict(repository="https://github.com/bad/repo")):
            with self.subTest(change=change), patch.dict(self.row, change), self.assertRaises(Refusal):
                self.plan()

    def test_requires_single_authorized_registry_and_approval_for_missing_package(self):
        self.db.config["distributions"]["other"] = deepcopy(self.cfg)
        self.grant["registries"].append("other")
        with self.assertRaisesRegex(Refusal, "store_registry_required"):
            self.plan()
        self.remote.assert_not_called()
        self.entry["source"]["registry"] = "office"
        self.assertEqual(self.plan()["registry"], "office")
        self.remote.return_value = dict(items=[])
        self.grant["approvals"] = []
        with self.assertRaisesRegex(Refusal, "approval_required"):
            self.plan()

    def private_lane(self):
        fixture = private.PrivateRegistryArchive()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.site = fixture.site
        self.enterContext(patch("providers.github_managed.read_scope", return_value={}))
        self.reader = self.enterContext(patch("providers.github_app.reader", return_value="test-reader"))
        self.enterContext(patch("providers.github_access.metadata",
                                return_value=dict(repository=private.SLUG, commit=private.COMMIT)))
        self.download = self.enterContext(patch("providers.github_access.invoke",
                                               return_value=(private.zipball(), {})))
        self.enterContext(patch("catalog.publish.submit", side_effect=receive))
        self.lose = set()

        def remote(cfg, action, archive=None, **args):
            response = self.site.request(dict(action=action, **args), io.BytesIO(archive) if archive else None)
            if action in self.lose:
                self.lose.remove(action)
                raise Refusal("distribution_unavailable")
            return response

        self.remote.side_effect = remote

    def finish(self, step, actor="agent", key="parent"):
        for _ in range(300):
            store_delivery.advance(self.db, actor, step, key)
            if step["state"] == "succeeded":
                store_delivery.verify(self.db, actor, step)
                return
            self.assertEqual(step["state"], "running")
            time.sleep(0.025)
        self.fail("Registry did not complete")

    def test_private_build_and_publish_recover_lost_responses_and_parent_checkpoint(self):
        self.private_lane()
        before = deepcopy(self.db.data)
        step = self.plan()
        self.assertEqual(step["delivery_action"], "build")
        self.assertEqual(self.db.data, before)
        self.assertEqual([c.args[1] for c in self.remote.call_args_list],
                         ["versions", "inventory", "build_catalog"])
        self.reader.assert_not_called()
        self.lose = {"build_submit", "submit"}
        # Discard the parent checkpoint immediately after the publisher accepted the build.
        store_delivery.advance(self.db, "agent", deepcopy(step), "parent")
        self.finish(step)
        self.assertFalse(self.lose)
        self.download.assert_called_once()
        self.assertEqual(self.reader.call_args.args[:2], ("agent", private.SLUG))
        self.assertEqual({r["platform"] for r in step["artifacts"]}, {"linux", "windows"})
        self.assertEqual({r["sha256"] for r in step["artifacts"]}, set(self.site.released()))
        self.assertEqual(step["revision"], private.COMMIT)
        self.assertEqual(len(self.db.all("registry_build_operation")), 1)
        self.assertEqual(len(self.db.all("distribution_operation")), 1)
        self.assertNotIn("test-reader", compact(self.db.data))
        self.assertEqual(self.plan("console")["release_id"], step["release_id"])

    def test_console_can_distribute_existing_candidate_without_rebuilding(self):
        self.private_lane()
        step = self.plan("console")
        for _ in range(300):
            store_delivery.advance(self.db, "console", step, "first")
            if step.get("release_id"):
                break
            time.sleep(0.025)
        self.assertTrue(step.get("release_id"))
        self.remote.reset_mock()
        candidate = self.plan("console")
        self.assertEqual(candidate["delivery_action"], "distribute")
        self.assertEqual([c.args[1] for c in self.remote.call_args_list], ["versions", "inventory"])
        self.finish(candidate, "console", "second")
        self.assertEqual(candidate["release_id"], step["release_id"])
        self.assertEqual(len(self.db.all("registry_build_operation")), 1)
        self.assertEqual(len(self.db.all("distribution_operation")), 1)

    def test_private_recipe_requires_visible_live_subscription_and_rechecks_access(self):
        self.private_lane()
        step = self.plan()
        self.source["enabled"] = False
        with self.assertRaisesRegex(Refusal, "build_unavailable"):
            self.plan()
        with self.assertRaisesRegex(Refusal, "stale_option"):
            store_delivery.advance(self.db, "agent", step, "parent")
        self.source["enabled"] = True
        self.grant["store_sources"].clear()
        with self.assertRaisesRegex(Refusal, "build_unavailable"):
            self.plan()
        self.grant["approvals"].clear()
        with self.assertRaisesRegex(Refusal, "approval_required"):
            store_delivery.advance(self.db, "agent", step, "parent")
        self.reader.assert_not_called()
        self.assertFalse(self.db.all("registry_build_operation"))

    def test_does_not_build_over_a_new_recommendation(self):
        self.private_lane()
        step = self.plan()
        self.remote.side_effect = None
        with self.assertRaisesRegex(Refusal, "stale_option"):
            store_delivery.advance(self.db, "agent", step, "parent")
        self.assertEqual(self.plan()["state"], "reuse")
        self.reader.assert_not_called()
        self.assertFalse(self.db.all("registry_build_plan"))

    def test_bundle_publishes_only_its_built_members_before_the_bundle(self):
        from catalog import build, registry_build
        from tests.test_registry_autobuild import SourceBuildTests

        lane = SourceBuildTests()
        self.addCleanup(lane.doCleanups)
        lane.setUp()
        # Real source checkout, archive manifests and member pins. Stub the Go compiler.
        lane.config["argv"] = [sys.executable, "-B", "-c",
            "import sys,json;sys.path.insert(0,sys.argv[1]);import registry_build as w;"
            "w.build.native=lambda *a:b'worker';w.execute(json.load(sys.stdin),sys.stdout.buffer)",
            str(Path(registry_build.__file__).parent)]
        files = {"go.mod": "module test", "go.sum": "", "internal/protocol/dummy": "x",
                 "scripts/workspace/bundle.yaml": compact(dict(version=1, bundle=dict(code="workspace"),
                     packages=[dict(path="./apps/" + n + "/app.yaml") for n in build.CHILDREN]))}
        for name in build.CHILDREN:
            manifest = "app.yaml.tmpl" if name == "shell" else "app.yaml"
            files[f"apps/{name}/{manifest}"] = compact(dict(
                version=1, app=dict(code=name), runtime=dict(command=["./runtime/oiapp-" + name])))
        lane.source(files)
        self.entry = dict(id="workspace", source=dict(package_kind="bundle", repository=REPO))
        self.cfg.clear()
        self.cfg["packages"] = self.grant["packages"] = lane.rule["managed"]
        self.remote.side_effect = lambda cfg, action, **args: lane.site.request(dict(action=action, **args))
        step = self.plan()
        with patch("catalog.publish.submit", side_effect=receive):
            self.finish(step)
        published = [distribution.identity(row) for row in self.db.all("distribution_operation").values()]
        self.assertEqual(published, ["app/" + name for name in sorted(build.CHILDREN)] + ["bundle/workspace"])
        self.assertEqual(self.plan()["release_id"], step["release_id"])
