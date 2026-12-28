"""Manager, host admission, executor receipts, and normal API fences on real PostgreSQL."""
from contextlib import closing, nullcontext
from http.client import HTTPConnection
import json
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from threading import Thread
import time
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlsplit

from host.edge import Edge
from host.supervisor import _Gateway
from manager import api, fleet, host_join
from manager.state import Store, now
from sdk.contract import Refusal
from web.server import server_at


class Fleet(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Store(Path(temp.name)/"manager")
        self.addCleanup(self.db.close)
        self.enterContext(patch.dict("os.environ", TEST_ISSUER=secrets.token_urlsafe(32)))
        source = Path(__file__).resolve()
        self.profile = dict(release_id="v1", stateless=True, runtime="static", content="test")
        self.cfg = dict(url="https://ops.example", ois_url="https://oi.example", issuer_env="TEST_ISSUER",
                        instance_id="oi", oic={"linux-amd64": str(source)}, capacity=2,
                        deployments={"my-app": self.profile})
        self.site = dict(version=1, host_management=self.cfg,
                         grants=dict(reader=dict(actions=["status"])),
                         environments=dict(test=dict(slots=dict(app=dict(project="app", units=dict(web={}))))))
        self.save()
        self.dep = dict(project="app", release_id="v1", deployment="my-app", name="app", replicas=1,
                        environment="test", health="healthy", state="running")
        self.db.put("deployment", "my-app", self.dep)
        self.db.put("release", "v1", dict(spec=dict(sequence=["web"])))
        self.auth = dict(Authorization="Bearer " + secrets.token_urlsafe(40))
        self.oi = self.enterContext(patch.object(host_join, "ois", side_effect=self.controller))

    def controller(self, cfg, body=None, verify=False):
        if verify:
            return dict(verified=True, **body)
        if body:
            return dict(host_id="equipment", channel_id="channel", poll_token="temporary")
        return dict(hosts=[dict(host_id="equipment", channel_id="channel", online=True, name="lab")])

    def save(self):
        (self.db.path/"site.json").write_text(json.dumps(self.site), encoding="utf8")

    def call(self, action, **args):
        return api.call(self.db, "@local", "interaction."+action, args)

    def preview(self, intent, changes=None, **args):
        ref = self.call("options", intent="host_"+intent, **args)["items"][0]["ref"]
        return self.call("preview", ref=ref, changes=changes or {})

    def apply(self, plan):
        return self.call("apply", plan_ref=plan["plan_ref"], confirm=True)

    def inspect(self, **args):
        return self.call("inspect", view="hosts", **args)

    def connections(self, host):
        row, = self.inspect(query=host)["items"]
        self.assertEqual(row["host"], host)
        return row["connections"]

    def send(self, task, **args):
        return host_join.callback(self.db, self.auth, task, args)

    def claim(self, existing=False):
        change = dict(capabilities=["python"], name="New")
        if existing:
            change.update(source="ois", oi_host="equipment")
        plan = self.preview("join", change, environment="test")
        result = self.apply(plan)
        self.op = result["operation_id"]
        self.assertEqual(result["follow_up"], dict(action="get_operation", operation_id=self.op))
        self.assertNotIn("command", self.apply(plan))
        path = urlsplit(result["download_url"]).path
        self.ticket = path.rsplit("/", 1)[1]
        blob = host_join.package(self.db, path, {})
        compile(blob, "join.py", "exec")
        self.assertNotIn(self.ticket, json.dumps(self.inspect()))
        self.assertNotIn(self.ticket, json.dumps(self.db.get("fleet_job", self.op)))
        data = self.send("claim", operation_id=self.op, ticket=self.ticket, oi_host=change.get("oi_host"))
        self.host = data["host"]
        self.report = dict(host=self.host, platform="linux", channel="channel", capabilities=["python"],
                           resources=dict(cpu=2, memory_mb=4096, disk_free_mb=1024))
        with self.assertRaises(Refusal):
            host_join.package(self.db, path, {})
        with self.assertRaises(Refusal):
            self.send("claim", operation_id=self.op, ticket=self.ticket)
        return data

    def join(self, existing=False):
        data = self.claim(existing)
        self.assertEqual("challenge" in data, existing)
        self.assertEqual(self.send("finish", operation_id=self.op, **self.report)["status"], "succeeded")
        self.assertEqual(self.send("finish", operation_id=self.op, **self.report)["status"], "succeeded")
        view = self.inspect()
        self.assertNotIn("devices", view)
        self.assertEqual(view["summary"]["discovered"], 0)
        self.assertNotIn("credential", json.dumps(view))
        self.assertNotRegex(json.dumps(view["items"]), r'"(oi_host|oi_devices|connections|equipment)"')
        self.assertEqual([h["host"] for h in view["items"] if h["managed"]], [self.host])
        connection, = (c for c in self.connections(self.host) if c["linked"])
        self.assertEqual((connection["host"], connection["channel"]), ("equipment", "channel"))
        self.assertTrue(connection["linked"])
        self.assertFalse(connection["can_adopt"])
        self.assertEqual(self.call("get_operation", operation_id=self.op)["host"], self.host)

    def scale(self, n):
        return self.preview("scale", {"replicas": n}, node=self.host, deployment="my-app")

    def test_issuer_file_is_exclusive_and_reloads(self):
        path = self.db.path/"issuer"
        cfg = dict(self.cfg, issuer_file=str(path))
        path.write_bytes(b"first\r\n")
        self.assertFalse(host_join.configured(cfg))
        del cfg["issuer_env"]
        self.assertTrue(host_join.configured(cfg))
        self.assertEqual(host_join.issuer(cfg), "first")
        path.write_bytes(b"rotated")
        self.assertEqual(host_join.issuer(cfg), "rotated")
        for value in (b"", b"invalid\nheader", b"bad\x00value", b"a"*8193):
            path.write_bytes(value)
            self.assertFalse(host_join.configured(cfg))
        path.unlink()
        self.assertFalse(host_join.configured(cfg))
        self.assertFalse(host_join.configured(dict(cfg, issuer_file="relative")))

    def test_join_through_edge_supervisor_and_manager(self):
        def serve(server):
            thread = Thread(target=server.serve_forever, args=(.02,))
            thread.start()
            self.addCleanup(thread.join, 3)
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            return thread

        manager = server_at(self.db, 0)
        manager.worker = serve(manager)
        slot = SimpleNamespace(port=manager.server_port)
        gateway = _Gateway(("127.0.0.1", 0), SimpleNamespace(lease=lambda: nullcontext(slot)))
        serve(gateway)
        edge = Edge(("127.0.0.1", 0), "127.0.0.1:" + str(gateway.server_port), interval=.1)
        serve(edge)
        deadline = time.monotonic() + 5
        while not edge.candidates() and time.monotonic() < deadline:
            time.sleep(.02)

        def request(path, data=None, *, auth=True):
            headers = {"Content-Type": "application/json", **(self.auth if auth else {})}
            with closing(HTTPConnection(*edge.server_address, timeout=5)) as client:
                client.request("GET" if data is None else "POST", path,
                               None if data is None else json.dumps(data), headers)
                reply = client.getresponse()
                body = reply.read()
                self.assertEqual(reply.status, 200)
                self.assertEqual(reply.getheader("Cache-Control"), "no-store")
                return body if data is None else json.loads(body)

        result = self.apply(self.preview("join", dict(capabilities=["python"]), environment="test"))
        path = urlsplit(result["download_url"]).path
        op = result["operation_id"]
        compile(request(path, auth=False), "join.py", "exec")
        job = request("/host-join/claim", dict(operation_id=op, ticket=path.rsplit("/", 1)[1], oi_host=None))
        self.assertEqual(request(f"/host-join/{op}/linux-amd64"), Path(__file__).read_bytes())
        report = dict(host=job["host"], channel=job["channel"], platform="linux", capabilities=["python"],
                      resources=dict(cpu=2, memory_mb=1024, disk_free_mb=1024))
        self.assertEqual(request("/host-join/finish", dict(report, operation_id=op))["status"], "succeeded")
        self.assertEqual(request("/host-join/sync", report)["status"], "idle")

    def test_join_replay_and_membership(self):
        initial = self.inspect()
        discovered, = (h for h in initial["items"] if h.get("discovered"))
        self.assertEqual([h["host"] for h in initial["items"] if h["runtime"]], ["runtime-local"])
        self.join()
        self.apply(self.preview("environment", environment="empty"))
        self.assertIn("empty", self.inspect()["environments"])
        self.apply(self.preview("link", node=self.host, environment="empty"))
        self.assertEqual(self.inspect(query=self.host)["items"][0]["environments"], ["test", "empty"])
        self.apply(self.preview("unlink", node=self.host, environment="empty"))
        plan = self.scale(2)
        self.apply(self.preview("maintenance", node=self.host))
        with self.assertRaises(Refusal):
            self.apply(plan)
        self.apply(self.preview("resume", node=self.host))
        self.apply(self.preview("remove", node=self.host))
        self.assertEqual(self.inspect()["summary"], initial["summary"])
        connection, = self.connections(discovered["host"])
        self.assertFalse(connection["linked"])
        self.assertTrue(connection["can_adopt"])
        with self.assertRaises(Refusal):
            self.send("sync", **self.report)

    def test_existing_needs_proof(self):
        self.join(existing=True)
        self.assertTrue(any(c.kwargs.get("verify") for c in self.oi.call_args_list))
        self.assertEqual(self.preview("join", dict(source="ois", oi_host="equipment"))["code"], "host_duplicate")

    def test_ois_listing_without_installer_and_control_plane_outage(self):
        self.site["host_management"].pop("oic")
        self.save()
        local = self.call("inspect", view="hosts", include_devices=False)
        self.assertEqual(local["discovery"], "skipped")
        self.oi.assert_not_called()
        view = self.inspect()
        self.assertFalse(view["enabled"])
        self.assertEqual(view["discovery"], "ok")
        self.assertEqual(view["summary"]["unconfirmed"], 1)
        discovered, = (h for h in view["items"] if h.get("discovered"))
        self.assertFalse(self.connections(discovered["host"])[0]["can_adopt"])
        self.assertEqual(view["summary"]["deployments"], 1)
        self.oi.side_effect = Refusal("ois_unavailable")
        failed = self.inspect()
        self.assertEqual(failed["discovery"], "unavailable")
        self.assertTrue(failed["devices_hint"])
        self.assertEqual(failed["summary"], local["summary"])
        self.assertEqual(failed["items"][0]["instances"], local["items"][0]["instances"])
        self.oi.side_effect = lambda *a: dict(hosts=[dict(host_id=["bad"])])
        self.assertEqual(self.inspect()["discovery"], "unavailable")
        self.cfg.pop("issuer_env")
        self.save()
        self.assertEqual(self.inspect()["discovery"], "unconfigured")

    def test_ois_uses_unique_online_channel_not_display_name(self):
        def device(host, channel, online=True):
            return dict(host_id=host, channel_id=channel, name="same", online=online)

        records = [device("one", "c1"), device("two", "c2", False), device("one", "c3"),
                   device("three", "c4"), device("three", "c5", False)]
        def list_devices(*args):
            self.assertFalse(self.db.in_transaction)
            return dict(hosts=records)
        self.oi.side_effect = list_devices
        self.cfg["executor_hosts"] = dict(local=dict(name="Desktop", oi_hosts=["three"]))
        self.save()
        view = self.inspect()
        self.assertEqual(view["summary"], dict(hosts=1, discovered=0, unconfirmed=2, managed=0, deployments=1, instances=1))
        self.assertNotIn("devices", view)
        self.assertNotRegex(json.dumps(view["items"]), r'"(oi_devices|oi_host|connections|one|two|three|c[1-5])"')
        self.assertEqual(len(view["items"]), 3)
        runtime, = (h for h in view["items"] if h["runtime"])
        self.assertEqual(runtime["name"], "Desktop")
        connected = {c["channel"]: c for c in self.connections(runtime["host"])}
        self.assertEqual(set(connected), {"c4", "c5"})
        self.assertTrue(connected["c4"]["can_adopt"])
        self.assertFalse(connected["c5"]["can_adopt"])
        found = [h for h in view["items"] if h.get("discovered")]
        self.assertEqual(len({h["host"] for h in found}), 2)
        for h in found:
            self.assertFalse(h["confirmed"] or h["managed"] or h["runtime"])
            self.assertEqual(h["source"], "discovered")
            connections = self.connections(h["host"])
            self.assertFalse(any(c["can_adopt"] for c in connections))
            self.assertEqual({c["channel"] for c in connections}, {"c1", "c3"} if h["online"] else {"c2"})
        self.cfg["executor_hosts"]["local"]["instance_id"] = "other-oi"
        self.save()
        self.assertEqual(self.inspect()["summary"]["unconfirmed"], 3)
        self.assertFalse(self.connections(runtime["host"]))
        self.cfg["executor_hosts"]["local"]["instance_id"] = "oi"
        self.save()
        for oid in ("one", "two", "absent"):
            self.assertEqual(self.preview("join", dict(source="ois", oi_host=oid))["state"], "blocked")
        self.assertFalse(self.db.all("fleet_job"))
        plan = self.preview("join", dict(source="ois", oi_host="three"))
        self.assertEqual(plan["state"], "ready")
        self.apply(plan)
        self.assertFalse(any(c["can_adopt"] for c in self.connections(runtime["host"])))
        self.assertFalse(fleet.active(self.db))

    def test_read_only_catalog_preserves_unknown_status_and_cannot_enroll(self):
        self.cfg.pop("issuer_env")
        self.cfg["executor_hosts"] = dict(local=dict(oi_hosts=["primary"]))
        self.save()
        records = [dict(host_id="primary", channel_id="attached", name="Server", online=True),
                   dict(host_id="spare", channel_id="worker", name="Workstation", online=False, status="unknown")]
        with patch.object(host_join, "catalog_configured", return_value=True), \
                patch.object(host_join, "ois_catalog", return_value=records):
            view = self.inspect()
            self.assertEqual(view["discovery"], "partial")
            self.assertFalse(view["enabled"])
            self.assertNotRegex(json.dumps(view["items"]), r'"(primary|attached|spare|worker)"')
            runtime, = (h for h in view["items"] if h["runtime"])
            candidate, = (h for h in view["items"] if h.get("discovered"))
            self.assertEqual(candidate["status"], "unknown")
            self.assertEqual(self.connections(candidate["host"])[0]["status"], "unknown")
            self.assertFalse(self.connections(runtime["host"])[0]["can_adopt"])
            self.assertEqual(self.preview("join", dict(source="ois", oi_host="primary"))["state"], "blocked")
        self.oi.assert_not_called()
        self.assertFalse(self.db.all("fleet_job"))

    def test_discovered_groups_are_instance_scoped_and_detail_only(self):
        records = [dict(host_id="oic-tools", channel_id="tools", online=True, name="Tools"),
                   dict(host_id="oic-work", channel_id="work", online=False, name="Work"),
                   dict(host_id="oic-other", channel_id="spare", online=True, name="Spare")]
        self.oi.side_effect = lambda *_: dict(hosts=records)
        self.cfg["discovered_hosts"] = dict(lab=dict(name="Workstation", instance_id="oi",
                                                    oi_hosts=["oic-tools", "oic-work"]))
        self.save()
        view = self.inspect()
        self.assertEqual(view["summary"], dict(hosts=2, discovered=1, unconfirmed=1, managed=0, deployments=1, instances=1))
        self.assertNotRegex(json.dumps(view["items"]), r'oic-(tools|work|other)|"(tools|work|spare)"')
        station, = (h for h in view["items"] if h.get("discovered") and h["confirmed"])
        self.assertEqual(station["name"], "Workstation")
        self.assertTrue(station["online"])
        self.assertFalse(station["managed"])
        self.assertFalse(station["instances"])
        query = station["host"]
        records.reverse()
        detail = self.inspect(query=query)
        self.assertEqual(detail["summary"], view["summary"])
        row, = detail["items"]
        self.assertEqual(row["host"], query)
        self.assertCountEqual([(c["host"], c["channel"], c["name"], c["online"]) for c in row["connections"]],
                              [("oic-tools", "tools", "Tools", True), ("oic-work", "work", "Work", False)])
        self.assertNotIn("oic-other", json.dumps(detail))
        self.assertEqual(self.connections("runtime-local"), [])
        for value in ("missing", "oic-tools"):
            absent = self.inspect(query=value)
            self.assertEqual(absent["items"], [])
            self.assertNotIn("oic-work", json.dumps(absent))
        self.cfg["discovered_hosts"]["lab"]["instance_id"] = "other-oi"
        self.save()
        self.assertEqual(self.inspect()["summary"]["unconfirmed"], 3)
        self.assertEqual(self.inspect(query=query)["items"], [])
        self.assertFalse(self.db.all("fleet_job"))
        self.assertFalse(fleet.active(self.db))

    def test_simultaneous_plans_cannot_enroll_two_connections_to_one_machine(self):
        self.cfg["discovered_hosts"] = dict(lab=dict(instance_id="oi", name="Lab", oi_hosts=["x", "y"]))
        self.save()
        self.oi.side_effect = lambda *_: dict(hosts=[
            dict(host_id=k, channel_id=k, online=True, name=k) for k in ("x", "y")])
        first, second = [self.preview("join", dict(source="ois", oi_host=k)) for k in ("x", "y")]
        self.apply(first)
        station, = (h for h in self.inspect()["items"] if h.get("discovered"))
        self.assertFalse(any(c["can_adopt"] for c in self.connections(station["host"])))
        with self.assertRaisesRegex(Refusal, "host_duplicate"):
            self.apply(second)
        self.assertEqual(len(self.db.all("fleet_job")), 1)

    def test_adoption_keeps_other_connections_on_the_same_machine(self):
        def controller(cfg, body=None, verify=False):
            result = self.controller(cfg, body, verify)
            if not body:
                result["hosts"].append(dict(host_id="extra", channel_id="secondary", name="build", online=True))
            return result

        self.oi.side_effect = controller
        self.cfg["discovered_hosts"] = dict(lab=dict(instance_id="oi", name="Lab",
                                                    oi_hosts=["equipment", "extra"]))
        self.save()
        self.assertEqual(self.inspect()["summary"]["discovered"], 1)
        self.join(existing=True)
        view = self.inspect()
        self.assertEqual(view["summary"], dict(hosts=2, discovered=0, unconfirmed=0, managed=1, deployments=1, instances=1))
        connections = self.connections(self.host)
        self.assertCountEqual([(c["host"], c["linked"]) for c in connections],
                              [("equipment", True), ("extra", False)])
        self.assertFalse(any(c["can_adopt"] for c in connections))
        self.assertEqual(self.preview("join", dict(source="ois", oi_host="extra"))["state"], "blocked")
        self.assertEqual(len(self.db.all("fleet_job")), 1)

    def test_explicit_ois_proof_merges_display_without_reassigning(self):
        conf = self.site["environments"]["test"]["slots"]["app"]
        conf.update(consumer=dict(url=self.cfg["ois_url"], channel="channel"))
        conf["units"]["web"].update(provider="oic", local=dict(host="equipment", channel="channel"))
        self.save()
        self.assertEqual(self.connections("runtime-local")[0]["host"], "equipment")
        self.join(existing=True)
        view = self.inspect()
        row, = view["items"]
        self.assertTrue(row["managed"] and row["runtime"])
        self.assertEqual(row["host"], self.host)
        self.assertEqual(view["summary"], dict(hosts=1, discovered=0, unconfirmed=0, managed=1, deployments=1, instances=1))
        self.assertEqual(self.db.get("deployment", "my-app"), self.dep)
        self.assertEqual(self.db.all("fleet_instance"), {})
        self.apply(self.preview("remove", node=self.host))
        view = self.inspect()
        self.assertEqual(view["items"][0]["host"], "runtime-local")
        self.assertEqual(view["summary"]["instances"], 1)
        self.assertEqual(self.connections("runtime-local")[0]["host"], "equipment")

    def test_wrong_proof(self):
        self.claim(existing=True)
        self.oi.side_effect = Refusal("denied")
        with self.assertRaises(Refusal):
            self.send("finish", operation_id=self.op, **self.report)
        self.assertFalse(fleet.active(self.db))

    def test_out_of_scope_enrollment_is_not_rediscovered_or_queryable(self):
        self.join(existing=True)
        self.site["environments"]["other"] = dict(slots={})
        self.site["grants"]["operator"] = dict(actions=["manage_hosts"], environments=["other"])
        self.save()
        for args in ({}, dict(query=self.host), dict(query="runtime-local")):
            view = api.call(self.db, "operator", "interaction.inspect", dict(view="hosts", **args))
            self.assertEqual(view["summary"]["discovered"], 0)
            self.assertEqual(view["summary"]["managed"], 0)
            self.assertNotIn("equipment", json.dumps(view))
            if args.get("query") == self.host:
                self.assertEqual(view["items"], [])

    def test_expiry_grant_and_revocation(self):
        with self.assertRaises(Refusal):
            api.call(self.db, "reader", "interaction.inspect", dict(view="hosts"))
        job = self.apply(self.preview("join", dict(source="offline")))
        key = job["operation_id"]
        self.db.put("fleet_job", key, dict(self.db.get("fleet_job", key), expires_at=now()-1))
        self.assertEqual(self.call("get_operation", operation_id=key)["status"], "expired")
        with self.assertRaises(Refusal):
            host_join.package(self.db, urlsplit(job["download_url"]).path, {})
        self.assertFalse(host_join.configured(dict(self.cfg, url="http://insecure.example")))
        self.assertFalse(host_join.configured(dict(self.cfg, url="https://test.example/'")))

    def test_missing_and_stale(self):
        self.claim()
        self.report["capabilities"] = []
        self.assertEqual(self.send("finish", operation_id=self.op, **self.report)["code"], "capabilities_missing")
        self.assertEqual([h["host"] for h in self.inspect(include_devices=False)["items"]], ["runtime-local"])
        self.join()
        self.assertEqual(self.scale(4)["code"], "host_capacity")
        info = self.db.get("fleet_host", self.host)
        self.db.put("fleet_host", self.host, dict(info, last_seen=now()-90000))
        self.assertEqual(self.scale(2)["code"], "host_not_ready")
        with self.assertRaises(Refusal):
            host_join.callback(self.db, {"Authorization": "Bearer "+"a"*50}, "sync", self.report)

    def test_two_phase_scale(self):
        self.join()
        change = self.scale(2)
        self.profile["content"] = "different"
        self.save()
        with self.assertRaises(Refusal):
            self.apply(change)
        job = self.apply(self.scale(2))
        op = job["operation_id"]
        self.assertEqual(self.scale(2)["code"], "host_in_use")
        task = self.send("sync", **self.report)["task"]
        self.assertEqual(task, self.send("sync", **self.report)["task"])
        self.assertFalse(fleet.instances(self.db))
        replica, = task["ids"]
        confirmation = dict(operation_id=op, results={replica: 8123}, health={replica: 8123})
        self.send("sync", **confirmation, **self.report)
        self.send("sync", **confirmation, **self.report)
        self.assertEqual(self.inspect()["deployments"][0]["replicas"], 2)
        self.assertEqual(self.db.get("deployment", "my-app"), self.dep)
        self.assertEqual(self.call("get_operation", operation_id=op)["status"], "succeeded")
        self.assertEqual(self.preview("unlink", node=self.host, environment="test")["code"], "host_in_use")
        self.assertEqual(self.preview("remove", node=self.host)["code"], "host_in_use")
        self.assertEqual(self.scale(0)["code"], "host_capacity")
        reduction = self.apply(self.scale(1))
        self.assertEqual(self.send("sync", **self.report)["task"]["retire"], [replica])
        self.send("sync", operation_id=reduction["operation_id"], results={}, health={}, **self.report)
        self.assertEqual(self.inspect()["deployments"][0]["replicas"], 1)
        self.assertFalse(fleet.instances(self.db))
        self.assertEqual(self.db.get("deployment", "my-app"), self.dep)

    def test_scoped_new_environment_and_no_grant_widening(self):
        for actor in ("creator", "other"):
            self.site["grants"][actor] = dict(actions=["manage_hosts"], approvals=["manage_hosts"],
                                              environments=["test"])
        self.save()
        def invoke(actor, action, **args):
            return api.call(self.db, actor, "interaction."+action, args)
        choice = invoke("creator", "options", intent="host_environment", environment="empty")["items"][0]
        plan = invoke("creator", "preview", ref=choice["ref"])
        result = invoke("creator", "apply", plan_ref=plan["plan_ref"], confirm=True)
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(invoke("creator", "inspect", view="hosts")["environments"], ["empty", "test"])
        self.assertEqual(invoke("other", "inspect", view="hosts")["environments"], ["test"])
        with self.assertRaises(Refusal):
            invoke("other", "get_operation", operation_id=result["operation_id"])

    def test_failed_replica_not_counted_and_original_deployment_fenced(self):
        from manager.plan import proposal
        from manager.state import Grant
        self.join()
        job = self.apply(self.scale(2))
        task = self.send("sync", **self.report)["task"]
        self.assertEqual(job["operation_id"], task["operation_id"])
        site = self.db.site()
        with self.assertRaisesRegex(Refusal, "host_in_use"):
            proposal(self.db, site, Grant(site, "@local"), "undeploy", dict(deployment="my-app"))
        result = self.send("sync", operation_id=job["operation_id"], error="unhealthy", **self.report)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(fleet.instances(self.db), [])
        self.assertEqual(self.db.get("deployment", "my-app"), self.dep)

    def test_local_executor_recovers_only_its_own_replica(self):
        from executor import host
        server = host.static("hello")
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        key = "loom-" + "a"*24
        servers = {key: server}
        replicas = {key: dict(profile=self.profile, port=server.server_port)}
        journal = self.db.path / "replicas.json"
        with self.assertRaises(ValueError):
            host.retire(key, dict(self.profile, release_id="other"), "server", journal, replicas, servers)
        self.assertTrue(host.probe(server.server_port, "/"))
        host.retire(key, self.profile, "server", journal, replicas, servers)
        host.retire(key, self.profile, "server", journal, replicas, servers)
        self.assertEqual(host.read(journal), {})
