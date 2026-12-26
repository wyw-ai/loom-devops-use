import hashlib
import io
import os
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from manager import pg_binary as pg


def archive(files, *, links=(), duplicate=False):
    """Small in-memory substitute for the signed-off Maven artifact."""
    txz = io.BytesIO()
    with tarfile.open(fileobj=txz, mode="w:xz") as tar:
        for name, data in files.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(data)
            tar.addfile(entry, io.BytesIO(data))
        for name, kind, target in links:
            entry = tarfile.TarInfo(name)
            entry.type = kind
            entry.linkname = target
            tar.addfile(entry)
    jar = io.BytesIO()
    with zipfile.ZipFile(jar, "w") as bundle:
        bundle.writestr("postgres.txz", txz.getvalue())
        if duplicate:
            bundle.writestr("extra.txz", txz.getvalue())
    return jar.getvalue()


class BinaryDiscovery(unittest.TestCase):
    def test_search_path_and_pg_config_fallback(self):
        root = Path.cwd().parent
        system = root / "system"
        configured = root / "postgres"
        with patch.object(pg.shutil, "which", side_effect=lambda name: str(system / name)), \
                patch.object(pg, "_run", return_value=str(configured)):
            self.assertEqual(list(pg._installed()), [system, configured])

    def test_no_implicit_program_in_checkout(self):
        with patch.object(pg.shutil, "which", side_effect=lambda name: str(Path.cwd() / name)), \
                patch.object(pg, "_run") as run:
            self.assertEqual(list(pg._installed()), [])
            run.assert_not_called()


class BinarySelection(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name).resolve()
        self.key = "test-platform"
        suffix = ".exe" if os.name == "nt" else ""
        self.files = {"bin/" + name + suffix: name.encode() for name in ("pg_ctl", "postgres", "initdb")}
        self.files["share/settings"] = b"defaults"
        self.payload = archive(self.files)
        settings = patch.dict(os.environ, LOOM_PG_BIN="")
        settings.start()
        self.addCleanup(settings.stop)
        pins = patch.dict(pg.PINS, {})
        pins.start()
        self.addCleanup(pins.stop)
        self.pin(self.payload)
        self.mock("_platform", return_value=self.key)
        self.installed = self.mock("_installed", return_value=[])
        self.run = self.mock("_run", return_value="postgres (PostgreSQL) 17.12")
        self.download = self.mock("_download", side_effect=lambda file, key: file.write_bytes(self.payload))

    def mock(self, attr, **kwargs):
        target = patch.object(pg, attr, **kwargs)
        self.addCleanup(target.stop)
        return target.start()

    def pin(self, payload):
        tree = hashlib.sha256()
        for name, data in sorted(self.files.items()):
            tree.update(name.encode() + b"\x00" + hashlib.sha256(data).digest())
        pg.PINS[self.key] = hashlib.sha256(payload).hexdigest(), tree.hexdigest()

    def test_explicit_location_takes_precedence_and_must_work(self):
        path = self.home / "custom"
        path.mkdir()
        os.environ["LOOM_PG_BIN"] = str(path)
        with self.assertRaisesRegex(RuntimeError, "missing_program"):
            pg.select(self.home)
        for name in self.files:
            (path / Path(name).name).touch()
        self.assertEqual(pg.select(self.home), path)
        self.installed.assert_not_called()
        self.download.assert_not_called()

    def test_installed_fallback_and_version_requirements(self):
        path = self.home / "system"
        path.mkdir()
        for name in self.files:
            (path / Path(name).name).touch()
        self.installed.return_value = [self.home / "missing", path]
        self.assertEqual(pg.select(self.home, offline=True), path)
        self.run.return_value = "postgres (PostgreSQL) 13.2"
        with self.assertRaisesRegex(RuntimeError, "incompatible"):
            pg.validate(path)
        self.run.side_effect = ["(PostgreSQL) " + version for version in ("17.12", "15.1", "17.12")]
        with self.assertRaisesRegex(RuntimeError, "version_mismatch"):
            pg.validate(path)
        self.download.assert_not_called()

    def test_offline_reuses_checked_install(self):
        with self.assertRaisesRegex(RuntimeError, "offline_missing"):
            pg.select(self.home, offline=True)
        self.download.assert_not_called()
        directory = pg.select(self.home)
        self.assertEqual(pg.select(self.home, offline=True), directory)
        self.download.assert_called_once()
        self.assertEqual(list((self.home / pg.CACHE).iterdir()), [directory.parent])
        if os.name != "nt":
            self.assertTrue(os.access(directory / "pg_ctl", os.X_OK))

    def test_cache_changes_are_rejected_before_exec(self):
        directory = pg.select(self.home)
        self.run.reset_mock()
        (directory.parent / "share/settings").write_bytes(b"modified")
        for action in (lambda: pg.select(self.home), lambda: pg.validate(directory)):
            with self.assertRaisesRegex(RuntimeError, "cache_corrupt"):
                action()
        self.run.assert_not_called()
        self.download.assert_called_once()

    def test_wrong_digest_not_extracted(self):
        self.payload = b"interrupted download"
        with self.assertRaisesRegex(RuntimeError, "digest_mismatch"):
            pg.select(self.home)
        self.assertFalse(list((self.home / pg.CACHE).iterdir()))
        self.run.assert_not_called()

    def test_wrong_tree_never_published(self):
        digest, _ = pg.PINS[self.key]
        pg.PINS[self.key] = digest, "x" * 64
        with self.assertRaisesRegex(RuntimeError, "cache_corrupt"):
            pg.select(self.home)
        self.assertFalse(list((self.home / pg.CACHE).iterdir()))
        self.run.assert_not_called()

    def test_rejects_ambiguous_or_unsafe_archives(self):
        for payload in (
            archive(self.files, duplicate=True),
            archive({"lib/../../escape": b"data"}),
            archive({"bin/one": b"a", "bin/ONE": b"b"}),
            archive({"share/bad\\name": b"a"}),
            archive({}, links=[("lib/x", tarfile.SYMTYPE, "../bin/pg_ctl")]),
            archive({}, links=[("bin/x", tarfile.LNKTYPE, "bin/pg_ctl")]),
        ):
            with self.subTest(digest=hashlib.sha256(payload).hexdigest()):
                self.payload = payload
                self.pin(payload)
                with self.assertRaisesRegex(RuntimeError, "invalid_archive"):
                    pg.select(self.home)
                self.assertFalse(list((self.home / pg.CACHE).iterdir()))
        self.run.assert_not_called()

    def test_lib_alias_is_materialized_as_regular_file(self):
        self.files["lib/libdemo.so.1"] = b"lib"
        self.payload = archive(self.files, links=[("lib/libdemo.so", tarfile.SYMTYPE, "libdemo.so.1")])
        self.files["lib/libdemo.so"] = b"lib"
        self.pin(self.payload)
        alias = pg.select(self.home).parent / "lib/libdemo.so"
        self.assertEqual(alias.read_bytes(), b"lib")
        self.assertFalse(alias.is_symlink())
