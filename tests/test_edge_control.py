"""Whole operator/agent contract against a real disposable PostgreSQL site."""
from unittest import TestCase
from unittest.mock import patch

from manager import edge_control as edges
from manager.state import now
from manager.plan import deployment_ref
from sdk.contract import Refusal, compact
from sdk.manifest import snapshot
from tests import test_management as fixture


class PublicIngress(TestCase):
    def setUp(self):
        t = self.t = fixture.Trial()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.db, self.site = t.db, t.site
        t.slot["units"]["server"]["members"] = [dict(name=f"replica-{n}", port=9750+n) for n in range(3)]
        eps = dict(web=dict(unit="server", protocol="http", port=8080, health="/health", default=True),
                   socket=dict(unit="server", protocol="tcp", port=8080),
                   packets=dict(unit="server", protocol="udp", port=8080))
        for version in ("one", "two"):
            root = t.root / version
            (root / "app.json").write_text(compact(dict(t.doc, endpoints=eps)))
            t.site["sources"]["source"]["revisions"][version]["digest"] = snapshot(root)
        self.site["edge_control"] = dict(manager_url="https://mgr.site.test", ports=[8080, 8443],
                                         reserved_ports=[65533], allow_endpoints=["*"],
                                         allowed_addresses=["192.0.2.1", "192.0.2.2"])
        self.grant = self.site["grants"]["operator"]
        self.grant["actions"].extend(["manage_network", "edge_installer"])
        self.grant.update(edges=["east", "west"], zones=["example.test"], domains=["*.example.test"],
                          endpoints=["web", "packets", "socket"])
        self.site["grants"]["bot"] = dict(self.grant, actions=[a for a in self.grant["actions"]
                                                               if a != "edge_installer"])
        t.write()
        t.start()
        self.dep = t.job["deployment"]
        self.assertEqual(self.dep, deployment_ref("team", "primary"))

    def call(self, verb, actor="operator", **args):
        return self.t.ask("interaction."+verb, args, actor)

    def plan(self, kind, **changes):
        choices = self.call("options", intent=kind)
        self.assertEqual(len(choices["items"]), 1, choices)
        option = choices["items"][0]
        return self.call("preview", ref=option["ref"], changes=changes)

    def change(self, kind, **c):
        p = self.plan(kind, **c)
        self.assertEqual(p.get("state"), "ready", p)
        args = dict(plan_ref=p["plan_ref"], confirm=True)
        done = self.call("apply", **args)
        self.assertEqual(done["status"], "succeeded")
        self.assertEqual(self.call("apply", **args), done)
        return done

    def test_adopt_existing_gateway(self):
        import ast, hashlib, secrets
        path = self.t.root / 'sample.pyz'
        path.write_bytes(b'approved package')
        conf = dict(manager_url='https://mgr.site.test', package=str(path.resolve()), notify_claim=True,
                    sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        self.site.pop('edge_control')
        self.site.update(network=dict(edges=dict(east=dict(address='192.0.2.1'))),
                         edge_adoption=dict(east=conf))
        self.t.write()
        def issue(actor='operator'):
            result = edges.installer(self.db, self.site, actor, dict(edge='east'))
            source = result['install_script']
            compile(source, 'script', 'exec')
            line = next(s for s in source.splitlines() if s.startswith('url,edge,ticket,expected='))
            return ast.literal_eval(line.split('=',1)[1])[2]
        def report(key, phase, **kw):
            return edges.callback(self.db, {'Authorization':'Bearer '+key}, 'enroll',
                                  dict(mode='existing',edge='east',phase=phase,**kw))
        with self.assertRaises(Refusal):
            issue('bot')
        invalidated, key = issue(), issue()
        marker=path.with_suffix('.request')
        with patch('manager.edge_adopt.now',return_value=now()+864000000):
            with self.assertRaises(Refusal):
                report(key,'download')
            self.assertTrue(self.call('inspect',view='network')['edges'][0]['can_adopt'])
            key=issue()
        with self.assertRaises(Refusal):
            report(invalidated, 'download')
        self.assertEqual(report(key,'download'), path.read_bytes())
        self.assertFalse(marker.exists())
        path.write_bytes(b'wrong')
        with self.assertRaises(Refusal):
            report(key,'download')
        path.write_bytes(b'approved package')
        session = secrets.token_urlsafe(32)
        claim = hashlib.sha256(session.encode()).hexdigest()
        params = dict(claim=claim,snapshot='a'*64,public_key='A'*43+'=')
        report(key,'claimed',**params)
        self.assertEqual(marker.read_text(),claim)
        for fn in [issue,lambda: report(key,'claimed',**params),lambda:report(key,'invitation'),
                   lambda:report(session,'switched')]:
            with self.assertRaises(Refusal):
                fn()
        self.assertEqual(report(session,'invitation'),{})
        report(session,'paired')
        self.assertEqual(self.call('inspect',view='network')['edges'][0]['adoption'],'paired')
        self.assertFalse(self.db.get('edge_identity','east',False))
        self.assertFalse(edges.desired(self.db)['edges'])
        with patch('manager.edge_adopt.now',return_value=now()+3700000),self.assertRaises(Refusal):
            report(session,'registered')

    def east(self, **options):
        self.change("edge_add", edge="east", address="192.0.2.1", environment="team", **options)

    def host(self, **options):
        self.east(**options)
        self.change("zone_add", zone="example.test", edges=["east"], wildcard=True)
        return self.change("route_set", domain="app.example.test", protocol="http", port=8080)["affected_routes"][0]

    def test_replica_counts_follow_inventory_without_a_scale_target(self):
        dep = self.db.get("deployment", self.dep)
        dep.pop("replicas", None)
        self.db.put("deployment", self.dep, dep)
        self.t.slot["units"]["server"]["provider"] = "docker"
        self.t.write()

        def check(count):
            item, = [row for row in self.call("inspect", query="primary")["items"]
                     if row.get("deployment") == self.dep]
            info = self.call("inspect", deployment=self.dep)
            self.assertEqual(item["running_replicas"], count)
            self.assertEqual(info["running_replicas"], count)
            members = self.call("inspect", view="replicas", deployment=self.dep)["items"]
            self.assertEqual(sum(m["status"] == "running" for m in members), count)

        check(3)
        dep["replicas"] = 2
        self.db.put("deployment", self.dep, dep)
        check(2)
        dep["state"] = "stopped"
        self.db.put("deployment", self.dep, dep)
        check(0)

    def test_executor_placements_are_visible_but_not_local_targets(self):
        from manager import fleet
        dep = self.db.get("deployment", self.dep)
        dep.pop("replicas", None)
        self.db.put("deployment", self.dep, dep)
        self.t.slot["units"]["server"]["provider"] = "docker"
        self.t.write()
        profile = dict(release_id=dep["release_id"], runtime="docker", stateless=True,
                       image="example/web@sha256:"+"1"*64, port=8080, health="/health")
        cfg = dict(deployments={self.dep: profile})
        self.assertEqual(fleet.deployment(self.db, cfg, self.dep)[0]["replicas"], 3)

        def place(key, *, live=True, status="healthy", release=None):
            self.db.put("fleet_host", key, dict(host=key, name=key, oi_host="oi-"+key, platform="linux",
                source="script", capabilities=["docker"], resources={}, executor="executor-"+key,
                maintenance=False, environments=["team"], last_seen=now() if live else 0, credential="never-show"))
            self.db.put("fleet_instance", key, dict(host=key, deployment=self.dep, port=6999,
                replica="remote-"+key, environment="team", application="demo", status=status,
                release_id=release or dep["release_id"]))

        place("one")
        self.assertEqual(fleet.deployment(self.db, cfg, self.dep)[0]["replicas"], 4)
        place("one", status="unhealthy")
        from manager.state import Grant
        site = dict(self.site, host_management=cfg)
        operator = Grant(site, "operator")
        candidate, = fleet.inventory(self.db, site, operator)["deployments"]
        self.assertEqual(candidate["shrink_only_host"], "one")
        place("one")
        place("two", live=False)
        self.assertFalse(fleet.inventory(self.db, site, operator)["deployments"])
        with self.assertRaisesRegex(Refusal, "host_conflict"):
            fleet.deployment(self.db, cfg, self.dep)
        place("three", release="other")
        place("four", status="unhealthy")
        brief, = [r for r in self.call("inspect", query="primary")["items"] if r.get("deployment") == self.dep]
        info = self.call("inspect", deployment=self.dep)
        detail = self.call("inspect", view="replicas", deployment=self.dep)
        for row in (brief, info, detail):
            self.assertEqual((row["replicas"], row["running_replicas"], row["base_replicas"]), (7, 4, 3))
            self.assertEqual((row["remote_replicas"], row["running_remote_replicas"]), (4, 1))
            self.assertIsNone(row["max_replicas"])
        self.assertEqual(len(detail["items"]), 3)
        extras = detail["remote_instances"]
        self.assertEqual({i["host"]: i["status"] for i in extras},
                         dict(one="running", two="unavailable", three="drift", four="unhealthy"))
        self.assertTrue(all(i["actions"] == [] and "port" not in i for i in extras))
        self.assertNotIn("never-show", str(detail))
        self.assertEqual(self.db.get("deployment", self.dep), dep)
        self.assertEqual(self.plan("replica", intent="restart", replica="remote-one")["state"], "blocked")

        inventory = fleet.inventory(self.db, site, operator)
        offline, = [r for r in inventory["items"] if not r["online"]]
        self.assertTrue(offline["in_use"])
        self.assertEqual(offline["instances"][0]["replica"], "remote-two")
        self.assertNotIn("port", offline["instances"][0])
        self.assertNotIn("never-show", str(inventory))
        self.site["grants"]["host-manager"] = dict(actions=["status", "manage_hosts"], projects=["another"],
                                                   environments=["team"], deployments=["*"])
        scope = Grant(self.site, "host-manager")
        limited = fleet.inventory(self.db, self.site, scope)
        self.assertTrue(all(not r["instances"] for r in limited["items"]))
        self.assertTrue(all(r["in_use"] for r in limited["items"] if r["managed"]))
        self.assertNotIn(self.dep, str(limited))

    def test_registration_callback_grants_and_cross_site_redaction(self):
        rid = self.host(transport="frp_tcp")
        state = self.call("inspect", view="network", environment="team", actor="bot")
        self.assertFalse(state["can_issue_installer"])
        self.assertEqual(state["edges"][0]["status"], "awaiting_install")
        self.assertEqual(state["routes"][0]["status"], "pending_line")
        self.assertFalse(self.call("inspect", view="network", environment="other")["edges"])
        with self.assertRaisesRegex(Refusal, "denied"):
            edges.installer(self.db, self.site, "bot", dict(edge="east"))
        args = (self.db, self.site, "operator", {"edge": "east"})
        first = edges.installer(*args)
        invitation = edges.installer(*args)
        compile(invitation["install_script"], "<installation>", "exec")
        self.assertNotIn(invitation["enroll"], invitation["script_url"])
        client = dict(edge="east", identity="local", version="3.0")
        def enroll(packet):
            return edges.callback(self.db, {"Authorization":"Bearer "+packet["enroll"]}, "enroll", client)
        with self.assertRaisesRegex(Refusal, "denied"):
            enroll(first)
        auth = enroll(invitation)
        with self.assertRaisesRegex(Refusal, "denied"):
            enroll(invitation)
        headers = {"Authorization":"Bearer "+auth["token"]}
        cfg = edges.callback(self.db, headers, "sync", client)
        self.assertEqual(len(cfg["lines"]), 1)
        self.assertNotIn("backends", cfg["routes"][0])
        with self.assertRaisesRegex(Refusal, "denied"):
            edges.callback(self.db, headers, "sync", dict(client, identity="different"))
        origin = edges.make_config(self.db, self.site)
        self.assertEqual(origin["routes"][0]["backends"][0]["port"], 9750)
        with patch.object(edges, "_resolve", return_value=["192.0.2.1"]):
            edges.observe_dns(self.db, self.site)
        def obs(c):
            return dict(status="ready", revision=c["revision"], lines=[dict(id=c["lines"][0]["id"], status="ready")],
                        routes=[dict(id=c["routes"][0]["id"], status="ready", requests=1, active=0)],
                        logs=[dict(id=c["routes"][0]["id"], at=now(), status=200, backend="replica-0",
                                   headers="not-persisted")])
        edges.callback(self.db, headers, "sync", dict(client, **obs(cfg)))
        edges.report(self.db, "@origin", obs(origin), origin)
        result = self.call("inspect", view="network", deployment=self.dep)
        self.assertEqual(result["routes"][0]["status"], "ready")
        with patch.object(edges, "_resolve", side_effect=lambda _, h: ["192.0.2.2" if h == "app.example.test" else "192.0.2.1"]):
            edges.observe_dns(self.db, self.site)
        self.assertEqual(self.call("inspect", view="network")["routes"][0]["status"], "pending_dns")
        self.assertNotIn(cfg["lines"][0]["token"], compact(result))
        traffic = self.call("diagnose", view="traffic", route=rid)
        self.assertEqual(traffic["logs"][0]["backend"], "replica-0")
        self.assertNotIn("not-persisted", compact(traffic))

    def test_exact_override_multi_edge_and_approval(self):
        rid = self.host()
        self.change("edge_add", edge="west", address="192.0.2.2")
        self.change("record_set", zone="example.test", name="app", edges=["east","west"])
        self.change("route_set", domain="other.example.test", port=8080, protocol="http")
        net = edges.desired(self.db)
        self.assertEqual(net["routes"][rid]["edges"], ["east","west"])
        self.assertEqual(len(net["lines"]), 2)
        self.assertEqual(edges.choose(net, "other.example.test")[2]["edges"], ["east"])
        self.assertEqual(self.plan("route_set", domain="app.example.test", protocol="http", port=8080,
                                   policy="least_conn")["code"], "route_conflict")
        self.grant["edges"] = ["east"]
        self.t.write()
        state = self.call("inspect", view="network")
        self.assertEqual(len(state["routes"]), 1)
        self.assertEqual(self.plan("route_remove", route=rid)["code"], "route_missing")
        self.assertEqual(self.plan("record_set", zone="example.test", name="app", edges=["east"])["code"],
                         "edge_denied")
        self.grant["approvals"] = []
        self.t.write()
        plan = self.plan("zone_add", zone="example.test")
        self.assertEqual(plan["code"], "zone_exists")
        plan = self.plan("record_set", zone="example.test", name="other", edges=["east"])
        self.assertEqual(plan["approval"], "pending")
        with self.assertRaisesRegex(Refusal, "approval_required"):
            self.call("apply", plan_ref=plan["plan_ref"], confirm=True)

    def test_port_claims_and_raw_transport(self):
        self.assertEqual(self.plan("edge_add", edge="east", address="192.0.2.1", control_port=65533)["code"],
                         "port_denied")
        self.east()
        self.assertEqual(self.plan("route_set", edge="east", protocol="tcp", port=8080)["code"],
                         "endpoint_protocol_mismatch")
        for protocol, endpoint in (("tcp", "socket"), ("udp", "packets")):
            self.change("route_set", edge="east", protocol=protocol, port=8080, endpoint=endpoint)
        self.assertEqual(len(edges.desired(self.db)["lines"]), 3)
        self.assertEqual(self.plan("route_set", edge="east", protocol="http", port=8080)["code"],
                         "port_conflict")
        self.assertEqual(self.plan("route_set", edge="east", protocol="http", port=65533)["code"],
                         "listener_denied")
        self.assertEqual(self.plan("route_set", edge="east", protocol="https", cert="absent", port=8443)["code"],
                         "certificate_mismatch")

    def test_placement_change_keeps_routes_valid(self):
        rid = self.host()
        def preflight(action, **args):
            return self.t.ask("preflight", dict(action=action,input=dict(deployment=self.dep, **args)))
        self.assertEqual(preflight("undeploy")["code"], "remove_routes_first")
        self.assertEqual(preflight("publish", revision="three")["code"], "endpoint_unavailable")
        self.assertEqual(self.plan("replica", replica="replica-0", intent="drain")["code"], "no_active_backends")
        self.t.change("change_runtime", intent="scale", replicas=2, deployment=self.dep)
        self.change("replica", replica="replica-0", intent="drain")
        self.assertEqual(preflight("change_runtime", intent="scale", replicas=1)["code"], "no_active_backends")
        self.change("replica", replica="replica-0", intent="resume")
        self.change("route_set", route=rid, domain="app.example.test", protocol="http", port=8080,
                    policy="weighted", weights={"replica-0": 2, "replica-1": 1})
        self.assertEqual(preflight("change_runtime", intent="scale", replicas=3)["code"], "review_traffic_weights")
        self.change("route_remove", route=rid)
        self.assertEqual(preflight("undeploy")["state"], "ready")

    def test_old_confirmation_does_not_overwrite_new_state(self):
        self.east()
        p = self.plan("zone_add", zone="example.test", edges=["east"])
        self.change("edge_add", edge="west", address="192.0.2.2")
        with self.assertRaisesRegex(Refusal, "stale_option"):
            self.call("apply", plan_ref=p["plan_ref"], confirm=True)
        self.assertFalse(edges.desired(self.db)["zones"])

    def test_release_with_hostname_publishes_route_only_on_commit(self):
        self.change("edge_add", edge="east", address="192.0.2.1")
        self.change("zone_add", zone="example.test", edges=["east"], wildcard=True)
        candidate, = self.call("options", intent="update", deployment=self.dep)["items"]
        args = dict(ref=candidate["ref"], domain="app.example.test", revision="two")
        self.assertEqual(self.call("preview", **args)["code"], "listener_required")
        self.site["edge_control"].update(default_listener=dict(protocol="http", port=8080))
        self.t.write()
        candidate, = self.call("options", intent="update", deployment=self.dep)["items"]
        args["ref"] = candidate["ref"]
        plan = self.call("preview", **args)
        self.assertEqual(plan.get("state"), "ready", plan)
        self.assertEqual(plan["entry_routes"][0]["domain"], "app.example.test")
        self.assertEqual(plan["added_lines"], [dict(edge="east", environment="team",
                                                    transport="wireguard", control_ports=[7000])])
        self.assertFalse(edges.desired(self.db)["routes"])
        receipt = self.call("apply", plan_ref=plan["plan_ref"], confirm=True)
        self.assertFalse(edges.desired(self.db)["routes"])
        from executor.jobs import drain
        drain(self.db)
        op = self.call("get_operation", operation_id=receipt["operation_id"])
        self.assertEqual(op.get("status"), "succeeded", op)
        self.assertEqual(op["ingress_status"], "pending_verification")
        self.assertEqual(op["added_lines"], plan["added_lines"])
        self.assertEqual(self.call("inspect", query="app.example.test")["items"][0]["deployment"], self.dep)
        entry, = self.call("inspect", deployment=self.dep)["entry_routes"]
        self.assertEqual(entry["status"], "pending_line")
        self.assertEqual(entry["port"], 8080)


    def test_replacing_a_device_revokes_old_sync_and_requires_explicit_detach(self):
        rid = self.host()
        self.assertEqual(self.plan("line_unbind", edge="east", environment="team")["code"], "line_in_use")
        self.assertEqual(self.plan("record_remove", zone="example.test", name="*")["code"], "record_in_use")
        self.assertEqual(self.plan("zone_remove", zone="example.test")["code"], "zone_in_use")
        self.assertEqual(self.plan("edge_remove", edge="east")["code"], "edge_in_use")
        creds = edges.installer(self.db, self.site, "operator", dict(edge="east"))
        client = dict(edge="east", identity="local", version="3.0")
        auth = edges.callback(self.db, {"Authorization":"Bearer "+creds["enroll"]}, "enroll", client)
        synced = {"Authorization":"Bearer "+auth["token"]}
        self.assertTrue(edges.callback(self.db, synced, "sync", client)["lines"])
        self.assertEqual(self.call("options", intent="edge_reset", actor="bot")["total"], 0)
        result = self.change("edge_reset", edge="east")
        self.assertEqual(result["affected_routes"], [rid])
        with self.assertRaisesRegex(Refusal, "denied"):
            edges.callback(self.db, synced, "sync", client)
        self.assertFalse(edges.make_config(self.db, self.site)["lines"])
        self.change("route_remove", route=rid)
        self.change("line_unbind", edge="east", environment="team")
        for name in ("*", "@"):
            self.change("record_remove", zone="example.test", name=name)
        self.change("zone_remove", zone="example.test")
        self.change("edge_remove", edge="east")
        self.assertFalse(edges.desired(self.db)["edges"])
