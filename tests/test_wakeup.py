"""Worker handoff and LISTEN/NOTIFY against a disposable loopback database."""

from contextlib import ExitStack, closing
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from executor import jobs
from manager import maintenance
from manager.local_pg import local_database
from manager.state import Store
from sdk.contract import compact


class ManagerHandoff(unittest.TestCase):
    def test_standby_neither_claims_nor_resumes(self):
        db = MagicMock()
        db.pending.return_value = {"new": {"status": "queued"}, "old": {"status": "running"}}
        with patch.object(jobs, "run") as run:
            jobs.drain(db, active=lambda: False)
            run.assert_not_called()

    def test_switch_during_first_job_leaves_the_rest_for_new_manager(self):
        db = MagicMock()
        # Store.pending() returns newest first. Both workers see the same journal.
        later = dict(status="queued")
        first = dict(status="running")
        db.pending.return_value = {"later": later, "first": first}
        current = "old"
        completed = []

        def execute(worker, op):
            nonlocal current
            if op is first:
                current = "new"
            op["status"] = "succeeded"
            completed.append((worker, op))

        with patch.object(jobs, "run", side_effect=execute):
            jobs.drain(db, active=lambda: current == "old")
            self.assertEqual(completed, [(db, first)])
            self.assertEqual(later["status"], "queued")
            successor = MagicMock()
            successor.pending.return_value = {"later": later}
            jobs.drain(successor, active=lambda: current == "new")
            self.assertEqual(completed, [(db, first), (successor, later)])


@unittest.skipUnless(os.environ.get("LOOM_PG_BIN"), "set LOOM_PG_BIN to PostgreSQL bin directory")
class PostgresWakeup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        cls.home = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="devops-wake-")))
        cls.url = stack.enter_context(local_database(cls.home, Path(os.environ["LOOM_PG_BIN"])))

    def setUp(self):
        self.writer = Store(self.home / self._testMethodName, _url=self.url)
        self.addCleanup(self.writer.close)
        self.worker = self.writer.reopen()
        self.addCleanup(self.worker.close)
        self.worker.listen()

    def test_only_committed_queued_operations_wake_the_worker(self):
        with self.writer.atomic():
            self.writer.put("operation", "one", dict(status="queued"))
            self.assertFalse(self.worker.wait_for_work(timeout=0.1))
            self.assertEqual(self.worker.pending(), {})
        self.assertTrue(self.worker.wait_for_work())
        self.assertEqual(self.worker.pending(), {"one": {"status": "queued"}})
        self.writer.put("operation", "one", dict(status="running"))
        self.writer.put("plan", "two", dict(status="queued"))
        self.assertFalse(self.worker.wait_for_work(timeout=0.1))

    def test_rollback_discards_wakeup_and_operation(self):
        with self.assertRaisesRegex(RuntimeError, "abort"):
            with self.writer.atomic():
                self.writer.put("operation", "one", dict(status="queued"))
                raise RuntimeError("abort")
        self.assertFalse(self.worker.wait_for_work(timeout=0.1))
        self.assertEqual(self.worker.pending(), {})

    def test_reconnect_finds_missed_work_then_receives_new_wakeups(self):
        self.worker.close()
        self.writer.put("operation", "missed", dict(status="queued"))
        with closing(self.writer.reopen()) as replacement:
            replacement.listen()
            self.assertEqual(list(replacement.pending()), ["missed"])
            self.assertFalse(replacement.wait_for_work(timeout=0.1))
            self.writer.put("operation", "new", dict(status="queued"))
            self.assertTrue(replacement.wait_for_work())
            self.assertEqual(list(replacement.pending()), ["new", "missed"])

    def test_sites_in_the_same_database_have_independent_channels(self):
        with closing(Store(self.home / "other", _url=self.url)) as other:
            other.listen()
            self.writer.put("operation", "same", dict(status="queued"))
            self.assertTrue(self.worker.wait_for_work())
            self.assertFalse(other.wait_for_work(timeout=0.1))
            self.assertEqual(other.pending(), {})
            other.put("operation", "same", dict(status="queued"))
            self.assertTrue(other.wait_for_work())
            self.assertFalse(self.worker.wait_for_work(timeout=0.1))

    def test_notification_alone_cannot_create_work(self):
        self.writer.db.execute("SELECT pg_notify(%s, %s)", (self.writer.wake_channel, "queued"))
        self.assertTrue(self.worker.wait_for_work())
        with patch.object(jobs, "run") as run:
            jobs.drain(self.worker)
            run.assert_not_called()

    def test_maintenance_handoff_after_acceptance_does_not_claim_next_job(self):
        monitor = dict(actor="operator", seconds=10)
        slots = {name: dict(monitor=monitor) for name in ("one", "two")}
        grant = dict(actions=["healthcheck", "get_operation"], projects=["demo"],
                     deployments=["*"], environments=["local"])
        site = dict(version=1, environments=dict(local=dict(slots=slots)), grants=dict(operator=grant))
        (self.writer.path / "site.json").write_text(compact(site), encoding="utf8")
        for name in slots:
            self.writer.put("deployment", name, dict(
                name=name, deployment=name, environment="local", project="demo",
                state="running", release_id="v1",
            ))

        # Simulate the version switch immediately after the probe commits.
        def active():
            return not self.writer.pending()

        with patch.object(jobs, "run") as run:
            maintenance.tick(self.worker, active=active)
            run.assert_not_called()
            operation, = self.writer.pending().values()
            self.assertEqual((operation["action"], operation["status"]), ("healthcheck", "queued"))
            self.assertEqual(len(self.writer.all("monitor")), 1)
            self.assertFalse(self.writer.all("monitor_error"))
            jobs.drain(self.writer, active=lambda: True)
            run.assert_called_once_with(self.writer, operation)
