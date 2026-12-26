"""Exercise the same proposal, accept and executor path as the OIApp."""
import json
from pathlib import Path
import sys
from unittest import TestCase
from unittest.mock import patch

from executor.jobs import drain
from sdk.contract import Refusal, compact
from sdk.generate import TOOLS
from sdk.manifest import snapshot
from tests import test_management as fixture


ADAPTER = """
import json,os,pathlib,sys
a=json.load(sys.stdin)
if a["action"]=="prepare":
    f=pathlib.Path(a["credential_file"])
    with os.fdopen(os.open(f, os.O_EXCL|os.O_WRONLY|os.O_CREAT, 0o600), 'w') as out:
        out.write(a["allocation_id"])
"""


class Assembly(TestCase):
    def setUp(self):
        t = self.t = fixture.Trial()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.db = t.db
        self.grant = t.site["grants"]["operator"]
        self.grant.update(resources=["*"], allocations=["*"], modes=["shared", "external"])
        self.env = t.site["environments"]["team"]
        self.env.update(modes=["shared", "external"])
        self.offer = dict(capabilities=["db"], capacity=1, driver="adapter",
                          argv=[sys.executable, "-c", ADAPTER])
        t.slot["provides"] = dict(store=self.offer)
        self.env["slots"].update(web={k:v for k,v in t.slot.items() if k != "provides"},
                                 qa={k:v for k,v in t.slot.items() if k != "provides"})
        t.doc.update(dependencies=dict(db=dict(kind="resource", capabilities=["db"], allocate=True)))
        t.doc["units"]["server"]["bindings"] = dict(database="db")
        for name in ("two", "three"):
            root = t.root / name
            (root / "app.json").write_text(compact(t.doc))
            t.site["sources"]["source"]["revisions"][name]["digest"] = snapshot(root)
        t.write()
        t.start()
        self.payload = dict(project="demo", environment="team", name="web", revision="two")

    def check(self, **kwargs):
        return self.t.ask("preflight", dict(action="publish", input=dict(self.payload, **kwargs)))

    def inventory(self):
        return self.t.ask("inspect", dict(environment="team"))["resources"]

    def test_preview_apply_repeat_update_rollback_retain_redeploy(self):
        plan = self.check()
        self.assertEqual(plan["assembly"][0]["action"], "allocate")
        self.assertNotIn("credential_file", compact(plan))
        self.assertNotIn(str(self.db.path), compact(plan))
        self.assertFalse(self.db.all("allocation"))
        args = dict(plan_ref=plan["plan_ref"], confirm=True)
        first = self.t.ask("apply", args)
        drain(self.db)
        op = self.t.ask("apply", args)
        self.assertEqual(first["operation_id"], op["operation_id"])
        self.assertEqual(op["status"], "succeeded", op)
        target = dict(deployment=op["deployment"])
        path = Path(json.loads((self.t.root/"events").read_text().splitlines()[-1])["binding_files"]["database"])
        aid = plan["assembly"][0]["allocation"]
        self.assertEqual(path.read_text(), aid)
        self.assertEqual(self.inventory()[0]["consumers"], [op["deployment"]])
        self.assertNotIn("argv", compact(self.inventory()))
        self.assertEqual(self.check(name="qa")["code"], "quota_exceeded")
        self.t.change("publish", revision="three", **target)
        self.t.change("rollback", release_id=op["release_id"], **target)
        self.assertEqual(list(self.db.all("allocation")), [aid])
        self.t.change("change_runtime", intent="stop", **target)
        self.assertTrue(path.is_file())
        self.t.change("undeploy", **target)
        self.assertFalse(path.exists())
        self.assertEqual(self.db.get("allocation", aid)["state"], "retained")
        self.assertEqual(self.inventory()[0]["consumers"], [])
        self.assertEqual(self.check(name="qa")["code"], "quota_exceeded")
        self.assertEqual(self.check()["assembly"][0]["action"], "reuse")
        self.t.change("publish", **self.payload)
        self.assertEqual(path.read_text(), aid)
        self.assertEqual(self.db.get("allocation", aid)["state"], "active")

    def test_denied_unhealthy_and_changed_capacity(self):
        ref = self.inventory()[0]["ref"]
        self.grant["allocations"] = []
        self.t.write()
        blocked = self.check()
        self.assertEqual(blocked["code"], "missing_resource")
        self.assertNotIn(ref, compact(blocked))
        self.grant["allocations"] = ["*"]
        self.t.write()
        p = self.check()
        self.offer["capacity"] = 3
        self.t.write()
        with self.assertRaisesRegex(Refusal, "stale_plan"):
            self.t.ask("apply", dict(plan_ref=p["plan_ref"], confirm=True))
        self.t.change("change_runtime", intent="stop", **self.t.target)
        self.assertEqual(self.check()["code"], "missing_resource")
        self.assertFalse(self.db.all("allocation"))

    def test_ambiguous_no_implicit_first_and_no_user_allocation_id(self):
        self.env["slots"]["other"] = self.t.slot
        self.t.write()
        self.t.change("publish", **dict(self.payload, name="other", revision="one"))
        p = self.check()
        self.assertEqual(p["code"], "binding_required")
        self.assertEqual(len(p["candidates"]), 2)
        choice = dict(mode="shared", ref=p["candidates"][1]["ref"])
        plan = self.check(bindings=dict(db=choice))
        self.assertEqual(plan["bindings"]["db"]["ref"], choice["ref"])
        self.assertEqual(self.check(bindings=dict(db=dict(choice, allocation="forged")))["state"], "blocked")
        self.assertFalse(self.db.all("allocation"))

    def test_failed_first_rollout_revokes_access(self):
        args = self.t.plan("publish", **self.payload)
        self.t.ask("publish", args)
        with patch("providers.runtime.action", side_effect=[Refusal("failed_probe"), None]):
            drain(self.db)
        self.assertEqual(self.t.ask("publish", args)["status"], "failed")
        row, = self.db.all("allocation").values()
        self.assertEqual(row["state"], "retained")
        self.assertFalse(list((self.db.path/"allocations").glob("*.url")))

    def test_retained_identity_beats_new_provider_and_revoked_release_stops_early(self):
        op = self.t.change("publish", **self.payload)
        target = dict(deployment=op["deployment"])
        self.grant["allocations"] = []
        self.t.write()
        preview = self.t.ask("preflight", dict(action="undeploy", input=target))
        self.assertEqual(preview["code"], "binding_denied")
        self.assertNotIn("primary", compact(preview))
        self.grant["allocations"] = ["*"]
        self.env["slots"]["second"] = self.t.slot
        self.t.write()
        self.t.change("undeploy", **target)
        self.t.change("publish", **dict(self.payload, name="second", revision="one"))
        first = self.t.target["deployment"]
        self.assertEqual(self.check()["bindings"]["db"]["provider"], first)
        self.t.change("change_runtime", intent="stop", **self.t.target)
        self.assertEqual(self.check()["code"], "binding_unavailable")

    def test_supply_plan_is_separate_and_never_silently_accepted(self):
        self.t.change("undeploy", **self.t.target)
        options = self.t.ask("options", dict(intent="launch", environment="team"))
        item = next(i for i in options["items"] if i["name"] == "web")
        block = self.t.ask("preview", dict(ref=item["ref"]))
        self.assertEqual(block["next"], "confirm_provider")
        self.assertNotIn("plan_ref", block)
        option, = block["supply_options"]
        self.assertEqual(option["name"], "primary")
        provider = self.t.ask("preview", dict(ref=option["ref"], revision="one"))
        self.assertEqual(provider["state"], "ready")
        self.assertFalse(self.db.pending())
        self.assertFalse(self.db.all("allocation"))

    def test_interrupted_before_first_unit_cleans_up_without_starting_consumer(self):
        args = self.t.plan("publish", **self.payload)
        op = self.t.ask("publish", args)
        from manager import resources
        provision = resources.provision
        def crash_after_provision(*args, **kwargs):
            provision(*args, **kwargs)
            raise KeyboardInterrupt
        with patch.object(resources, "provision", side_effect=crash_after_provision):
            with self.assertRaises(KeyboardInterrupt):
                drain(self.db)
        self.assertEqual(self.db.get("operation", op["operation_id"])["touched"], [])
        drain(self.db)
        row, = self.db.all("allocation").values()
        self.assertEqual(row["state"], "retained")
        self.assertEqual(self.t.ask("publish", args)["recovery"], "removed")
        self.assertIsNone(self.db.get("deployment", op["deployment"], False))
        self.assertFalse(list((self.db.path/"allocations").glob("*.url")))

    def test_unknown_provider_result_never_passes_for_verified_retention(self):
        args = self.t.plan("publish", **self.payload)
        self.t.ask("publish", args)
        with patch("providers.allocations.prepare", side_effect=Refusal("allocation_postgres_failed")), \
                patch("providers.allocations.release", side_effect=Refusal("allocation_database_missing")):
            drain(self.db)
        op = self.t.ask("publish", args)
        self.assertEqual((op["status"], op["recovery"]), ("unknown", "verification_failed"))
        row, = self.db.all("allocation").values()
        self.assertEqual(row["state"], "unknown")
        self.assertEqual(self.check()["code"], "allocation_review_required")

    def test_move_to_another_alias_requires_handoff(self):
        op = self.t.change("publish", **self.payload)
        self.t.doc["units"]["server"]["bindings"] = dict(another="db")
        root = self.t.root / "three"
        (root/"app.json").write_text(compact(self.t.doc))
        self.t.site["sources"]["source"]["revisions"]["three"]["digest"] = snapshot(root)
        self.t.write()
        preview = self.t.ask("preflight", dict(action="publish",
                                  input=dict(deployment=op["deployment"], revision="three")))
        self.assertEqual(preview["code"], "binding_change_requires_handoff")

    def test_eight_actions_and_discovery(self):
        self.assertEqual(set(TOOLS), {"inspect", "options", "preview", "apply", "get_operation",
                                      "history", "diagnose", "healthcheck"})
        self.assertIn("launch", self.t.ask("options", dict(area="resource"))["intents"])
        with self.assertRaises(Refusal):
            self.t.ask("options", dict(area="network", intent="launch"))
        self.assertEqual(self.t.ask("options", dict(intent="connect"))["total"], 0)
