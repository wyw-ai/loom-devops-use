"""LOOM_PG_BIN enables end-to-end tests on a disposable, private cluster."""

from contextlib import closing
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import psycopg

from manager import local_pg as pg
from manager.state import Store
from sdk.contract import Refusal


class LocalSafety(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.cluster = pg._Cluster(self.home, self.home)
        self.cluster.ctl.touch()
        self.cluster.initdb.touch()

    def test_existing_data_without_metadata_is_never_reinitialized(self):
        self.cluster.data.mkdir(parents=True)
        marker = self.cluster.data / "PG_VERSION"
        marker.write_bytes(b"17")
        with patch.object(pg, "_run") as run, self.assertRaisesRegex(Refusal, "state_invalid"):
            with pg.local_database(self.home, self.home):
                self.fail()
        run.assert_not_called()
        self.assertEqual(marker.read_bytes(), b"17")

    def test_interrupted_init_does_not_publish_partial_data(self):
        with patch.object(pg, "_run", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            with pg.local_database(self.home, self.home):
                self.fail()
        self.assertFalse(self.cluster.folder.exists())
        self.assertFalse(list(self.home.glob(".pg-*")))

    @unittest.skipUnless(os.name == "nt", "Windows initdb encoding")
    def test_non_ascii_install_uses_disposable_bootstrap_inputs(self):
        package = self.home / "站点 smoke"
        share = package / "share"
        share.mkdir(parents=True)
        (share / "postgres.bki").write_bytes(b"bootstrap")
        (package / "initpw").write_bytes(b"private")
        with patch.object(tempfile, "gettempdir", return_value=str(package)):
            with pg._init_files(package, package / "bin" / "initdb.exe") as (flag, directory):
                self.assertEqual(flag, "-L")
                self.assertTrue(directory.isascii())
                self.assertEqual(os.listdir(directory), ["postgres.bki"])
                self.assertEqual((Path(directory) / "postgres.bki").read_bytes(), b"bootstrap")
            self.assertFalse(Path(directory).exists())

    def test_connection_errors_hide_driver_details(self):
        error = psycopg.OperationalError("secret database url")
        with patch.object(pg._Cluster, "start", side_effect=error):
            with self.assertRaises(Refusal) as raised:
                with pg.local_database(self.home, self.home):
                    self.fail()
        self.assertEqual(str(raised.exception), "local_postgres_unavailable")
        self.assertTrue(raised.exception.__suppress_context__)

    def test_replaced_postmaster_is_left_alone(self):
        self.cluster.data.mkdir(parents=True)
        self.cluster.owned = (123, 100, 5432)
        (self.cluster.data / "postmaster.pid").write_bytes(b"123\npath\n200\n5432\n")
        with patch.object(pg, "_run") as run, self.assertRaisesRegex(Refusal, "identity_mismatch"):
            self.cluster.stop()
        run.assert_not_called()


@unittest.skipUnless(os.environ.get("LOOM_PG_BIN"), "set LOOM_PG_BIN to PostgreSQL bin directory")
class LocalPostgres(unittest.TestCase):
    def test_start_reopen_and_recover_owner(self):
        tmp = tempfile.TemporaryDirectory(prefix="devops private ")
        self.addCleanup(tmp.cleanup)
        home, bins = Path(tmp.name).resolve(), Path(os.environ["LOOM_PG_BIN"]).resolve()
        cluster = pg._Cluster(home, bins)
        with patch.object(subprocess, "run", wraps=subprocess.run) as run:
            with self.assertRaisesRegex(RuntimeError, "launcher interrupted"):
                with pg.local_database(home, bins) as url:
                    with self.assertRaisesRegex(Refusal, "local_postgres_busy"):
                        with pg.local_database(home, bins):
                            self.fail()
                    with closing(Store(home / "site", _url=url)) as store:
                        info = store.db.execute("""
                            SELECT current_user, current_database(), current_setting('listen_addresses'),
                                   current_setting('password_encryption'), current_setting('fsync'),
                                   rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls
                              FROM pg_roles WHERE rolname = current_user
                        """).fetchone()
                        self.assertEqual(info, ("loom_devops", "loom_devops", "127.0.0.1",
                                                "scram-sha-256", "on", False))
                        store.put("sample", "record", {"value": 123})
                    with self.assertRaises(psycopg.OperationalError):
                        psycopg.connect(url, password="wrong", connect_timeout=3).close()
                    raise RuntimeError("launcher interrupted")
            self.assertIsNone(pg._pid(cluster.data))
            owner = pg._owner(cluster.folder)
            log = (cluster.folder / "postgres.log").read_bytes()
            for key in ("admin", "password"):
                self.assertFalse(owner[key] in repr(run.call_args_list))
                self.assertFalse(owner[key].encode() in log)

        # A live cluster whose launcher exited can be recovered only with verified ownership.
        self.addCleanup(cluster.stop)
        url = cluster.start()
        with patch.object(pg, "_owner", return_value=dict(owner, tag="mismatch", port=cluster.owned[2])):
            with self.assertRaisesRegex(Refusal, "identity_mismatch"):
                with pg.local_database(home, bins):
                    self.fail()
        with psycopg.connect(url) as db:
            self.assertEqual(db.execute("SELECT 1").fetchone(), (1,))
        with pg.local_database(home, bins) as recovered:
            with closing(Store(home / "site", _url=recovered)) as store:
                self.assertEqual(store.get("sample", "record"), {"value": 123})
        self.assertIsNone(pg._pid(cluster.data))
