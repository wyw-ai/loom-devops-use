"""A Compose service can be observed without adopting its runtime lifecycle."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from providers import live_inventory as inv
from sdk.contract import Refusal, compact, digest
from sdk.manifest import sha


class ObservedContainers(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.src = self.root / "source"
        self.src.mkdir()
        self.file = self.src / "main.py"
        self.file.write_text("private-value")
        self.image = "sha256:" + digest("image")
        self.mount = dict(Source=str(self.src), Destination="/app", Type="bind", RW=False)
        self.api = dict(id=digest("api"), name="/team-api", image=self.image, running=True,
                        mode="team_default", networks={"team_default": {"NetworkID": "n", "Aliases": ["a", "b"]}},
                        mounts=[self.mount, dict(Type="volume", Name="state", Destination="/data", RW=True)],
                        ports={}, project="team", service="api", hash=digest("settings"), health="healthy")
        self.sidecar = dict(self.api, service="helper", id=digest("helper"), name="/team-helper",
                            mode="container:" + self.api["id"], networks={})
        self.rows = {"api": self.api, "helper": self.sidecar}
        docker = patch.object(inv.runtime, "docker", side_effect=self.docker)
        docker.start()
        self.addCleanup(docker.stop)

    def docker(self, cmd, *args, **kwargs):
        if cmd == "ps":
            self.assertIn("label=com.docker.compose.project=team", args)
            return self.rows[args[-1].rsplit("=", 1)[1]]["id"]
        if cmd == "inspect":
            for forbidden in (".Config.Env", ".Config.Cmd", ".State.Health.Log"):
                self.assertNotIn(forbidden, args[-2])
            row = next(r for r in self.rows.values() if r["id"] == args[-1])
            return compact([row[k] for k in ("id", "name", "image", "running", "mode", "networks",
                                             "mounts", "ports", "project", "service", "hash", "health")])
        if cmd == "image" and args[0] == "inspect":
            return self.image
        self.fail("Unexpected runtime command")

    def enroll(self, name="api", **fields):
        result = inv.capture_container("team", name, **fields)
        self.obs = dict(project="team", files=result["files"], identity=result["identity"], **fields)
        self.conf = dict(provider="docker", observation=self.obs)
        slot = dict(project="service", units={name: self.conf})
        self.site = {"environments": {"test": {"slots": {"one": slot}}}}
        self.dep = dict(environment="test", name="one", project="service")
        doc = dict(units={name: dict(provider="docker", artifact="img")}, artifacts={"img": {"kind": "image"}})
        self.rel = dict(project="service", spec=dict(sequence=[name], document=doc), artifacts={"img": self.image})
        return result

    def read(self):
        rows = inv.observe(self.site, self.dep, self.rel)["units"]
        self.assertEqual(len(rows), 1)
        result, = rows.values()
        self.assertNotIn(str(self.root), str(result))
        self.assertNotIn("private-value", str(result))
        self.assertFalse(result["rollback_verified"])
        return result

    def test_read_only_receipt_is_stable_and_not_a_rollback_certificate(self):
        result = self.enroll(source_files=[str(self.file)])
        self.assertEqual(result, dict(state="match", reason="verified", digest=self.image, ready=True,
                                      container=dict(target=digest("team-api"), instance=digest(self.api["id"])),
                                      identity=self.obs["identity"], files=[sha(self.file)], rollback_verified=False))
        self.assertNotIn(self.api["id"], compact(result))
        self.assertNotIn("team-api", compact(result))
        self.api["mounts"].reverse()
        self.api["networks"]["team_default"]["Aliases"].reverse()
        self.assertEqual(self.read(), result)
        self.file.write_text("updated")
        self.assertEqual(self.read()["reason"], "source_changed")

    def test_identity_and_expected_image_are_checked_separately(self):
        self.enroll()
        for field, change in (("id", digest("recreated")), ("name", "/renamed"), ("hash", digest("new")),
                              ("ports", {"9000/tcp": []}), ("networks", {"other": {}}), ("mounts", [])):
            with self.subTest(field=field), patch.dict(self.api, {field: change}):
                self.assertEqual(self.read()["reason"], "identity_changed")
        self.rel["artifacts"]["img"] = "sha256:" + digest("another")
        self.assertEqual(self.read()["reason"], "image_changed")

    def test_network_namespace_must_belong_to_the_named_sibling(self):
        with self.assertRaises(Refusal):
            inv.capture_container("team", "helper")
        captured = self.enroll("helper", peer="api")
        self.assertEqual(self.read(), captured)
        self.api["id"] = digest("replacement")
        self.assertEqual(self.read()["reason"], "network_changed")
        self.sidecar["mode"] = "container:" + self.api["id"]
        self.assertEqual(self.read()["reason"], "identity_changed")

    def test_no_fallback_from_failed_health_to_healthy_oic(self):
        local = dict(host="worker", channel="main", config="private-value")
        state = dict(running=True, instance_ref="oic", status=dict(host_id="worker", channel_id="main"))
        self.api["health"] = None
        with self.assertRaises(Refusal):
            inv.capture_container("team", "api")
        with patch.object(inv.local_oic, "_cli", return_value=state) as cli:
            self.enroll(local=local)
            cli.assert_called_once_with(local, "status")
            state["status"]["host_id"] = "another"
            self.assertEqual(self.read()["state"], "unknown")
            self.api["health"] = "unhealthy"
            cli.reset_mock()
            self.assertEqual(self.read()["state"], "drift")
            cli.assert_not_called()

    def test_absent_ambiguous_unreadable_and_stopped_fail_closed(self):
        self.enroll()
        for change in (dict(id=""), dict(id="a\nb"), dict(running=False), dict(hash=None),
                       dict(service="another"), dict(image="sha256:" + digest("missing"))):
            with self.subTest(change=change), patch.dict(self.api, change):
                self.assertNotEqual(self.read()["state"], "match")
        with patch.object(inv.runtime, "docker", side_effect=PermissionError("private-value")):
            self.assertEqual(self.read()["state"], "unknown")

    def test_requires_visible_read_only_bind_with_regular_absolute_file(self):
        other = self.root / "external"
        other.write_text("private-value")
        for path in ("main.py", self.src, other, self.src / "../external", self.src / "absent"):
            with self.subTest(path=path), self.assertRaises(Refusal):
                inv.capture_container("team", "api", source_files=[str(path)])
        self.mount["RW"] = True
        with self.assertRaises(Refusal):
            inv.capture_container("team", "api", source_files=[str(self.file)])
        self.mount["RW"] = False
        self.api["mounts"].append(dict(Type="volume", Name="shadow", Destination="/app/main.py", RW=True))
        with self.assertRaises(Refusal):
            inv.capture_container("team", "api", source_files=[str(self.file)])
        self.mount.update(Source=str(self.file), Destination="/direct")
        self.assertEqual(self.enroll(source_files=[str(self.file)])["files"], [sha(self.file)])

    def test_rejects_symlink_inside_bind(self):
        alias = self.src / "alias.py"
        try:
            alias.symlink_to(self.file)
        except OSError:
            self.skipTest("No permission to create symbolic links")
        with self.assertRaises(Refusal):
            inv.capture_container("team", "api", source_files=[str(alias)])
