"""Distribution uses the shared action contract independently of deployment."""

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
        self.pin = dict(kind="app", application="fs", version="3", commit="a" * 40)
        self.offer = dict(self.pin, key="d" * 64, dependents=["kit"], publisher="lab")
        base = dict(self.pin, publisher="lab", platform="linux", arch="amd64", size_bytes=123)
        self.items = [
            dict(base, sha256="b" * 64),
            dict(base, kind="bundle", application="kit", sha256="c" * 64),
        ]
        t.site["distributions"] = dict(b=dict(socket="/private", packages=["app/fs", "bundle/kit"]))
        self.grant = dict(
            actions=["distribution_read", "distribute", "discover"],
            approvals=["distribute"],
            registries=["b"],
            packages=["app/fs", "bundle/kit"],
            distribution_only=dict(b=self.pin),
        )
        t.site["grants"].update(publisher=self.grant, other=dict(self.grant))
        t.write()
        stub = patch("manager.distribution.remote", side_effect=self.remote)
        self.requests = stub.start()
        self.addCleanup(stub.stop)

    def remote(self, cfg, action, **params):
        if action == "inventory":
            return dict(items=[self.offer], choices=[self.offer], withdrawals=[])
        if action == "plan":
            return dict(self.offer, items=self.items, fingerprint="e" * 64)
        if action == "submit":
            return dict(status="queued", items=self.items)
        return dict(
            status="succeeded",
            items=[
                dict(r, receipt=dict(r, name=r["application"], source="lab", deprecated=False))
                for r in self.items
            ],
        )

    def call(self, action, actor="publisher", **kw):
        return interact(self.t.db, actor, action, kw)

    def preview(self):
        (choice,) = self.call("options", intent="distribute", target="registry")["items"]
        return self.call("preview", ref=choice["ref"])["plan_ref"]

    def test_registry_only_application_and_search_follow_package_visibility(self):
        result = self.call("inspect", application="fs")
        self.assertEqual(result["kind"], "application")
        self.assertEqual(result["delivery"], ["registry"])
        self.assertIn("withdraw", result["hint"])
        found = self.call("inspect", query="fs")
        self.assertTrue(any(r.get("application") == "fs" for r in found["items"]))
        self.grant["packages"] = ["bundle/kit"]
        self.t.write()
        self.assertFalse(any(r.get("application") == "fs" for r in self.call("inspect", query="fs")["items"]))
        with self.assertRaises(Refusal):
            self.call("inspect", application="fs")

    def test_recommended_device_selectors_distinguish_package_kinds(self):
        app, bundle = self.items
        app = dict(app, application="kit")
        site = self.t.site
        site["distributions"]["b"]["packages"].append("app/kit")
        self.grant["packages"].append("app/kit")
        del self.grant["distribution_only"]
        self.t.write()
        self.requests.side_effect = None
        self.requests.return_value = dict(items=[app, bundle, dict(application="fs", kind="app",
                                          candidate=self.pin)], choices=[], withdrawals=[])
        rows = self.call("inspect", view="distribution")["items"]
        self.assertEqual({r.get("device_selector") for r in rows}, {"kit", "bundle:kit", None})
        self.assertTrue(all(c.args[1] == "inventory" for c in self.requests.call_args_list))

    def test_receipts_and_replay(self):
        before = self.t.db.all("deployment")
        self.assertEqual(self.call("inspect", view="distribution")["items"][0]["application"], "fs")
        plan = self.preview()
        args = dict(plan_ref=plan, confirm=True)
        with self.assertRaises(Refusal):
            self.call("apply", actor="other", **args)
        op = self.call("apply", **args)
        self.assertEqual(op["status"], "queued")
        (history,) = self.call("history", view="distribution", application="kit", package_kind="bundle")[
            "items"
        ]
        self.assertEqual(history["status"], "succeeded")
        self.assertEqual(self.call("get_operation", operation_id=op["operation_id"]), history)
        self.assertEqual(self.call("apply", **args), history)
        self.assertEqual(sum(c.args[1] == "submit" for c in self.requests.call_args_list), 1)
        self.assertEqual(self.t.db.all("deployment"), before)
        self.assertFalse(self.t.db.pending())

    def test_scope_and_revocation(self):
        plan = self.preview()
        for change in [
            dict(approvals=[]),
            dict(distribution_only=dict(b=dict(self.pin, commit="0" * 40))),
            dict(packages=["app/fs"]),
            dict(registries=[]),
        ]:
            self.t.site["grants"]["publisher"] = dict(self.grant, **change)
            self.t.write()
            with self.assertRaises(Refusal):
                self.call("apply", plan_ref=plan, confirm=True)
        self.assertFalse(self.t.db.all("distribution_operation"))

    def test_stale_choice(self):
        (choice,) = self.call("options", intent="distribute", target="registry")["items"]
        self.offer.update(commit="1" * 40)
        self.assertFalse(self.call("options", intent="distribute", target="registry")["items"])
        with self.assertRaises(Refusal):
            self.call("preview", ref=choice["ref"])

    def test_incomplete_platform_set(self):
        self.requests.side_effect = lambda *a, **kw: dict(
            items=[dict(self.offer, missing_platforms=["windows"])], choices=[], withdrawals=[]
        )
        result = self.call("options", intent="distribute", target="registry", application="fs")
        self.assertEqual(result["items"], [])
        self.assertEqual(result["missing_platforms"], ["windows"])
        self.assertIn("windows", result["hint"])

    def test_mismatched_receipt(self):
        plan = self.preview()
        self.requests.side_effect = lambda *a, **kw: dict(status="succeeded", items=self.items[:1])
        with self.assertRaisesRegex(Refusal, "receipt_mismatch"):
            self.call("apply", plan_ref=plan, confirm=True)
        self.assertEqual(list(self.t.db.all("distribution_operation").values())[0]["status"], "queued")

    def test_wrong_sender_or_size_cannot_complete_an_operation(self):
        plan = self.preview()
        response = self.remote({}, "status")
        self.requests.side_effect = lambda *a, **kw: response
        for change in (
            dict(publisher="other"),
            dict(size_bytes=124),
            dict(source="another"),
            dict(deprecated=True),
        ):
            response["items"][1]["receipt"] = dict(
                self.remote({}, "status")["items"][1]["receipt"], **change
            )
            with self.assertRaisesRegex(Refusal, "receipt_mismatch"):
                self.call("apply", plan_ref=plan, confirm=True)
