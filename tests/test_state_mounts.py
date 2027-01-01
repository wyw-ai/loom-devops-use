"""Independent data and identity selection and fail-closed Docker handoff."""

import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

from providers import live_inventory, replicas, runtime, state_mounts as state
from sdk.contract import Refusal, compact


class PrivateState(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.origin = self.root / "original"
        self.origin.write_text("a" * 32, encoding="ascii")
        self.data = dict(kind="data", target="/data", new={"type": "volume"},
                         candidates={"store": dict(name="Archive", type="volume", source="old-db")})
        self.identity = dict(kind="identity", targets=["/etc/machine-id", "/var/lib/dbus/machine-id"],
                             new=dict(root=str(self.root)), candidates={
                                 "device": dict(source=str(self.origin), hostname="device-1",
                                                mac="02:11:22:33:44:55")})
        self.conf = dict(provider="docker", port=9000, container_port=80, url="http://localhost:9000/",
                         state_mounts=dict(files=self.data, device=self.identity))
        self.slot = dict(units=dict(app=self.conf))
        self.dep = dict(project="example", environment="here", deployment="dep-id", state="new")
        self.db = Mock(site_id="site-test")
        self.db.all.return_value = {}
        self.grant = Mock()
        self.grant.sees.return_value = True

    def choose(self, files="reuse", device="new"):
        requested = dict(app=dict(files=dict(strategy=files), device=dict(strategy=device)))
        pin, choices = state.resolve(self.db, {}, self.grant, self.slot, self.dep, requested)
        self.dep["state_mounts"] = pin
        return state.layout(self.dep, "app", self.conf, {}), choices

    def test_selection_and_plan_are_opaque_and_repeatable(self):
        self.assertEqual(state.resolve(self.db, {}, self.grant, {}, self.dep, {}), ({}, []))
        with patch.object(runtime, "docker") as docker:
            with self.assertRaisesRegex(Refusal, "state_selection_required") as error:
                state.resolve(self.db, {}, self.grant, self.slot, self.dep, {})
            self.assertEqual([r["kind"] for r in error.exception.details["state_choices"]],
                             ["data", "identity"])
            entries, choices = self.choose()
            self.assertEqual(choices[0]["ref"], "store")
            self.assertEqual(choices[1]["strategy"], "new")
            self.assertEqual(entries[0]["source"], "old-db")
            self.assertNotEqual(entries[1]["source"], str(self.origin))
            self.dep["state"] = "running"
            pin, again = state.resolve(self.db, {}, self.grant, self.slot, self.dep, {})
            self.assertEqual(pin, self.dep["state_mounts"])
            self.assertTrue(all(c["retained"] and c["options"] == ["auto"] for c in again))
            for private in ["old-db", self.root.name, "02:11:22:33:44:55", "device-1"]:
                self.assertNotIn(private, compact([pin, choices, error.exception.details]))
            with self.assertRaisesRegex(Refusal, "state_change_requires_handoff"):
                self.choose("new", "reuse")
            with self.assertRaisesRegex(Refusal, "state_change_requires_handoff"):
                self.choose("auto", "new")
            self.data["candidates"]["store"]["source"] = "other"
            with self.assertRaisesRegex(Refusal, "state_mount_changed"):
                state.resolve(self.db, {}, self.grant, self.slot, self.dep, {})
            docker.assert_not_called()

    def test_cannot_supply_arbitrary_paths_aliases_or_overwrite_existing(self):
        for bad in ({"strategy": "reuse", "ref": "/tmp/data"}, {"strategy": "new", "source": "/"},
                    {"strategy": "auto", "ref": "store"}, {"strategy": "reuse", "ref": "unknown"}):
            with self.assertRaises(Refusal):
                state.resolve(self.db, {}, self.grant, self.slot, self.dep, dict(app=dict(files=bad)))
        self.grant.sees.return_value = False
        with self.assertRaisesRegex(Refusal, "denied") as error:
            self.choose()
        self.assertEqual(error.exception.details, {})
        self.grant.sees.return_value = True
        self.dep["state"] = "running"
        with self.assertRaisesRegex(Refusal, "state_change_requires_handoff"):
            self.choose()
        self.dep["state"] = "new"
        for target in ("/", "/bad,readonly", "/a/../etc", "/etc"):
            self.data["target"] = target
            with self.assertRaises(Refusal):
                self.choose()

    def test_another_deployment_or_replica_cannot_claim_same_state(self):
        self.choose()
        self.db.all.return_value = {"dep-other": dict(self.dep, state="stopped", deployment="dep-other")}
        with self.assertRaisesRegex(Refusal, "state_in_use"):
            self.choose("auto", "auto")
        self.dep.pop("state_mounts")
        self.db.all.return_value = {}
        self.dep["replicas"] = 2
        with self.assertRaisesRegex(Refusal, "state_requires_single_instance"):
            self.choose("new", "new")

    def test_no_writes_if_volume_missing_owned_or_aliases_identity(self):
        entries, _ = self.choose()
        with patch.object(runtime, "docker", side_effect=["", ""]):
            with self.assertRaisesRegex(Refusal, "state_missing"):
                state.prepare(entries, None, {}, initial=True)
        self.assertFalse(Path(entries[1]["source"]).exists())
        vol = compact([dict(Name="old-db", Driver="local", Options=dict(
            type="none", o="bind", device=str(self.root)))])
        with patch.object(runtime, "docker", side_effect=["", "old-db", vol]):
            with self.assertRaisesRegex(Refusal, "overlapping_state_sources"):
                state.prepare(entries, None, {}, initial=True)
        vol = compact([dict(Name="old-db", Driver="local", Mountpoint="/volumes/old-db")])
        peer = compact(dict(id="foreign", mounts=[
            dict(Type="volume", Name="old-db", Source="/volumes/old-db")], networks={}))
        with patch.object(runtime, "docker", side_effect=["foreign", peer, "old-db", vol]):
            with self.assertRaisesRegex(Refusal, "state_in_use"):
                state.prepare(entries, None, {}, initial=True)
        self.assertFalse(Path(entries[1]["source"]).exists())

    def test_reuse_device_and_create_data_then_reject_rw_and_identity_drift(self):
        entries, _ = self.choose("new", "reuse")
        name = entries[0]["source"]
        meta = compact([dict(Name=name, Driver="local", Labels={"loom.state": name},
                             Mountpoint="/volumes/" + name, CreatedAt="original")])
        with patch.object(runtime, "docker", side_effect=["", "", "created", meta]) as docker:
            state.prepare(entries, None, {}, initial=True)
            self.assertEqual(docker.call_args_list[-2].args[:2], ("volume", "create"))
        with patch.object(runtime, "docker", side_effect=["", name, meta.replace("original", "changed")]):
            with self.assertRaisesRegex(Refusal, "state_mount_changed"):
                state.prepare(entries, None, {}, initial=False)
        self.assertEqual(self.origin.read_text(encoding="ascii"), "a" * 32)
        args = state.flags(entries)
        self.assertEqual(sum("readonly" in a for a in args), 2)
        self.assertIn("device-1", args)
        row = self.row(entries)
        state.verify(entries, row, {})
        for change in ("writable", "different_device", "unexpected_volume"):
            wrong = deepcopy(row)
            if change == "writable":
                wrong["Mounts"][1]["RW"] = True
            elif change == "different_device":
                wrong["Config"]["Hostname"] = "different"
            else:
                wrong["Mounts"][0]["Name"] = "different"
            with self.assertRaisesRegex(Refusal, "state_mount_changed"):
                state.verify(entries, wrong, {})

    def row(self, entries):
        mounts = [dict(Type=e["type"], Destination=t, Source=e["source"], Name=e["source"],
                       RW="mac" not in e) for e in entries for t in e["targets"]]
        return dict(Id="1"*64, Image="a", Config=dict(Hostname=entries[1]["hostname"]),
                    State=dict(Running=True), Mounts=mounts, NetworkSettings=dict(
                        Networks=dict(net=dict(MacAddress=entries[1]["mac"]))))

    def test_apply_then_revert_keeps_original_data_and_generated_device(self):
        self.data["new"] = dict(type="bind", root=str(self.root))
        entries, _ = self.choose("new", "new")
        row = self.row(entries)
        release = dict(spec=dict(document=dict(units=dict(app=dict(provider="docker", artifact="app")))),
                       artifacts=dict(app="a"))
        files, machine = (Path(e["source"]) for e in entries)
        with patch.object(runtime, "docker", return_value="") as docker, \
                patch.object(runtime, "current", side_effect=[None, row, dict(row, Image="b"), row]), \
                patch.object(runtime, "probe"):
            runtime.action({}, self.slot, self.dep, release, "app", "apply", "k")
            first = docker.call_args.args
            self.assertTrue(files.is_dir())
            first_identity = machine.read_bytes()
            self.assertRegex(first_identity, b"^[0-9a-f]{32}\n$")
            (files / "sentinel").write_text("kept")
            self.dep["state"] = "running"
            runtime.action({}, self.slot, self.dep, release, "app", "apply", "k")
            self.assertEqual(first, docker.call_args.args)
            docker.assert_any_call("stop", "--time", "-1", row["Id"])
            docker.assert_any_call("rm", row["Id"])
            self.assertEqual((files / "sentinel").read_text(), "kept")
            self.assertEqual(machine.read_bytes(), first_identity)
            with self.assertRaisesRegex(Refusal, "state_in_use"):
                state.prepare(entries, None, {}, initial=True)
            machine.chmod(0o600)
            machine.write_bytes(b"b" * 32 + b"\n")
            with self.assertRaisesRegex(Refusal, "state_mount_changed"):
                state.prepare(entries, None, {}, initial=False)
            machine.unlink()
            with self.assertRaisesRegex(Refusal, "state_path_unavailable"):
                state.prepare(entries, None, {}, initial=False)
            self.assertFalse(machine.exists())

    def test_replica_slot_uses_identical_mounts_and_detects_mount_swap(self):
        self.conf.update(network="local-apps", members=[dict(name="blue", port=9000)])
        entries, _ = self.choose()
        slot, = replicas._slots(dict(network=dict(namespace="local")), self.dep, "app", self.conf,
                                dict(port=80, health="/ready"))
        with patch.object(runtime, "docker") as docker:
            replicas._create(slot, "sha256:" + "a"*64)
            for option in state.flags(entries):
                self.assertIn(option, docker.call_args.args)
        row = self.row(entries)
        row.update(Name="/" + slot["name"], HostConfig=dict(NetworkMode="local-apps",
                   PortBindings={"80/tcp": [dict(HostIp="127.0.0.1", HostPort="9000")]}),
                   Image="sha256:" + "a"*64)
        row["Config"]["Labels"] = slot["labels"]
        with patch.object(runtime, "current", return_value=row):
            self.assertEqual(replicas._owned(slot), row)
            row["Mounts"].pop()
            with self.assertRaisesRegex(Refusal, "state_mount_changed"):
                replicas._owned(slot)


class PrivateDocker(unittest.TestCase):
    def setUp(self):
        self.dep = dict(deployment="dep-id", state="new")
        self.conf = dict(provider="docker", healthcheck="docker", network="lab",
                         health_argv=["python3", "/opt/check.py"])
        self.slot = dict(project="example", units=dict(app=self.conf))
        self.release = dict(project="example", spec=dict(document=dict(units=dict(
            app=dict(provider="docker", artifact="app")))), artifacts=dict(app="a"))
        self.row = dict(Id="1"*64, Image="a", Config=dict(Healthcheck=dict(
            Test=["CMD-SHELL", "python3 /opt/check.py"])), State=dict(
                Running=True, Health=dict(Status="healthy")), HostConfig=dict(NetworkMode="lab"),
                NetworkSettings=dict(Networks={"lab": {}}))

    def action(self):
        runtime.config_for(dict(slots={"test": self.slot}), "test", self.release)
        runtime.action({}, self.slot, self.dep, self.release, "app", "apply", "k")

    def test_launch_closed_network_wait_for_healthy_and_observe(self):
        self.conf["tmpfs_mib"] = {"/tmp": 256}
        self.row["HostConfig"]["Tmpfs"] = {"/tmp": "size=256m,mode=1777"}
        waiting = deepcopy(self.row)
        waiting["State"]["Health"]["Status"] = "starting"
        with patch.object(runtime, "docker", return_value="true bridge lab") as docker, \
                patch.object(runtime, "current", side_effect=[None, waiting, self.row, self.row]), \
                patch.object(runtime.time, "sleep") as sleep, \
                patch.object(live_inventory, "_available", return_value=True):
            self.action()
            args, = [c.args for c in docker.call_args_list if c.args[0] == "run"]
            self.assertNotIn("-p", args)
            self.assertEqual(args[args.index("--tmpfs")+1], "/tmp:size=256m,mode=1777")
            self.assertEqual(args[args.index("--network")+1], "lab")
            self.assertEqual(args[args.index("--health-cmd")+1], "python3 /opt/check.py")
            sleep.assert_called_once()
            result = live_inventory._private_docker(self.dep, "app", self.conf, "a")
            self.assertTrue(result["ready"] and result["rollback_verified"])

    def test_ephemeral_storage_cannot_cover_persistent_data(self):
        self.conf["tmpfs_mib"] = {"/scratch": 32}
        self.conf["state_mounts"] = {"cache": dict(kind="data", target="/scratch/data")}
        with self.assertRaisesRegex(Refusal, "overlapping_state_targets"):
            runtime._private_docker(self.conf)

    def test_no_switch_with_foreign_network_public_ports_or_no_probe(self):
        with patch.object(runtime, "docker", return_value="false bridge lab") as docker, \
                patch.object(runtime, "current", return_value=None):
            with self.assertRaisesRegex(Refusal, "invalid_replica_network"):
                self.action()
            for network in ("host", "bridge", "container:other", ""):
                self.conf["network"] = network
                with self.assertRaisesRegex(Refusal, "invalid_replica_network"):
                    self.action()
            self.conf.update(network="none", port=8080)
            with self.assertRaisesRegex(Refusal, "invalid_probe"):
                self.action()
            self.conf.pop("port")
            self.conf.pop("health_argv")
            docker.return_value = ""
            with self.assertRaisesRegex(Refusal, "probe_missing"):
                self.action()
            self.assertFalse(any(c.args[0] in ("rm", "run") for c in docker.call_args_list))

    def test_recheck_rejects_replaced_container(self):
        waiting = deepcopy(self.row)
        waiting["State"]["Health"]["Status"] = "starting"
        with patch.object(runtime, "current", return_value=dict(self.row, Id="2"*64)), \
                patch.object(runtime.time, "sleep"):
            with self.assertRaisesRegex(Refusal, "unexpected_instance"):
                runtime.private_ready(self.conf, "name", waiting, 10)


class StateHandoff(unittest.TestCase):
    def test_public_preview_switch_and_failed_update_restore_original_state(self):
        from executor.jobs import drain
        from sdk.manifest import snapshot
        from tests.test_management import Trial
        trial = Trial()
        self.addCleanup(trial.doCleanups)
        trial.setUp()
        trial.doc.pop("maintenance")
        trial.doc["units"]["server"]["provider"] = "docker"
        trial.doc["artifacts"]["app"] = dict(kind="image", source="registry", image="sample", version="2")
        for key, rev in trial.site["sources"]["source"]["revisions"].items():
            root = trial.root / key
            (root / "app.json").write_text(compact(trial.doc))
            rev["digest"] = snapshot(root)
        store = dict(kind="data", target="/data", new=dict(type="bind", root=str(trial.root)),
                     candidates=dict(previous=dict(type="bind", source=str(trial.data))))
        trial.slot.pop("data")
        trial.slot["units"]["server"] = dict(provider="docker", port=8080, container_port=80,
                                            url="http://localhost:8080/", state_mounts=dict(cache=store))
        trial.write()
        running = {}
        images = dict(one="sha256:" + "a"*64, two="sha256:" + "b"*64)

        def docker(action, *args):
            if action == "run":
                running.update(Id="1"*64, Image=args[-1], State=dict(Running=True),
                               Mounts=[dict(Destination="/data", Type="bind", Source=str(trial.data), RW=True)])
            elif action == "stop":
                running["State"]["Running"] = False
            elif action == "rm":
                self.assertFalse(running["State"]["Running"])
                running.clear()
            else:
                self.assertEqual(action, "ps")
            return ""

        def probe(*args):
            if running["Image"] == images["two"]:
                raise Refusal("health_failed")

        with patch.object(runtime, "build", side_effect=lambda s, c: {"app": images[c["revision"]]}), \
                patch.object(runtime, "current", side_effect=lambda name: running or None), \
                patch.object(runtime, "docker", side_effect=docker), patch.object(runtime, "probe", probe):
            item, = trial.ask("interaction.options", dict(intent="launch"))["items"]
            request = dict(ref=item["ref"], revision="one")
            blocked = trial.ask("interaction.preview", request)
            self.assertEqual(blocked["code"], "state_selection_required")
            self.assertNotIn(str(trial.data), compact(blocked))
            choice = dict(server=dict(cache=dict(strategy="reuse", ref="previous")))
            ready = trial.ask("interaction.preview", dict(request, state_mounts=choice))
            self.assertEqual(ready["state"], "ready", ready)
            self.assertEqual(ready["state_choices"][0]["ref"], "previous")
            job = trial.ask("interaction.apply", dict(plan_ref=ready["plan_ref"], confirm=True))
            drain(trial.db)
            first = trial.db.get("operation", job["operation_id"])
            self.assertEqual(first["status"], "succeeded", first)
            ref = first["deployment"]
            previous = trial.db.get("deployment", ref)
            self.assertIn("proof", previous["state_mounts"]["server"]["cache"])
            update = trial.plan("publish", revision="two", deployment=ref)
            trial.ask("publish", update)
            drain(trial.db)
            failed = trial.ask("publish", update)
            self.assertEqual(failed.get("recovery"), "restored", failed)
            self.assertEqual(running["Image"], images["one"])
            self.assertEqual(trial.db.get("deployment", ref)["state_mounts"], previous["state_mounts"])
            self.assertEqual((trial.data / "file").read_text(), "kept")
