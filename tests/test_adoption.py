"""Read-only discovery, isolated PostgreSQL restore, approval fences and rollback."""
from contextlib import closing
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import psycopg

from host import adoption, adoption_backup, adoption_docker, catalog, native
from manager.state import Store
from release import build
from sdk.contract import Refusal
from start import save


class OwnerGuard(unittest.TestCase):
    def test_docker_command_sees_only_local_context_and_requested_grant(self):
        with patch.dict(os.environ, DOCKER_CONTEXT="other", LOOM_DEVOPS_TEST="selected",
                        LOOM_DEVOPS_UNRELATED="unrelated"), \
             patch.object(adoption_docker.subprocess, "run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = b""
            adoption_docker._docker("create", "--env", "LOOM_DEVOPS_TEST", "image")
            call = run.call_args
            self.assertIn("--host=unix:///var/run/docker.sock", call.args[0])
            self.assertEqual(call.kwargs["env"]["LOOM_DEVOPS_TEST"], "selected")
            self.assertNotIn("DOCKER_CONTEXT", call.kwargs["env"])
            self.assertNotIn("LOOM_DEVOPS_UNRELATED", call.kwargs["env"])

    def test_foreign_project_and_unapproved_mounts(self):
        path = "/deployment/state"
        cfg = dict(site=path, container="manager-a", project="first", port=9400)
        old = dict(id="0" * 64, running=True, name="/manager-a", project="first",
                   service="manager", network="host", restart="unless-stopped",
                   args=["--state", path, "serve", "--port", "9400"],
                   mounts=[dict(Type="bind", Source=path, Destination=path, RW=True)])
        adoption_docker.check_identity(cfg, old)
        for changed in (dict(project="other"), dict(service="application"), dict(name="/manager-b"),
                        dict(mounts=[]), dict(network="custom"),
                        dict(args=["--state", path, "serve", "--port", "9333"])):
            with self.assertRaises(Refusal):
                adoption_docker.check_identity(cfg, dict(old, **changed))
        old["mounts"].append(dict(Type="bind", Source="/", Destination="/", RW=True))
        with self.assertRaisesRegex(Refusal, "dependency_mount_review_required"):
            adoption_docker.check_identity(cfg, old)

    def test_wrong_publisher_coordinates(self):
        for up in (None, {}, dict(kind="github_release", artifact="manager.zip", manager=True,
                                  ref="main", repository="https://secret@github.com/demo/demo")):
            with self.assertRaises(Refusal):
                adoption.check_upstream(up)


class Installation(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.db = Store(self.root / "state")
        self.addCleanup(self.db.close)
        self.original = dict(version=1, grants=dict(operator=catalog._grant("operator")),
                             environments=dict(server=dict(slots={})), sources={})
        save(self.db.path / "site.json", self.original)
        save(self.db.path / "executor.lock", "")
        self.db.put("project", "proxy", dict(project="proxy", revision=1, description="test\n\t汉字"))
        build(self.root / "build")
        package = self.root / "build" / "manager.zip"
        sha = hashlib.sha256(package.read_bytes()).hexdigest()
        inbox = self.root / "inbox"
        folder = inbox / "77"
        folder.mkdir(parents=True)
        repo = "https://github.com/example/manager"
        save(folder / "receipt-1-manager.zip.json", dict(repository=repo, artifact="manager.zip",
             schema=1, ref="refs/heads/main", sequence=[77,1], platform="linux/amd64",
             run_id=77, commit="2"*40, dependencies={}, sha256=sha, size=package.stat().st_size))
        (folder / sha).write_bytes(package.read_bytes())
        upstream = dict(kind="github_release", ref="main", repository=repo,
                        artifact="manager.zip", manager=True, inbox=str(inbox))
        self.home = self.root / "host"
        self.profile = dict(project="demo", container="demo-manager", version="build77",
                            site=str(self.db.path), home=str(self.home), actor="operator",
                            register_self_for="operator",
                            port=18551, ports=[18552,18553], bindings=dict(server="a"),
                            sha256=sha, package=str(package), runtime_image="sha256:"+"3"*64,
                            allow_management_pause=True, upstream=upstream)
        env = patch.dict(os.environ, LOOM_DEVOPS_LOCAL_CONSOLE="c"*40, LOOM_BUS_REDIS="unused",
                         LOOM_RESTORE_DATABASE_URL=os.getenv("LOOM_RESTORE_DATABASE_URL", "unused"))
        env.start()
        self.addCleanup(env.stop)
        observe = patch.object(adoption.Docker, "observe", self.observe)
        observe.start()
        self.addCleanup(observe.stop)

    @staticmethod
    def observe(engine):
        engine.old = dict(id="9"*64, restart="unless-stopped")
        return "observed"

    def test_read_only_inventory_counts_only_selected_database_identity(self):
        from host import inventory
        with closing(Store(self.root / "other-status")) as other:
            other.put("project", "elsewhere", dict(project="elsewhere", source="foreign"))
        before = adoption_backup._tree(self.root / "state")
        cfg = dict(mode="adopt", site=str(self.db.path), port=18551)
        with patch.object(inventory, "health", return_value=dict(health="unverified")):
            view, rows, _ = inventory.profile(cfg)
        self.assertEqual(view["applications"],1)
        self.assertIsNone(view["containers"])
        self.assertEqual(rows,[dict(application="proxy",update_source="unbound")])
        self.assertEqual(before,adoption_backup._tree(self.root / "state"))

    def test_no_writes_on_preview_or_stale_plan(self):
        before = adoption_backup._tree(self.root)
        choice = adoption.preview(self.profile)
        self.assertEqual(choice["state"], "ready", choice)
        self.assertTrue(choice["management_pause"])
        self.assertNotIn(str(self.root), str(choice))
        self.assertEqual(before, adoption_backup._tree(self.root))
        self.assertIsNone(self.db.get("project", native.APPLICATION, False))
        self.db.put("project", "proxy", dict(project="proxy", revision=2))
        result = adoption.apply(self.profile, choice["fingerprint"], "op-2")
        self.assertEqual(result["code"], "stale_plan")
        self.assertFalse(self.home.exists())

    def test_second_home_cannot_handoff_same_database(self):
        self.db.db.execute("SELECT pg_advisory_lock(%s::bigint)", self.db._lock_key("adoption"))
        choice = adoption.preview(self.profile)
        result = adoption.apply(self.profile, choice["fingerprint"], "op-concurrent")
        self.assertEqual(result["code"], "adoption_in_progress")
        self.assertFalse(self.home.exists())

    def test_changed_endpoint_or_grant_invalidates_approval(self):
        expected = adoption.preview(self.profile)["fingerprint"]
        for key in ("LOOM_RESTORE_DATABASE_URL", "LOOM_BUS_REDIS", "LOOM_DEVOPS_LOCAL_CONSOLE"):
            with patch.dict(os.environ, {key:"different"*5}):
                result = adoption.apply(self.profile, expected, "op-changed")
            self.assertEqual(result["code"], "stale_plan")
            self.assertFalse(self.home.exists())

    def test_missing_or_wrong_identity_never_bootstraps(self):
        (self.db.path / "site.id").unlink()
        result = adoption.preview(self.profile)
        self.assertEqual(result["code"], "identity_missing")
        self.assertFalse((self.db.path / "site.id").exists())

    def test_missing_prerequisites_do_not_change_legacy(self):
        for delta, code in ((dict(allow_management_pause=False), "management_window_required"),
                            (dict(register_self_for=None), "self_grant_required"),
                            (dict(register_self_for="someone"), "self_grant_required"),
                            (dict(sha256="f"*64), "package_digest_mismatch"),
                            (dict(bindings={}), "executor_binding_required"),
                            (dict(port=18552), "invalid_manager_ports"),
                            (dict(upstream=None), "manager_source_required")):
            self.assertEqual(adoption.preview(dict(self.profile, **delta))["code"], code)
        self.assertFalse(self.home.exists())
        self.assertEqual(self.db.base_site(), self.original)

    def test_iteration_and_pending_operation_block(self):
        save(self.db.path / "site.json", dict(self.original, iterations={"task": {}}))
        self.assertEqual(adoption.preview(self.profile)["code"], "legacy_iteration_review_required")
        save(self.db.path / "site.json", self.original)
        self.db.put("operation", "earlier", dict(status="unknown"))
        self.assertEqual(adoption.preview(self.profile)["code"], "site_in_use")

    def test_unverified_backup_never_stops_manager(self):
        choice = adoption.preview(self.profile)
        with patch.object(adoption.Docker, "run", return_value={"state":"invalid"}), \
             patch.object(adoption.Docker, "stop_old") as stop:
            result = adoption.apply(self.profile, choice["fingerprint"], "op-3")
            stop.assert_not_called()
        self.assertEqual(result["code"], "restore_unverified")
        self.assertFalse(self.home.exists())
        self.assertEqual(self.db.base_site(), self.original)

    def test_start_failure_restores_old_configuration(self):
        choice = adoption.preview(self.profile)
        trial = dict(state="verified",artifact=self.profile["sha256"])

        def start(db, engine, data, revision, mark):
            mark("starting_pairs")
            save(db.path / "site.json", dict(changed=True))
            raise Refusal("candidate_unavailable")

        with patch.object(adoption.Docker, "run", return_value=trial), \
             patch.object(adoption.Docker, "stop_old") as stop, \
             patch.object(adoption.Docker, "start_old") as restart, \
             patch.object(adoption, "_activate", side_effect=start):
            result = adoption.apply(self.profile, choice["fingerprint"], "op-4")
            stop.assert_called_once()
            restart.assert_called_once()
        self.assertEqual(result["recovery"], "restored")
        self.assertEqual(self.db.base_site(), self.original)

    def test_changed_legacy_identity_never_restarts_someone_elses_manager(self):
        choice = adoption.preview(self.profile)
        trial = dict(state="verified",artifact=self.profile["sha256"])
        with patch.object(adoption.Docker, "run", return_value=trial), \
             patch.object(adoption_docker, "inspect", return_value={"id":"8"*64}), \
             patch.object(adoption_docker, "_docker") as docker:
            result = adoption.apply(self.profile, choice["fingerprint"], "op-conflict")
            docker.assert_not_called()
        self.assertEqual(result, dict(state="failed", code="manager_identity_changed"))
        self.assertFalse(self.home.exists())

    def test_uncertain_activation_never_restarts_a_second_writer(self):
        choice = adoption.preview(self.profile)
        trial = dict(state="verified", artifact=self.profile["sha256"])
        def lost_reply(db, engine, data, revision, mark):
            mark("activating")
            raise TimeoutError()

        with patch.object(adoption.Docker, "run", return_value=trial), \
             patch.object(adoption.Docker, "stop_old"), \
             patch.object(adoption.Docker, "start_old") as restart, \
             patch.object(adoption, "_activate", side_effect=lost_reply):
            result = adoption.apply(self.profile, choice["fingerprint"], "op-5")
            restart.assert_not_called()
        self.assertEqual(result["state"], "unknown")
        self.assertEqual(self.db.base_site(), self.original)

    @unittest.skipUnless(os.getenv("LOOM_RESTORE_DATABASE_URL"), "dedicated restore database required")
    def test_real_restore_and_claim_roll_back_exactly_one_identity(self):
        with closing(Store(self.root / "other")) as other:
            other.put("project", "foreign", dict(name="not-in-scope"))
        folder = self.root / "restore"
        adoption_backup.snapshot(self.db, folder)
        self.assertNotIn(b"not-in-scope", (folder / "journal.copy").read_bytes())
        self.assertTrue(adoption_backup.unchanged(self.db, folder))
        live = os.environ["LOOM_DEVOPS_DATABASE_URL"]
        url = os.environ["LOOM_RESTORE_DATABASE_URL"]
        with self.assertRaisesRegex(Refusal, "empty_restore_database_required"):
            adoption_backup.restore(folder, live)
        self.home.mkdir()
        revision, data = adoption._stage(self.profile, adoption.Docker(self.profile))
        with patch.dict(os.environ, LOOM_CLUSTER_NODES="a,b"):
            receipt = adoption_backup.rehearse(folder, url, self.home,
                                             ["operator", revision, "server=a"], data)
        self.assertEqual(receipt["records"], 1)
        self.assertEqual(receipt["artifact"], self.profile["sha256"])
        self.assertTrue(adoption_backup.unchanged(self.db, folder))
        with psycopg.connect(url) as conn:
            self.assertIsNone(conn.execute("SELECT to_regnamespace('loom_devops')").fetchone()[0])
        (folder / "journal.copy").write_bytes(b"")
        with self.assertRaisesRegex(Refusal, "journal_changed"):
            adoption_backup.restore(folder, url)
