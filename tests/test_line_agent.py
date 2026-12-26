"""Public Agent actions for choosing and changing an edge-to-environment link."""
import os
import secrets
import threading
import unittest
from unittest.mock import patch

from app import worker
from sdk.contract import Refusal, compact
from tests import test_edge_control as fixture
from web.server import server_at


class LineAgent(unittest.TestCase):
    def setUp(self):
        fx = self.fx = fixture.PublicIngress()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        self.pair = dict(edge="east", environment="team")

    def test_oiapp_worker_round_trip_without_installer_privileges(self):
        fx = self.fx
        fx.site["grants"]["bot"]["token_env"] = "TEST_LINE_BOT"
        fx.t.write()
        path = fx.t.root / "bot.grant"
        secret = secrets.token_hex(32)
        path.write_text(secret, encoding="ascii")
        server = server_at(fx.db, 0)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(server.shutdown)
        ctx = dict(instance_ref="agent", access_identity="test")
        grant = dict(instance_ref="agent", identity="test", grant_file=str(path), actions=list(worker.ACTIONS))
        cfg = dict(port=server.server_port, allowed_callers=[grant])

        def call(action, **data):
            packet = dict(handler=action, call_id=secrets.token_hex(12), context=ctx, input=data)
            result = worker.invoke(cfg, packet)
            self.assertNotIn(secret, compact(result))
            return result

        with patch.dict(os.environ, TEST_LINE_BOT=secret):
            option, = call("options", intent="edge_add")["items"]
            plan = call("preview", ref=option["ref"], changes=dict(**self.pair, address="192.0.2.1"))
            self.assertEqual(plan["line"]["transport"], "wireguard")
            receipt = call("apply", plan_ref=plan["plan_ref"], confirm=True)
            self.assertEqual(receipt["line"], plan["line"])
            self.assertNotIn("enroll", receipt)
            self.assertNotIn("command", receipt)
            state = call("inspect", view="network")
            self.assertFalse(state["can_issue_installer"])
            self.assertEqual(state["lines"][0]["error"], "awaiting_install")
            option, = call("options", intent="line_bind")["items"]
            plan = call("preview", ref=option["ref"], changes=dict(**self.pair, transport="frp_websocket"))
            self.assertEqual(plan["line"]["previous_transport"], "wireguard")
            call("apply", plan_ref=plan["plan_ref"], confirm=True)
            self.assertEqual(call("inspect", view="network")["lines"][0]["transport"], "frp_websocket")

    def test_choices_follow_grant_and_site_policy(self):
        fx = self.fx
        fx.site["edge_control"].update(direct_origins={"team": "10.0.1.2", "other": "10.0.1.3"},
                                       transports=["frp_websocket", "direct"], default_transport="frp_websocket",
                                       control_port=7123)
        fx.t.write()
        self.assertEqual(fx.call("options", intent="line_bind")["state"], "no_match")
        option, = fx.call("options", actor="bot", intent="edge_add", environment="team")["items"]
        self.assertEqual(option["environments"], ["team"])
        self.assertEqual(option["direct_environments"], ["team"])
        self.assertEqual(option["transports"], ["frp_websocket", "direct"])
        self.assertEqual(option["default_transport"], "frp_websocket")
        self.assertEqual(option["default_control_port"], 7123)
        self.assertNotIn("10.0.1.", compact(option))
        self.assertEqual(fx.call("options", intent="edge_add", environment="other")["items"], [])
        changes = dict(**self.pair, address="192.0.2.1")
        self.assertEqual(fx.plan("edge_add", **changes, transport="wireguard")["code"], "transport_denied")
        receipt = fx.change("edge_add", **changes)
        self.assertEqual(receipt["line"]["transport"], "frp_websocket")
        self.assertEqual(receipt["line"]["control_port"], 7123)
        option, = fx.call("options", intent="line_bind")["items"]
        self.assertEqual(option["edges"], ["east"])
        self.assertEqual(option["parameter"], "changes")
        self.assertEqual(option["required"], ["edge", "environment"])
        self.assertEqual(option["optional"], ["transport", "control_port"])
        receipt = fx.change("line_bind", **self.pair, transport="direct")
        self.assertEqual(receipt["line"]["control_port"], 0)
        self.assertEqual(receipt["line"]["control_ports"], [])
        state = fx.call("inspect", view="network", actor="bot")
        self.assertEqual(state["lines"][0]["transport"], "direct")
        self.assertNotIn("10.0.1.", compact([state, receipt]))

    def test_preview_explains_existing_routes_and_preserves_an_explicit_choice(self):
        fx = self.fx
        rid = fx.host()
        plan = fx.plan("line_bind", **self.pair, transport="frp_tcp", control_port=7030)
        line = plan["line"]
        self.assertEqual(line["transport"], "frp_tcp")
        self.assertEqual(line["previous_transport"], "wireguard")
        self.assertEqual(line["previous_control_port"], 7000)
        self.assertEqual(line["affected_routes"], 1)
        self.assertEqual(plan["affected_routes"], [rid])
        self.assertIn("长连接", plan["hint"])
        self.assertEqual(fx.call("inspect", view="network")["lines"][0]["transport"], "wireguard")
        receipt = fx.call("apply", plan_ref=plan["plan_ref"], confirm=True)
        self.assertEqual(receipt["line"], line)
        self.assertIn("inspect", receipt["hint"])
        self.assertEqual(fx.plan("line_bind", **self.pair)["state"], "no_change")
        state = fx.call("inspect", view="network", environment="team")
        self.assertEqual(state["lines"][0]["control_port"], 7030)
        self.assertEqual(state["lines"][0]["transport"], "frp_tcp")
        self.assertEqual(state["lines"][0]["error"], "awaiting_install")
        self.assertTrue(state["lines"][0]["hint"])
        self.assertEqual(state["routes"][0]["route"], rid)

    def test_implicit_links_and_raw_listeners_have_scoped_ports(self):
        fx = self.fx
        fx.change("edge_add", edge="east", address="192.0.2.1")
        route = dict(edge="east", protocol="tcp", endpoint="socket", port=8080)
        plan = fx.plan("route_set", **route)
        self.assertEqual(plan["added_lines"], [dict(**self.pair, transport="wireguard", control_ports=[7000])])
        receipt = fx.call("apply", plan_ref=plan["plan_ref"], confirm=True)
        self.assertEqual(receipt["added_lines"], plan["added_lines"])
        receipt = fx.change("line_bind", **self.pair, transport="frp_websocket")
        self.assertEqual(len(receipt["line"]["control_ports"]), 2)
        self.assertNotIn("added_lines", receipt)
        fx.grant["endpoints"] = ["web"]
        fx.t.write()
        denied = fx.plan("line_bind", **self.pair, transport="wireguard")
        self.assertEqual(denied["code"], "route_denied")
        self.assertNotIn("affected_routes", denied)
        self.assertNotIn("line", denied)

    def test_an_unrelated_pair_stays_unchanged_and_an_old_selection_cannot_apply(self):
        fx = self.fx
        fx.grant["environments"] = ["team", "other"]
        fx.t.write()
        fx.east(transport="frp_tcp")
        fx.change("line_bind", edge="east", environment="other", transport="frp_websocket")
        fx.change("edge_add", edge="west", address="192.0.2.2", environment="team")

        def observed():
            state = fx.call("inspect", view="network")
            return {(r["edge"], r["environment"]): (r["transport"], r["control_port"]) for r in state["lines"]}

        expected = observed()
        plan = fx.plan("line_bind", **self.pair, transport="wireguard")
        fx.site["edge_control"]["default_transport"] = "frp_websocket"
        fx.t.write()
        with self.assertRaisesRegex(Refusal, "stale_option"):
            fx.call("apply", plan_ref=plan["plan_ref"], confirm=True)
        self.assertEqual(fx.plan("line_bind", **self.pair)["state"], "no_change")
        self.assertEqual(observed(), expected)
        fx.change("line_bind", **self.pair, transport="wireguard")
        expected["east", "team"] = ("wireguard", 7000)
        self.assertEqual(observed(), expected)

    def test_actionable_refusals_do_not_create_a_line(self):
        fx = self.fx
        edge = dict(edge="east", address="192.0.2.1")
        blocked = fx.plan("edge_add", **edge, transport="frp_tcp")
        self.assertEqual(blocked["code"], "transport_requires_environment")
        self.assertIn("environment", blocked["hint"])
        self.assertNotIn("line", fx.change("edge_add", **edge))
        cases = [
            (dict(transport="http"), "unsupported_transport"),
            (dict(transport="direct"), "direct_origin_required"),
            (dict(transport="direct", control_port=7030), "direct_has_no_control_port"),
            (dict(transport="wireguard", control_port=65533), "port_denied"),
            (dict(transport="frp_websocket", control_port=8080), "port_conflict"),
            (dict(transport="direct", origin_address="10.1.2.3"), "invalid_fields"),
            (dict(transport="wireguard", private_key="untrusted-value"), "invalid_fields"),
        ]
        for changes, reason in cases:
            with self.subTest(reason=reason):
                plan = fx.plan("line_bind", **self.pair, **changes)
                self.assertEqual(plan["state"], "blocked")
                self.assertEqual(plan["code"], reason)
                self.assertTrue(plan["hint"])
                self.assertNotIn("untrusted-value", compact(plan))
        self.assertEqual(fx.call("inspect", view="network")["lines"], [])
