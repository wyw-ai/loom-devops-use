"""The hosts action projects existing deployments without granting host ownership."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from manager import fabric, fleet, machine
from manager.state import Store, now
from sdk.contract import Refusal


class HostInventory(TestCase):
    def setUp(self):
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.db = Store(Path(root.name))
        self.addCleanup(self.db.close)
        self.enterContext(patch.dict(os.environ, LOOM_CLUSTER_NODES=""))
        self.env = {"prod": dict(slots={})}
        self.site = dict(version=1, environments=self.env)

    def inspect(self, actor="@local", **args):
        (self.db.path / "site.json").write_text(json.dumps(self.site), encoding="utf8")
        return fleet.interact(self.db, actor, "inspect", dict(view="hosts", include_devices=False, **args))

    def deploy(self, key, env="prod", units=None, **attrs):
        units = units or dict(web={})
        self.env[env]["slots"][key] = dict(project=key, units=units)
        self.db.put("release", "v-" + key, dict(spec=dict(sequence=list(units))))
        deployment = dict(deployment=key, project=key, name=key, environment=env,
                          release_id="v-" + key, state="running")
        self.db.put("deployment", key, dict(deployment, **attrs))

    def cluster(self, keys):
        os.environ["LOOM_CLUSTER_NODES"] = ",".join(keys)
        self.env["prod"]["executors"] = list(keys)
        fabric.initialize(self.db)
        for node, key in keys.items():
            for table in ("members", "executor_members"):
                self.db.db.execute(
                    f"INSERT INTO loom_devops.{table} VALUES (%s,%s,%s,'version',clock_timestamp())",
                    (self.db.site_id, node, "generation-" + node))
            if key:
                self.db.put("executor_machine", node, dict(instance="generation-" + node,
                                                          machine=key, platform="linux"))

    def maintenance(self, node):
        choice, = fleet.interact(self.db, "@local", "options",
                                 dict(intent="host_maintenance", node=node))["items"]
        return fleet.interact(self.db, "@local", "preview", dict(ref=choice["ref"]))

    def test_new_standalone_machine_needs_neither_ois_nor_deployments(self):
        view = self.inspect()
        row, = view["items"]
        self.assertTrue(row["online"])
        self.assertTrue(row["runtime"])
        self.assertFalse(row["managed"])
        self.assertEqual(row["executors"], ["local"])
        self.assertEqual(row["environments"], ["prod"])
        self.assertEqual(row["instances"], [])
        self.assertFalse(view["enabled"])
        plan = self.maintenance(row["host"])
        self.assertEqual((plan["state"], plan["code"]), ("blocked", "runtime_readonly"))
        self.assertEqual(self.db.all("fleet_host"), {})

    def test_one_machine_keeps_each_control_replica_and_one_pool_placement(self):
        self.cluster({"a": "1"*64, "b": "1"*64})
        self.site["self_deployment_ref"] = "control"
        self.deploy("control")
        self.deploy("api")
        self.db.db.execute("""UPDATE loom_devops.members SET seen_at=clock_timestamp()-interval '1 minute'
                             WHERE site_id=%s AND node='b'""", (self.db.site_id,))
        view = self.inspect()
        row, = view["items"]
        self.assertEqual(row["executors"], ["a", "b"])
        self.assertEqual(row["deployment_count"], 2)
        self.assertCountEqual([(i["deployment"], i["replica"], i["status"]) for i in row["instances"]],
                              [("control", "a", "running"), ("control", "b", "unavailable"),
                               ("api", "web", "running")])
        self.assertEqual(view["unresolved"], [])
        self.assertEqual(view["summary"], dict(hosts=1, discovered=0, unconfirmed=0, managed=0, deployments=2, instances=3))
        self.assertNotIn("1"*64, json.dumps(view))
        self.assertEqual(self.db.all("fleet_host"), {})

    def test_known_cross_machine_members_count_once_each_and_one_deployment(self):
        self.cluster({"a": "1"*64, "b": "2"*64})
        self.deploy("api", units=dict(worker=dict(provider="docker", members=[
            dict(name="first", host="a"), dict(name="second", host="b")])))
        view = self.inspect()
        self.assertEqual(view["unresolved"], [])
        self.assertEqual(view["summary"], dict(hosts=2, discovered=0, unconfirmed=0, managed=0, deployments=1, instances=2))
        self.assertEqual({h["executor"]: h["instances"][0]["replica"] for h in view["items"]},
                         {"a": "first", "b": "second"})

    def test_old_heartbeats_and_ambiguous_pool_do_not_duplicate_deployments(self):
        self.cluster({"a": None, "b": None})
        self.site["host_management"] = dict(executor_hosts={"a": dict(name="server"), "b": dict(name="server")})
        self.deploy("unknown")
        self.deploy("pinned", units=dict(worker=dict(host="b")))
        for different_machines in (False, True):
            if different_machines:
                for node in "ab":
                    self.db.put("executor_machine", node, dict(instance="generation-" + node,
                                                              machine=node*64, platform="linux"))
            view = self.inspect()
            by_node = {row["executor"]: row for row in view["items"]}
            self.assertEqual(set(by_node), {"a", "b"})
            self.assertEqual(by_node["a"]["instances"], [])
            self.assertEqual([i["deployment"] for i in by_node["b"]["instances"]], ["pinned"])
            self.assertEqual([i["deployment"] for i in view["unresolved"]], ["unknown"])

    def test_handoff_drain_and_removed_deployments_follow_replica_membership(self):
        self.deploy("stack", units=dict(cache={}, web=dict(provider="docker", members=[
            dict(name="blue"), dict(name="green")])), handed_off=["cache"])
        self.deploy("cache")
        self.deploy("retired", state="removed")
        self.deploy("broken", release_id="missing")
        self.db.put("drain", "stack", {"web.blue": True})
        view = self.inspect()
        row, = view["items"]
        self.assertCountEqual([(i["deployment"], i["replica"], i["status"]) for i in row["instances"]],
                              [("stack", "web.blue", "drained"), ("stack", "web.green", "running"),
                               ("cache", "web", "running")])
        self.assertEqual(row["deployment_count"], 2)
        self.assertEqual([i["deployment"] for i in view["unresolved"]], ["broken"])

    def test_scope_applies_before_grouping_and_before_reporting_unknown_placements(self):
        self.cluster({"a": "1"*64, "b": "1"*64})
        self.env["prod"] = dict(slots={}, executor="a")
        self.env["private"] = dict(slots={}, executor="b")
        self.deploy("visible")
        self.deploy("hidden", release_id="missing")
        self.deploy("secret", env="private")
        self.site["grants"] = dict(
            reader=dict(actions=["manage_hosts", "status"], projects=["visible"],
                        deployments=["*"], environments=["prod"]),
            operator=dict(actions=["manage_hosts"], environments=["prod"]))
        with self.assertRaisesRegex(Refusal, "denied"):
            self.inspect("anonymous")
        view = self.inspect("reader")
        row, = view["items"]
        self.assertEqual(row["executors"], ["a"])
        self.assertEqual(row["environments"], ["prod"])
        self.assertEqual([r["deployment"] for r in row["instances"]], ["visible"])
        self.assertEqual(view["unresolved"], [])
        self.assertNotRegex(json.dumps(view), "hidden|secret|private")
        self.assertEqual(self.inspect("operator")["items"][0]["instances"], [])

    def test_grouping_preserves_explicit_registration_targets_and_runtime_state(self):
        self.env["extra"] = dict(slots={})
        self.site["host_management"] = dict(instance_id="controller")
        self.deploy("app", env="extra")
        self.deploy("original")
        self.enterContext(patch.object(machine, "local", return_value=dict(
            machine="a"*64, platform="linux", online=True, last_seen=now())))
        for key in ("one", "two"):
            self.db.put("fleet_host", key, dict(
                host=key, name=key, source="ois", instance_id="controller", channel="chan-"+key, oi_host="oic-"+key,
                platform="linux", machine="a"*64, credential="never-return-this", last_seen=now(),
                resources={}, executor="worker-" + key, maintenance=False, revision=1,
                environments=["extra"], capabilities=["python"]))
        self.db.put("fleet_instance", "copy", dict(host="two", application="app", deployment="app",
                                                  release_id="v-app", environment="extra",
                                                  replica="copy", status="healthy"))
        before = self.db.all("deployment")
        view = self.inspect()
        row, = view["items"]
        self.assertTrue(row["runtime"] and row["managed"])
        self.assertEqual(row["environments"], ["extra", "prod"])
        self.assertCountEqual(row["executors"], ["local", "worker-one", "worker-two"])
        self.assertEqual(row["deployment_count"], 2)
        self.assertEqual(len(row["instances"]), 3)
        self.assertEqual(view["summary"], dict(hosts=1, discovered=0, unconfirmed=0, managed=1, deployments=2, instances=3))
        self.assertNotRegex(json.dumps(view["items"]), r'oi_host|oic-(one|two)|chan-(one|two)')
        self.assertNotIn("never-return-this", json.dumps(view))
        self.assertNotIn("a"*64, json.dumps(view))
        registrations = {r["host"]: r for r in row["registrations"]}
        self.assertEqual(registrations["two"]["managed_environments"], ["extra"])
        self.assertEqual([i["replica"] for i in registrations["two"]["instances"]], ["copy"])
        self.assertEqual(registrations["one"]["instances"], [])
        self.assertEqual(row["connection_count"], 2)
        self.assertNotIn("connections", row)
        for key in ("one", "two"):
            detail, = self.inspect(query=key)["items"]
            self.assertEqual(detail["host"], "one")
            self.assertNotIn("oi_host", detail)
            self.assertTrue(all("oi_host" not in r for r in detail["registrations"]))
            self.assertCountEqual([(c["registration"], c["host"], c["channel"]) for c in detail["connections"]],
                                  [("one", "oic-one", "chan-one"), ("two", "oic-two", "chan-two")])
            self.assertTrue(all(c["linked"] and c["status"] == "unknown" for c in detail["connections"]))
        self.db.put("fleet_host", "two", dict(self.db.get("fleet_host", "two"), last_seen=0))
        parent, = self.inspect()["items"]
        self.assertTrue(parent["online"])
        copy, = [i for i in parent["instances"] if i.get("registration") == "two"]
        self.assertEqual(copy["status"], "unavailable")
        self.assertEqual(self.db.get("fleet_instance", "copy")["status"], "healthy")
        self.db.put("fleet_host", "two", dict(self.db.get("fleet_host", "two"), last_seen=now()))
        plan = self.maintenance(registrations["two"]["host"])
        result = fleet.interact(self.db, "@local", "apply", dict(plan_ref=plan["plan_ref"], confirm=True))
        self.assertEqual(result["host"], "two")
        self.assertTrue(self.db.get("fleet_host", "two")["maintenance"])
        self.assertFalse(self.db.get("fleet_host", "one")["maintenance"])
        self.assertEqual(self.db.all("deployment"), before)
