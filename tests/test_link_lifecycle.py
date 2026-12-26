"""Management plane invariants for independent edge/environment associations."""
import base64
import unittest

from manager import edge_control as edges
from manager.state import now
from sdk.contract import Refusal, compact
from tests import test_edge_control as fixture


class LinkLifecycle(unittest.TestCase):
    def setUp(self):
        self.fx = fixture.PublicIngress()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.db, self.site = self.fx.db, self.fx.site
        self.pair = dict(edge="east", environment="team")

    def test_mode_switch_preserves_other_environment_and_raw_routes(self):
        fx = self.fx
        fx.grant["environments"].append("other")
        self.site["edge_control"]["ports"].append(8444)
        fx.t.write()
        fx.east()
        fx.change("line_bind", edge="east", environment="other", transport="frp_tcp")
        for kind, name, port in (("tcp", "socket", 8443), ("udp", "packets", 8444)):
            fx.change("route_set", edge="east", protocol=kind, port=port, endpoint=name)
        before = edges.desired(self.db)
        other, = [line for line in before["lines"].values() if line["environment"] == "other"]
        team = [line for line in before["lines"].values() if line["environment"] == "team"]
        self.assertEqual(len(team), 3)
        self.assertEqual(len({(v["peer_id"], v["edge_ip"], v["control_port"]) for v in team}), 1)
        port = next(v["local_port"] for v in team if v["dedicated"])
        self.assertEqual(fx.plan("line_bind", **self.pair, control_port=port)["code"], "port_conflict")
        for mode in ("frp_tcp", "frp_websocket", "wireguard"):
            receipt = fx.change("line_bind", **self.pair, transport=mode)
            after = edges.desired(self.db)
            self.assertEqual(before["routes"], after["routes"])
            self.assertEqual(after["lines"][other["id"]], other)
            ctrls = receipt["line"]["control_ports"]
            self.assertEqual(len(ctrls), 1 if mode == "wireguard" else 3)
            self.assertNotIn(other["control_port"], ctrls)
            for row in after["lines"].values():
                for field in ("local_port", "remote_port"):
                    self.assertNotIn(row[field], ctrls)
                    self.assertEqual(row[field], before["lines"][row["id"]][field])

    def test_different_edges_do_not_share_addresses_or_public_keys(self):
        fx = self.fx
        self.site["edge_control"]["wireguard_pool"] = "10.23.0.0/29"
        fx.t.write()
        fx.east()
        fx.change("edge_add", edge="west", address="192.0.2.2", environment="team")
        pairs = [v for v in edges.desired(self.db)["lines"].values()]
        self.assertEqual(len({v[k] for v in pairs for k in ("edge_ip", "origin_ip")}), 4)
        for name in ("east", "west"):
            self.enroll(name)
            cfg = edges.make_config(self.db, self.site, only=name)
            self.assertEqual(len(cfg["lines"]), 1)
            self.assertEqual(cfg["lines"][0]["peer_id"], next(v["id"] for v in pairs if v["edge"] == name))
        foreign = edges.make_config(self.db, self.site, only="west")["lines"][0]["peer_id"]
        own = edges.make_config(self.db, self.site, only="east")
        with self.assertRaisesRegex(Refusal, "invalid_peer_key"):
            edges.report(self.db, "east", dict(revision=own["revision"], public_keys={
                foreign: base64.b64encode(b"a"*32).decode()}), own)

    def enroll(self, name):
        invite = edges.installer(self.db, self.site, "operator", dict(edge=name))
        client = dict(edge=name, identity="isolated", version="3.0")
        auth = edges.callback(self.db, {"Authorization": "Bearer " + invite["enroll"]}, "enroll", client)
        return {"Authorization": "Bearer " + auth["token"]}, client

    def test_peers_must_have_probed_each_other_after_rotation(self):
        self.fx.east()
        headers, client = self.enroll("east")
        cfg = lambda side: edges.make_config(self.db, self.site, only=None if side == "@origin" else side)
        view = lambda: self.fx.call("inspect", view="network", actor="bot")["lines"][0]
        for incompatible in ("1.0", None):
            with self.assertRaisesRegex(Refusal, "edge_runtime_upgrade"):
                edges.callback(self.db, headers, "sync", dict(client, version=incompatible))
            self.assertEqual(view()["error"], "edge_runtime_upgrade")
        peer = cfg("east")["lines"][0]["peer_id"]
        def observe(side, byte, revision=None):
            config = cfg(side)
            row = dict(revision=revision or config["revision"], status="ready",
                       public_keys={peer: base64.b64encode(byte*32).decode()},
                       lines=[dict(id=peer, status="ready", error="do-not-expose")])
            edges.report(self.db, side, row, config)
        with self.assertRaisesRegex(Refusal, "invalid_peer_key"):
            observe("east", bytes(1))
        observe("east", b"a", "stale-config")
        self.assertFalse(cfg("@origin")["lines"][0]["peer_public_key"])
        observe("@origin", b"b")
        observe("east", b"a")
        self.assertEqual(view()["status"], "pending")
        observe("@origin", b"b")
        self.assertEqual(view()["status"], "ready")
        observe("@origin", b"c")
        self.assertEqual(view()["status"], "pending")
        observe("east", b"a")
        self.assertEqual(view()["status"], "ready")
        self.assertNotIn("public_key", compact(view()))
        self.assertNotIn("do-not-expose", compact(self.db.get("edge_report", "east")))
        stale = self.db.get("edge_report", "east")
        self.db.put("edge_report", "east", dict(stale, observed=now()-16000))
        self.assertEqual(view()["status"], "pending")
        self.fx.change("line_bind", **self.pair, transport="frp_tcp")
        self.assertNotIn("peer_id", cfg("east")["lines"][0])
        self.assertEqual(view()["status"], "pending")
