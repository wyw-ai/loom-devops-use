"""Exercise the public surface and upgrade on a real, isolated PostgreSQL site."""

import hashlib
import os
import unittest
from contextlib import closing
from unittest.mock import patch

from manager import builds, cluster, distribution, fabric, lifecycle, package_versions
from sdk.contract import Refusal
from tests import test_builds


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.fx = test_builds.Packages()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.db = self.fx.db
        self.call = self.fx.call

    def build(self):
        op = self.fx.start()
        self.fx.complete()
        return op, self.db.get("operation", op)["release_id"]

    def test_file_timeline_revocation_and_immutable_index(self):
        oid, rid = self.build()
        summary = self.call("inspect", view="artifacts", target="download", application="demo")
        (file,) = summary["items"]
        self.assertEqual((file["release_id"], file["build_id"], file["size"]), (rid, oid, len(self.fx.raw)))
        self.assertEqual(file["sha256"], self.fx.digest)
        self.assertTrue(file["can_share"])
        self.assertFalse(file["withdrawn"] or file["published"])
        link = self.fx.apply(self.fx.preview("distribute"))
        (row,) = self.call("inspect", view="releases", artifact_id=file["artifact_id"])["items"]
        self.assertEqual(row["origin"]["commit"], "b" * 40)
        self.assertEqual(row["used_by"], ["下载中心"])
        self.assertEqual(row["artifacts"][0]["public_url"], link["public_url"])
        self.fx.apply(self.fx.preview("withdraw"))
        deliveries = self.call("inspect", view="deliveries", release_id=rid, limit=1)
        self.assertEqual(deliveries["total"], 2)
        self.assertEqual(deliveries["items"][0]["intent"], "withdraw")
        (first,) = self.call("inspect", view="deliveries", release_id=rid, cursor=deliveries["cursor"])[
            "items"
        ]
        self.assertEqual(first["intent"], "distribute")
        self.assertNotIn("public_url", first)
        (row,) = self.call("inspect", view="artifacts", release_id=rid)["items"]
        self.assertTrue(row["withdrawn"])
        self.assertNotIn("public_url", row)
        self.assertEqual(builds.file_path(self.db, row["sha256"]).read_bytes(), self.fx.raw)
        changed = self.db.get("release", rid)
        with self.assertRaises(Refusal):
            self.db.put("release", rid, dict(changed, origin=dict(changed["origin"], commit="c" * 40)))
        changed["files"][0]["sha256"] = changed["artifacts"][row["name"]] = "d" * 64
        with self.assertRaises(Refusal):
            self.db.put("release", rid, changed)
        self.assertEqual(self.db.get("release", rid)["files"][0]["sha256"], row["sha256"])

    def test_actor_scope_storage_and_frozen_pagination(self):
        _, rid = self.build()
        grants = self.fx.trial.site["grants"]
        grants["other"] = dict(grants["operator"], audit=["build_history"], actions=["status", "history"])
        grants["denied"] = dict(grants["other"], sources=[])
        self.fx.trial.write()
        for who, count in (("other", 1), ("denied", 0)):
            result = self.fx.trial.ask("interaction.inspect", dict(view="artifacts"), actor=who)
            self.assertEqual(result["total"], count)
            self.assertEqual(result["storage"]["bytes"], count * len(self.fx.raw))
            if count:
                self.assertFalse(result["items"][0]["can_share"])
        self.fx.raw = b"new build"
        self.fx.digest = hashlib.sha256(self.fx.raw).hexdigest()
        _, other = self.build()
        rows = self.call("inspect", view="artifacts", limit=1)
        self.assertNotEqual(rid, other)
        self.assertEqual(rows["total"], 2)
        self.assertEqual(self.call("inspect", view="artifacts", cursor=rows["cursor"])["total"], 2)
        self.fx.apply(
            self.call(
                "preview",
                ref=self.call("options", intent="distribute", target="download", release_id=rid)["items"][
                    0
                ]["ref"],
            )
        )
        with self.assertRaises(Refusal):
            self.call("inspect", view="artifacts", cursor=rows["cursor"])

    def test_migration_preserves_bindings_and_rolls_back_on_dangling_link(self):
        _, rid = self.build()
        rel = self.db.get("release", rid)
        file = rel["files"][0]
        key = builds.file_id(rid, file["name"])

        def remove(kind, key):
            self.db.db.execute(
                "DELETE FROM loom_devops.documents WHERE site_id=%s AND kind=%s AND id=%s",
                (self.db.site_id, kind, key),
            )

        with self.db.atomic():
            remove("migration", lifecycle.MIGRATION)
            remove("release_outputs", rid)
            self.db.put("file_share", key, dict(id="link-original", published=True))
            self.db.put("file_share", "broken", dict(id="link-broken", published=True))
            self.db.put(
                "operation",
                "old-id",
                dict(
                    operation_id="old-id",
                    actor="operator",
                    project="demo",
                    action="share_artifact",
                    release_id=rid,
                    created=1,
                    name=file["name"],
                    sha256=file["sha256"],
                    status="succeeded",
                ),
            )
        with self.assertRaises(Refusal):
            self.db.reopen()
        self.assertFalse(self.db.all("download_binding"))
        self.assertFalse(self.db.all("release_outputs"))
        self.assertEqual(len(self.db.all("file_share")), 2)
        remove("file_share", "broken")
        for _ in range(2):
            with closing(self.db.reopen()) as db:
                self.assertFalse(db.all("file_share"))
                self.assertEqual(db.get("migration", lifecycle.MIGRATION)["outputs"], 1)
                self.assertEqual(db.get("operation", "old-id")["action"], "distribute")
                _, path = builds.download(db, ["downloads", "link-original", rid, file["name"]], None)
                self.assertEqual(path.read_bytes(), self.fx.raw)

    def test_rejects_obsolete_intents_and_ambiguous_distribution(self):
        for kind in ("package", "share_artifact", "unshare_artifact", "distribute", "withdraw"):
            with self.subTest(intent=kind), self.assertRaises(Refusal):
                self.call("options", intent=kind)
        self.assertFalse(self.db.all("download_binding"))

    def prepare_switch(self):
        _, self.rid = self.build()
        self.name = self.db.get("release", self.rid)["files"][0]["name"]
        self.key = builds.file_id(self.rid, self.name)
        self.parts = ["downloads", "link-original", self.rid, self.name]
        self.fx.trial.site["self_deployment_ref"] = "self"
        self.fx.trial.write()
        fabric.initialize(self.db)
        self.db.db.execute(
            "DELETE FROM loom_devops.documents WHERE site_id=%s AND kind IN ('migration','release_outputs')",
            (self.db.site_id,),
        )
        self.db.put("file_share", self.key, dict(id="link-original", published=True))
        self.db.put("plan", "plan-switch", dict(bound=dict(
            deployed=dict(deployment="self", revision=1, versions={}, bindings={}),
            candidate=dict(project="devops-manager", source="devops", revision="new"),
        )))
        self.op = dict(
            operation_id="op-switch", status="running", deployment="self", action="publish",
            project="devops-manager", plan_ref="plan-switch", steps=[],
            rollout=dict(verb="switch", done=[], remaining=["b", "a"], baseline="d"*64, artifact="c"*64),
        )
        self.db.put("operation", "op-switch", self.op)
        nodes = patch.dict(os.environ, LOOM_CLUSTER_NODES="a,b")
        nodes.start()
        self.addCleanup(nodes.stop)

    def open_candidate(self):
        peer = self.db.reopen()
        self.addCleanup(peer.close)
        self.assertEqual(peer.get("migration", lifecycle.MIGRATION)["staged"]["operation_id"], "op-switch")
        self.assertIsNone(peer.get("migration", package_versions.MIGRATION, False))
        self.assertEqual(self.db.get("file_share", self.key), dict(id="link-original", published=True))
        self.assertEqual(builds.download(peer, self.parts, None)[1].read_bytes(), self.fx.raw)
        return peer

    def verify_pairs(self, peer):
        legacy = self.db.get("file_share", self.key)
        self.op["rollout"].update(done=["b", "a"], remaining=[], verify_pair="a",
                                   resume_after=cluster._seconds(peer) - 1)
        peer.put("operation", "op-switch", self.op)
        cluster.tick(peer, "a", "owner", "c"*64)
        cluster.tick(self.db, "b", "peer", "c"*64)
        for node in ("a", "b"):
            peer.db.execute(
                "INSERT INTO loom_devops.executor_members VALUES (%s,%s,'worker',%s,clock_timestamp())",
                (peer.site_id, node, "c"*64),
            )
            cluster.tick(peer, "a", "owner", "c"*64)
            if node == "a":
                self.assertEqual(self.db.get("file_share", self.key), legacy)
                self.assertEqual(self.db.get("operation", "op-switch")["status"], "running")
        return self.db.get("operation", "op-switch")

    def test_self_switch_keeps_old_downloads_until_every_executor_is_current(self):
        self.prepare_switch()
        peer = self.open_candidate()
        with self.assertRaisesRegex(Refusal, "migration_in_progress"):
            self.fx.apply(self.fx.preview("withdraw"))
        with self.assertRaisesRegex(Refusal, "migration_in_progress"):
            peer.put("operation", "op-late", dict(status="queued"))
        result = self.verify_pairs(peer)
        self.assertEqual(result["status"], "succeeded")
        with closing(peer.reopen()) as db:
            self.assertFalse(db.all("file_share"))
            self.assertIn("completed", db.get("migration", lifecycle.MIGRATION))
            self.assertIn("completed", db.get("migration", package_versions.MIGRATION))
            self.assertEqual(builds.download(db, self.parts, None)[1].read_bytes(), self.fx.raw)
            self.assertEqual(set(db.all("release_outputs")), {self.rid, result["release_id"]})

    def test_self_switch_never_deletes_an_unexpected_late_legacy_write(self):
        self.prepare_switch()
        peer = self.open_candidate()
        self.db.put("file_share", self.key, dict(id="link-new", published=False))
        result = self.verify_pairs(peer)
        self.assertEqual((result["status"], result["code"]), ("unknown", "migration_changed"))
        self.assertFalse(peer.get("file_share", self.key)["published"])
        self.assertIn("staged", peer.get("migration", lifecycle.MIGRATION))

    def test_staged_registry_reads_do_not_preempt_history_import(self):
        self.prepare_switch()
        row = dict(application="demo", publisher="test", kind="app", version="1.0.0",
                   platform="linux", arch="amd64", commit="a"*40, sha256="b"*64, size_bytes=128)
        self.db.put("distribution_operation", "dist-old", dict(
            row, operation_id="dist-old", registry="lab", items=[row], action="distribute", status="succeeded",
        ))
        peer = self.open_candidate()
        inventory = dict(items=[dict(row, verified=True, published=True)])
        with patch.object(distribution, "remote", return_value=inventory) as remote:
            with self.assertRaisesRegex(Refusal, "migration_in_progress"):
                distribution.interact(peer, "operator", "preview", dict(ref="dist-ref-demo"))
            remote.assert_not_called()
            self.assertTrue(package_versions._refresh(peer, "lab", {}, ["app/demo"]))
        self.assertFalse(peer.all(package_versions.INDEX))
        self.assertNotIn("target", peer.get("distribution_operation", "dist-old"))
        self.assertEqual(self.verify_pairs(peer)["status"], "succeeded")
        self.assertEqual(peer.get("distribution_operation", "dist-old")["target"], "registry")
        self.assertEqual(len(peer.all(package_versions.INDEX)), 1)

    def test_failed_switch_and_reopen_preserve_legacy_links_and_the_freeze(self):
        self.prepare_switch()
        peer = self.open_candidate()
        self.op["rollout"].update(verb="restore", artifact="d"*64)
        with peer.atomic():
            cluster._committed(peer, self.op)
        self.assertEqual(self.db.get("operation", "op-switch")["status"], "failed")
        reopened = self.open_candidate()
        with self.assertRaisesRegex(Refusal, "migration_in_progress"):
            reopened.put("release", "late", dict(artifacts={}))

    def test_self_switch_commit_and_legacy_cleanup_roll_back_together(self):
        self.prepare_switch()
        peer = self.open_candidate()
        with patch.object(cluster, "remember", side_effect=Refusal("commit_failed")):
            result = self.verify_pairs(peer)
        self.assertEqual((result["status"], result["code"]), ("unknown", "commit_failed"))
        self.assertEqual(set(peer.all("release_outputs")), {self.rid})
        self.open_candidate()

    def test_self_switch_requires_drained_queue_before_first_open(self):
        self.prepare_switch()
        self.db.put("store_op", "busy", dict(status="running"))
        with self.assertRaisesRegex(Refusal, "migration_busy"):
            self.db.reopen()
        self.assertTrue(self.db.get("file_share", self.key)["published"])
        self.assertFalse(self.db.all("download_binding"))
        self.assertFalse(self.db.all("migration"))

    def test_service_release_reuse_pins_output_before_pagination(self):
        trial = self.fx.trial
        trial.change(
            "save_project",
            project="demo",
            source="source",
            mode="update",
            expected_revision=2,
            manifest="app.json",
        )
        trial.start()
        dep = self.db.get("deployment", trial.target["deployment"])
        rid = dep["release_id"]
        (rec,) = self.call("inspect", view="releases", release_id=rid)["items"]
        self.assertEqual(rec["delivery"], ["deployment"])
        self.assertIn(dep["deployment"], rec["used_by"])
        self.assertTrue(rec["artifacts"])
        self.assertFalse(self.call("options", intent="reuse", release_id="rel-absent")["items"])
        self.assertEqual(self.call("inspect", view="artifacts", target="download")["total"], 0)
