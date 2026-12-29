"""A shared console can follow approved builds without broad operational audit."""
import hashlib
from unittest import TestCase

from manager import builds
from sdk.contract import Refusal
from tests import test_builds


class BuildHistory(TestCase):
    def setUp(self):
        fixture = self.fixture = test_builds.Packages()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.trial = fixture.trial
        self.grants = self.trial.site["grants"]
        viewer = dict(actions=["status", "history", "get_operation"], sources=["source"],
                      projects=["demo"], audit=["build_history", "build_logs"])
        self.grants.update(
            viewer=viewer,
            peer=dict(viewer, audit=["build_logs"]),
            summary=dict(viewer, audit=["build_history"]),
            legacy=dict(viewer, audit=["others", "logs"]),
            hidden=dict(viewer, projects=[]),
            other_source=dict(viewer, sources=[]),
            console=dict(viewer, token_env="LOOM_DEVOPS_LOCAL_CONSOLE"),
            restricted=dict(viewer, token_env="LOOM_DEVOPS_LOCAL_CONSOLE", audit=[]),
        )
        del self.grants["console"]["audit"]
        self.trial.write()

    def rows(self, actor):
        return self.trial.ask("interaction.inspect", dict(view="builds"), actor=actor)["builds"]

    def test_scoped_reader_follows_build_and_downloads_private_output(self):
        oid = self.fixture.start()
        row, = self.rows("viewer")
        self.assertEqual((row["operation_id"], row["status"], row["actor"]), (oid, "running", "operator"))
        self.fixture.complete()
        for actor in ("viewer", "legacy", "console"):
            row, = self.rows(actor)
            self.assertEqual(row["status"], "succeeded")
            self.assertEqual(row["logs"], "built")
            self.assertEqual(row["artifacts"][0]["sha256"], self.fixture.digest)
        parts = row["artifacts"][0]["url"][1:].split("/")
        self.assertEqual(builds.download(self.fixture.db, parts, lambda: "viewer")[1].read_bytes(), self.fixture.raw)
        self.assertNotIn("logs", self.rows("summary")[0])
        for actor in ("peer", "hidden", "other_source", "restricted"):
            self.assertEqual(self.rows(actor), [])
        with self.assertRaisesRegex(Refusal, "denied"):
            builds.download(self.fixture.db, parts, lambda: "other_source")
        # The cross-actor permission is specific to builds. Raw operations stay private.
        with self.assertRaisesRegex(Refusal, "not_found"):
            self.trial.ask("get_operation", dict(operation_id=oid), actor="viewer")

    def test_history_redacts_saved_worker_output(self):
        oid = self.fixture.start()
        self.fixture.complete()
        raw = ("download https://builder:sample1@repo.test/path\n"
               "AUTH\x1b[0mORIZATION: Bearer sample2\n"
               "DB_PASSWORD = sample3\r\n"
               "export ACCESS_TOKEN=sample4\n"
               '{"api_key":"sample5"}\n'
               "-----BEGIN RSA PRIVATE KEY-----\nsample6\n-----END RSA PRIVATE KEY-----\n"
               "succeeded")
        self.fixture.db.put("build_log", oid, dict(text=raw))
        for actor in ("viewer", "console", "operator"):
            text = self.rows(actor)[0]["logs"]
            self.assertNotIn("sample", text)
            self.assertIn("[redacted]", text)
            self.assertIn("succeeded", text)

    def test_share_options_filter_release_before_paging(self):
        job = self.fixture
        first = job.start()
        job.complete()
        rid = job.db.get("operation", first)["release_id"]
        job.raw = b"different bytes"
        job.digest = hashlib.sha256(job.raw).hexdigest()
        second = job.start()
        job.complete()
        other = job.db.get("operation", second)["release_id"]
        self.assertNotEqual(rid, other)
        args = dict(intent="distribute", target="download", application="demo", limit=1)
        self.assertEqual(job.call("options", **args)["total"], 2)
        result = job.call("options", release_id=rid, **args)
        self.assertEqual(result["total"], 1)
        self.assertNotIn("cursor", result)
        offer, = result["items"]
        self.assertEqual(offer["release_id"], rid)
        self.assertEqual(job.call("options", release_id="rel-missing", **args)["items"], [])
        job.apply(job.call("preview", ref=offer["ref"]))
        self.assertEqual(job.call("options", release_id=rid, **args)["items"], [])
        args["intent"] = "withdraw"
        self.assertEqual(job.call("options", release_id=other, **args)["items"], [])
        item, = job.call("options", release_id=rid, **args)["items"]
        self.assertEqual(item["release_id"], rid)
        job.apply(job.call("preview", ref=item["ref"]))

    def test_service_build_respects_environment_and_deployment(self):
        self.grants["operator"]["audit"] = []
        self.grants["viewer"].update(environments=["team"], deployments=["*"])
        self.grants["other_environment"] = dict(self.grants["viewer"], environments=["other"])
        self.grants["other_deployment"] = dict(self.grants["viewer"], deployments=[])
        self.trial.write()
        self.trial.change("save_project", project="demo", source="source", mode="update",
                          expected_revision=2, manifest="app.json")
        self.trial.start()
        row, = self.rows("viewer")
        self.assertEqual(row["status"], "succeeded")
        self.assertTrue(row["digests"])
        self.assertIn("build", row["logs"])
        self.assertEqual(self.rows("other_environment"), [])
        self.assertEqual(self.rows("other_deployment"), [])
