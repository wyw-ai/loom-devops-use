"""Exercise the private CI inbox and the site publisher with real app and Bundle ZIPs."""
import io
import json
from pathlib import Path
import shutil
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from catalog import build, candidates, distribution, publish, registry_lane as lane


class RegistryLaneTests(unittest.TestCase):
    before, after = "2026.1226.9", "2026.1226.10"
    platforms = ["linux", "windows"]

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.source, self.art, self.spool = root / "build", root / "site", root / "spool"
        for path in (self.source, self.art, self.spool):
            path.mkdir()
        self.acl = self.art / "access.json"
        self.rule = dict(repository="org/demo", visibility="public", channels=["lab"],
                         app=["files", "host"], bundle=["kit"], managed=["app/files", "bundle/kit"],
                         required_platforms={"app/files": self.platforms})
        spec = dict(id=11, visibility="private", ref="refs/heads/test", builder="c" * 40,
                    source="org/demo", commit="b" * 40, version=self.after,
                    packages=["app/files"], platforms=self.platforms)
        credential = root / "fixture"
        credential.write_text("local-only")
        self.policy = dict(directory=str(self.art), spool=str(self.spool), publisher="example",
                           repositories={"demo": self.rule}, candidate_builds={"org/builder": spec},
                           ois="https://ois.invalid", credential=str(credential), channel="lab",
                           instance_ref="registry-test", origin="https://artifacts.invalid")
        self.claims = dict(repository="org/builder", repository_id="11", repository_visibility="private",
                           ref=spec["ref"], sha=spec["builder"], event_name="workflow_dispatch",
                           workflow_ref="org/builder/.github/workflows/registry-build.yml@" + spec["ref"],
                           runner_environment="github-hosted", run_id="42")
        # Defer execution until after request() releases the manager request lock.
        self.workers, self.calls = [], []
        self.bad_receipt = None
        self.enterContext(patch.object(lane, "threading", SimpleNamespace(Lock=threading.Lock, Thread=self.thread)))
        self.enterContext(patch.object(publish.urllib.request, "build_opener",
                                       return_value=SimpleNamespace(open=self.receipt)))
        self.enterContext(patch.object(publish.ssl, "create_default_context", return_value=None))
        self.site = lane.Publisher(self.policy)

    def thread(self, target, args):
        return SimpleNamespace(start=lambda: self.workers.append(lambda: target(*args)))

    def receipt(self, request, timeout):
        body = json.loads(request.data)
        args = body["arguments"]
        kind = {"publish_package": "app", "publish_bundle": "bundle"}[body["action"]]
        sha = args["artifact_ref"]["file_ref"]["sha256"]
        self.calls.append((kind, args["manifest"]["platform"], sha))
        if len(self.calls) == self.bad_receipt:
            sha = "0" * 64
        result = dict(args["manifest"], kind=kind, sha256=sha, source="lab", deprecated=False,
                      size_bytes=args["artifact_ref"]["file_ref"]["size_bytes"])
        return io.BytesIO(json.dumps(dict(result=result)).encode())

    def save(self, kind, name, platform, version, files, **kwargs):
        manifest = dict(name=name, version=version, publisher="example", platform=platform, arch="amd64", **kwargs)
        row = build.save_zip(self.source, kind, manifest, files)
        return dict(row, repo="demo", commit=("a" if version == self.before else "b") * 40)

    def app(self, platform, name="files", version=after, payload=None):
        descriptor = dict(version=2, app=dict(code=name, version=version, platform=platform, arch="amd64"),
                          runtime=dict(command=["./worker"]))
        files = {"app.yaml": (build.yaml_bytes(descriptor), 0o644), "worker": (payload or version.encode(), 0o755)}
        return self.save("app", name, platform, version, files), files

    def seed(self, row):
        sha = row["sha256"]
        shutil.copyfile(self.source / row["path"], self.art / (sha + ".zip"))
        (self.art / (sha + ".json")).write_text(json.dumps(row))
        access = json.loads(self.acl.read_bytes()) if self.acl.exists() else {}
        access[sha] = self.rule["channels"]
        self.acl.write_text(json.dumps(access))

    def kit(self, platform, version=before):
        files, pins = {}, []
        spec = dict(version=1, bundle=dict(code="kit", version=version), packages=[])
        for name in ("host", "files"):
            row, contents = self.app(platform, name, self.before)
            self.seed(row)
            prefix = "apps/" + name + "/"
            spec["packages"].append(dict(path="./" + prefix + "app.yaml"))
            pins.append(dict(publisher="example", name=name, version=self.before, sha256=row["sha256"]))
            files.update({prefix + k: v for k, v in contents.items()})
        files["bundle.yaml"] = (build.yaml_bytes(spec), 0o644)
        return self.save("bundle", "kit", platform, version, files, packages=pins)

    def stage(self, row):
        candidates.permit(self.policy, row, self.claims)
        normalized = candidates.normalized(row, self.claims)
        return candidates.store(self.policy, normalized, self.source / row["path"])

    def offers(self):
        return self.site.request(dict(action="inventory"))["choices"]

    def batch(self):
        for platform in self.platforms:
            self.seed(self.kit(platform))
            self.stage(self.app(platform)[0])
            if platform == "linux":
                self.assertEqual(self.offers(), [])
                staged, = [r for r in self.site.request(dict(action="inventory"))["items"] if r.get("candidate")]
                self.assertEqual(staged["missing_platforms"], ["windows"])
        offer, = self.offers()
        self.assertEqual(offer["platforms"], self.platforms)
        self.assertEqual(offer["dependents"], ["kit"])
        self.plan = self.site.request(dict(action="plan", key=offer["key"]))
        return dict(action="submit", key=offer["key"], fingerprint=self.plan["fingerprint"],
                    operation_id="dist-op-" + "a" * 32, expires=int(time.time() * 1000) + 60000)

    def test_candidate_pins_builder_and_source_and_records_verified_provenance(self):
        row = dict(self.app("linux")[0], builder="untrusted", run_id=55, origin="untrusted")
        for key in ("sha", "ref", "workflow_ref", "job_workflow_ref", "repository_id", "runner_environment"):
            with self.subTest(key=key), self.assertRaises(PermissionError):
                candidates.permit(self.policy, row, dict(self.claims, **{key: "other"}))
        with self.assertRaises(PermissionError):
            candidates.permit(self.policy, dict(row, commit="a" * 40), self.claims)
        self.assertEqual(self.stage(row), row["size_bytes"])
        self.assertEqual(self.stage(row), row["size_bytes"])
        meta, = self.site.inbox.glob("*.json")
        staged = json.loads(meta.read_bytes())
        self.assertEqual(staged["run_id"], 42)
        self.assertEqual(staged["builder"], self.claims["sha"])
        self.assertNotIn("origin", staged)
        self.assertFalse(self.acl.exists())
        self.assertEqual(self.calls, [])

    def test_candidate_digest_and_immutable_coordinate(self):
        row, _ = self.app("linux")
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            self.stage(dict(row, sha256="0" * 64))
        self.stage(row)
        self.source = self.source / "rebuild"
        self.source.mkdir()
        changed, _ = self.app("linux", payload=b"different")
        with self.assertRaisesRegex(ValueError, "immutable"):
            self.stage(changed)
        self.assertEqual([p.stem for p in self.site.inbox.glob("*.zip")], [row["sha256"]])
        publish.verify(self.site.inbox / (row["sha256"] + ".zip"), row)

    def test_same_version_from_different_commits_is_not_a_platform_batch(self):
        self.stage(self.app("linux")[0])
        self.policy["candidate_builds"]["org/builder"]["commit"] = "d" * 40
        self.stage(dict(self.app("windows")[0], commit="d" * 40))
        self.assertEqual(self.offers(), [])
        self.assertFalse(self.calls)

    def test_immutable_release_cannot_be_restaged_under_different_digest(self):
        row, _ = self.app("linux")
        self.seed(row)
        self.source = self.source / "other"
        self.source.mkdir()
        with self.assertRaisesRegex(ValueError, "immutable_conflict"):
            self.stage(self.app("linux", payload=b"another build")[0])
        self.assertFalse(list(self.site.inbox.glob("*.json")))
        self.assertEqual(self.site.released(), {row["sha256"]: row})

    def test_conflicting_release_after_plan_quarantines_only_that_candidate(self):
        msg = self.batch()
        self.source = self.source / "other"
        self.source.mkdir()
        self.seed(self.app("linux", payload=b"another build")[0])
        status = self.site.request(dict(action="inventory"))
        blocked, = [i for i in status["items"] if i.get("code") == "immutable_conflict"]
        self.assertEqual((blocked["application"], blocked["platform"]), ("files", "linux"))
        self.assertNotIn("candidate", blocked)
        self.assertFalse(status["choices"])
        self.site.request(msg)
        self.workers.pop()()
        self.assertEqual(self.site.request(dict(msg, action="status"))["code"], "immutable_conflict")
        self.assertFalse(self.calls)

    def test_separately_built_bundle_reserves_version_across_both_platforms(self):
        msg = self.batch()
        self.policy["candidate_builds"]["org/builder"]["packages"].append("bundle/kit")
        # Include the reservation policy when fingerprinting the original preview.
        plan = self.site.request(dict(action="plan", key=msg["key"]))
        msg.update(fingerprint=plan["fingerprint"])
        self.stage(self.kit("linux", self.after))
        self.site.request(msg)
        self.workers.pop()()
        self.assertEqual(self.site.request(dict(msg, action="status"))["code"], "immutable_conflict")
        self.assertFalse(self.calls)
        updated = self.site.request(dict(action="plan", key=msg["key"]))
        self.assertEqual([i["version"] for i in updated["items"] if i["kind"] == "bundle"],
                         ["2026.1226.11", "2026.1226.11"])

    def test_unaccepted_expired_and_mismatched_submissions(self):
        msg = self.batch()
        with self.assertRaisesRegex(ValueError, "not_accepted"):
            self.site.request(dict(msg, action="status"))
        with self.assertRaisesRegex(ValueError, "plan_expired"):
            self.site.request(dict(msg, expires=0))
        with self.assertRaises(ValueError):
            self.site.request(dict(msg, key="0" * 64))
        self.assertFalse(self.workers)
        self.assertFalse(self.calls)
        self.assertEqual(len(self.site.released()), 6)
        self.assertEqual(len(list(self.art.glob("*.zip"))), 6)

    def test_two_platform_batch_recovery_and_idempotent_resubmit(self):
        msg = self.batch()
        self.assertEqual(self.plan, self.site.request(dict(action="plan", key=msg["key"])))
        for _ in range(2):
            self.assertEqual(self.site.request(msg)["status"], "queued")
        self.assertEqual(len(self.workers), 1)
        with self.assertRaises(ValueError):
            self.site.request(dict(msg, fingerprint="0" * 64))
        self.workers.clear()  # lost worker after durable acceptance
        self.site = lane.Publisher(self.policy)
        self.site.recover()
        self.workers.pop()()
        final = self.site.request(dict(msg, action="status"))
        self.assertEqual(final["status"], "succeeded")
        self.assertEqual([(k, p) for k, p, _ in self.calls],
                         [(k, p) for k in ("app", "bundle") for p in self.platforms])
        self.assertEqual(self.site.request(dict(msg, expires=0)), final)
        self.site.recover()
        self.assertFalse(self.workers)
        self.assertEqual(self.offers(), [])
        released = self.site.released()
        self.assertEqual(len(released), 10)
        for item in final["items"]:
            self.assertEqual(item["status"], "succeeded")
            row = released[item["sha256"]]
            distribution.verify(row, self.art / (item["sha256"] + ".zip"), self.art)
            if row["kind"] == "bundle":
                host, files = row["manifest"]["packages"]
                self.assertEqual(host["version"], self.before)
                self.assertEqual(files["version"], self.after)
                self.assertEqual(files["sha256"], row["trigger_sha256"])

    def test_failed_last_receipt_keeps_entire_batch_private(self):
        msg = self.batch()
        old = self.acl.read_bytes()
        self.bad_receipt = 4
        self.site.request(msg)
        self.workers.pop()()
        status = self.site.request(dict(msg, action="status"))
        self.assertEqual(status["status"], "failed")
        self.assertEqual(status["code"], "publication_failed")
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(self.acl.read_bytes(), old)
        self.assertTrue(all(i["sha256"] not in self.site.released() for i in self.plan["items"]))
        self.assertTrue(all(not (self.art / (i["sha256"] + ".json")).exists() for i in self.plan["items"]))
        retry = dict(msg, operation_id="dist-op-" + "b" * 32)
        self.site.request(retry)
        self.workers.pop()()
        self.assertEqual(self.site.request(dict(retry, action="status"))["status"], "succeeded")
        self.assertEqual(len(self.site.released()), 10)

    def test_two_submissions_of_same_plan_do_not_republish(self):
        msg = self.batch()
        other = dict(msg, operation_id="dist-op-" + "b" * 32)
        for req in (msg, other):
            self.site.request(req)
        self.assertEqual(len(self.workers), 2)
        while self.workers:
            self.workers.pop()()
        for req in (msg, other):
            status = self.site.request(dict(req, action="status"))
            self.assertEqual(status["status"], "succeeded")
            self.assertTrue(all(i["receipt"]["sha256"]==i["sha256"] for i in status["items"]))
        self.assertEqual(len(self.calls), 4)

    def test_derived_bundle_requires_its_own_complete_platform_set(self):
        self.rule["required_platforms"]={"bundle/kit":self.platforms}
        self.seed(self.kit("linux"))
        self.stage(self.app("linux")[0])
        self.assertFalse(self.offers())
        staged, = [r for r in self.site.request(dict(action="inventory"))["items"] if r.get("candidate")]
        self.assertEqual(staged["missing_platforms"],["windows"])
        self.seed(self.kit("windows"))
        self.stage(self.app("windows")[0])
        self.assertEqual(len(self.offers()),1)

    def test_changed_plan_or_corrupt_materialization_never_reaches_registry(self):
        msg = self.batch()
        before = self.acl.read_bytes()
        self.site.request(msg)
        self.policy["instance_ref"] = "another-registry"
        self.workers.pop()()
        self.assertEqual(self.site.request(dict(msg, action="status"))["code"], "stale_plan")
        self.policy["instance_ref"] = "registry-test"
        path = self.site.work / (self.plan["items"][-1]["sha256"] + ".zip")
        path.write_bytes(b"x" * path.stat().st_size)
        retry = dict(msg, operation_id="dist-op-" + "b" * 32)
        self.site.request(retry)
        self.workers.pop()()
        self.assertEqual(self.site.request(dict(retry, action="status"))["code"], "publication_failed")
        self.assertFalse(self.calls)
        self.assertEqual(self.acl.read_bytes(), before)

    def test_first_bundle_requires_published_pins_not_just_staged_archives(self):
        row = self.kit("linux", self.after)
        self.policy["candidate_builds"]["org/builder"]["packages"].append("bundle/kit")
        self.stage(row)
        access = self.acl.read_bytes()
        self.acl.write_text("{}")
        offer, = self.offers()
        with self.assertRaisesRegex(ValueError, "unpublished_dependency"):
            self.site.request(dict(action="plan", key=offer["key"]))
        self.assertFalse(self.calls)
        self.acl.write_bytes(access)
        plan = self.site.request(dict(action="plan", key=offer["key"]))
        item, = plan["items"]
        self.assertEqual(item["sha256"], row["sha256"])
        self.assertIsNone(item["previous"])
        self.assertFalse(self.calls)
