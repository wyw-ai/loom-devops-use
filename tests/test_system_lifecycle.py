"""Exercise the operation journal and the actual OIApp -> lifecycle HTTP contract."""
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch, Mock

from app.worker import invoke
from host import inventory, lifecycle
from sdk.contract import Refusal


class Lifecycle(unittest.TestCase):
    def setUp(self):
        d = TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name).resolve()
        self.root.chmod(0o700)
        self.tokens = {}
        rules = {}
        for actor in ("operator","viewer"):
            path = self.root / actor
            self.tokens[actor] = actor * 8
            path.write_text(self.tokens[actor])
            path.chmod(0o600)
            rules[actor] = dict(token_file=str(path),
                actions=["inspect","options","preview","apply","get_operation","history"],
                intents=["adopt_system"] if actor == "operator" else [])
        self.config = dict(version=1, port=18894, callers=rules, target=dict(
            mode="adopt", project="demo", port=18893, version="1.0.0", sha256="1" * 64,
            allow_management_pause=True))
        self.path = self.root / "policy.json"
        self.save()
        self.j = lifecycle.Journal(self.path)
        self.view = dict(state="legacy",runtime=dict(health="ok"),pending=0)
        self.profile = self.mock("host.inventory.profile")
        self.profile.return_value = self.view, [dict(application="one"),dict(application="two")], "stable"
        self.execute = Mock(return_value=dict(state="succeeded",code="adopted", private="never",
                                              release_id="release-1",operation_id="op-1",replicas=2))
        self.mock("host.lifecycle.adapter").return_value = (
            lambda cfg: dict(state="ready",fingerprint="private"), self.execute)

    def mock(self, name):
        p = patch(name)
        self.addCleanup(p.stop)
        return p.start()

    def save(self):
        self.path.write_text(json.dumps(self.config))
        self.path.chmod(0o600)

    def call(self, action, actor="operator", **args):
        return self.j.call("Bearer "+self.tokens[actor], action, args)

    def preview(self):
        result = self.call("options", area="system")
        self.assertNotIn("fingerprint",result["items"][0])
        return self.call("preview",ref=result["items"][0]["ref"])["plan_ref"]

    def test_human_approval_not_exposed_to_agent_and_duplicate_apply(self):
        plan = self.preview()
        with self.assertRaisesRegex(Refusal,"approval_required"):
            self.call("apply",plan_ref=plan,confirm=True)
        with self.assertRaisesRegex(Refusal,"denied"):
            self.call("approve",plan_ref=plan)
        self.assertEqual("required", self.j.review(plan)["approval"])
        self.assertEqual("approved",self.j.review(plan,approve=True)["approval"])
        self.execute.assert_not_called()
        first = self.call("apply",plan_ref=plan,confirm=True)
        self.assertEqual(first["operation_id"],self.call("apply",plan_ref=plan,confirm=True)["operation_id"])
        self.j.step()
        self.j.step()
        self.execute.assert_called_once()
        row = self.call("get_operation",operation_id=first["operation_id"])
        self.assertEqual("succeeded",row["status"])
        self.assertEqual("op-1",row["receipt"]["operation_id"])
        self.assertNotIn("never",json.dumps(row))
        self.assertEqual([row],self.call("history",view="system")["items"])
        self.assertEqual([],self.call("history","viewer",view="system")["items"])
        with self.assertRaisesRegex(Refusal,"not_found"):
            self.call("get_operation","viewer",plan_ref=plan)
        self.assertNotIn(self.tokens["operator"].encode(),(self.root/"operations.sqlite").read_bytes())

    def test_stop_on_expiry_drift_or_revocation(self):
        plan = self.preview()
        with self.j.db() as db:
            db.execute("UPDATE plans SET expires=0")
        with self.assertRaisesRegex(Refusal,"plan_expired"):
            self.call("apply",plan_ref=plan,confirm=True)
        plan = self.preview()
        self.j.review(plan,approve=True)
        self.call("apply",plan_ref=plan,confirm=True)
        self.config["target"]["sha256"]="2"*64
        self.save()
        self.j.step()
        self.assertEqual("stale_plan",self.call("get_operation",plan_ref=plan)["code"])
        next_plan = self.preview()
        self.j.review(next_plan,approve=True)
        self.call("apply",plan_ref=next_plan,confirm=True)
        self.config["callers"]["operator"]["intents"]=[]
        self.save()
        self.j.step()
        self.assertEqual("blocked",self.call("get_operation",plan_ref=next_plan)["status"])
        self.execute.assert_not_called()

    def test_fail_closed_on_ambiguous_credentials_or_malformed_policy(self):
        actor = self.config["callers"]["viewer"]
        actor["actions"] = "inspect history"
        self.save()
        with self.assertRaisesRegex(Refusal,"invalid_host_policy"):
            lifecycle.policy(self.path)
        actor["actions"] = ["inspect","history"]
        actor["token_file"] = self.config["callers"]["operator"]["token_file"]
        self.save()
        with self.assertRaisesRegex(Refusal,"invalid_host_authority"):
            lifecycle.policy(self.path)
        del self.config["callers"]["viewer"]
        self.config["target"].update(mode="initialize",agent_grant_file=actor["token_file"])
        self.save()
        with self.assertRaisesRegex(Refusal,"separate_manager_grant_required"):
            lifecycle.policy(self.path)

    def test_no_replay_of_unconfirmed_handoff(self):
        self.config["callers"]["operator"]["preapproved"]=["adopt_system"]
        self.save()
        plan = self.preview()
        self.call("apply",plan_ref=plan,confirm=True)
        with self.j.db() as db:
            db.execute("UPDATE plans SET status='running'")
        self.j = lifecycle.Journal(self.path)
        self.j.recover()
        self.j.step()
        self.assertEqual("unknown",self.call("get_operation",plan_ref=plan)["status"])
        with self.assertRaisesRegex(Refusal,"operation_in_progress"):
            self.call("apply",plan_ref=self.preview(),confirm=True)
        self.execute.assert_not_called()

    def test_inventory_paging_and_scope_fences(self):
        p = self.call("inspect",view="inventory",limit=1)
        self.assertEqual([dict(application="two")],
                         self.call("inspect",view="inventory",cursor=p["cursor"])["items"])
        with self.assertRaisesRegex(Refusal,"inventory_changed"):
            self.call("inspect","viewer",view="inventory",cursor=p["cursor"])
        with self.assertRaisesRegex(Refusal,"host_permission_required"):
            self.call("options","viewer",area="system")
        self.view["pending"] = 1
        with self.assertRaisesRegex(Refusal,"operations_pending"):
            self.preview()
        with self.assertRaisesRegex(Refusal,"invalid_fields"):
            self.call("inspect",view="inventory",project="different")
        self.view.update(state="managed",self_deployment="manager")
        self.assertEqual("no_change",self.call("options",area="system")["state"])

    def test_oi_worker_uses_only_bound_host_grant(self):
        grant = dict(identity="trusted",instance_ref="demo",actions=["inspect"])
        frame = dict(context=dict(access_identity="trusted",instance_ref="demo"),
                     handler="inspect",input=dict(view="system"),call_id="test")
        config = dict(allowed_callers=[grant])
        self.assertEqual("host_not_connected",invoke(config,frame)["code"])
        with ThreadingHTTPServer(("127.0.0.1",0),lifecycle.Handler) as http:
            http.journal = self.j
            worker = Thread(target=http.serve_forever, daemon=True)
            worker.start()
            try:
                config["host_port"] = http.server_port
                grant.update(host_grant_file=str(self.root/"operator"))
                self.assertEqual("legacy",invoke(config,frame)["state"])
                with self.assertRaises(ValueError):
                    invoke(config,dict(frame,context=dict(access_identity="other",instance_ref="demo")))
            finally:
                http.shutdown()
                worker.join()


class Observations(unittest.TestCase):
    def test_identity_must_already_exist(self):
        with TemporaryDirectory() as d:
            root = Path(d).resolve()
            with self.assertRaisesRegex(Refusal,"identity_missing"):
                inventory.records(root)
            self.assertEqual([],list(root.iterdir()))

    def test_unrelated_project_or_changed_image_cannot_establish_ownership(self):
        container = dict(ownership="observed",container_id="id1",image="one")
        cfg = dict(mode="adopt",port=8850,site="/test",project="owned",
                   owners={"id1":dict(deployment="dep", image="two")})
        records = [("deployment","dep","app",None,None,None,"running","healthy",None,None),
                   ("project","app",None,"s",None,None,None,None,None,None)]
        with patch.object(inventory,"records",return_value=("identity",{"version":1},records)), \
             patch.object(inventory,"health",return_value=dict(health="ok")), \
             patch.object(inventory,"containers",return_value=[container]) as observe:
            view, rows, _ = inventory.profile(cfg)
            observe.assert_called_once_with("owned")
            self.assertEqual(1,view["unbound_sources"])
            self.assertEqual("observed",rows[-1]["ownership"])


    def test_manager_requires_live_release_evidence(self):
        cfg = dict(mode="adopt",port=8850,site="/test")
        source = dict(project="devops-manager")
        config = dict(version=1,sources=dict(devops=source), self_deployment_ref="dp")
        rows = [
            ("project","devops-manager",None,"devops",None,None,None,None,None,None),
            ("deployment","dp","devops-manager",None,"r1",None,"running","healthy",None,None),
            ("release","r1","devops-manager",None,None,None,None,None,None,"c"*64),
        ]
        with patch.object(inventory,"records",return_value=("identity",config,rows)), \
             patch.object(inventory,"health") as health:
            health.return_value = dict(health="ok",release="d"*64)
            view, _, _ = inventory.profile(cfg)
            self.assertEqual(view["state"],"unverified")
            self.assertIsNone(view["containers"])
            health.return_value = dict(health="ok",release="c"*64)
            self.assertEqual(inventory.profile(cfg)[0]["state"],"managed")
            rows.pop()
            self.assertEqual(inventory.profile(cfg)[0]["state"],"incomplete")
