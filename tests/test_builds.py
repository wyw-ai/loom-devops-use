"""Exercise the actual journal, intents, executor and release store with an OIS fixture."""
import base64
import hashlib
import os
from contextlib import closing
from unittest import TestCase
from unittest.mock import patch

from executor import jobs, remote
from manager import builds, cluster, fabric
from providers import build_oi, github
from sdk.contract import Refusal, compact
from sdk.manifest import snapshot
from tests import test_management


class Packages(TestCase):
    def setUp(self):
        trial = self.trial = test_management.Trial()
        self.addCleanup(trial.doCleanups)
        trial.setUp()
        self.db = trial.db
        self.source = trial.root / "two"
        self.target = dict(platform="windows/amd64", requires=["rust"], recipe="desktop-win",
                           outputs=["demo.exe"], distribution="download")
        self.doc = dict(version=2, project="demo", units={}, build=dict(targets=dict(win=self.target)))
        (self.source / "deployment.yaml").write_text(compact(self.doc))
        trial.site["sources"]["source"]["revisions"]["two"].update(
            digest=snapshot(self.source), origin=dict(repository="https://github.com/acme/demo",
                                                     commit="b"*40, verified=True, kind="github"))
        trial.site["build_oi"] = dict(instance_id="lab")
        trial.site["grants"]["operator"]["actions"].append("share_artifact")
        trial.write()
        trial.change("save_project", project="demo", source="source", mode="update",
                     expected_revision=1, manifest="deployment.yaml")
        self.cpu = dict(platform="windows/amd64", tools=["rust"], recipes=["desktop-win"],
                        capacity=1, busy=0, enabled=True)
        self.raw = b"pkg" * 75000
        self.digest = hashlib.sha256(self.raw).hexdigest()
        self.commands = []
        self.job = None
        stub = patch.object(build_oi, "request", self.ois)
        stub.start()
        self.addCleanup(stub.stop)

    def ois(self, conf, path, body=None):
        if not body:
            actions = [dict(name=a, source=dict(channel="win", app="build-use", action=a))
                       for a in build_oi.ACTIONS]
            return dict(instance_id="lab", instances=[
                dict(id="n", ready=True, channel="win", host="win", package="build-use",
                     app="build-use", actions=actions, revision=7)])
        action = body["action"]
        self.assertEqual(body["instance_ref"], "n")
        self.assertEqual(body["expected_revision"], 7)
        self.assertEqual(body["expected_source"], dict(channel="win", app="build-use", action=action))
        args = body["arguments"]
        if action == "capabilities":
            return dict(call_id="call", result=self.cpu)
        self.commands.append(action)
        if action == "build":
            self.assertEqual(args["repository"], "acme/demo")
            self.job = args
            result = dict(args, state="running")
        else:
            self.assertEqual(args["job_id"], self.job["job_id"])
            if action == "status":
                result = dict(self.job, state="succeeded", artifacts=[
                    dict(name="demo.exe", sha256=self.digest, size=len(self.raw))])
            elif action == "logs":
                result = dict(text="built")
            else:
                self.assertEqual(action, "read_artifact")
                data = self.raw[args["offset"]:][:args["limit"]]
                result = dict(data=base64.b64encode(data).decode())
        return dict(call_id="call", result=result)

    def call(self, action, **fields):
        return self.trial.ask("interaction." + action, fields)

    def preview(self, intent="build", **fields):
        item, = self.call("options", application="demo", target="download", intent=intent)["items"]
        return self.call("preview", ref=item["ref"], **fields)

    def apply(self, plan):
        inputs = dict(plan_ref=plan["plan_ref"], confirm=True)
        op = self.call("apply", **inputs)
        self.assertEqual(op["operation_id"], self.call("apply", **inputs)["operation_id"])
        return op

    def start(self):
        op = self.apply(self.preview())
        jobs.drain(self.db)
        self.assertEqual(self.job["job_id"], op["operation_id"])
        return op["operation_id"]

    def complete(self):
        with patch("executor.jobs.now", return_value=10**15), closing(self.db.reopen()) as db:
            jobs.drain(db)

    def test_build_resume_publish_revoke(self):
        key = self.start()
        pending = self.call("get_operation", operation_id=key)
        self.assertEqual((pending["status"], pending["next"]), ("running", "get_operation"))
        self.complete()
        result = self.call("get_operation", operation_id=key)
        item, = result["artifacts"]
        self.assertFalse(item["published"])
        self.assertEqual(self.call("preview", ref=item["share_ref"])["release_id"], result["release_id"])
        self.assertEqual(self.commands.count("build"), 1)
        self.assertEqual(self.commands.count("read_artifact"), 2)
        row, = self.call("inspect", view="builds")["builds"]
        self.assertEqual(row["status"], "succeeded")
        self.assertEqual(row["logs"], "built")
        file, = row["artifacts"]
        self.assertFalse(file["published"])
        private = file["url"][1:].split("/")
        with self.assertRaises(Refusal):
            builds.download(self.db, private, lambda: "readonly")
        self.assertEqual(builds.download(self.db, private, lambda: "operator")[1].read_bytes(), self.raw)
        self.assertEqual(self.call("inspect", view="downloads")["downloads"], [])
        self.assertFalse(self.call("options", intent="launch", application="demo")["items"])
        share = self.apply(self.preview("distribute"))
        published, = self.call("get_operation", operation_id=key)["artifacts"]
        self.assertEqual(published["public_url"], share["public_url"])
        self.assertNotIn("share_ref", published)
        public = share["public_url"][1:].split("/")
        builds.download(self.db, public, None)
        self.apply(self.preview("withdraw"))
        self.apply(self.preview("distribute"))
        with self.assertRaises(Refusal):
            builds.download(self.db, public, None)

    def test_history_pages_keep_their_position_when_logs_change(self):
        first = self.start()
        self.complete()
        latest = self.start()
        args = dict(view="builds", application="demo", limit=1)
        page = self.call("inspect", **args)
        self.assertEqual(page["builds"][0]["operation_id"], latest)
        self.db.put("build_log", latest, dict(text="new output"))
        previous, = self.call("inspect", cursor=page["cursor"], **args)["builds"]
        self.assertEqual(previous["operation_id"], first)
        self.assertEqual(previous["artifacts"][0]["sha256"], self.digest)

    def test_mismatch_never_commits(self):
        key = self.start()
        self.digest = "0" * 64
        self.complete()
        self.assertEqual(self.db.get("operation", key)["code"], "artifact_corrupt")
        self.assertFalse(self.db.all("release"))
        self.assertFalse(list((self.db.path / "artifacts").iterdir()))

    def test_matching_and_no_untrusted_command(self):
        self.assertEqual(self.preview(changes=dict(node="wrong"))["code"], "no_build_node")
        self.assertEqual(self.preview(changes=dict(command="forbidden"))["state"], "blocked")
        self.cpu["busy"] = 1
        self.assertEqual(self.preview()["code"], "build_node_busy")
        self.cpu["tools"] = []
        self.assertEqual(self.preview()["code"], "no_build_node")
        self.assertFalse(self.commands)

    def test_build_only_github_and_no_deployment(self):
        data = github.prepare(self.source, "demo", static_image="unused")
        self.assertTrue(data["discovery"]["build_only"])
        self.assertIsNone(data["port"])
        self.assertFalse(self.call("options", intent="build", application="demo")["items"])
        self.target["command"] = "run"
        (self.source / "deployment.yaml").write_text(compact(self.doc))
        with self.assertRaises(Refusal):
            github.prepare(self.source, "demo", static_image="unused")

    def test_stale_source(self):
        plan = self.preview()
        (self.source / "version").write_text("changed")
        with self.assertRaisesRegex(Refusal, "source_changed"):
            self.apply(plan)
        self.assertEqual(self.commands, [])

    def test_cluster_resumes_without_duplicate_dispatch(self):
        db = self.db
        fabric.initialize(db)

        def deliver():
            db.db.execute("""
                INSERT INTO loom_devops.bus_inbox(site_id,id,sender,recipient,kind,request_id,payload)
                SELECT site_id,id,sender,recipient,kind,request_id,payload FROM loom_devops.bus_outbox
                WHERE site_id=%s ON CONFLICT DO NOTHING""", (db.site_id,))

        with patch.dict(os.environ, LOOM_CLUSTER_NODES="a,b"):
            op = self.apply(self.preview())["operation_id"]
            cluster.tick(db, "a", "one", "1"*64)
            deliver()
            node = db.get("operation", op)["rollout"]["remaining"][0]
            remote.tick(db, node, self.trial.root, self.trial.root)
            self.assertEqual(self.commands.count("build"), 1)
            self.assertNotIn("executor_result", db.get("operation", op))
            stale = db.get("operation", op)
            other = "b" if node == "a" else "a"
            with patch.object(fabric, "live_executors", return_value={other}):
                cluster.tick(db, "a", "one", "1"*64)
            deliver()
            self.assertEqual(db.get("operation", op)["rollout"]["remaining"], [other])
            with self.assertRaisesRegex(Refusal, "build_reassigned"):
                jobs.save(db, stale, "started")
            with patch("executor.jobs.now", return_value=10**15):
                remote.tick(db, other, self.trial.root, self.trial.root)
            deliver()
            cluster.tick(db, "a", "one", "1"*64)
            self.assertEqual(db.get("operation", op)["status"], "succeeded")
            self.assertEqual(self.commands.count("build"), 1)
