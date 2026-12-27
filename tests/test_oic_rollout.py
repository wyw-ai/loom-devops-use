"""Receipt, admission and replay checks on local OIC's atomic pool transition."""
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from providers import local_oic, official_apps
from sdk.contract import Refusal, digest
from sdk.manifest import snapshot


class Rollout(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name).resolve()
        self.conf = dict(provider="oic", local=dict(
            binary=str(root / "oic"), config=str(root / "oic.yaml"), host="lab", channel="lab",
            state_dir=str(root / "receipts")), package="registry", instance="mirror", releases={},
            config=dict(source="lab", postgres_dsn_file=str(root / "dsn")))
        self.slot = dict(local_service="registry", units={"registry": self.conf}, max_replicas=5)
        self.old, self.new = self.release("old"), self.release("new")
        self.row = dict(instance_id="mirror", package="registry", owner="local", autostart=True,
                        ready=True, registered=True, exports=dict(actions=["search_packages"]),
                        revision=digest(["instance"]))
        self.package = self.app(self.old)
        self.conf["adoption"] = dict(sha256=self.package["sha256"], revision=self.row["revision"])
        self.applied = 0
        self.preview = {}
        self.lose_reply = False
        cli = patch.object(local_oic, "_cli", side_effect=self.command)
        cli.start()
        self.addCleanup(cli.stop)

    def release(self, value):
        path = self.root / value / "app.yaml"
        path.parent.mkdir()
        path.write_text(value)
        pin = snapshot(path.parent)
        self.conf["releases"][pin] = str(path)
        return pin

    def app(self, version):
        return dict(name="registry", source=self.conf["releases"][version], sha256=digest([version]))

    def command(self, local, *args, settings=None):
        if args == ("status",):
            return dict(instance_ref="oic", running=True, status=dict(host_id="lab", channel_id="lab"))
        if args == ("inspect", "registry"):
            return dict(self.package, instances=[deepcopy(self.row)], references=["mirror"])
        if args == ("validate", self.conf["releases"][self.old]):
            return dict(valid=True, app="registry")
        self.assertEqual(args[:3], ("app", "rollout", "mirror"))
        self.assertEqual(args[4:6], ("--revision", self.row["revision"]))
        app = self.app(snapshot(Path(args[3]).parent))
        dry = args[6] == "--dry-run"
        result = dict(app, dry_run=dry, exports_compatible=True, host="lab", channel="lab",
                      instance_id="mirror", package="registry", previous_revision=self.row["revision"],
                      revision=digest([self.row["revision"], app, settings]),
                      instance_exports=self.row["exports"], replicas=settings["replicas"], rollout=settings)
        if dry:
            return result | self.preview
        self.assertEqual(args[6:], ("--sha256", result["sha256"]))
        self.applied += 1
        self.package = app
        self.row.update(revision=result["revision"], rollout=settings,
                        ready_replicas=settings["replicas"], replicas=settings["replicas"])
        if self.lose_reply:
            raise Refusal("outcome_unknown")
        return dict(result, installed=True)

    def invoke(self, intent="apply", version=None, count=1, key="op"):
        policy = local_oic.rollout_policy(self.slot, {"replicas": count}, intent, key)
        local_oic.reconcile(self.conf, intent, "registry", version or self.old, rollout=policy)

    def test_first_explicit_handoff_can_use_pool_without_stopping_old_worker(self):
        self.invoke(version=self.new, count=2)
        self.assertEqual(self.applied, 1)
        self.assertEqual(self.package, self.app(self.new))
        self.assertEqual(self.row["ready_replicas"], 2)

    def test_lost_release_reply_recovers_only_the_expected_revision_and_policy(self):
        self.invoke()
        self.lose_reply = True
        with self.assertRaisesRegex(Refusal, "outcome_unknown"):
            self.invoke(version=self.new)
        for field, value in (("revision", "b"*64), ("rollout", {}), ("exports", {"actions": ["admin"]})):
            with patch.dict(self.row, {field: value}), self.assertRaises(Refusal):
                self.invoke(version=self.new)
        self.invoke(version=self.new)
        self.assertEqual(self.applied, 2)

    def test_mismatched_preview_never_changes_the_running_package(self):
        self.invoke()
        for field, value in (("host", "other"), ("channel", "other"), ("source", "other"),
                             ("previous_revision", "b"*64), ("exports_compatible", False),
                             ("instance_exports", None), ("replicas", 2), ("rollout", {})):
            self.preview = {field: value}
            with self.subTest(field=field), self.assertRaises(Refusal):
                self.invoke(version=self.new)
        self.assertEqual(self.applied, 1)
        self.assertEqual(self.package, self.app(self.old))

    def test_replay_scale_and_restart_and_no_silent_downgrade(self):
        self.invoke()
        self.invoke("restart")
        self.invoke("restart")
        self.invoke("scale", count=5)
        self.invoke("scale", count=5)
        self.assertEqual(self.applied, 3)
        self.assertTrue(self.row["rollout"]["restart_id"])
        with self.assertRaisesRegex(Refusal, "scale_unsupported"):
            self.invoke("scale", count=6)
        with self.assertRaisesRegex(Refusal, "replica_policy_required"):
            local_oic.reconcile(self.conf, "apply", "registry", self.new)

    def test_old_listener_needs_explicit_transfer(self):
        with self.assertRaisesRegex(Refusal, "chat_listener_migration_required"):
            local_oic.reconcile(self.conf, "apply", "registry", self.old,
                                rollout=dict(http_port=7841, replicas=1))
        self.assertEqual(self.applied, 0)

    def test_registry_migration_requires_a_separate_directory_and_private_file(self):
        (self.root / "releases.json").write_text("[]")
        with self.assertRaisesRegex(Refusal, "registry_migration_required"):
            official_apps._check_legacy_registry(self.root)
        for path in ("relative", str(self.root / "release" / "dsn")):
            with self.assertRaisesRegex(Refusal, "invalid_data_path"):
                official_apps._registry_file(path, (self.root / "release",))
