"""Exercise the self-hosting catalog and read-only OIS host discovery."""

from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from executor.jobs import drain
from host import adapter, catalog
from manager import fabric, host_join
from manager.interaction import interact
from manager.state import Store
from providers import runtime
from sdk.contract import Refusal, compact, loads


class SelfHosting(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        (self.home / "packages").mkdir()
        self.db = Store(self.home / "site")
        self.addCleanup(self.db.close)
        self.one, self.two = self.package("one"), self.package("two")
        self.active = self.one
        self.reject = None
        self.requests = []
        catalog.install(self.home, "v1", self.one)
        self.command = runtime.command
        mock = patch.object(runtime, "command", self.invoke)
        mock.start()
        self.addCleanup(mock.stop)

    def package(self, data):
        raw = BytesIO()
        with ZipFile(raw, "w") as package:
            package.writestr("version", data)
        artifact = sha256(raw.getvalue()).hexdigest()
        (self.home / "packages" / (artifact + ".zip")).write_bytes(raw.getvalue())
        return artifact

    def invoke(self, argv, timeout, stdin):
        self.assertEqual(argv[1:3], ["-I", "-B"])
        self.assertEqual(Path(argv[3]), Path(adapter.__file__).resolve())
        task = loads(stdin)
        if task["action"] == "build":
            return self.command(argv, timeout, stdin)
        with patch.object(adapter, "_control", self.control):
            return compact(adapter.run(Path(argv[4]), argv[5], task))

    def control(self, home, action, artifact):
        self.requests.append((action, artifact))
        if artifact == self.reject:
            raise Refusal("provider_rejected")
        if action == "apply":
            self.active = artifact
        if home != self.home or artifact != self.active:
            raise Refusal("wrong_release")

    def call(self, action, actor="agent", **args):
        return interact(self.db, actor, action, args)

    def finish(self, key, status="succeeded"):
        drain(self.db)
        result = self.call("get_operation", operation_id=key)
        self.assertEqual(result["status"], status, result)
        return result

    def change(self, intent, status="succeeded"):
        row, = self.call("options", application="devops", intent=intent)["items"]
        plan = self.call("preview", ref=row["ref"])
        self.assertEqual(plan["state"], "ready", plan)
        op = self.call("apply", plan_ref=plan["plan_ref"], confirm=True)
        return self.finish(op["operation_id"], status)

    def test_adopt_update_and_rollback_through_existing_actions(self):
        catalog.install(self.home, "v2", self.two)
        key = catalog.claim(self.db, "v1")
        self.assertEqual(catalog.claim(self.db, "v1"), key)
        first = self.finish(key)
        self.assertEqual(self.requests, [("apply", self.one)])
        dep = first["deployment"]
        self.assertEqual(self.call("inspect", deployment=dep)["version"], "v1")
        self.assertTrue(self.call("inspect", deployment=dep, updates=True)["change"])
        updated = self.change("update")
        self.assertEqual(self.active, self.two)
        self.assertIsNone(catalog.claim(self.db, "v1"))
        self.assertEqual(self.call("inspect", deployment=dep)["release_id"], updated["actual"])
        self.assertEqual(self.change("rollback")["actual"], first["actual"])
        self.assertEqual(self.active, self.one)
        check = self.call("healthcheck", deployment=dep)
        self.assertEqual(self.finish(check["operation_id"])["health"], "healthy")
        self.assertEqual(self.requests[-1], ("probe", self.one))
        history = self.call("history", deployment=dep, kind="release")
        self.assertEqual({row["artifacts"]["manager"] for row in history["items"]},
                         {self.one, self.two})
        self.assertEqual(self.call("diagnose", operation_id=key)["status"], "succeeded")

    def test_rejected_upgrade_restores_and_verifies_previous(self):
        first = self.finish(catalog.claim(self.db, "v1"))
        catalog.install(self.home, "v2", self.two)
        self.reject = self.two
        result = self.change("update", "failed")
        self.assertEqual((result["actual"], result["recovery"]), (first["actual"], "restored"))
        self.assertEqual(self.requests[-3:], [("apply", self.two), ("apply", self.one),
                                              ("probe", self.one)])

    def test_self_inventory_counts_only_fresh_matching_pairs(self):
        dep = self.finish(catalog.claim(self.db, "v1"))["deployment"]
        original = self.db.get("deployment", dep)
        with patch.dict(os.environ, LOOM_CLUSTER_NODES=""):
            self.assertEqual(self.call("inspect", deployment=dep)["running_replicas"], 1)
        fabric.initialize(self.db)
        with patch.dict(os.environ, LOOM_CLUSTER_NODES="a,b,c,d"):
            self.assertEqual(self.call("inspect", deployment=dep)["running_replicas"], 0)
            for table in ("members", "executor_members"):
                for node in "abcdx":
                    old = table == "executor_members" and node == "c"
                    artifact = self.two if node == "b" or (node == "d" and table == "members") else self.one
                    self.db.db.execute(
                        f"INSERT INTO loom_devops.{table} VALUES (%s,%s,'test',%s,"
                        "clock_timestamp() - %s * interval '1 second')",
                        (self.db.site_id, node, artifact, 30 if old else 0))
            brief, = [row for row in self.call("inspect")["items"] if row.get("deployment") == dep]
            info = self.call("inspect", deployment=dep)
            detail = self.call("inspect", deployment=dep, view="replicas")
            for row in (brief, info, detail):
                self.assertEqual((row["replicas"], row["running_replicas"]), (4, 2))
            for row in (info, detail):
                self.assertTrue(row["mixed_versions"])
                self.assertEqual(row["switching_replicas"], 1)
            self.assertEqual([item["status"] for item in detail["items"]],
                             ["running", "running", "unavailable", "switching"])
            self.assertEqual(self.db.get("deployment", dep), original)

    def test_register_only_fixed_packages_and_preserve_existing_config(self):
        path = self.db.path / "site.json"
        site = self.db.base_site()
        site["grants"]["operator"]["actions"].remove("build")
        site["environments"]["local"]["available"] = dict(cpu=2)
        path.write_text(compact(site), encoding="utf8")
        catalog.install(self.home, "v2", self.two)
        catalog.install(self.home, "v1", self.one)
        current = self.db.base_site()
        self.assertEqual(current["grants"], site["grants"])
        self.assertEqual(current["environments"], site["environments"])
        self.assertEqual(current["sources"]["devops"]["current"], "v2")
        for version, artifact in [("v1", self.two), ("../outside", self.one),
                                  ("v3", "https://invalid/"), ("v3", "../other.zip")]:
            with self.subTest(version=version, artifact=artifact), self.assertRaises(Refusal):
                catalog.install(self.home, version, artifact)
        self.assertEqual(self.db.base_site(), current)
        (self.home / "packages" / (self.two + ".zip")).write_bytes(b"changed")
        with self.assertRaisesRegex(Refusal, "package_changed"):
            catalog.install(self.home, "v2", self.two)
        self.finish(catalog.claim(self.db, "v1"))
        self.change("update", "failed")
        self.assertEqual(self.requests, [("apply", self.one)])

    def test_site_denies_destructive_operations_and_foreign_targets(self):
        self.finish(catalog.claim(self.db, "v1"))
        for actor in ("agent", "operator"):
            for intent in ("stop", "undeploy", "remove", "restart"):
                row, = self.call("options", actor, intent=intent)["items"]
                self.assertTrue(row["readonly"])
                plan = self.call("preview", actor, ref=row["ref"])
                self.assertEqual(plan["state"], "blocked")
                self.assertNotIn("plan_ref", plan)
        task = dict(action="apply", unit="manager", operation="op", deployment=catalog.DEPLOYMENT,
                    bindings={}, artifact=self.one, replicas=1)
        for bad in (dict(action="stop"), dict(action="undeploy"), dict(unit="other"),
                    dict(deployment="other"), dict(artifact=self.two), dict(argv=["other"]),
                    dict(bindings={"db": "other"}), dict(url="http://invalid")):
            with self.subTest(bad=bad), self.assertRaises(Refusal):
                adapter.run(self.home, catalog.DEPLOYMENT, dict(task, **bad))
        self.assertEqual(self.requests, [("apply", self.one)])

    def test_import_never_regrants_access_or_reconfigures_a_foreign_slot(self):
        path = self.db.path / "site.json"
        site = self.db.base_site()
        del site["grants"]["agent"]
        path.write_text(compact(site), encoding="utf8")
        catalog.install(self.home, "v2", self.two)
        self.assertNotIn("agent", self.db.base_site()["grants"])
        site["environments"]["local"]["slots"]["manager"]["project"] = "other"
        path.write_text(compact(site), encoding="utf8")
        with self.assertRaisesRegex(Refusal, "self_slot_conflict"):
            catalog.install(self.home, "v2", self.two)
        self.assertEqual(self.db.base_site(), site)

    def test_control_requires_the_requested_running_release(self):
        with patch.object(adapter, "socket") as sockets:
            client = sockets.socket.return_value.__enter__.return_value
            reply = client.makefile.return_value.__enter__.return_value
            for ok, artifact in [(True, self.two), (False, self.one)]:
                reply.readline.return_value = (compact(dict(ok=ok, artifact=artifact)) + "\n").encode()
                with self.assertRaisesRegex(Refusal, "wrong_release"):
                    adapter._control(self.home, "apply", self.one)
            client.connect.assert_called_with(str(self.home / "control.sock"))
            client.settimeout.assert_called_with(60)
            client.sendall.assert_called_with(
                (compact(dict(action="apply", artifact=self.one)) + "\n").encode())


class ConsumerHostCatalog(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        grant = Path(tmp.name).resolve() / "consumer"
        grant.write_text("unit-test-read-only-consumer\n", encoding="ascii")
        grant.chmod(0o600)
        self.requests, self.responses = [], []
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                fixture.requests.append((self.path, self.headers["Authorization"],
                                         self.headers["Loom-Expected-Instance"]))
                status, body = fixture.responses.pop(0) if fixture.responses else (500, {})
                self.send_response(status)
                if status == 302:
                    self.send_header("Location", "/wrong-destination")
                self.end_headers()
                self.wfile.write(compact(body).encode())

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        worker = Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(server.shutdown)
        self.cfg = dict(ois_url=f"http://127.0.0.1:{server.server_port}", instance_id="test-ois",
                        catalog_grant_file=str(grant))

    def page(self, *instances, **extra):
        self.responses.append((200, dict(dict(instance_id="test-ois", instances=instances,
                                              revision="v1"), **extra)))

    def test_paged_oic_discovery_omits_sdk_peers_and_keeps_multiple_channels(self):
        self.assertTrue(host_join.catalog_configured(self.cfg))
        self.assertFalse(host_join.configured(self.cfg, discovery=True))
        common = dict(host_id="box", host="box", channel="one", host_name="My PC")
        sdk = dict(host_id="sdk", host="sdk", channel="peer", ready=True, app="sdk-app",
                   actions=[dict(host="sdk", source=dict(channel="peer"))])
        self.page(dict(common, ready=False, app="editor"), sdk, next_cursor="p_2")
        self.page(dict(common, ready=True, app="worker"), dict(common, ready=False, app="db"),
                  dict(common, channel="two", ready=False, app="oic"),
                  workspace_hosts=[dict(host="workspace", channel="three", ready=True)])
        self.assertEqual(host_join.ois_catalog(self.cfg), [
            dict(host_id="box", channel_id="one", name="My PC", online=True, status="online"),
            dict(host_id="box", channel_id="two", name="My PC", online=False, status="unknown"),
            dict(host_id="workspace", channel_id="three", name="workspace", online=True, status="online")])
        self.assertEqual(self.requests, [("/api/v1/consumer/instances?limit=100" + suffix,
                                          "Bearer unit-test-read-only-consumer", "test-ois")
                                         for suffix in ("", "&cursor=p_2")])

    def test_static_actions_do_not_imply_liveness(self):
        action = dict(host="one", routing_key="channel:c", source=dict(channel="c"))
        self.page(dict(ready=True, actions=[action]),
                  dict(host_id="two", channel="d", ready=True,
                       actions=[dict(host="two", routing_key="channel:d", source=dict(channel="d"))]))
        self.assertEqual(host_join.ois_catalog(self.cfg), [
            dict(host_id="one", channel_id="c", name="one", online=False, status="unknown"),
            dict(host_id="two", channel_id="d", name="two", online=True, status="online")])

    def test_restart_changed_catalog_without_stale_rows(self):
        self.page(dict(host_id="old", channel="old", app="oic", ready=True), next_cursor="n")
        self.responses.append((409, {}))
        self.page(revision="v2")
        self.assertEqual(host_join.ois_catalog(self.cfg), [])
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(self.requests[0], self.requests[-1])

    def test_bad_pages_never_leak_partial_inventory(self):
        for bad in (dict(instance_id="other"), dict(revision="v2"), dict(next_cursor="n"),
                    dict(instances="not a list"), dict(workspace_hosts=[dict(host="bad")])):
            self.page(dict(host_id="old", channel="old", app="oic", ready=True), next_cursor="n")
            self.page(**bad)
            with self.subTest(bad=bad), self.assertRaisesRegex(Refusal, "^ois_unavailable$"):
                host_join.ois_catalog(self.cfg)
        self.assertFalse(self.responses)

    def test_no_redirect_issuer_fallback_or_untrusted_url(self):
        for bad in (dict(ois_url="http://example.invalid"), dict(ois_url="https://user@example.invalid"),
                    dict(catalog_grant_file="relative"), dict(instance_id="bad\nheader")):
            cfg = dict(self.cfg, **bad)
            self.assertFalse(host_join.catalog_configured(cfg))
            with self.assertRaisesRegex(Refusal, "^ois_unavailable$"):
                host_join.ois_catalog(cfg)
        self.assertFalse(self.requests)
        for status in (302, 401, 403):
            self.responses.append((status, {}))
            with patch.object(host_join, "issuer", side_effect=AssertionError), self.assertRaisesRegex(
                    Refusal, "^ois_unavailable$"):
                host_join.ois_catalog(self.cfg)
        self.assertEqual(len(self.requests), 3)

    def test_timeout_discards_partial_pages(self):
        self.page(dict(host_id="old", channel="old", app="oic", ready=True), next_cursor="n")
        with patch.object(host_join, "monotonic", side_effect=[10, 10, 16]), self.assertRaisesRegex(
                Refusal, "^ois_unavailable$"):
            host_join.ois_catalog(self.cfg)
        self.assertEqual(len(self.requests), 1)
