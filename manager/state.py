"""PostgreSQL site journal. Each site owns a separate ordered document stream."""

import contextlib
import os
import time
import uuid
from pathlib import Path

import psycopg
from psycopg.pq import TransactionStatus

from sdk.contract import Refusal, compact, digest, loads, require


DATABASE_ENV = "LOOM_DEVOPS_DATABASE_URL"


class Store:
    def __init__(self, root, *, _url=None, _site=None, _import=None):
        self.path = Path(root).resolve()
        self._url = _url or os.getenv(DATABASE_ENV)
        require(self._url and self._url.strip(), "database_url_required")
        self.path.mkdir(mode=0o700, parents=True, exist_ok=True)
        marker = self.path / "site.id"
        if _import is not None:
            require(not marker.exists(), "site_already_initialized")
        elif not marker.exists():
            require(_site is None, "site_identity_changed")
            require(not (self.path / "manager.sqlite").exists(), "migration_required")
            require(not (self.path / "site.json").exists(), "site_identity_missing")
        self.db = psycopg.connect(
            self._url, autocommit=True, connect_timeout=5,
            application_name="loom-devops", options="-c lock_timeout=20000",
        )
        try:
            if _import is not None or not marker.exists():
                with self._host_guard():
                    if marker.exists():
                        require(_import is None, "site_already_initialized")
                    else:
                        require(_site is None, "site_identity_changed")
                        self._create(marker, _import)
            try:
                self.site_id = uuid.UUID(marker.read_text(encoding="ascii").strip())
            except (OSError, ValueError):
                raise Refusal("invalid_site_id") from None
            require(_site is None or _site == self.site_id, "site_identity_changed")
            require(self.db.execute(
                "SELECT 1 FROM loom_devops.sites WHERE id = %s", (self.site_id,)
            ).fetchone(), "site_not_registered")
            from manager.lifecycle import migrate
            migrate(self)
            self._recover_probe_history()
        except BaseException:
            self.close()
            raise

    @staticmethod
    def create_schema(connection):
        connection.execute("CREATE SCHEMA IF NOT EXISTS loom_devops")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS loom_devops.sites (
                id uuid PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now()
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS loom_devops.documents (
                site_id uuid NOT NULL REFERENCES loom_devops.sites(id),
                kind text NOT NULL, id text NOT NULL, data json NOT NULL,
                seq bigint GENERATED ALWAYS AS IDENTITY,
                PRIMARY KEY (site_id, kind, id)
            )
        """)
        connection.execute("""
            CREATE INDEX IF NOT EXISTS journal_order
            ON loom_devops.documents (site_id, kind, seq DESC)
        """)
        connection.execute("""
            CREATE INDEX IF NOT EXISTS pending_operations
            ON loom_devops.documents (site_id, seq)
            WHERE kind='operation' AND data->>'status' NOT IN ('succeeded','failed')
        """)

    def _create(self, marker, records):
        # Publish this site's ID only after the complete journal has committed.
        site = uuid.uuid4()
        with self.db.transaction():
            self.db.execute("SELECT pg_advisory_xact_lock(173121, 0)")
            self.create_schema(self.db)
            self.db.execute("INSERT INTO loom_devops.sites(id) VALUES (%s)", (site,))
            if records is not None:
                with self.db.cursor() as cur:
                    cur.executemany(
                        "INSERT INTO loom_devops.documents(site_id,kind,id,data)"
                        " VALUES (%s,%s,%s,%s::json)",
                        ((site, kind, key, compact(value)) for kind, key, value in records),
                    )
        temp = marker.with_name(site.hex + ".tmp")
        try:
            temp.write_text(str(site) + "\n", encoding="ascii")
            try:
                os.link(temp, marker)
            except FileExistsError:
                require(records is None, "site_already_initialized")
        finally:
            temp.unlink(missing_ok=True)

    def reopen(self):
        return Store(self.path, _url=self._url, _site=self.site_id)

    def close(self):
        self.db.close()

    @property
    def in_transaction(self):
        return self.db.info.transaction_status == TransactionStatus.INTRANS

    def _lock_key(self, role):
        return (int(digest([str(self.site_id), role])[:16], 16) - 2**63,)

    @contextlib.contextmanager
    def atomic(self):
        # Take the lock in its own statement before reading plans or requests.
        with self.db.transaction():
            self.db.execute("SELECT pg_advisory_xact_lock(%s::bigint)", self._lock_key("writer"))
            yield

    def get(self, kind, key, must=True):
        row = self.db.execute(
            "SELECT data::text FROM loom_devops.documents WHERE site_id=%s AND kind=%s AND id=%s",
            (self.site_id, kind, key),
        ).fetchone()
        if not row:
            require(not must, "not_found")
            return None
        return loads(row[0])

    def all(self, kind):
        return {
            k: loads(v)
            for k, v in self.db.execute(
                "SELECT id,data::text FROM loom_devops.documents "
                "WHERE site_id=%s AND kind=%s ORDER BY seq DESC", (self.site_id, kind)
            )
        }

    def build_index(self, project):
        # Project both visibility scopes in one query. Omit the full source manifest
        # and defer logs and release contents until we know which page is visible.
        for oid, operation, candidate, package in self.db.execute(
            """SELECT o.id, o.data::text, json_build_object(
                  'project', c->'project', 'environment', c->'environment',
                  'deployment', c->'deployment', 'data', c->'data', 'actor', c->'actor',
                  'revision', c->'revision', 'source', c->'source',
                  'commit', c#>'{origin,commit}')::text,
                  (p.data#>'{bound,package}')::text
               FROM loom_devops.documents o JOIN loom_devops.documents p
                 ON p.site_id=o.site_id AND p.kind='plan' AND p.id=o.data->>'plan_ref'
               CROSS JOIN LATERAL (SELECT p.data#>'{bound,candidate}' AS c) AS candidates
               WHERE o.site_id=%s AND o.kind='operation'
                 AND o.data->>'action' IN ('build','publish') AND c->>'source' IS NOT NULL
                 AND (%s::text IS NULL OR o.data->>'project'=%s)
               ORDER BY o.seq DESC""", (self.site_id, project, project)
        ):
            yield oid, loads(operation), loads(candidate), loads(package) if package else None

    def release_index(self, projects):
        # Choices only need identity and visibility. Keep manifests, unit
        # configuration and artifact lists out of the candidate join.
        return {
            key: loads(data)
            for key, data in self.db.execute(
                """SELECT id, json_build_object(
                    'project', data->'project', 'actor', data->'actor',
                    'environment', data->'environment', 'deployment', data->'deployment',
                    'source', data->'source', 'revision', data->'revision',
                    'digest', data->'digest', 'pruned', data->'pruned', 'package', data->'package'
                )::text FROM loom_devops.documents
                WHERE site_id=%s AND kind='release' AND data->>'project'=ANY(%s)
                ORDER BY seq DESC""", (self.site_id, list(projects))
            )
        }

    @property
    def wake_channel(self):
        # PostgreSQL names are restricted to this manager's verified site UUID.
        return "loom_devops_" + self.site_id.hex

    def listen(self):
        self.db.execute("LISTEN " + self.wake_channel)

    def wait_for_work(self, timeout=2):
        # Keep polling as a fallback even if LISTEN was interrupted. No messages
        # are work items: the next drain always reads the committed journal.
        with contextlib.closing(self.db.notifies(timeout=timeout, stop_after=1)) as bursts:
            return next(bursts, None) is not None

    def store_pending(self):
        return [key for key, in self.db.execute(
            "SELECT id FROM loom_devops.documents WHERE site_id=%s AND kind='store_op' "
            "AND data->>'status' IN ('queued','running') ORDER BY seq", (self.site_id,))]

    def pending(self):
        # The worker polls every two seconds. Keep completed history off that path.
        return {
            k: loads(v)
            for k, v in self.db.execute(
                "SELECT id,data::text FROM loom_devops.documents WHERE site_id=%s "
                "AND kind='operation' AND data->>'status' NOT IN ('succeeded','failed') "
                "ORDER BY seq DESC", (self.site_id,)
            )
        }

    def _recover_probe_history(self):
        marker = "verified-health-recovery-v1"
        if self.get("migration", marker, False):
            return
        with self.atomic():
            if self.get("migration", marker, False):
                return
            count = self._resolve_probes()
            self.put("migration", marker, dict(completed=now(), resolved=count))

    def _resolve_probes(self, success=None):
        """Close only alerts raised by failed probes, after a later full probe.

        Match the original journal entry in both directions. Never infer
        recovery from a release, a partial unit check or cached health.
        """
        rows = self.db.execute("""
            SELECT DISTINCT ON (i.id) i.id,i.data::text,h.id
            FROM loom_devops.documents AS i
            JOIN loom_devops.documents AS f ON f.site_id=i.site_id AND f.kind='operation'
                AND f.id=i.data->>'operation_id' AND f.data->>'incident'=i.id
            JOIN loom_devops.documents AS h ON h.site_id=i.site_id AND h.kind='operation'
                AND h.data->>'deployment'=i.data->>'deployment'
                AND h.data->>'environment'=i.data->>'environment'
                AND h.data->>'project'=i.data->>'project'
            WHERE i.site_id=%s AND i.kind='incident' AND i.data->>'state'='open'
                AND i.data->>'deployment'=f.data->>'deployment'
                AND i.data->>'environment'=f.data->>'environment'
                AND i.data->>'project'=f.data->>'project'
                AND f.data->>'action'='healthcheck' AND f.data->>'status'='failed'
                AND h.data->>'action'='healthcheck' AND h.data->>'status'='succeeded'
                AND h.data->>'health'='healthy' AND h.data->>'actual'<>''
                AND (h.data->>'created')::bigint > (f.data->>'finished')::bigint
                AND (h.data->>'created')::bigint > (i.data->>'at')::bigint
                AND (%s::text IS NULL OR h.id=%s)
            ORDER BY i.id,(h.data->>'finished')::bigint,h.id
            """, (self.site_id, success, success)).fetchall()
        for key, data, resolved_by in rows:
            self.put("incident", key, dict(loads(data), state="resolved", resolved_by=resolved_by))
        return len(rows)

    def put(self, kind, key, value):
        # An executor checkpoint must be durable before the next external action.
        with contextlib.nullcontext() if self.in_transaction else self.atomic():
            if (kind in ("release", "download_binding", "store_op")
                    or kind in ("operation", "distribution_operation") and value.get("status") == "queued"):
                from manager.lifecycle import MIGRATION
                marker = self.get("migration", MIGRATION, False)
                require(not marker or "staged" not in marker, "migration_in_progress")
            self.db.execute(
                "INSERT INTO loom_devops.documents (site_id,kind,id,data) VALUES (%s,%s,%s,%s::json) "
                "ON CONFLICT(site_id,kind,id) DO UPDATE SET data=excluded.data",
                (self.site_id, kind, key, compact(value)),
            )
            if kind == "release":
                from manager.lifecycle import index
                index(self, key, value)
            if (kind == "operation" and value.get("action") == "healthcheck"
                    and value.get("status") == "succeeded" and value.get("health") == "healthy"
                    and value.get("actual")):
                self._resolve_probes(key)
            if kind == "operation" and os.getenv("LOOM_CLUSTER_NODES"):
                from manager.fabric import fact
                fact(self, value)
            if kind == "operation" and value.get("status") == "queued":
                # Delivered on commit, never sent for a rolled-back plan.
                self.db.execute("SELECT pg_notify(%s, %s)", (self.wake_channel, "queued"))

    def forget_edge(self, key):
        # No token, seed, outstanding invitation or former observations may
        # survive re-enrollment. Operation receipts are kept separately.
        require(self.in_transaction, "transaction_required")
        self.db.execute(
            "DELETE FROM loom_devops.documents WHERE site_id=%s AND id=%s "
            "AND kind IN ('edge_identity','edge_invite','edge_report')",
            (self.site_id, key),
        )

    def base_site(self):
        site = loads((self.path / "site.json").read_text(encoding="utf-8-sig"))
        require(site.get("version") == 1, "invalid_site")
        return site

    def before_intake(self):
        """Include transferred units when previewing a new GitHub catalog."""
        site = self.base_site()
        for name, data in self.all("fleet_environment").items():
            if name in site.get("environments", {}):
                raise Refusal("environment_conflict")
            site.setdefault("environments", {})[name] = dict(modes=[], slots={})
            for actor, entry in site.get("grants", {}).items():
                grant = Grant(site, actor)
                if (actor == data["created_by"] and grant.has("actions", "manage_hosts")
                        or entry.get("manage_environments") is True):
                    if not grant.has("environments", name):
                        entry.setdefault("environments", []).append(name)
        handoffs = self.all("unit_handoff")
        if handoffs:
            from manager.adoption import materialize as attach
            attach(site, handoffs)
        registrations = self.all("compose_registration")
        if registrations:
            from manager.compose_registration import attach
            attach(site, registrations)
        containers = self.all("compose_handoff")
        if containers or any("observation" in unit
                             for env in site.get("environments", {}).values()
                             for slot in env.get("slots", {}).values()
                             for unit in slot.get("units", {}).values()):
            from manager.compose_handoff import materialize
            materialize(site, containers, self.all("compose_identity"))
        promotions = self.all("compose_promotion")
        if promotions:
            from manager.compose_promotion import attach
            attach(site, promotions)
        return site

    def site(self):
        site = self.before_intake()
        if site.get("github"):
            from manager.intake import materialize, _catalog
            site = materialize(site, _catalog(self))
        if site.get("standard_oi"):
            from manager import store_native
            store_native.materialize(site, self.all(store_native.KIND))
        placements = self.all("store_placement")
        if placements:
            from manager.store_images import materialize
            materialize(site, placements)
        return site

    @contextlib.contextmanager
    def leader(self):
        # Keep the local guard until in-flight host work returns, even if PG restarts.
        with self._host_guard():
            key = self._lock_key("executor")
            acquired = self.db.execute(
                "SELECT pg_try_advisory_lock(%s::bigint)", key
            ).fetchone()[0]
            require(acquired, "executor_busy")
            try:
                yield
            finally:
                if not self.db.closed:
                    self.db.execute("SELECT pg_advisory_unlock(%s::bigint)", key)

    @contextlib.contextmanager
    def _host_guard(self):
        with (self.path / "executor.lock").open("a+b") as lock:
            try:
                try:
                    import fcntl
                except ImportError:
                    import msvcrt

                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise Refusal("executor_busy") from None
            yield


def now():
    return int(time.time() * 1000)


class Grant:
    def __init__(self, site, actor):
        self.actor = actor
        self.local = actor == "@local"
        self.data = site.get("grants", {}).get(actor)
        require(self.local or self.data, "denied")

    def has(self, category, value):
        if self.local:
            return True
        allowed = self.data.get(category, [])
        return "*" in allowed or value in allowed

    def sees(self, ref):
        return all(
            self.has("data" if k == "data" else k + "s", ref[k])
            for k in ("project", "environment", "deployment", "data")
            if ref.get(k)
        )

    def check(self, action, ref):
        require(self.has("actions", action) and self.sees(ref), "denied")

    def approved(self, action, ref):
        self.check(action, ref)
        if ref.get("bound", {}).get("network", {}).get("changed"):
            self.check("set_ingress", ref)
            require(ref.get("owner_approved") or self.has("approvals", "set_ingress"),
                    "approval_required")
        if action == "publish":
            self.check("build", ref)
            self.check("deploy", ref)
        require(
            ref.get("owner_approved") or self.has("approvals", action),
            "approval_required",
        )
        if action == "change_runtime":
            require(self.has("intents", ref["intent"]), "denied")
        if action == "restore" and ref["destination"] == "replace":
            require(self.has("approvals", "replace"), "approval_required")


def public(value):
    return {
        k: v
        for k, v in value.items()
        if k not in ("spec", "bound", "grant", "args", "token", "request", "network_tx",
                     "read_logs_at", "poll_after", "submitted")
    }


def page(items, actor, query):
    offset = 0
    # A cursor pins the result set and the next offset, not a fixed page size.
    scope = digest([actor, {k: v for k, v in query.items() if k not in ("cursor", "limit")}, items])
    if "cursor" in query:
        n, sep, hash_value = query["cursor"].partition(".")
        require(
            sep and n.isdigit() and digest([n, scope]) == hash_value, "stale_cursor"
        )
        offset = int(n)
    size = min(50, query.get("limit", 10))
    result = dict(items=items[offset : offset + size])
    if offset + size < len(items):
        n = str(offset + size)
        result["cursor"] = n + "." + digest([n, scope])
    return result
