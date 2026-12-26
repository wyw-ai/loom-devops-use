"""DevOps against a real independent edge-use ledger and disposable site."""
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch

from manager import gateways
from sdk.contract import Refusal
from tests import test_management

ENGINE = Path(__file__).resolve().parents[2] / "loom-oi-apps/apps/edge-use/gateway.py"


@unittest.skipUnless(ENGINE.exists(), "requires adjacent edge-use")
class Ownership(unittest.TestCase):
    def setUp(self):
        trial = self.trial = test_management.Trial()
        self.addCleanup(trial.doCleanups)
        trial.setUp()
        self.site = trial.site
        self.site["edge_oi"] = dict(gateways=dict(east=dict(instance_ref="one",host="edge",
            roles=["public","environment"],environments=["team"],
            route_owners={"example.org":"route/main"})))
        self.site["grants"]["operator"].update(gateways=["east"],actions=["*"])
        self.site["grants"]["readonly"]["gateways"]=["east"]
        trial.write()
        engine = runpy.run_path(str(ENGINE))
        app = engine["Gateway"](dict(gateway="east",state_dir=str(trial.root/"gateway"),
            seed=[dict(kind="route",id=k,spec=dict(host=k+".test")) for k in ["main","personal"]]))
        self.online = True
        self.interrupt = False
        def invoke(c,name,action,args,**kw):
            try:
                r=app.invoke(dict(actions=sorted(engine["FIELDS"]),owner="devops",adopt=["route/main"]),action,args)
            except engine["Rejected"]:
                return dict(state="blocked",code="stale_plan")
            if action=="apply" and self.interrupt:
                self.interrupt=False
                raise Refusal("lost_receipt")
            return r
        def discover(c):
            return [dict(gateway="east",instance_ref="one",ready=self.online)]
        for method,fn in (("discover",discover),("invoke",invoke)):
            mocked=patch.object(gateways.edge_oi,method,fn)
            mocked.start()
            self.addCleanup(mocked.stop)

    def call(self,action,actor="operator",**kw):
        return self.trial.ask("interaction."+action,kw,actor)

    def preview(self,intent,**fields):
        option,=self.call("options",intent="gateway_"+intent)["items"]
        return self.call("preview",ref=option["ref"],changes=fields)

    def execute(self,plan):
        receipt = self.call("apply",plan_ref=plan["plan_ref"],confirm=True)
        self.assertEqual(receipt["status"],"succeeded")
        self.assertEqual(self.call("apply",plan_ref=plan["plan_ref"],confirm=True),receipt)
        self.assertEqual(self.call("get_operation",operation_id=receipt["operation_id"])["status"],"succeeded")

    def test_wildcard_actions_do_not_announce_unapproved_adoption(self):
        self.execute(self.preview("attach",resources=["route/main"]))
        self.site["grants"]["readonly"].update(actions=["*"],approvals=[])
        self.trial.write()
        view=self.call("inspect","readonly",view="network")
        self.assertFalse(view["gateways"][0]["editable"])
        self.assertFalse(set(view["intents"]).intersection(gateways.TASKS))
        self.assertEqual(self.call("options","readonly",intent="gateway_detach")["items"],[])

    def test_selective_grant_offline_and_return(self):
        view=self.call("inspect",view="network")
        self.assertEqual(view["available_gateways"][0]["adoptable"],["route/main"])
        self.assertEqual(self.call("inspect","readonly",view="network")["available_gateways"],[])
        self.assertEqual(self.preview("attach",resources=["route/personal"])["state"],"blocked")
        self.execute(self.preview("attach",resources=[]))
        with self.assertRaises(Refusal):
            gateways.check_routes(self.trial.db,self.site,["example.org"])
        plan=self.preview("adopt",resources=["route/main"])
        with self.assertRaises(Refusal):
            self.call("apply","readonly",plan_ref=plan["plan_ref"],confirm=True)
        self.execute(plan)
        gateways.check_routes(self.trial.db,self.site,["example.org"])
        self.assertEqual(self.call("inspect","readonly",view="network")["gateways"][0]["resources"],[])
        self.online=False
        self.assertEqual(self.call("inspect",view="network")["gateways"][0]["status"],"offline")
        self.assertEqual(self.call("options",intent="gateway_detach")["items"],[])
        self.online=True
        self.execute(self.preview("release",resources=["route/main"]))
        self.execute(self.preview("detach"))
        self.assertEqual(self.call("inspect",view="network")["gateways"],[])

    def test_interrupted_receipt_replays_the_same_remote_plan(self):
        plan=self.preview("attach",resources=["route/main"])
        self.interrupt=True
        with self.assertRaisesRegex(Refusal,"lost_receipt"):
            self.execute(plan)
        self.execute(plan)
        self.assertEqual(self.call("inspect",view="network")["gateways"][0]["revision"],1)
        self.execute(self.preview("detach"))
        self.assertEqual(self.call("inspect",view="network")["available_gateways"][0]["revision"],2)

    def test_pending_option_cannot_be_rebound_or_retargeted(self):
        plan=self.preview("attach",resources=["route/main"])
        self.site["edge_oi"]["gateways"]["east"]["instance_ref"]="different"
        self.trial.write()
        with self.assertRaisesRegex(Refusal,"stale_plan"):
            self.execute(plan)
