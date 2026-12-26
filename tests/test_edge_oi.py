"""Wire-level tests of the private edge-use consumer. No running OIS required."""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from providers import edge_oi
from sdk.contract import Refusal


def action(name):
    return dict(name=name, source=dict(channel="test-host", app="edge-use", action=name))


class EdgeConsumer(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name).resolve() / "grant"
        self.path.write_text("unit-test-consumer-11111\n", encoding="ascii")
        self.path.chmod(0o600)
        self.requests = []
        self.row = dict(id="inst-edge", package="edge-use", app="edge-use",
                        host="test-host", channel="test-host", revision="v1", ready=True,
                        actions=[action("inspect"), action("apply")])
        self.catalog = dict(instance_id="test-ois", instances=[self.row, {"id": "other"}])
        self.receipt = dict(call_id="c1", result={"gateway": "edge"})
        self.status = self.exec_status = 200
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                fixture.requests.append((self.command, self.path, dict(self.headers),
                                         json.loads(body) if body else None))
                post = self.command == "POST"
                self.send_response(fixture.exec_status if post else fixture.status)
                self.send_header("Content-Type", "application/json")
                if fixture.status == 302:
                    self.send_header("Location", "/unexpected")
                self.end_headers()
                self.wfile.write(json.dumps(fixture.receipt if post else fixture.catalog).encode())

            do_GET = do_POST = respond

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.config = dict(url=f"http://127.0.0.1:{server.server_port}/",
                           grant_file=str(self.path), instance_id="test-ois",
                           gateways={"edge": dict(host="test-host", instance_ref="inst-edge")})

    def invoke(self, name="inspect"):
        return edge_oi.invoke(self.config, "edge", name, {"key": "example"}, request_id="op-1")

    def test_discovery_exec_and_pins(self):
        self.assertEqual(self.invoke("apply"), {"gateway": "edge"})
        get, post = self.requests
        self.assertEqual(get[:2], ("GET", "/api/v1/consumer/instances"))
        self.assertEqual(post[:2], ("POST", "/api/v1/exec"))
        for _, _, headers, _ in self.requests:
            self.assertEqual(headers["Loom-Expected-Instance"], "test-ois")
            self.assertEqual(headers["Authorization"], "Bearer unit-test-consumer-11111")
        self.assertEqual(post[-1], dict(
            instance_ref="inst-edge", action="apply", expected_source=action("apply")["source"],
            expected_revision="v1", arguments={"key": "example"}, idempotency_key="op-1"))

    def test_missing_and_unauthorized_actions_never_fallback(self):
        self.assertEqual(edge_oi.discover({}), [])
        with self.assertRaisesRegex(Refusal, "unknown_gateway"):
            edge_oi.invoke(self.config, "other", "inspect", {})
        with self.assertRaisesRegex(Refusal, "invalid_edge_oi_action"):
            self.invoke("install")
        self.assertFalse(self.requests)
        with self.assertRaisesRegex(Refusal, "edge_oi_denied"):
            self.invoke("rollback")
        self.row["ready"] = False
        with self.assertRaisesRegex(Refusal, "edge_oi_offline"):
            self.invoke()
        self.catalog["instances"].pop(0)
        self.assertFalse(edge_oi.discover(self.config)[0]["ready"])
        with self.assertRaisesRegex(Refusal, "edge_oi_offline"):
            self.invoke()
        self.assertTrue(all(r[0] == "GET" for r in self.requests))

    def test_changed_source_and_ambiguous_grants_fail_closed(self):
        for patch in ({"app": "different"}, {"host": "different"}, {"package": "different"},
                      {"channel": "different"}, {"actions": [dict(name="inspect", source={})]},
                      {"actions": [action("inspect")] * 2}, {"actions": [dict(name=[])]}):
            with self.subTest(patch=patch), self.assertRaisesRegex(Refusal, "edge_oi_changed"):
                self.catalog["instances"] = [dict(self.row, **patch)]
                self.invoke()
        self.catalog["instances"] = [self.row, self.row]
        with self.assertRaisesRegex(Refusal, "edge_oi_changed"):
            self.invoke()
        self.catalog["instances"] = [self.row]
        self.config["gateways"]["duplicate"] = self.config["gateways"]["edge"]
        with self.assertRaisesRegex(Refusal, "duplicate_edge_oi_instance"):
            self.invoke()
        self.catalog["instance_id"] = "other-ois"
        with self.assertRaisesRegex(Refusal, "edge_oi_changed"):
            self.invoke()
        self.assertTrue(all(r[0] == "GET" for r in self.requests))

    def test_no_cleartext_external_endpoint_or_untrusted_grant(self):
        for url in ("http://example.invalid", "https://invalid.example/api", "https://user@host"):
            with self.assertRaisesRegex(Refusal, "invalid_edge_oi"):
                edge_oi.discover(dict(self.config, url=url))
        if os.name == "posix":
            self.path.chmod(0o644)
            with self.assertRaisesRegex(Refusal, "invalid_edge_oi_grant"):
                self.invoke()
            self.path.chmod(0o600)
        self.path.write_text("invalid-token-1234\nInjected: test", encoding="ascii")
        with self.assertRaisesRegex(Refusal, "invalid_edge_oi_grant"):
            self.invoke()
        self.assertFalse(self.requests)

    def test_redirects_are_not_followed_and_uncertain_writes_not_replayed(self):
        for status, code in ((302, "edge_oi_unavailable"), (403, "edge_oi_denied"),
                             (409, "edge_oi_changed")):
            self.status = status
            with self.assertRaisesRegex(Refusal, code):
                self.invoke("apply")
        self.assertEqual(len(self.requests), 3)
        self.status, self.exec_status = 200, 503
        with self.assertRaisesRegex(Refusal, "edge_oi_outcome_unknown"):
            self.invoke("apply")
        self.assertEqual(sum(r[0] == "POST" for r in self.requests), 1)
        self.exec_status = 200
        self.receipt.pop("call_id")
        with self.assertRaisesRegex(Refusal, "invalid_edge_oi_receipt"):
            self.invoke()
