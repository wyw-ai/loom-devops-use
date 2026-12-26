"""Scoped PostgreSQL backup for a legacy single-Manager installation.

Save one identity and its documents, including ordering and original JSON bytes.
Never dump another installation sharing the database. Verify by actually importing
the snapshot into an empty scratch database in a rolled-back transaction.
"""
from contextlib import closing
import hashlib
import os
from pathlib import Path
import shutil
import stat
import sys
import uuid
from tempfile import TemporaryDirectory

import psycopg

from manager.state import Store
from sdk.contract import compact, require
from start import read, save


def _journal(connection, identity, output=None):
    checksum = hashlib.sha256()
    with connection.cursor() as cursor:
        with cursor.copy(
            "COPY (SELECT site_id,kind,id,data,seq FROM loom_devops.documents "
            "WHERE site_id=%s ORDER BY seq,kind,id) TO STDOUT (ENCODING 'UTF8')", (identity,)
        ) as rows:
            for block in rows:
                checksum.update(block)
                if output is not None:
                    output.write(block)
    return checksum.hexdigest()


def _tree(path):
    hashes = {}
    for entry in path.rglob("*"):
        mode = entry.lstat().st_mode
        if stat.S_ISDIR(mode):
            continue
        require(stat.S_ISREG(mode), "unsupported_state_file")
        # Transient flock/Windows byte-range lock. It must be newly acquired,
        # never copied as evidence that a restored executor owns the deployment.
        if entry == path / "executor.lock":
            continue
        with entry.open("rb") as data:
            checksum = hashlib.sha256()
            for chunk in iter(lambda: data.read(1 << 20), b""):
                checksum.update(chunk)
            hashes[entry.relative_to(path).as_posix()] = checksum.hexdigest()
    return hashes


def snapshot(db, folder):
    """Use a new private folder. Caller must recheck the snapshot before handoff."""
    require(not folder.is_relative_to(db.path), "backup_inside_state")
    folder.mkdir(mode=0o700)
    original = _tree(db.path)
    shutil.copytree(db.path, folder / "state", symlinks=True,
                    ignore=lambda root, names: ["executor.lock"] if Path(root) == db.path else [])
    require(_tree(folder / "state") == original, "state_changed")
    with db.db.transaction():
        db.db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        created = db.db.execute("SELECT created_at FROM loom_devops.sites WHERE id=%s",
                                (db.site_id,)).fetchone()[0]
        with (folder / "journal.copy").open("xb") as stream:
            checksum = _journal(db.db, db.site_id, stream)
            stream.flush()
            os.fsync(stream.fileno())
    save(folder / "snapshot.json", dict(identity=str(db.site_id), created=created.isoformat(),
                                       database=db.db.info.dbname, journal=checksum, files=original))


def unchanged(db, folder):
    data = read(folder / "snapshot.json")
    return (data["identity"] == str(db.site_id) and data["files"] == _tree(db.path)
            and data["journal"] == _journal(db.db, db.site_id))


def restore(folder, url, *, verify_only=True, rehearsal=None):
    """Import into a distinct, empty management database. Never replace a live DB."""
    folder = Path(folder)
    data = read(folder / "snapshot.json")
    identity = data["identity"]
    state = folder / "state"
    require(data["files"] == _tree(state) and
            identity == (state / "site.id").read_text(encoding="ascii").strip(), "backup_changed")
    require(url, "restore_database_required")
    with closing(psycopg.connect(url, connect_timeout=5)) as target:
        with target.transaction(force_rollback=verify_only):
            require(target.info.dbname != data["database"] and
                    not target.execute("SELECT to_regnamespace('loom_devops')").fetchone()[0],
                    "empty_restore_database_required")
            # CREATE without IF NOT EXISTS fences concurrent restore attempts.
            target.execute("CREATE SCHEMA loom_devops")
            Store.create_schema(target)
            target.execute("INSERT INTO loom_devops.sites VALUES (%s,%s)", (identity, data["created"]))
            with (folder / "journal.copy").open("rb") as stream, target.cursor() as cursor:
                with cursor.copy("COPY loom_devops.documents (site_id,kind,id,data,seq) "
                                 "FROM STDIN (ENCODING 'UTF8')") as rows:
                    for block in iter(lambda: stream.read(1 << 20), b""):
                        rows.write(block)
            require(data["journal"] == _journal(target, identity), "journal_changed")
            target.execute("SELECT setval(pg_get_serial_sequence('loom_devops.documents','seq'),"
                           "coalesce(max(seq),1),max(seq) IS NOT NULL) FROM loom_devops.documents")
            count = target.execute("SELECT count(*) FROM loom_devops.documents").fetchone()[0]
            if rehearsal is not None:
                require(verify_only, "rehearsal_requires_rollback")
                rehearsal(target, uuid.UUID(identity))
            return count


class _Trial(Store):
    """One isolated transaction. Never let a trial reopen a live connection."""
    def __init__(self, root, connection, identity):
        self.path = root
        self.db = connection
        self.site_id = identity

    def reopen(self):
        raise RuntimeError("trial connection cannot escape its transaction")


def rehearse(folder, url, inputs, args, body):
    """Exercise the new host's actual registration and first publish without activating."""
    from host import catalog, native

    def register(connection, identity):
        with TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            site = home / "state"
            site.mkdir()
            for name in ("site.json", "site.id"):
                shutil.copyfile(folder / "state" / name, site / name)
            for name in ("upstream.json", "origin.json"):
                shutil.copyfile(inputs / name, home / name)
            save(home / "bus.token", "unused")
            db = _Trial(site, connection, identity)
            native.stage_adoption(db, home, ["adopt-with-feed", *args], body)
            op = catalog.claim(db, args[1], actor=args[0], application=native.APPLICATION)
            require(op and db.get("operation", op)["status"] == "queued", "initial_claim_unverified")
    count = restore(folder, url, rehearsal=register)
    return dict(state="verified", records=count, artifact=hashlib.sha256(body).hexdigest())


if __name__ == "__main__":
    from host.main import LIMIT
    print(compact(rehearse(Path("/backup"), os.environ["LOOM_RESTORE_DATABASE_URL"],
                           Path("/input"), sys.argv[1:], sys.stdin.buffer.read(LIMIT + 1))))
