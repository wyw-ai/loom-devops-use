"""Credential boundary and isolated PostgreSQL allocation lifecycle."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from providers import allocations as provider
from sdk.contract import Refusal


def private(path, value):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(value)


class ProviderBoundary(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / "bindings" / "app.url"
        self.admin = self.root / "admin"
        self.config = dict(driver="postgres", admin_url_file=str(self.admin))

    def test_validate_does_not_connect_execute_or_return_secrets(self):
        private(self.admin, "postgresql://admin:test@localhost:5432/admin?sslmode=require")
        with patch.object(psycopg, "connect") as connect, patch("subprocess.run") as run:
            with patch.object(Path, "read_text", side_effect=AssertionError):
                self.assertIsNone(provider.validate(self.config))
            self.assertIsNone(provider.validate(dict(driver="adapter", argv=[sys.executable])))
            connect.assert_not_called()
            run.assert_not_called()
        for config in (None, {}, {"driver": "other"}, dict(driver="adapter", argv=["relative"]),
                       dict(self.config, password="confidential"), dict(self.config, admin_url_file="admin")):
            with self.assertRaises(Refusal) as err:
                provider.validate(config)
            self.assertEqual(err.exception.details, {})
        self.admin.write_text("postgresql://admin:confidential@localhost/db?options=confidential")
        with self.assertRaisesRegex(Refusal, "^invalid_allocation_admin$"):
            provider.prepare(self.config, "a", self.path)
        self.assertFalse(self.path.parent.exists())

    def test_refuse_overwriting_admin_file(self):
        private(self.admin, "postgresql://admin:test@localhost:5432/admin")
        with patch.object(psycopg, "connect") as connect:
            for action in (provider.prepare, provider.release):
                with self.assertRaisesRegex(Refusal, "^allocation_credential_invalid$"):
                    action(self.config, "a", self.admin)
            connect.assert_not_called()
        self.assertTrue(self.admin.is_file())

    @unittest.skipUnless(os.name == "nt", "Windows final path resolution")
    def test_concurrent_parent_creation_during_final_path_lookup(self):
        import ntpath

        final_path = ntpath._getfinalpathname
        created = False

        def concurrent_lookup(name):
            nonlocal created
            try:
                return final_path(name)
            except FileNotFoundError:
                if not created and name in (str(self.path), str(self.path.parent)):
                    self.path.parent.mkdir()
                    created = True
                raise

        def prepare(config, action, allocation_id, path, existing):
            private(path, "prepared")

        with patch.object(ntpath, "_getfinalpathname", concurrent_lookup), \
                patch.object(provider, "_adapter", prepare):
            provider.prepare(dict(driver="adapter", argv=[sys.executable]), "demo", self.path)
        self.assertTrue(created)
        self.assertEqual(self.path.read_text(), "prepared")

    def test_adapter_stages_output_and_keeps_manager_secrets_out(self):
        script = self.root / "adapter.py"
        script.write_text("""
import json, os, sys
from pathlib import Path
req = json.load(sys.stdin)
if req["action"] == "release":
    assert req.pop("existing") is True
assert set(req) == {"action", "allocation_id", "credential_file"}
assert req["allocation_id"] == "demo"
assert "LOOM_DEVOPS_DATABASE_URL" not in os.environ and "PRIVATE_KEY" not in os.environ
path = Path(req["credential_file"])
if req["action"] == "prepare":
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(sys.argv[1])
else:
    assert req["action"] == "release" and path.read_text() == "original"
print("sensitive output", file=sys.stderr)
sys.exit(int(sys.argv[1] == "failed"))
""", encoding="utf8")
        argv = [sys.executable, "-I", "-B", str(script)]
        valid = dict(driver="adapter", argv=[*argv, "original"])
        failed = dict(driver="adapter", argv=[*argv, "failed"])
        with patch.dict(os.environ, PRIVATE_KEY="private", LOOM_DEVOPS_DATABASE_URL="secret"):
            self.assertIsNone(provider.prepare(valid, "demo", self.path))
            for action in (provider.prepare, provider.release):
                with self.assertRaisesRegex(Refusal, "^allocation_adapter_failed$") as err:
                    action(failed, "demo", self.path, existing=action == provider.release)
                self.assertEqual(err.exception.details, {})
                self.assertEqual(self.path.read_text(), "original")
                self.assertEqual(list(self.path.parent.iterdir()), [self.path])
            with self.assertRaisesRegex(Refusal, "^allocation_credential_invalid$"):
                provider.prepare(dict(driver="adapter", argv=[sys.executable, "-c", "pass"]),
                                 "demo", self.path)
            self.assertIsNone(provider.release(valid, "demo", self.path, existing=True))
            self.assertFalse(self.path.exists())


@unittest.skipUnless(os.getenv("LOOM_PG_BIN"), "requires PostgreSQL binaries for a disposable cluster")
class PostgresAllocations(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # This cluster is independent of the manager, even when both run in one test process.
        from tests.ra_site import postgres

        stack = ExitStack()
        cls.addClassCleanup(stack.close)
        cls.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        url = postgres(cls.root, stack)
        path = cls.root / "admin"
        private(path, url)
        cls.config = dict(driver="postgres", admin_url_file=str(path))
        cls.admin = stack.enter_context(psycopg.connect(url, autocommit=True))

    def path(self, key):
        return self.root / "allocations" / (key + ".url")

    def prepare(self, key):
        self.assertIsNone(provider.prepare(self.config, key, self.path(key)))
        return self.path(key).read_text()

    def state(self, key):
        name, _ = provider._identity(key)
        return self.admin.execute("""
            SELECT r.oid, d.oid, rolcanlogin, has_database_privilege(r.oid, d.oid, 'CONNECT')
              FROM pg_roles r JOIN pg_database d ON r.rolname = d.datname
             WHERE r.rolname = %s
        """, (name,)).fetchone()

    def test_concurrent_prepare_is_private_idempotent_and_isolated(self):
        query = "SELECT datacl::text FROM pg_database WHERE datname = 'postgres'"
        acl = self.admin.execute(query).fetchone()
        with ThreadPoolExecutor(max_workers=2) as pool:
            uri, other = pool.map(self.prepare, ("first", "first"))
        self.assertTrue(uri == other)
        if os.name != "nt":
            self.assertEqual(self.path("first").stat().st_mode & 0o077, 0)
        second = self.prepare("second")
        for own, peer in ((uri, second), (second, uri)):
            with psycopg.connect(own) as app:
                row = app.execute("""
                    SELECT rolsuper, rolcreaterole, rolcreatedb, rolbypassrls, rolreplication,
                           current_user = pg_get_userbyid(datdba)
                      FROM pg_roles CROSS JOIN pg_database
                     WHERE rolname = current_user AND datname = current_database()
                """).fetchone()
                self.assertEqual(row, (False,) * 6)
                self.assertEqual(app.execute(
                    "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'"
                ).fetchone(), (0,))
                app.execute("CREATE TABLE receipt (value int)")
                app.execute("INSERT INTO receipt VALUES (42)")
            with self.assertRaises(psycopg.OperationalError):
                psycopg.connect(own, dbname=conninfo_to_dict(peer)["dbname"]).close()
        self.assertEqual(acl, self.admin.execute(query).fetchone())
        with self.assertRaisesRegex(Refusal, "^allocation_credential_conflict$"):
            provider.release(self.config, "second", self.path("first"))
        self.assertTrue(self.state("second")[2])

    def test_release_disconnects_rotates_and_preserves_data_and_identity(self):
        before = self.prepare("retained")
        ids = self.state("retained")[:2]
        old = psycopg.connect(before, autocommit=True)
        self.addCleanup(old.close)
        old.execute("CREATE TABLE receipt (value int)")
        old.execute("INSERT INTO receipt VALUES (42)")
        for _ in range(2):
            self.assertIsNone(provider.release(self.config, "retained", self.path("retained")))
            self.assertFalse(self.path("retained").exists())
            self.assertEqual(self.state("retained"), (*ids, False, False))
        with self.assertRaises(psycopg.Error):
            old.execute("SELECT 1")
        after = self.prepare("retained")
        self.assertTrue(before != after)
        self.assertEqual(self.state("retained"), (*ids, True, True))
        with self.assertRaises(psycopg.OperationalError):
            psycopg.connect(before).close()
        with psycopg.connect(after) as app:
            self.assertEqual(app.execute("SELECT * FROM receipt").fetchone(), (42,))

    def test_failed_publish_leaves_no_login_and_retries_existing_database(self):
        with patch.object(provider, "_save", side_effect=OSError("sensitive")):
            with self.assertRaisesRegex(Refusal, "^allocation_credential_invalid$"):
                self.prepare("retry")
        self.assertFalse(self.path("retry").exists())
        state = self.state("retry")
        self.assertEqual(state[2:], (False, False))
        self.prepare("retry")
        self.assertEqual(self.state("retry"), (*state[:2], True, True))

    def test_retained_allocation_cannot_move_to_an_empty_cluster(self):
        from tests.ra_site import postgres

        key, output = "moved", self.path("moved")
        source = self.root / "moved-admin"
        original = Path(self.config["admin_url_file"]).read_text()
        private(source, original)
        config = dict(self.config, admin_url_file=str(source))
        provider.prepare(config, key, output)
        ids = self.state(key)[:2]
        provider.release(config, key, output, existing=True)
        with ExitStack() as stack:
            root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
            url = postgres(root, stack)
            source.write_text(url)
            for action in (provider.prepare, provider.release):
                with self.assertRaisesRegex(Refusal, "^allocation_database_missing$"):
                    action(config, key, output, existing=True)
            self.assertFalse(output.exists())
            name, _ = provider._identity(key)
            with psycopg.connect(url) as other:
                self.assertIsNone(other.execute(
                    "SELECT FROM pg_roles WHERE rolname = %s", (name,)).fetchone())
                self.assertIsNone(other.execute(
                    "SELECT FROM pg_database WHERE datname = %s", (name,)).fetchone())
        source.write_text(original)
        provider.prepare(config, key, output, existing=True)
        self.assertEqual(self.state(key), (*ids, True, True))

    def test_foreign_objects_and_acl_drift_are_not_adopted(self):
        for key, kind in (("foreign-role", "ROLE"), ("foreign-db", "DATABASE")):
            name, _ = provider._identity(key)
            self.admin.execute(sql.SQL("CREATE " + kind + " {}").format(sql.Identifier(name)))
            for action in (provider.prepare, provider.release):
                with self.assertRaisesRegex(Refusal, "^allocation_" + kind.lower() + "_conflict$"):
                    action(self.config, key, self.path(key))
            self.assertFalse(self.path(key).exists())
        self.prepare("drift")
        name, _ = provider._identity("drift")
        self.admin.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO PUBLIC").format(sql.Identifier(name)))
        with self.assertRaisesRegex(Refusal, "^allocation_database_exposed$"):
            self.prepare("drift")
