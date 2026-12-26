"""Origin gateway control loop tests using isolated site journals and real PG locks."""
from contextlib import closing
import threading
import time
import unittest
from unittest.mock import patch

import psycopg

from manager import edge_control as ctl
from tests import test_management
from web.server import server_at


class OriginLoop(unittest.TestCase):
    def setUp(self):
        fx = test_management.Trial()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        fx.site["edge_control"] = {}
        fx.write()
        self.db = fx.db
        self.server = server_at(self.db, 0)
        self.addCleanup(self.server.server_close)
        self.done = threading.Event()
        self.live = threading.Event()
        self.live.set()
        self.cfg = dict(lines=[dict(id="demo")], routes=[], revision="r1")
        constructor = patch("providers.edge_runtime.Connector")
        self.factory = constructor.start()
        self.addCleanup(constructor.stop)
        self.client = self.factory.return_value
        self.client.apply.return_value = dict(self.cfg, status="ready")

    def start(self):
        worker = threading.Thread(target=ctl.run, args=(self.server, self.done, self.live.is_set),
                                  daemon=True)
        worker.start()

        def stop():
            self.done.set()
            worker.join(8)
            self.assertFalse(worker.is_alive())
        self.addCleanup(stop)
        return worker

    def wait(self, predicate):
        until = time.monotonic() + 8
        while not predicate():
            self.assertLess(time.monotonic(), until, "gateway loop did not converge")
            time.sleep(0.025)

    def test_dns_does_not_stall_gateway_and_single_owner(self):
        entered, resume = threading.Event(), threading.Event()

        def slow_provider(*_):
            entered.set()
            resume.wait(15)

        with patch.object(ctl, "observe_dns", side_effect=slow_provider) as dns, \
                patch.object(ctl, "make_config", return_value=self.cfg):
            first = self.start()
            second = self.start()
            try:
                self.assertTrue(entered.wait(4))
                self.wait(lambda: self.client.apply.call_count >= 2)
                self.assertTrue(self.db.get("edge_report", "@origin"))
                self.factory.assert_called_once()
                dns.assert_called_once()
                self.live.clear()
                self.wait(lambda: self.client.close.called)
                self.client.close.assert_called_once()
            finally:
                resume.set()
                self.done.set()
                first.join(6)
                second.join(6)
        with closing(self.db.reopen()) as check:
            self.assertTrue(ctl._acquire(check, "return_gateway"))
            self.assertTrue(ctl._acquire(check, "edge_dns"))

    def test_connection_loss_freezes_state_until_reacquired(self):
        snapshots = []

        def read(db, _site):
            snapshots.append(db)
            if len(snapshots) == 2:
                db.close()
                raise psycopg.OperationalError("connection lost")
            return self.cfg

        with patch.object(ctl, "make_config", side_effect=read):
            worker = self.start()
            try:
                self.wait(lambda: self.client.apply.call_count >= 2)
                self.assertIsNot(snapshots[1], snapshots[2])
                self.factory.assert_called_once()
                self.client.close.assert_not_called()
            finally:
                self.done.set()
                worker.join(6)
            self.client.close.assert_called_once()

    def test_successor_owns_lock_on_reconnect(self):
        lock_lost = threading.Event()
        acquired = threading.Event()

        def read(db, _site):
            if self.client.apply.called:
                db.close()
                lock_lost.set()
                acquired.wait(4)
                raise psycopg.OperationalError("connection lost")
            return self.cfg

        with patch.object(ctl, "make_config", side_effect=read), closing(self.db.reopen()) as peer:
            worker = self.start()
            try:
                self.assertTrue(lock_lost.wait(6))
                self.wait(lambda: ctl._acquire(peer, "return_gateway"))
                acquired.set()
                self.wait(lambda: self.client.close.called)
                self.client.close.assert_called_once()
                self.client.apply.assert_called_once()
            finally:
                self.done.set()
                acquired.set()
                worker.join(6)
