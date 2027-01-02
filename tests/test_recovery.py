"""Safe closure of uncertain mutations before and after host changes."""

import unittest
from unittest.mock import patch

import devops
from sdk.contract import Refusal, digest


class MemoryDB:
    def __init__(self, operation, deployment, *, pending=None, site=None):
        self.records = {
            "operation": {"op-1": dict(operation)},
            "deployment": {"dep-1": dict(deployment)},
        }
        if pending:
            self.records["operation"].update(pending)
        self.site_value = site or {}

    def get(self, kind, key, default=None):
        return self.records.get(kind, {}).get(key, default)

    def put(self, kind, key, value):
        self.records.setdefault(kind, {})[key] = value

    def pending(self):
        return {
            key: value
            for key, value in self.records["operation"].items()
            if value["status"] not in ("succeeded", "failed")
        }

    def site(self):
        return self.site_value


class Recovery(unittest.TestCase):
    def setUp(self):
        self.bound = dict(deployment="dep-1", release_id="rel-old", state="running", revision=4)
        self.deployment = dict(self.bound, health="healthy")
        self.plan = dict(plan_ref="plan-1", bound=dict(deployed=self.bound), site_hash="old-site")
        self.operation = dict(
            operation_id="op-1",
            status="unknown",
            action="publish",
            plan_ref="plan-1",
            deployment="dep-1",
            code="provider_failed",
            steps=[dict(step="build"), dict(step="verified")],
        )

    def database(self, **changes):
        operation = dict(self.operation, **changes.pop("operation", {}))
        deployment = dict(self.deployment, **changes.pop("deployment", {}))
        db = MemoryDB(operation, deployment, **changes)
        db.put("plan", "plan-1", dict(self.plan))
        return db

    def test_pre_touch_unknown_closes_as_failed_without_host_recovery(self):
        db = self.database()
        with patch.object(devops, "recover") as recover:
            result = devops.recover_operation(db, "op-1")
        recover.assert_not_called()
        self.assertEqual((result["status"], result["recovery"]), ("failed", "not_started"))
        self.assertEqual(result["actual"], "rel-old")
        self.assertEqual(result["steps"][-1], dict(at=result["steps"][-1]["at"],
                                                   step="manual_resolution", touched=0))
        self.assertEqual(db.pending(), {})

    def test_pre_touch_recovery_rejects_possible_resource_or_host_changes(self):
        for changes in (
            dict(operation=dict(preparing_resources=True)),
            dict(operation=dict(steps=[dict(step="switching")])),
            dict(operation=dict(steps=[dict(step="recovering")])),
        ):
            with self.subTest(changes=changes):
                db = self.database(**changes)
                with patch.object(devops, "recover") as recover, self.assertRaisesRegex(
                        Refusal, "^cannot_recover$"):
                    devops.recover_operation(db, "op-1")
                recover.assert_not_called()

    def test_touched_unknown_recovers_when_target_is_unchanged_despite_site_hash_drift(self):
        db = self.database(
            operation=dict(touched=["app"], steps=[dict(step="switching")]),
            site={"changed": True},
        )
        with patch.object(devops, "recover") as recover:
            devops.recover_operation(db, "op-1")
        recover.assert_called_once()
        self.assertEqual(recover.call_args.args[2], db.get("operation", "op-1"))

    def test_interrupted_first_deploy_recovers_only_on_unchanged_site_without_a_replacement(self):
        for checkpoint in (dict(touched=["app"]), dict(touched=[], preparing_resources=True)):
            with self.subTest(checkpoint=checkpoint), patch.object(devops, "recover") as recover:
                db = self.database(operation=checkpoint)
                db.records["deployment"].clear()
                plan = db.get("plan", "plan-1")
                bound = dict(deployment="dep-1", state="new")
                plan["bound"] = dict(deployed=bound)
                plan["site_hash"] = digest(db.site())
                job = devops.recover_operation(db, "op-1")
                recover.assert_called_once_with(db, db.site(), job, None, bound, "manual_recovery")
                db.site_value["changed"] = True
                with self.assertRaises(Refusal):
                    devops.recover_operation(db, "op-1")
                db.site_value.clear()
                db.put("deployment", "dep-1", self.deployment)
                with self.assertRaises(Refusal):
                    devops.recover_operation(db, "op-1")
                recover.assert_called_once()

    def test_interrupted_deploy_can_restore_a_stopped_target_on_unchanged_site(self):
        self.bound["state"] = "stopped"
        db = self.database(operation=dict(touched=["app"]), deployment=dict(state="stopped"))
        db.get("plan", "plan-1")["site_hash"] = digest(db.site())
        with patch.object(devops, "recover") as recover:
            devops.recover_operation(db, "op-1")
        recover.assert_called_once()

    def test_changed_target_or_other_pending_operation_cannot_recover(self):
        for changes in (
            dict(deployment=dict(release_id="rel-new")),
            dict(deployment=dict(state="stopped")),
            dict(pending={"op-2": dict(status="running", environment="team")}),
        ):
            with self.subTest(changes=changes):
                db = self.database(
                    operation=dict(touched=["app"], environment="team"),
                    **changes,
                )
                with patch.object(devops, "recover") as recover, self.assertRaises(Refusal):
                    devops.recover_operation(db, "op-1")
                recover.assert_not_called()


if __name__ == "__main__":
    unittest.main()
