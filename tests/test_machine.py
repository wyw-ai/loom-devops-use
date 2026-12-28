"""Real executor heartbeat generation, installer report and inventory boundaries."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from executor import host, remote
from manager import fabric, host_join, machine
from manager.state import Store
from sdk.contract import Refusal


class Evidence(TestCase):
    def test_only_boot_digest_matches_the_local_controller_and_runner(self):
        self.addCleanup(host.machine_key.cache_clear)
        boot = uuid4()
        with patch.object(host, "_boot_uuid", return_value=boot), TemporaryDirectory() as home:
            host.machine_key.cache_clear()
            report = host.report(Path(home), dict(host="runner", channel="one", capabilities=["python"]))
            key = host_join.validate_report(report)["machine"]
            self.assertEqual(key, machine.local()["machine"])
            self.assertRegex(key, r"^[0-9a-f]{64}$")
            self.assertNotIn(boot.hex, key)
            report.pop("machine")
            self.assertEqual(host_join.validate_report(report)["machine"], "")
            with self.assertRaises(Refusal):
                host_join.validate_report(dict(report, machine=str(boot)))
        with patch.object(host, "_boot_uuid", return_value=uuid4()):
            host.machine_key.cache_clear()
            self.assertNotEqual(machine.local()["machine"], key)
        with patch.object(host, "_boot_uuid", side_effect=OSError):
            host.machine_key.cache_clear()
            self.assertEqual(machine.local()["machine"], "")


class Heartbeats(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Store(Path(temp.name))
        self.addCleanup(self.db.close)
        self.enterContext(patch.dict(os.environ, LOOM_CLUSTER_NODES="a,b,c", LOOM_NODE="a"))

    def pulse(self, node, instance, ago=0):
        self.db.db.execute("""
            INSERT INTO loom_devops.executor_members VALUES
              (%s,%s,%s,'artifact',clock_timestamp()-%s*interval '1 second')
            ON CONFLICT(site_id,node) DO UPDATE SET
                instance=excluded.instance, seen_at=excluded.seen_at
            """, (self.db.site_id, node, instance, ago))

    def test_empty_cluster_and_single_machine_reads_make_no_writes(self):
        with patch.dict(os.environ, LOOM_CLUSTER_NODES=""):
            self.assertEqual(machine.executors(self.db), {})
        with patch.object(self.db, "put", side_effect=AssertionError):
            rows = machine.executors(self.db)
            self.assertEqual(set(rows), set("abc"))
            self.assertTrue(all(not row["machine"] and not row["online"] for row in rows.values()))

    def test_current_worker_only_and_once_per_generation(self):
        fabric.initialize(self.db)
        self.pulse("a", "prior")
        self.pulse("b", "peer")
        self.pulse("d", "not-registered")
        # Reopening is how the supervisor starts a new generation. Its own
        # heartbeat may arrive after the dispatch loop first sees a live row.
        worker = self.db.reopen()
        self.addCleanup(worker.close)
        with patch.object(machine, "machine_key", return_value="1"*64):
            machine.register(worker, "b")
            remote.tick(worker, "a", worker.path, worker.path)
            self.assertEqual(self.db.all("executor_machine"), {})
            self.pulse("a", "new")
            with patch("manager.machine.time.monotonic", return_value=worker._machine_retry + 1):
                remote.tick(worker, "a", worker.path, worker.path)
            with patch.object(worker, "put", side_effect=AssertionError):
                machine.register(worker, "a")
        self.assertEqual(set(self.db.all("executor_machine")), {"a"})
        rows = machine.executors(self.db)
        self.assertEqual(set(rows), set("abc"))
        self.assertEqual(rows["a"]["machine"], "1"*64)
        self.assertTrue(rows["a"]["online"])
        self.assertGreater(rows["a"]["last_seen"], 0)
        self.assertEqual(rows["b"]["machine"], "")
        self.pulse("a", "new", 30)
        self.assertFalse(machine.executors(self.db)["a"]["online"])
        self.pulse("a", "moved")
        self.assertEqual(machine.executors(self.db)["a"]["machine"], "")
