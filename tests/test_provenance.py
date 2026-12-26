import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from manager.api import deployment_units
from manager.provenance import annotate, validate
from sdk.contract import Refusal

OIS = "sha256:" + "1" * 64
APP = "a" * 64
PROJECT = "polaris-a-ra"


class FakeDB:
    def __init__(self, root, site, deployments, releases, pending=None):
        self.path = root
        self.deployments = deployments
        self.releases = releases
        self.pending_ops = pending or {}
        (root / "site.json").write_text(json.dumps(site), encoding="utf8")

    def base_site(self):
        return json.loads((self.path / "site.json").read_text(encoding="utf8"))

    def all(self, kind):
        assert kind == "deployment"
        return copy.deepcopy(self.deployments)

    def get(self, kind, key, must=True):
        assert kind == "release"
        return copy.deepcopy(self.releases[key])

    def pending(self):
        return dict(self.pending_ops)


class Annotate(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.site = dict(
            version=1,
            sources={"site-source": dict(project=PROJECT, format="compose")},
            environments={},
            grants={},
        )
        self.dep = dict(project=PROJECT, deployment="dep-1", state="running", release_id="rel-1")
        self.release = dict(
            project=PROJECT,
            source="site-source",
            release_id="rel-1",
            artifacts={"ois": OIS},
            spec=dict(compose=dict(steps=[dict(service="ois", image=OIS)])),
        )
        self.app = dict(
            project=PROJECT,
            source="second",
            release_id="rel-2",
            artifacts={"pkg": APP},
            spec=dict(document=dict(
                artifacts={"pkg": dict(kind="oiapp", version=APP, source="offline")},
                units={"app": dict(provider="oic", artifact="pkg")},
            )),
        )
        self.site["sources"]["second"] = dict(project=PROJECT)
        app_dep = dict(self.dep, deployment="dep-2", release_id="rel-2")
        self.db = FakeDB(
            self.root, self.site, {"dep-1": self.dep, "dep-2": app_dep},
            {"rel-1": self.release, "rel-2": self.app},
        )

    def records(self):
        return {
            "ois": dict(
                digest=OIS,
                repository="https://github.com/wyw-ai/loom-remote-agent",
                commit="c" * 40,
                version="606d175",
            ),
            "app": dict(
                digest=APP,
                repository="https://github.com/wyw-ai/loom-oi",
                commit="d" * 40,
            ),
        }

    def test_binds_current_artifacts_and_persists_to_site(self):
        result = annotate(self.db, PROJECT, self.records())
        self.assertEqual(result["project"], PROJECT)
        self.assertEqual([r["unit"] for r in result["annotated"]], ["ois", "app"])
        site = self.db.base_site()
        bound = site["provenance"]
        self.assertEqual(bound["rel-1"]["ois"]["release_id"], "rel-1")
        self.assertEqual(bound["rel-1"]["ois"]["repository"], "https://github.com/wyw-ai/loom-remote-agent")
        self.assertEqual(bound["rel-1"]["ois"]["version"], "606d175")
        self.assertEqual(bound["rel-2"]["app"]["commit"], "d" * 40)
        self.assertEqual(bound["rel-2"]["app"]["source"], "second")
        _, units = deployment_units(self.db, site, self.dep)
        self.assertEqual(units["ois"]["commit"], "c" * 40)
        self.assertFalse(units["ois"]["github_verified"])
        self.assertEqual(json.loads((self.root / "site.json").read_text(encoding="utf8")), site)

    def test_rejects_artifact_outside_the_current_release(self):
        records = {
            "ois": dict(digest="sha256:" + "9" * 64, repository="https://github.com/a/b")
        }
        with self.assertRaisesRegex(Refusal, "artifact_not_current"):
            annotate(self.db, PROJECT, records)
        self.assertNotIn("provenance", self.db.base_site())

    def test_ignores_stopped_deployments(self):
        for dep in self.db.deployments.values():
            dep["state"] = "stopped"
        with self.assertRaisesRegex(Refusal, "not_running"):
            annotate(self.db, PROJECT, self.records())

    def test_rejects_malformed_records(self):
        bad = [
            {"ois": dict(digest="nothex", repository="https://github.com/a/b")},
            {"ois": dict(digest=OIS, repository="https://evil.example/a/b.git")},
            {"ois": dict(digest=OIS, repository="https://github.com/a/b", commit="master")},
            {"ois": dict(digest=OIS, repository="https://github.com/a/b", extra=1)},
            {"ois": dict(digest=OIS, repository="https://github.com/a/b", version="v1\n")},
        ]
        for records in bad:
            with self.subTest(records=records), self.assertRaises(Refusal):
                annotate(self.db, PROJECT, records)
        self.assertNotIn("provenance", self.db.base_site())

    def test_rebinding_is_idempotent_but_conflicts_and_pending_work_refuse(self):
        annotate(self.db, PROJECT, {"ois": self.records()["ois"]})
        annotate(self.db, PROJECT, {"ois": self.records()["ois"]})
        changed = dict(self.records()["ois"], commit="e" * 40)
        with self.assertRaisesRegex(Refusal, "provenance_conflict"):
            annotate(self.db, PROJECT, {"ois": changed})
        with self.assertRaisesRegex(Refusal, "artifact_not_current"):
            annotate(self.db, PROJECT, {"other": self.records()["ois"]})
        self.db.pending_ops = {"op": dict(status="running", project=PROJECT)}
        with self.assertRaisesRegex(Refusal, "pending_operations"):
            annotate(self.db, PROJECT, {"app": self.records()["app"]})
        self.assertNotIn("rel-2", self.db.base_site()["provenance"])

    def test_upgrades_partial_to_verified_with_the_same_artifact_identity(self):
        partial = dict(digest=OIS, repository="https://github.com/wyw-ai/loom-remote-agent",
                       version="606d175", source_path="/srv/ops/source", note="image only")
        annotate(self.db, PROJECT, {"ois": partial})
        verified = dict(partial,
                        commit="c" * 40,
                        note="binary self-report matches release tag")
        annotate(self.db, PROJECT, {"ois": verified})
        bound = self.db.base_site()["provenance"]["rel-1"]["ois"]
        self.assertEqual(bound["commit"], "c" * 40)
        self.assertEqual(bound["version"], "606d175")

    def test_github_verification_fails_closed_on_mismatch(self):
        response = mock.MagicMock(status=200)
        response.read.return_value = json.dumps(dict(sha="f" * 40)).encode()
        response.__enter__.return_value = response
        opener = mock.MagicMock()
        opener.open.return_value = response
        with mock.patch(
            "manager.provenance.urllib.request.build_opener", return_value=opener
        ):
            with self.assertRaisesRegex(Refusal, "github_revision_changed"):
                annotate(self.db, PROJECT, self.records(), verify=True)
        self.assertNotIn("provenance", self.db.base_site())

    def test_github_verification_accepts_the_registered_commit(self):
        response = mock.MagicMock(status=200)
        response.read.return_value = json.dumps(dict(sha="c" * 40)).encode()
        response.__enter__.return_value = response
        opener = mock.MagicMock()
        opener.open.return_value = response
        with mock.patch(
            "manager.provenance.urllib.request.build_opener", return_value=opener
        ):
            result = annotate(self.db, PROJECT, {"ois": self.records()["ois"]}, verify=True)
        self.assertEqual(result["annotated"][0]["commit"], "c" * 40)
        self.assertEqual(
            self.db.base_site()["provenance"]["rel-1"]["ois"]["commit"], "c" * 40
        )
        annotate(self.db, PROJECT, {"ois": self.records()["ois"]})
        _, units = deployment_units(self.db, self.db.base_site(), self.dep)
        self.assertTrue(units["ois"]["github_verified"])

    def test_verify_requires_a_commit(self):
        partial = dict(self.records()["ois"])
        del partial["commit"]
        with self.assertRaisesRegex(Refusal, "commit_required"):
            annotate(self.db, PROJECT, {"ois": partial}, verify=True)
        self.assertNotIn("provenance", self.db.base_site())

    def test_exact_unit_and_digest_required_even_with_another_live_release(self):
        for invalid in [{"app": self.records()["ois"]},
                        {"ois": self.records()["app"]},
                        {"pkg": self.records()["app"]},
                        {"ois": dict(self.records()["ois"], release_id="rel-2")}]:
            with self.subTest(invalid=invalid), self.assertRaisesRegex(Refusal, "artifact_not_current"):
                annotate(self.db, PROJECT, invalid)
        self.app["artifacts"]["pkg"] = "b" * 64
        with self.assertRaisesRegex(Refusal, "artifact_not_current"):
            annotate(self.db, PROJECT, self.records())
        self.assertNotIn("provenance", self.db.base_site())

    def test_explicit_release_disambiguates_shared_artifacts(self):
        self.db.deployments["dep-3"] = dict(self.dep, deployment="dep-3", release_id="rel-3")
        self.db.releases["rel-3"] = dict(self.release, release_id="rel-3", source="second")
        with self.assertRaisesRegex(Refusal, "ambiguous_release"):
            annotate(self.db, PROJECT, self.records())
        annotate(self.db, PROJECT, {"ois": dict(self.records()["ois"], release_id="rel-3")})
        _, units = deployment_units(self.db, self.db.base_site(), self.dep)
        self.assertEqual(units["ois"]["provenance_status"], "unverified")
        _, units = deployment_units(self.db, self.db.base_site(), self.db.deployments["dep-3"])
        self.assertEqual(units["ois"]["provenance_status"], "verified")

    def test_partial_replay_sparse_enrichment_and_conflict_are_atomic(self):
        partial = dict(digest=OIS, repository=self.records()["ois"]["repository"])
        with mock.patch("manager.provenance.now", side_effect=[10, 20]):
            first = annotate(self.db, PROJECT, {"ois": partial})
            self.assertEqual(annotate(self.db, PROJECT, {"ois": partial}), first)
            full = dict(self.records()["ois"], source_path="/tmp/a", package_sha256="2" * 64)
            enriched = annotate(self.db, PROJECT, {"ois": full})
            self.assertEqual(annotate(self.db, PROJECT, {"ois": partial}), enriched)
        self.assertEqual(enriched["annotated"][0]["recorded_at"], 20)
        saved = self.db.base_site()
        for field, value in [("version", "3"), ("source_path", "/tmp/b"),
                             ("package_sha256", "1" * 64), ("repository", "https://github.com/b/a")]:
            with self.assertRaisesRegex(Refusal, "provenance_conflict"):
                annotate(self.db, PROJECT, {"app": self.records()["app"],
                                           "ois": {**partial, field: value}})
            self.assertEqual(self.db.base_site(), saved)

    def test_accepts_remote_posix_paths_on_windows(self):
        record = validate(dict(
            digest=APP,
            repository="https://github.com/wyw-ai/loom-oi",
            source_path="/opt/loom/code-mode/app.yaml",
        ))
        self.assertEqual(record["source_path"], "/opt/loom/code-mode/app.yaml")


if __name__ == "__main__":
    unittest.main()
