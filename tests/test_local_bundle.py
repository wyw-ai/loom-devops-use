import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from providers import local_bundle
from sdk.contract import Refusal, digest
from sdk.manifest import snapshot


class LocalBundle(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.source = self.root / "bundle"
        self.source.mkdir()
        (self.source / "bundle.yaml").write_text("bundle")
        self.version = snapshot(self.source)
        self.path = str(self.source / "bundle.yaml")
        self.local = dict(binary=str(self.root / "oic"), config=str(self.root / "oic.yaml"),
                          host="lab", channel="lab", state_dir=str(self.root / "receipts"))
        self.service = dict(name="workspace-manager", actions=["list_workspaces"])
        self.manager = dict(name="workspace-manager", instance_id="workspace-manager",
                            package="workspace", owner="local", revision="",
                            exports=dict(instance_ref="workspace-manager", actions=["list_workspaces"]),
                            ready=True, registered=True,
                            published=True, autostart=True)
        self.manager["revision"] = local_bundle._transition_revision(self.manager, {}, "")
        self.view = dict(host="lab", channel="lab", bundle="workspace", sha256=digest("tree1"),
                         packages=[dict(name=name, source=self.path, registry=None, sha256=digest("tree1"))
                                   for name in ("workspace", "filesystem", "shell", "skills")],
                         instances=[self.manager])
        self.conf = dict(provider="oic", local=self.local, package="bundle:workspace",
                         instance="workspace-manager", service=self.service,
                         bundle_packages=["workspace", "filesystem", "shell", "skills"],
                         releases={self.version: self.path}, inputs={},
                         adoption=dict(sha256=self.view["sha256"], revision=self.manager["revision"]))
        self.effects = []
        self.lost = ""
        self.installed = True
        self.package_queries = 0
        cli = patch.object(local_bundle, "_cli", side_effect=self.command)
        self.cli = cli.start()
        self.addCleanup(cli.stop)

    def command(self, local, *args, settings=None):
        cmd = args[0]
        if cmd == "status":
            return dict(instance_ref="oic", running=True, pid=123,
                        status=dict(host_id="lab", channel_id="lab"))
        if cmd == "packages":
            self.package_queries += 1
            return dict(bundles=[])
        if cmd == "inspect":
            if not self.installed:
                return None
            return dict(self.view, instances=[dict(self.manager)])
        if cmd == "install":
            self.installed = True
            return dict(installed=True, sha256=self.view["sha256"])
        if cmd == "upgrade":
            if args[-1] == "--dry-run":
                return self.plan
            self.assertEqual(args[-2:], ("--sha256", self.plan["sha256"]))
            self.assertFalse(self.manager["autostart"])
            self.effects.append(cmd)
            self.view.update(sha256=self.plan["sha256"], packages=self.plan["packages"])
            return dict(self.view, installed=True)
        if cmd == "app":
            action = args[1]
            self.effects.append(action)
            running = action == "start"
            previous = self.manager["revision"]
            self.manager.update(autostart=running, ready=running, registered=running,
                                published=running)
            self.manager["revision"] = local_bundle._transition_revision(
                self.manager, {}, previous)
            if self.lost == action:
                self.lost = ""
                raise Refusal("outcome_unknown")
            return dict(self.manager)
        raise AssertionError(args)

    def prepare_upgrade(self):
        local_bundle.reconcile(self.conf, "apply", "bundle:workspace", self.version)
        folder = self.root / "next"
        folder.mkdir()
        path = folder / "bundle.yaml"
        path.write_text("updated")
        version = snapshot(folder)
        self.conf["releases"][version] = str(path)
        self.conf["upgrade_instances"] = ["workspace-manager", "project-filesystem"]
        owner = "manager:" + digest(["workspace-manager", "local", "workspace", "workspace"])
        child = dict(instance_id="project-filesystem", package="filesystem", owner=owner,
                     ready=True, autostart=True)
        self.plan = dict(self.view, dry_run=True, installed=False, worker_started=False,
                         exports_compatible=True, requires_stop=["workspace-manager"],
                         instances=[dict(self.manager), child], sha256=digest("tree2"),
                         packages=[dict(item, source=str(path), sha256=digest("tree2"))
                                   for item in self.view["packages"]])
        return version

    def test_upgrade_stops_only_bound_manager(self):
        version = self.prepare_upgrade()
        local_bundle.reconcile(self.conf, "apply", "bundle:workspace", version)
        self.assertEqual(self.effects, ["stop", "upgrade", "start"])
        local_bundle.reconcile(self.conf, "probe", "bundle:workspace", version)

    def test_check_approvals_before_stopping_manager(self):
        version = self.prepare_upgrade()
        manager, child = self.plan["instances"]
        for row, changes in [
            (manager, dict(exports={"instance_ref": "workspace", "actions": ["list_workspaces"]})),
            (manager, dict(exports={"instance_ref": "workspace-manager", "actions": ["other"]})),
            (manager, dict(revision=digest("unapproved"))),
            (child, dict(owner="local")),
            (child, dict(owner="manager:" + digest("another"))),
            (self.plan, dict(requires_stop=["workspace-manager", "other"])),
            (self.plan, dict(exports_compatible=False)),
            (self.plan["packages"][0], dict(sha256=digest("other"))),
        ]:
            with self.subTest(changes=changes), patch.dict(row, changes), self.assertRaises(Refusal):
                local_bundle.reconcile(self.conf, "apply", "bundle:workspace", version)
            self.assertEqual(self.effects, [])

    def test_old_service_response_cannot_replace_live_exports(self):
        self.manager["service"] = self.service
        self.manager.pop("exports")
        with self.assertRaisesRegex(Refusal, "unexpected_instance"):
            local_bundle.reconcile(self.conf, "apply", "bundle:workspace", self.version)
        self.assertEqual(self.effects, [])

    def test_adopt_and_probe_do_not_mutate_bundle(self):
        local_bundle.reconcile(self.conf, "apply", "bundle:workspace", self.version)
        local_bundle.reconcile(self.conf, "probe", "bundle:workspace", self.version)
        self.assertEqual(self.effects, [])
        self.assertEqual(len(list(Path(self.local["state_dir"]).glob("*.json"))), 1)

    def test_install_uses_exact_inspect_absence_without_package_listing(self):
        self.installed = False
        self.conf.pop("adoption")
        local_bundle.reconcile(self.conf, "apply", "bundle:workspace", self.version)
        self.assertEqual(self.effects, [])
        self.assertEqual(self.package_queries, 0)
        self.assertEqual(len(list(Path(self.local["state_dir"]).glob("*.json"))), 1)

    def test_adoption_rejects_revision_mismatch(self):
        self.conf["adoption"]["revision"] = "0" * 64
        with self.assertRaisesRegex(Refusal, "unexpected_instance"):
            local_bundle.reconcile(self.conf, "apply", "bundle:workspace", self.version)
        self.assertEqual(self.effects, [])

    def test_restart_changes_only_manager_instance(self):
        local_bundle.reconcile(self.conf, "apply", "bundle:workspace", self.version)
        local_bundle.reconcile(self.conf, "restart", "bundle:workspace", self.version)
        self.assertEqual(self.effects, ["stop", "start"])

    def test_retry_unknown_stop_and_start_preserves_committed_revision(self):
        local_bundle.reconcile(self.conf, "apply", "bundle:workspace", self.version)
        for action, running in (("stop", False), ("start", True)):
            self.lost = action
            with self.assertRaisesRegex(Refusal, "outcome_unknown"):
                local_bundle.reconcile(self.conf, action, "bundle:workspace", self.version)
            self.assertEqual(self.manager["autostart"], running)
            local_bundle.reconcile(self.conf, action, "bundle:workspace", self.version)
            self.assertEqual(self.manager["ready"], running)
            self.assertEqual(self.effects.count(action), 1)


if __name__ == "__main__":
    unittest.main()
