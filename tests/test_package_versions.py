"""Exercise the whole manager, real private ZIP inbox and publisher, with no devices."""

import unittest
from unittest.mock import patch

from manager import distribution, package_versions
from manager.interaction import interact
from manager.state import Grant
from sdk.contract import Refusal
from tests import test_management, test_registry_lane


class PackageVersions(unittest.TestCase):
    def setUp(self):
        self.trial = t = test_management.Trial()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.lane = lane = test_registry_lane.RegistryLaneTests()
        self.addCleanup(lane.doCleanups)
        lane.setUp()
        self.db = t.db
        self.site = t.site
        self.packages = ["app/files", "bundle/kit", "app/host"]
        self.site["distributions"] = dict(lab=dict(socket="/private", packages=self.packages))
        self.site["grants"]["publisher"] = dict(
            actions=["distribution_read", "distribute", "discover", "status"],
            approvals=["distribute"],
            registries=["lab"],
            packages=self.packages,
        )
        t.write()
        lane.batch()
        self.remote = self.enterContext(patch.object(distribution, "remote", side_effect=self.publisher))

    def publisher(self, cfg, action, **params):
        return self.lane.site.request(dict(action=action, **params))

    def call(self, action, **params):
        return interact(self.db, "publisher", action, params)

    def items(self, app):
        return self.call("inspect", view="releases", target="registry", application=app)["items"]

    def preview(self, app, intent, rid):
        args = dict(application=app, target="registry", intent=intent, release_id=rid)
        (item,) = self.call("options", **args)["items"]
        self.assertEqual(item["release_id"], rid)
        plan = self.call("preview", ref=item["ref"])
        self.assertEqual(plan["intent"], intent)
        self.assertEqual(plan["target"], "registry")
        return plan

    def execute(self, plan):
        op = self.call("apply", plan_ref=plan["plan_ref"], confirm=True)
        self.lane.workers.pop()()
        return self.call("get_operation", operation_id=op["operation_id"])

    def release(self):
        before = self.items("files")
        self.assertEqual(len(before), 2)
        (pending,) = [r for r in before if r["state"] == "candidate"]
        for a in pending["artifacts"]:
            self.assertTrue(a["verified"])
            self.assertFalse(a["published"])
            self.assertEqual(a["run_id"], 42)
        plan = self.preview("files", "distribute", pending["release_id"])
        result = self.execute(plan)
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(len(result["items"]), 4)
        for item in result["items"]:
            self.assertEqual(item["receipt"]["sha256"], item["sha256"])
            self.assertEqual(item["receipt"]["size_bytes"], item["size_bytes"])
        return pending["release_id"]

    def test_publish_and_withdraw_without_rewriting_locks(self):
        before = self.db.all("deployment")
        rid = self.release()
        (files,) = [r for r in self.items("files") if r["recommended"]]
        (kit,) = [r for r in self.items("kit") if r["recommended"]]
        self.assertTrue(files["can_withdraw"])
        self.assertEqual(files["release_id"], rid)
        self.assertEqual(files["used_by"], ["kit@" + self.lane.after])
        self.assertEqual(
            {a["sha256"] for a in files["artifacts"]},
            {d["sha256"] for d in kit["dependencies"] if d["application"] == "files"},
        )
        self.assertEqual(len(kit["dependencies"]), 4)
        self.assertEqual(
            {a["trigger_sha256"] for a in kit["artifacts"]}, {a["sha256"] for a in files["artifacts"]}
        )
        index = self.lane.acl.read_bytes()
        for app, key in (("files", rid), ("kit", kit["release_id"])):
            current = self.call("inspect", view="distribution", application=app)["items"]
            self.assertTrue(all(r["can_withdraw"] and r["release_id"] == key for r in current))
            plan = self.preview(app, "withdraw", key)
            self.assertTrue(
                all(
                    r["previous"] == self.lane.after and r["version"] == self.lane.before
                    for r in plan["items"]
                )
            )
            self.assertEqual(self.execute(plan)["status"], "succeeded")
            history = self.items(app)
            self.assertEqual(len(history), 2)
            self.assertEqual([r["revision"] for r in history if r["recommended"]], [self.lane.before])
            self.assertEqual([r["release_id"] for r in history if r["state"] == "retired"], [key])
            self.assertFalse(
                self.call("options", intent="withdraw", target="registry", release_id=key)["items"]
            )
            self.assertFalse(
                self.call("options", intent="distribute", target="registry", application=app)["items"]
            )
        self.assertEqual(index, self.lane.acl.read_bytes())
        self.assertEqual(len(self.lane.calls), 4)
        self.assertEqual(self.db.all("deployment"), before)

    def test_withdraw_rechecks_history_and_never_rolls_back_partial_platform_set(self):
        rid = self.release()
        plan = self.preview("files", "withdraw", rid)
        prior = self.lane.art / (plan["items"][0]["sha256"] + ".zip")
        prior.write_bytes(b"invalid")
        self.assertEqual(self.execute(plan)["status"], "failed")
        self.assertFalse(self.lane.site.withdrawn.exists())
        self.assertEqual(
            [r["revision"] for r in self.items("files") if r["recommended"]], [self.lane.after]
        )

    def test_history_migration_idempotent_and_offline_never_promotes(self):
        row = self.lane.plan["items"][0]
        op = dict(
            row,
            items=[row],
            registry="lab",
            operation_id="dist-op-history",
            action="distribute",
            status="succeeded",
            created=1,
            finished=2,
        )
        del op["publisher"]
        # The new Store initializes its migration marker even for an empty database.
        self.db.db.execute(
            "DELETE FROM loom_devops.documents WHERE site_id=%s AND kind='migration' AND id=%s",
            (self.db.site_id, package_versions.MIGRATION),
        )
        self.db.put("distribution_operation", op["operation_id"], op)
        package_versions.migrate(self.db)
        snapshot = self.db.all(package_versions.INDEX)
        package_versions.migrate(self.db)
        self.assertEqual(snapshot, self.db.all(package_versions.INDEX))
        self.assertEqual(len(snapshot), 1)
        migrated = self.db.get("distribution_operation", op["operation_id"])
        self.assertEqual(migrated["target"], "registry")
        self.assertEqual(migrated["release_id"], next(iter(snapshot)))
        self.remote.side_effect = Refusal("distribution_unavailable")
        (old,) = self.items("files")
        self.assertEqual(old["state"], "unverified")
        self.assertFalse(old["can_withdraw"])
        self.assertFalse(old["recommended"])
        self.assertEqual(old["artifacts"][0]["operation_id"], op["operation_id"])

    def test_scope_and_explicit_target(self):
        self.assertFalse(distribution.handles("options", dict(intent="distribute")))
        self.assertFalse(self.items("unrelated"))
        self.remote.assert_not_called()
        self.release()
        self.site["grants"]["publisher"]["packages"] = ["app/files"]
        grant = Grant(self.site, "publisher")
        rows = package_versions.read(self.db, self.site, grant)
        self.assertTrue(rows)
        self.assertTrue(all(r["application"] == "files" and not r["used_by"] for r in rows))
        self.site["grants"]["publisher"]["packages"] = []
        self.assertEqual(package_versions.read(self.db, self.site, grant), [])

    def test_partial_inventory_and_conflict_leave_complete_cache_intact(self):
        rid = self.release()
        self.items("files")
        snapshot = self.db.get(package_versions.INDEX, rid)

        def tampered(cfg, action, **params):
            response = self.publisher(cfg, action, **params)
            row = next(
                r
                for r in response["items"]
                if r["application"] == "files" and r["version"] == self.lane.after
            )
            if change == "missing":
                response["items"].remove(row)
            elif change == "wrong_digest":
                row["sha256"] = "e" * 64
            elif change == "duplicate":
                response["items"].append(dict(row))
            else:
                return dict(items=[{}])
            return response

        self.remote.side_effect = tampered
        for change, code in (
            ("missing", "incomplete_registry_snapshot"),
            ("wrong_digest", "release_output_conflict"),
            ("duplicate", "release_output_conflict"),
            ("invalid", "invalid_registry_record"),
        ):
            (stale,) = [g for g in self.items("files") if g["release_id"] == rid]
            self.assertEqual(stale["state"], "unverified")
            self.assertEqual(stale["code"], code)
            self.assertFalse(stale["recommended"])
            self.assertEqual(len(stale["artifacts"]), 2)
            self.assertEqual(self.db.get(package_versions.INDEX, rid), snapshot)

    def test_publish_during_inventory_fetch_is_not_overwritten(self):
        (pending,) = [r for r in self.items("files") if r["state"] == "candidate"]
        plan = self.preview("files", "distribute", pending["release_id"])

        def delayed(cfg, action, **params):
            result = self.publisher(cfg, action, **params)
            if action == "versions":
                self.assertFalse(self.db.in_transaction)
                self.assertEqual(self.execute(plan)["status"], "succeeded")
            return result

        self.remote.side_effect = delayed
        (winner,) = [r for r in self.items("files") if r["release_id"] == pending["release_id"]]
        self.assertTrue(all(a["published"] and a["operation_id"] for a in winner["artifacts"]))

    def test_conflicting_legacy_records_abort_migration_atomically(self):
        row = self.lane.plan["items"][0]
        self.db.db.execute(
            "DELETE FROM loom_devops.documents WHERE site_id=%s AND kind='migration' AND id=%s",
            (self.db.site_id, package_versions.MIGRATION),
        )
        for n, sha in enumerate((row["sha256"], "c" * 64)):
            op = dict(
                row,
                items=[dict(row, sha256=sha)],
                registry="lab",
                operation_id="dist-op-history-" + str(n),
                action="distribute",
                status="succeeded",
                created=n,
                finished=n + 1,
            )
            self.db.put("distribution_operation", op["operation_id"], op)
        original = self.db.all("distribution_operation")
        with self.assertRaisesRegex(Refusal, "release_output_conflict"):
            package_versions.migrate(self.db)
        self.assertEqual(original, self.db.all("distribution_operation"))
        self.assertFalse(self.db.all(package_versions.INDEX))
        self.assertIsNone(self.db.get("migration", package_versions.MIGRATION, False))
