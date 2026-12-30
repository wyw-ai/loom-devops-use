from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from manager.state import Store


class ProbeRecovery(TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Store(Path(folder.name))
        self.addCleanup(self.db.close)
        self.scope = dict(environment="example", project="web", deployment="dep-web")

    def fail_probe(self, key, **changes):
        op = dict(self.scope, action="healthcheck", operation_id=key, incident=key, status="failed",
                  finished=10, created=5)
        op.update(changes)
        self.db.put("operation", key, op)
        self.db.put("incident", key, dict(self.scope, incident=key, operation_id=key,
                                          at=9, state="open", code="bad_health"))

    def pass_probe(self, key="ok", **changes):
        op = dict(self.scope, action="healthcheck", operation_id=key, status="succeeded",
                  health="healthy", actual="rel-a", created=12, finished=14)
        op.update(changes)
        self.db.put("operation", key, op)

    def test_probe_receipt_resolves_only_prior_failures_for_exact_target(self):
        for key in ["one", "two"]:
            self.fail_probe(key)
        self.fail_probe("later", finished=13)
        self.fail_probe("overlap", finished=12)
        self.fail_probe("other", deployment="other")
        self.fail_probe("reused", incident="one")
        self.fail_probe("publish", action="publish")
        self.pass_probe("edited", action="save_project")
        self.pass_probe("unknown", health="unknown")
        self.pass_probe("pending", status="running")
        self.pass_probe("wrong", environment="wrong")
        self.pass_probe("incomplete", actual=None)
        self.assertTrue(all(i["state"] == "open" for i in self.db.all("incident").values()))
        self.pass_probe()
        for key, data in self.db.all("incident").items():
            if key in ("one", "two"):
                self.assertEqual((data["state"], data["resolved_by"]), ("resolved", "ok"))
            else:
                self.assertEqual(data["state"], "open")
        self.assertEqual(self.db.get("operation", "one")["status"], "failed")

    def test_backfill_is_site_local_and_preserves_first_recovery(self):
        self.pass_probe("first")
        self.pass_probe("second", created=15, finished=16)
        self.fail_probe("historic")
        self.db.db.execute("DELETE FROM loom_devops.documents WHERE site_id=%s AND kind='migration' "
                           "AND id='verified-health-recovery-v1'", (self.db.site_id,))
        self.db._recover_probe_history()
        self.db._recover_probe_history()
        self.assertEqual(self.db.get("incident", "historic")["resolved_by"], "first")
        self.assertEqual(self.db.get("migration", "verified-health-recovery-v1")["resolved"], 1)
