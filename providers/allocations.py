"""Site-controlled resource allocation. Credentials never cross the manager API."""

import hashlib
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from sdk.contract import Refusal, compact, label, require


def _check_file(path, code):
    require(path.is_absolute() and path.resolve() == path and path.is_file(), code)
    info = path.stat()
    require(info.st_nlink == 1 and 0 < info.st_size <= 16384
            and (os.name == "nt" or info.st_mode & 0o077 == 0), code)


def _admin(config):
    code = "invalid_allocation_admin"
    try:
        path = Path(config["admin_url_file"])
        url = path.read_text(encoding="utf8").strip()
        require(url.startswith(("postgresql://", "postgres://")) and "\0" not in url, code)
        params = conninfo_to_dict(url)
        # Never copy service, passfile, options or admin-only SSL material to a consumer.
        require(all(params.get(k) for k in ("host", "user", "password", "dbname"))
                and not params.keys() - {"host", "port", "user", "password", "dbname", "sslmode"}
                and re.fullmatch(r"[A-Za-z0-9._:-]+", params["host"])
                and 1 <= int(params.get("port", "5432")) <= 65535
                and params.get("sslmode", "prefer") in
                ("disable", "allow", "prefer", "require", "verify-ca", "verify-full"), code)
        return params
    except (OSError, RuntimeError, ValueError, psycopg.Error):
        raise Refusal(code) from None


def validate(config):
    """Preview checks file metadata only. Credentials are read by the executor."""
    code = "invalid_allocation_provider"
    require(type(config) is dict, code)
    if config.get("driver") == "postgres":
        require(set(config) == {"driver", "admin_url_file"}
                and isinstance(config["admin_url_file"], str), code)
        try:
            _check_file(Path(config["admin_url_file"]), "invalid_allocation_admin")
        except (OSError, RuntimeError, ValueError):
            raise Refusal("invalid_allocation_admin") from None
        return
    argv = config.get("argv")
    require(config.get("driver") == "adapter" and set(config) == {"driver", "argv"}
            and type(argv) is list and argv
            and all(isinstance(s, str) and s and "\0" not in s for s in argv)
            and Path(argv[0]).is_absolute(), code)


def _adapter(config, action, allocation_id, path, existing):
    request = dict(action=action, allocation_id=allocation_id, credential_file=str(path))
    if existing:
        request["existing"] = True
    env = {k: v for k, v in os.environ.items()
           if k.upper() in ("WINDIR", "SYSTEMROOT", "PATH", "TMP", "TEMP")}
    try:
        subprocess.run(config["argv"], input=compact(request).encode(), env=env,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=60, check=True)
    except (OSError, subprocess.SubprocessError):
        raise Refusal("allocation_adapter_failed") from None


def _identity(allocation_id):
    key = hashlib.sha256(allocation_id.encode()).hexdigest()
    return "loom_" + key[:32], "loom-devops allocation " + key


def _check_objects(admin, name, marker):
    # Both are cluster-wide names. Never adopt a pre-existing database or role.
    role = admin.execute("""
        SELECT shobj_description(oid, 'pg_authid'), rolcanlogin,
               rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls
               OR EXISTS (SELECT FROM pg_auth_members WHERE member = r.oid
                          OR (roleid = r.oid AND member <> current_user::regrole))
          FROM pg_roles r WHERE rolname = %s
    """, (name,)).fetchone()
    db = admin.execute("""
        SELECT shobj_description(oid, 'pg_database'), pg_get_userbyid(datdba) = current_user,
               datallowconn AND NOT EXISTS (
                   SELECT FROM aclexplode(coalesce(datacl, acldefault('d', datdba)))
                    WHERE grantee <> datdba AND grantee <> to_regrole(%s)::oid)
          FROM pg_database WHERE datname = %s
    """, (name, name)).fetchone()
    if role:
        pending = not db and not role[1] and role[0] == marker + " pending"
        require(not role[2] and (role[0] == marker or pending), "allocation_role_conflict")
        require(db or role[0] != marker, "allocation_database_missing")
    require(not db or (role and db[:2] == (marker, True)), "allocation_database_conflict")
    return role, db


def _create(admin, ident, marker, role, db):
    if not role:
        with admin.transaction():
            admin.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOINHERIT").format(ident))
            admin.execute(sql.SQL("COMMENT ON ROLE {} IS {}").format(ident, marker + " pending"))
    if not db:
        # CREATE DATABASE must run outside a transaction. Keep it inaccessible
        # until its ownership marker and private ACL are committed together.
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0 ALLOW_CONNECTIONS false")
                      .format(ident))
        with admin.transaction():
            admin.execute(sql.SQL("COMMENT ON ROLE {} IS {}").format(ident, marker))
            admin.execute(sql.SQL("COMMENT ON DATABASE {} IS {}").format(ident, marker))
            admin.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(ident))
            admin.execute(sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS true").format(ident))
    admin.execute(sql.SQL("GRANT CONNECT, TEMPORARY, CREATE ON DATABASE {} TO {}")
                  .format(ident, ident))


def _disable(admin, name, ident, db):
    with admin.transaction():
        admin.execute(sql.SQL("ALTER ROLE {} NOLOGIN PASSWORD NULL").format(ident))
        if db:
            admin.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM {}").format(ident, ident))
    # NOLOGIN does not affect sessions already running.
    sessions = admin.execute("""
        SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity WHERE usename = %s
    """, (name,)).fetchall()
    require(all(ok for (ok,) in sessions), "allocation_sessions_active")


def _uri(params, name, password):
    host = params["host"]
    if ":" in host:
        host = "[" + host + "]"
    ssl = "?sslmode=" + params["sslmode"] if "sslmode" in params else ""
    return f"postgresql://{name}:{password}@{host}:{params.get('port', '5432')}/{name}{ssl}"


def _probe(uri):
    table = sql.Identifier("public", "loom_probe_" + secrets.token_hex(12))
    try:
        with psycopg.connect(uri, connect_timeout=5, options="-c statement_timeout=5000") as app:
            with app.transaction(force_rollback=True):
                app.execute(sql.SQL("CREATE TABLE {} (value int)").format(table))
                app.execute(sql.SQL("INSERT INTO {} VALUES (1)").format(table))
                require(app.execute(sql.SQL("SELECT value FROM {}").format(table)).fetchone()
                        == (1,), "allocation_probe_failed")
    except psycopg.Error:
        raise Refusal("allocation_probe_failed") from None


def _save(path, uri):
    out = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with out:
            out.write(uri.encode("ascii"))
        Path(out.name).replace(path)
    finally:
        Path(out.name).unlink(missing_ok=True)


def _postgres(params, action, allocation_id, path, existing):
    name, marker = _identity(allocation_id)
    ident = sql.Identifier(name)
    options = "-c search_path=pg_catalog -c lock_timeout=10000 -c statement_timeout=60000"
    with psycopg.connect(**params, autocommit=True, connect_timeout=5, options=options) as admin:
        admin.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (name,))
        role, db = _check_objects(admin, name, marker)
        # The same admin URL file can start pointing at a different cluster.
        # An existing allocation must never silently become an empty database.
        require(not existing or (role and db), "allocation_database_missing")
        uri = None
        if path.exists():
            _check_file(path, "allocation_credential_invalid")
            uri = path.read_text(encoding="ascii").strip()
            password = uri.partition("@")[0].split(":")[-1]
            require(role and db and re.fullmatch(r"[0-9a-f]{64}", password)
                    and uri == _uri(params, name, password), "allocation_credential_conflict")
        if action == "release":
            if role:
                _disable(admin, name, ident, db)
            path.unlink(missing_ok=True)
            return
        require(not db or db[2], "allocation_database_exposed")
        if role and role[1] and uri:
            _probe(uri)
            return
        if role and role[1]:
            _disable(admin, name, ident, db)
        _create(admin, ident, marker, role, db)
        with psycopg.connect(**dict(params, dbname=name), connect_timeout=5, options=options) as target:
            target.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
            target.execute(sql.SQL("GRANT USAGE, CREATE ON SCHEMA public TO {}").format(ident))
        password = secrets.token_hex(32)
        verifier = admin.pgconn.encrypt_password(password.encode(), name.encode(), b"scram-sha-256")
        admin.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(ident, verifier.decode()))
        try:
            uri = _uri(params, name, password)
            _probe(uri)
            _save(path, uri)
        except Exception:
            _disable(admin, name, ident, True)
            raise


def _run(config, action, allocation_id, credential_file, existing):
    validate(config)
    label(allocation_id)
    try:
        path = Path(credential_file)
        # On Windows resolving a missing file while another caller creates its
        # parent can yield an extended path prefix. Check the parent first, then
        # canonicalize the full path once its directory is in place.
        require(path.is_absolute() and ".." not in path.parts and path.parent.resolve() == path.parent
                and not path.is_symlink(), "allocation_credential_invalid")
        params = _admin(config) if config["driver"] == "postgres" else None
        if action == "prepare":
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        require(path.resolve() == path and not path.is_symlink(), "allocation_credential_invalid")
        if params is not None:
            require(path != Path(config["admin_url_file"]), "allocation_credential_invalid")
            _postgres(params, action, allocation_id, path, existing)
        else:
            if path.exists():
                _check_file(path, "allocation_credential_invalid")
            if action == "prepare":
                with tempfile.TemporaryDirectory(dir=path.parent) as folder:
                    out = Path(folder) / path.name
                    _adapter(config, action, allocation_id, out, existing)
                    _check_file(out, "allocation_credential_invalid")
                    out.replace(path)
            else:
                _adapter(config, action, allocation_id, path, existing)
                path.unlink(missing_ok=True)
    except (OSError, RuntimeError, ValueError):
        raise Refusal("allocation_credential_invalid") from None
    except psycopg.errors.InsufficientPrivilege:
        raise Refusal("allocation_admin_denied") from None
    except psycopg.errors.LockNotAvailable:
        raise Refusal("allocation_busy") from None
    except psycopg.OperationalError:
        raise Refusal("allocation_postgres_unavailable") from None
    except psycopg.Error:
        raise Refusal("allocation_postgres_failed") from None


def prepare(config, allocation_id, credential_file, *, existing=False):
    _run(config, "prepare", allocation_id, credential_file, existing)


def release(config, allocation_id, credential_file, *, existing=False):
    _run(config, "release", allocation_id, credential_file, existing)
