"""Distribution goes through the same eight actions, never through a deployment."""
import unittest
from unittest.mock import patch
from manager.interaction import interact
from sdk.contract import Refusal
from tests import test_management


class Distribution(unittest.TestCase):
    def setUp(self):
        self.t = t = test_management.Trial()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.pin = dict(kind="app", application="fs", version="3", commit="a"*40)
        self.offer = dict(self.pin, key="d"*64, dependents=["kit"])
        self.items = [dict(self.pin, sha256="b"*64), dict(kind="bundle", application="kit", sha256="c"*64)]
        t.site["distributions"] = dict(b=dict(socket="/private", packages=["app/fs", "bundle/kit"]))
        self.grant = dict(actions=["distribution_read", "distribute","discover"], approvals=["distribute"],
                          registries=["b"], packages=["app/fs","bundle/kit"], distribution_only=dict(b=self.pin))
        t.site["grants"].update(publisher=self.grant, other=dict(self.grant))
        t.write()
        stub = patch("manager.distribution.remote", side_effect=self.remote)
        self.requests = stub.start()
        self.addCleanup(stub.stop)

    def remote(self,cfg,action,**params):
        if action == "inventory":
            return dict(items=[self.offer], choices=[self.offer])
        if action == "plan":
            return dict(self.offer, items=self.items, fingerprint="e"*64)
        return dict(status="queued" if action=="submit" else "succeeded",items=self.items)

    def call(self, action, actor="publisher", **kw):
        return interact(self.t.db, actor, action, kw)

    def preview(self):
        choice, = self.call("options", intent="distribute")["items"]
        return self.call("preview", ref=choice["ref"])["plan_ref"]

    def test_receipts_and_replay(self):
        before=self.t.db.all("deployment")
        self.assertEqual(self.call("inspect",view="distribution")["items"][0]["application"],"fs")
        plan = self.preview()
        args = dict(plan_ref=plan, confirm=True)
        with self.assertRaises(Refusal):
            self.call("apply", actor="other", **args)
        op=self.call("apply", **args)
        self.assertEqual(op["status"],"queued")
        history,=self.call("history",view="distribution",application="kit",package_kind="bundle")["items"]
        self.assertEqual(history["status"],"succeeded")
        self.assertEqual(self.call("get_operation",operation_id=op["operation_id"]),history)
        self.assertEqual(self.call("apply", **args),history)
        self.assertEqual(sum(c.args[1]=="submit" for c in self.requests.call_args_list),1)
        self.assertEqual(self.t.db.all("deployment"),before)
        self.assertFalse(self.t.db.pending())

    def test_scope_and_revocation(self):
        plan=self.preview()
        for change in [dict(approvals=[]),dict(distribution_only=dict(b=dict(self.pin,commit="0"*40))),
                       dict(packages=["app/fs"]),dict(registries=[])]:
            self.t.site["grants"]["publisher"]=dict(self.grant,**change)
            self.t.write()
            with self.assertRaises(Refusal):
                self.call("apply", plan_ref=plan,confirm=True)
        self.assertFalse(self.t.db.all("distribution_operation"))

    def test_stale_choice(self):
        choice,=self.call("options",intent="distribute")["items"]
        self.offer.update(commit="1"*40)
        self.assertFalse(self.call("options",intent="distribute")["items"])
        with self.assertRaises(Refusal):
            self.call("preview",ref=choice["ref"])

    def test_incomplete_platform_set(self):
        self.requests.side_effect=lambda *a,**kw:dict(items=[dict(self.offer,missing_platforms=["windows"])],choices=[])
        result=self.call("options",intent="distribute",application="fs")
        self.assertEqual(result["items"],[])
        self.assertEqual(result["missing_platforms"],["windows"])
        self.assertIn("windows",result["hint"])

    def test_mismatched_receipt(self):
        plan=self.preview()
        self.requests.side_effect=lambda *a,**kw:dict(status="succeeded",items=self.items[:1])
        with self.assertRaisesRegex(Refusal,"receipt_mismatch"):
            self.call("apply",plan_ref=plan,confirm=True)
        self.assertEqual(list(self.t.db.all("distribution_operation").values())[0]["status"],"queued")
