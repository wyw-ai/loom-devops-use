"""Offline fixtures: the observational path must never run a lifecycle command."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from providers import live_inventory as inv
from sdk.contract import Refusal, compact, digest
from sdk.manifest import sha, snapshot

IMAGE = "sha256:" + "a" * 64
OTHER = "sha256:" + "f" * 64


class Inventory(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.slot = {"project": "orders"}
        self.dep = {
            "deployment": "d1",
            "project": "orders",
            "release_id": "r1",
            "environment": "test",
            "name": "default",
        }
        self.site = {"environments": {"test": {"slots": {"default": self.slot}}}}
        self.rel = {"project": "orders", "release_id": "r1", "revision": "v1", "source": "reviewed"}

    def observe(self):
        result = inv.observe(self.site, self.dep, self.rel)
        self.assertNotIn(str(self.root), str(result))
        self.assertNotIn("private-value", str(result))
        return result["units"]


class LocalOIC(Inventory):
    def setUp(self):
        super().setUp()
        self.local = {
            "config": str(self.root / "config.yaml"),
            "binary": str(self.root / "oic"),
            "host": "machine",
            "channel": "operations",
            "state_dir": str(self.root),
        }
        pkg = self.root / "pkg"
        pkg.mkdir()
        self.source = pkg / "app.yaml"
        self.source.write_text("offline")
        self.pin = snapshot(pkg)
        self.sha = digest("installed-tree")
        self.conf = {
            "provider": "oic",
            "local": self.local,
            "instance": "reader",
            "package": "orders",
            "config": {"setting": "private-value"},
            "releases": {self.pin: str(self.source)},
        }
        self.slot.update(units={"api": self.conf})
        doc = {
            "units": {"api": {"provider": "oic", "artifact": "app"}},
            "artifacts": {"app": {"package": "orders", "source": "offline", "version": self.pin}},
        }
        self.rel.update(spec={"sequence": ["api"], "document": doc}, artifacts={"app": self.pin})
        self.row = {
            "instance_id": "reader",
            "owner": "local",
            "package": "orders",
            "revision": digest("r1"),
            "ready": True,
            "registered": True,
            "published": False,
            "autostart": True,
        }
        self.view = {
            "name": "orders",
            "references": ["reader"],
            "source": str(self.source),
            "instances": [self.row],
            "sha256": self.sha,
        }
        key = digest([self.local["config"], "machine", "operations", "orders"])
        self.path = self.root / (key + ".json")
        self.record = {
            "binding": digest([None, "reader", self.conf["config"]]),
            "packages": [{"sha256": self.sha, "digest": self.pin}],
            "revision": self.row["revision"],
        }
        self.path.write_text(compact(self.record))
        self.valid = True
        mock = patch.object(inv.local_oic, "_cli", side_effect=self.cli)
        self.calls = mock.start()
        self.addCleanup(mock.stop)

    def cli(self, local, *args):
        self.assertEqual(local, self.local)
        if args == ("status",):
            return {
                "running": True,
                "instance_ref": "oic",
                "status": {"host_id": "machine", "channel_id": "operations"},
            }
        if args == ("inspect", "orders"):
            return self.view
        if args == ("validate", str(self.source)):
            if not self.valid:
                raise Refusal("provider_failed", details="private-value")
            return {"valid": True, "app": "orders"}
        self.fail("unexpected command")

    def test_receipt_maps_exact_hashes_without_mutating_any_record(self):
        unit = self.observe()["api"]
        self.assertEqual(unit["digest"], self.pin)
        self.assertEqual(unit["package_sha256"], self.sha)
        self.assertTrue(unit["ready"] and unit["rollback_verified"])
        self.assertEqual(unit["state"], "match")
        self.assertEqual(self.path.read_text(), compact(self.record))
        self.assertEqual(self.calls.call_count, 3)

    def test_missing_permissions_do_not_prove_absence(self):
        self.view = None
        self.assertEqual(self.observe()["api"]["state"], "absent")
        self.calls.side_effect = PermissionError("private-value")
        self.assertEqual(self.observe()["api"]["state"], "unknown")

    def test_installed_legacy_app_cannot_be_assumed_reinstallable(self):
        self.valid = False
        unit = self.observe()["api"]
        self.assertTrue(unit["ready"])
        self.assertFalse(unit["rollback_verified"])
        self.assertEqual(unit["reason"], "rollback_unverified")

    def test_reject_conflicting_or_stale_evidence(self):
        for obj, key, value, reason in (
            (self.row, "revision", "c" * 64, "revision_changed"),
            (self.row, "registered", False, "not_ready"),
            (self.row, "ready", False, "not_ready"),
            (self.view, "sha256", "e" * 64, "package_changed"),
            (self.view, "source", "private-value", "package_changed"),
            (self.view, "instances", [self.row, self.row], "ambiguous_instance"),
            (self.row, "owner", "elsewhere", "identity_changed"),
            (self.conf, "config", {"setting": "changed"}, "identity_changed"),
        ):
            with self.subTest(key=key), patch.dict(obj, {key: value}):
                unit = self.observe()["api"]
                self.assertEqual((unit["state"], unit["reason"]), ("drift", reason))
                self.assertFalse(unit["rollback_verified"])

    def test_no_automatic_adoption_or_repair(self):
        self.path.unlink()
        self.assertEqual(self.observe()["api"]["reason"], "missing_receipt")
        self.assertFalse(self.path.exists())
        self.record["pending_rollout"] = {"revision": self.row["revision"]}
        self.path.write_text(compact(self.record))
        self.assertEqual(self.observe()["api"]["state"], "unknown")
        self.assertEqual(self.path.read_text(), compact(self.record))

    def test_no_fallback_to_unowned_commands(self):
        self.conf["argv"] = ["private-value"]
        self.assertEqual(self.observe()["api"]["state"], "unknown")
        self.calls.assert_not_called()
        self.conf.pop("local")
        self.assertEqual(self.observe()["api"]["reason"], "unsupported_provider")
        self.calls.assert_not_called()

    def test_approved_adoption_without_receipt_checks_every_pin_and_never_writes(self):
        self.conf["adoption"] = {"sha256": self.sha, "revision": self.row["revision"]}
        self.path.unlink()
        unit = self.observe()["api"]
        self.assertEqual((unit["state"], unit["ownership"]), ("match", "adoption"))
        self.assertFalse(self.path.exists())
        with patch.dict(self.view, source="private-value"):
            self.assertEqual(self.observe()["api"]["state"], "drift")
        for key in ("sha256", "revision"):
            with patch.dict(self.conf["adoption"], {key: "c" * 64}):
                self.assertEqual(self.observe()["api"]["state"], "drift")
        self.path.write_text(compact(dict(self.record, revision="e" * 64)))
        self.assertEqual(self.observe()["api"]["reason"], "revision_changed")
        self.path.write_text("{")
        self.assertEqual(self.observe()["api"]["state"], "unknown")

    def test_adopted_bundle_requires_expected_members_and_publication(self):
        source = self.source.with_name("bundle.yaml")
        self.source.rename(source)
        pin = snapshot(source.parent)
        self.conf.update(
            package="bundle:desk",
            service={"name": "reader", "actions": ["read"]},
            bundle_packages=["files"],
            releases={pin: str(source)},
            adoption={"sha256": self.sha, "revision": self.row["revision"]},
        )
        self.rel["artifacts"]["app"] = pin
        self.rel["spec"]["document"]["artifacts"]["app"].update(package="bundle:desk", version=pin)
        self.row.update(package="files", exports={"instance_ref": "reader", "actions": ["read"]})
        self.view.update(
            bundle="desk",
            host="machine",
            channel="operations",
            installed=True,
            packages=[{"name": "files", "source": str(source), "sha256": self.sha}],
        )

        def bundle(local, *args):
            return self.view if args == ("inspect", "bundle:desk") else self.cli(local, *args)

        self.calls.side_effect = bundle
        self.assertEqual(self.observe()["api"]["reason"], "not_ready")
        self.row["published"] = True
        unit = self.observe()["api"]
        self.assertEqual(unit["state"], "match")
        self.assertFalse(unit["rollback_verified"])
        self.view["packages"][0]["name"] = "another"
        self.assertEqual(self.observe()["api"]["reason"], "identity_changed")

    def test_tampered_snapshot_prevents_validation(self):
        self.source.write_text("tampered")
        self.assertEqual(self.observe()["api"]["reason"], "source_changed")
        self.assertEqual(self.calls.call_count, 2)


class Compose(Inventory):
    def setUp(self):
        super().setUp()
        self.slot.update(compose="lab", services=["web", "helper"])
        steps = [
            {"service": n, "image": IMAGE, "url": "http://127.0.0.1:9090/health"} for n in self.slot["services"]
        ]
        self.rel.update(
            artifacts={"web": IMAGE, "helper": IMAGE},
            spec={"sequence": ["web", "helper"], "compose": {"project": "lab", "steps": steps}},
        )
        self.source = self.root / "compose.yaml"
        self.source.write_text(
            compact(
                {
                    "services": {
                        "web": {"image": IMAGE, "volumes": ["/private-value:/target:ro"]},
                        "helper": {"image": IMAGE, "network_mode": "service:web"},
                    }
                }
            )
        )
        self.rel["digest"] = snapshot(self.root)
        self.rel["spec"]["compose"]["compose_sha256"] = sha(self.source)
        self.site["sources"] = {
            "reviewed": {
                "project": "orders",
                "revisions": {"v1": {"path": str(self.root), "digest": self.rel["digest"]}},
            }
        }
        self.web = [
            "b" * 64,
            "/lab-web",
            IMAGE,
            True,
            "lab_default",
            {"lab_default": {}},
            [{"Destination": "/target", "Type": "bind", "Source": "/private-value", "RW": False}],
            {},
            "lab",
            "web",
            "5" * 64,
            "healthy",
        ]
        self.helper = [
            "c" * 64,
            "/lab-helper",
            IMAGE,
            True,
            "container:" + self.web[0],
            {},
            [],
            {},
            "lab",
            "helper",
            "6" * 64,
            "healthy",
        ]
        self.ids = {"web": self.web[0], "helper": self.helper[0]}
        mock = patch.object(inv.runtime, "docker", side_effect=self.docker)
        self.calls = mock.start()
        self.addCleanup(mock.stop)
        cli = patch.object(inv.runtime, "command", side_effect=self.compose_command)
        self.commands = cli.start()
        self.addCleanup(cli.stop)

    def compose_command(self, argv, timeout):
        if argv == ["docker", "compose", "version"]:
            return "v2"
        self.assertEqual(argv[-2:], ["config", "--hash=*"])
        self.assertIn(str(self.source), argv)
        return "web " + "5" * 64 + "\nhelper " + "6" * 64

    def docker(self, cmd, *args, **kwargs):
        if cmd == "ps":
            self.assertIn("label=com.docker.compose.project=lab", args)
            return self.ids[args[-1].rsplit("=", 1)[1]]
        if cmd == "inspect":
            self.assertNotIn(".Config.Env", args[-2])
            self.assertIn(args[-1], self.ids.values())
            return compact(self.web if args[-1] == self.web[0] else self.helper)
        if cmd == "image" and args[0] == "inspect":
            return IMAGE
        self.fail("unexpected command")

    def test_components_are_observed_independently(self):
        self.assertEqual([u["state"] for u in self.observe().values()], ["match", "match"])
        self.web[2] = OTHER
        units = self.observe()
        self.assertEqual(units["web"]["reason"], "image_changed")
        self.assertEqual(units["web"]["digest"], OTHER)
        self.assertEqual(units["helper"]["state"], "match")

    def test_refuse_changed_network_owner_or_mounts(self):
        self.helper[4] = "container:" + "f" * 64
        self.web[6][0]["RW"] = True
        units = self.observe()
        self.assertEqual(units["web"]["reason"], "mounts_changed")
        self.assertEqual(units["helper"]["reason"], "network_changed")

    def test_container_replacement_invalidates_prior_observation(self):
        before = self.observe()
        self.helper[0] = self.ids["helper"] = "d" * 64
        after = self.observe()
        self.assertEqual(before["web"], after["web"])
        self.assertNotEqual(before["helper"]["identity"], after["helper"]["identity"])

    def test_explicit_absence_and_ambiguous_container(self):
        self.ids.update(web="", helper="c" * 64 + "\n" + "d" * 64)
        units = self.observe()
        self.assertEqual(units["web"]["state"], "absent")
        self.assertEqual(units["helper"]["reason"], "ambiguous_instance")

    def test_scope_checked_before_any_external_calls(self):
        self.slot["compose"] = "unrelated"
        self.assertEqual(self.observe()["web"]["reason"], "topology_changed")
        self.calls.assert_not_called()

    def test_bad_snapshot_never_authorizes_rollback(self):
        self.source.write_text("changed")
        observed = self.observe()["web"]
        self.assertEqual((observed["state"], observed["rollback_verified"]), ("unknown", False))
        self.commands.assert_not_called()

    def test_same_image_different_config_does_not_match(self):
        self.web[10] = "f" * 64
        self.assertEqual(self.observe()["web"]["reason"], "configuration_changed")
        self.commands.side_effect = PermissionError("private-value")
        self.assertEqual(self.observe()["helper"]["state"], "unknown")

    def test_external_compose_input_is_not_resolved_for_hashing(self):
        doc = {"services": {"web": {"image": IMAGE, "env_file": "private-value"}}}
        self.assertEqual(inv._config_hashes(self.root, doc, {}), {})
        self.commands.assert_not_called()

    def test_wrong_container_identity_cannot_be_used(self):
        self.web[8] = "another-project"
        self.assertEqual(self.observe()["web"]["state"], "unknown")


class Replicas(Inventory):
    def setUp(self):
        super().setUp()
        self.site["network"] = {"namespace": "lab"}
        conf = {
            "provider": "docker",
            "network": "lab-apps",
            "members": [{"name": "blue", "port": 9801}, {"name": "green", "port": 9802}],
        }
        self.slot["units"] = {"web": conf}
        doc = {
            "units": {"web": {"provider": "docker", "artifact": "image"}},
            "endpoints": {"http": {"unit": "web", "port": 8080, "health": "/health"}},
            "artifacts": {"image": {"kind": "image", "source": "registry"}},
        }
        self.rel.update(spec={"sequence": ["web"], "document": doc}, artifacts={"image": IMAGE})
        self.rows = {}
        for slot in inv.replicas._slots(self.site, self.dep, "web", conf, doc["endpoints"]["http"]):
            self.rows[slot["name"]] = {
                "Id": digest(slot["name"]),
                "Image": IMAGE,
                "Name": "/" + slot["name"],
                "State": {"Running": True},
                "Config": {"Labels": slot["labels"]},
                "HostConfig": {
                    "NetworkMode": "lab-apps",
                    "PortBindings": {"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(slot["local"])}]},
                },
            }
        for name, handler in [
            ("current", self.rows.get),
            ("image_id", lambda name: IMAGE),
            ("probe", lambda url, wait: None),
        ]:
            mock = patch.object(inv.runtime, name, side_effect=handler)
            mock.start()
            self.addCleanup(mock.stop)

    def test_each_member_is_checked_and_inactive_slots_must_not_be_running(self):
        self.assertEqual(self.observe()["web"]["state"], "match")
        green = list(self.rows.values())[1]
        green["Image"] = OTHER
        self.assertEqual(self.observe()["web"]["reason"], "image_changed")
        self.dep["replicas"] = 1
        self.assertEqual(self.observe()["web"]["reason"], "topology_changed")
        green["State"]["Running"] = False
        self.assertEqual(self.observe()["web"]["state"], "match")


if __name__ == "__main__":
    unittest.main()
