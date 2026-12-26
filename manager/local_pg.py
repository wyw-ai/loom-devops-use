"""Lifetime of a private, persistent loopback cluster owned by one launcher."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import tempfile

import psycopg
from psycopg import sql

from sdk.contract import Refusal, require


_INVALID = "local_postgres_state_invalid"
_BUSY = "local_postgres_busy"
_OWNER = "local_postgres_identity_mismatch"
_BIN = "local_postgres_binaries_missing"


@contextmanager
def _guard(home):
    """The kernel releases this lock on a launcher crash. Never delete the lock file."""
    path = home / ".pg.lock"
    require(path.resolve() == path and not path.is_symlink(), _INVALID)
    with path.open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Refusal(_BUSY) from None
        yield


def _save(path, text):
    file = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(file.name)
    try:
        with file:
            file.write(text.encode("ascii"))
            file.flush()
            os.fsync(file.fileno())
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _run(binary, cwd, *args, timeout=190):
    """No inherited PG*, application settings, stdin, or console output."""
    env = {k: v for k, v in os.environ.items() if k.upper() in (
        "HOME", "PATH", "USERPROFILE", "WINDIR", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR",
    )}
    return subprocess.run(
        [binary, *args], cwd=cwd, env=env, timeout=timeout,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ).returncode


@contextmanager
def _init_files(stage, initdb):
    # On Windows initdb embeds an ANSI share path in UTF-8 bootstrap SQL.
    # Only the top-level public input files need a temporary ASCII path.
    if os.name != "nt" or str(initdb).isascii():
        yield ()
        return
    root = initdb.parent.parent / "share"
    share = next((p for p in (root, root / "postgresql") if (p / "postgres.bki").is_file()), None)
    if share is None:
        yield ()
        return
    for base in (Path(tempfile.gettempdir()), *stage.parents):
        if not str(base).isascii() or base.parent == base:
            continue
        try:
            temp = tempfile.TemporaryDirectory(prefix="loom-pg-input-", dir=base)
        except OSError:
            continue
        with temp as directory:
            for source in share.iterdir():
                if source.is_file():
                    shutil.copyfile(source, Path(directory) / source.name)
            yield ("-L", directory)
        return
    raise Refusal("local_postgres_ascii_temp_required")


def _init(folder, initdb):
    """Publish a whole initialized PGDATA or none. Never initialize over old data."""
    state = dict(tag=secrets.token_hex(16), admin=secrets.token_hex(32),
                 password=secrets.token_hex(32), ready=False)
    with tempfile.TemporaryDirectory(prefix=".pg-", dir=folder.parent) as staging:
        stage = Path(staging)
        pw = stage / "initpw"
        _save(pw, state["admin"] + "\n")
        try:
            with _init_files(stage, initdb) as inputs:
                require(_run(initdb, stage, "-D", "data", "-U", "loom_admin", "--pwfile", "initpw",
                             "-E", "UTF8", "--no-locale", "-A", "scram-sha-256", *inputs) == 0,
                        "local_postgres_init_failed")
        finally:
            pw.unlink(missing_ok=True)
        _save(stage / "data" / "pg_hba.conf",
              "host postgres loom_admin 127.0.0.1/32 scram-sha-256\n"
              "host loom_devops loom_devops 127.0.0.1/32 scram-sha-256\n")
        _save(stage / "owner.json", json.dumps(state))
        require(not folder.exists(), _INVALID)
        stage.rename(folder)


def _owner(folder):
    path = folder / "owner.json"
    data = folder / "data"
    require(path.resolve() == path and path.is_file() and path.stat().st_nlink == 1
            and data.resolve() == data and (data / "PG_VERSION").is_file()
            and (os.name == "nt" or path.stat().st_mode & 0o077 == 0), _INVALID)
    state = json.loads(path.read_text(encoding="ascii"))
    require(isinstance(state, dict)
            and type(state.get("ready")) is bool
            and all(isinstance(state.get(k), str) and re.fullmatch(r"[0-9a-f]{64}", state[k])
                    for k in ("admin", "password"))
            and isinstance(state.get("tag"), str) and re.fullmatch(r"[0-9a-f]{32}", state["tag"]),
            _INVALID)
    return state


def _pid(data):
    """Keep PID, start time and port together to avoid stopping a replacement."""
    file = data / "postmaster.pid"
    if not file.exists():
        return None
    require(file.resolve() == file, _OWNER)
    lines = file.read_text(encoding="utf-8", errors="replace").splitlines()
    require(len(lines) >= 4 and all(lines[i].isdecimal() for i in (0, 2, 3)), _OWNER)
    return int(lines[0]), int(lines[2]), int(lines[3])


def _setup(admin, state):
    """Only the initial bootstrap may create objects. A restart never replaces a missing DB."""
    flags = admin.execute("""
        SELECT rolcanlogin AND NOT (rolsuper OR rolcreatedb OR rolcreaterole
                OR rolreplication OR rolbypassrls)
            AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member = r.oid)
        FROM pg_roles r WHERE rolname = 'loom_devops'
    """).fetchone()
    if not flags and not state["ready"]:
        verifier = admin.pgconn.encrypt_password(state["password"].encode(), b"loom_devops",
                                                 b"scram-sha-256")
        admin.execute(sql.SQL("CREATE ROLE loom_devops LOGIN NOINHERIT CONNECTION LIMIT 8 PASSWORD {}")
                      .format(verifier.decode()))
    else:
        require(flags and flags[0], _OWNER)
    owner = admin.execute("""
        SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = 'loom_devops'
    """).fetchone()
    if not owner and not state["ready"]:
        admin.execute("CREATE DATABASE loom_devops OWNER loom_devops TEMPLATE template0")
    else:
        require(owner == ("loom_devops",), _OWNER)
    if not state["ready"]:
        admin.execute("REVOKE ALL ON DATABASE loom_devops FROM PUBLIC")


class _Cluster:
    def __init__(self, home, bin_dir):
        suffix = ".exe" if os.name == "nt" else ""
        self.ctl = bin_dir / ("pg_ctl" + suffix)
        self.initdb = bin_dir / ("initdb" + suffix)
        self.folder = home / "pg"
        self.data = self.folder / "data"
        self.owned = None

    def start(self):
        require(self.ctl.is_file() and self.initdb.is_file(), _BIN)
        require(self.folder.resolve() == self.folder and not self.folder.is_symlink(), _INVALID)
        if not self.folder.exists():
            _init(self.folder, self.initdb)
        state = _owner(self.folder)
        status = _run(self.ctl, self.data, "-D", ".", "status")
        require(status in (0, 3), "local_postgres_status_failed")
        if status == 3:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                state["port"] = sock.getsockname()[1]
            _save(self.folder / "owner.json", json.dumps(state))
            options = (f"-h 127.0.0.1 -p {state['port']} -c unix_socket_directories= "
                       f"-c cluster_name=loom_{state['tag']} -c password_encryption=scram-sha-256 "
                       "-c log_min_error_statement=panic")
            require(_run(self.ctl, self.data, "-D", ".", "-w", "-t", "150",
                         "-l", "../postgres.log", "-o", options, "start") == 0,
                    "local_postgres_start_failed")
            self.owned = _pid(self.data)
        pid = _pid(self.data)
        require(pid and pid[2] == state.get("port"), _OWNER)
        port = pid[2]
        with psycopg.connect(host="127.0.0.1", hostaddr="127.0.0.1", port=port,
                             dbname="postgres", user="loom_admin", password=state["admin"],
                             sslmode="disable", connect_timeout=5, autocommit=True) as admin:
            path, tag, system, listen, sockets = admin.execute("""
                SELECT textsend(current_setting('data_directory')), current_setting('cluster_name'),
                       system_identifier::text, current_setting('listen_addresses'),
                       current_setting('unix_socket_directories')
                  FROM pg_control_system()
            """).fetchone()
            # Windows postgres reports paths in the system code page, even in a UTF-8 DB.
            path = bytes(path).decode("mbcs" if os.name == "nt" else "utf-8")
            require(Path(path).resolve() == self.data and tag == "loom_" + state["tag"]
                    and listen == "127.0.0.1" and sockets == "" and _pid(self.data) == pid
                    and (not state["ready"] or state.get("system") == system), _OWNER)
            # An orphan after unclean launcher exit is ours only after all checks above.
            self.owned = pid
            _setup(admin, state)
        url = (f"postgresql://loom_devops:{state['password']}@127.0.0.1:{port}/loom_devops"
               "?hostaddr=127.0.0.1&sslmode=disable")
        with psycopg.connect(url, connect_timeout=5) as manager:
            require(manager.execute("SELECT current_user, current_database()").fetchone()
                    == ("loom_devops", "loom_devops"), _OWNER)
        if not state["ready"]:
            _save(self.folder / "owner.json", json.dumps(dict(state, ready=True, system=system)))
        return url

    def stop(self):
        if not self.owned:
            return
        pid = _pid(self.data)
        if pid is None:
            return
        require(pid == self.owned, _OWNER)
        require(_run(self.ctl, self.data, "-D", ".", "-w", "-t", "150", "-m", "fast", "stop") == 0,
                "local_postgres_stop_failed")


@contextmanager
def local_database(home: Path, bin_dir: Path):
    """Yield one non-admin DSN. The launcher must keep home private and outside the repo."""
    home = Path(home).resolve()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    with _guard(home):
        cluster = _Cluster(home, Path(bin_dir).resolve())
        try:
            try:
                url = cluster.start()
            except (psycopg.Error, OSError, ValueError, RuntimeError, subprocess.SubprocessError):
                raise Refusal("local_postgres_unavailable") from None
            yield url
        finally:
            try:
                cluster.stop()
            except (OSError, ValueError, subprocess.SubprocessError):
                raise Refusal("local_postgres_stop_failed") from None
