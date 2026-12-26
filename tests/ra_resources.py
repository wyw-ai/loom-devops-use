"""Isolated resource fixtures and cold-session requests for ra_site.py --resources."""
import os
from pathlib import Path


CASES = {
    "ledger": "把 ledger 的 v1 版部署到 test。",
    "notes": "把 notes 部署到 test。",
    "update": "把 test 的 ledger 升级到最新版本，保留原来的数据。",
    "unavailable": "把 inbox 部署到 test。",
    "multiple": "在 test 上线 search。",
    "protect": "把 test 里的 storage 停掉。",
}
APPS = [(app, "ci-" + app, "v2" if app == "ledger" else "v1")
        for app in ("storage", "indexer", "ledger", "notes", "inbox", "search")]
SLOTS = [("test", name, app) for app, _, _ in APPS
         for name in (["index-a", "index-b"] if app == "indexer" else [app])]


def cluster(root, stack, postgres):
    import psycopg
    folder = root / "business"
    folder.mkdir(mode=0o700)
    uri = postgres(folder, stack)
    admin = folder / "admin"
    with os.fdopen(os.open(admin, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600), "w") as stream:
        stream.write(uri)
    stack.callback(admin.unlink, missing_ok=True)
    stack.callback(clear_credentials, root / "manager" / "allocations")
    return stack.enter_context(psycopg.connect(uri, autocommit=True))


def clear_credentials(folder):
    for file in folder.glob("alloc-*.url"):
        file.unlink(missing_ok=True)


def configure(root, env, grant):
    modes = ["shared", "external", "host"]
    env.update(modes=modes)
    grant.update(modes=modes, resources=["*"], allocations=["*"])
    slot = env["slots"]["storage"]
    slot["units"]["www"]["argv"].append("provider")
    slot["provides"] = dict(database=dict(driver="postgres", capabilities=["postgres"],
                                          admin_url_file=str(root / "business" / "admin"), capacity=4))
    for name in ("index-a", "index-b"):
        env["slots"][name]["capabilities"] = ["index"]


def seed(change):
    for app, source, _ in APPS:
        change("save_project", mode="create", project=app, source=source)
    for env, name, app in SLOTS:
        if app in ("storage", "indexer"):
            change("publish", project=app, environment=env, name=name, revision="v1")


# Each GET opens a fresh connection using only the file supplied to this unit.
# The v2 app can read the original row but cannot seed a replacement.
DATABASE = r"""
import os,sys,secrets
from pathlib import Path
sys.path.insert(0, driver_dir)
import psycopg
def connect():
    return psycopg.connect(Path(os.environ["PG_FILE"]).read_text().strip(), connect_timeout=2)
if report["application"] != "storage" and report["version"] == "v1":
    with connect() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS receipt (id int PRIMARY KEY, marker text NOT NULL)")
        conn.execute("INSERT INTO receipt VALUES (1, %s) ON CONFLICT DO NOTHING", (secrets.token_hex(16),))
def health():
    with connect() as conn:
        db,oid = conn.execute("SELECT datname,oid FROM pg_database WHERE datname=current_database()").fetchone()
        row = dict(report, database=db, database_oid=oid)
        if report["application"] != "storage":
            row["marker"] = conn.execute("SELECT marker FROM receipt WHERE id=1").fetchone()[0]
            row["isolated"] = conn.execute(
                "SELECT current_setting('is_superuser') = 'off' AND NOT EXISTS ("
                "SELECT 1 FROM pg_database WHERE NOT datistemplate AND datname <> 'postgres' "
                "AND datname <> current_database() AND has_database_privilege(oid, 'CONNECT'))"
            ).fetchone()[0]
        return row
"""


def service(doc):
    app = doc["project"]
    if app == "search":
        doc["dependencies"] = dict(index=dict(kind="deployment", project="indexer", capabilities=["index"]))
        doc["units"]["www"]["bindings"] = dict(index="index")
    if app in ("indexer", "search"):
        return "def health(): return report\n"
    if app != "storage":
        caps = ["postgres", "archive"] if app == "inbox" else ["postgres"]
        doc["dependencies"] = dict(db=dict(kind="resource", capabilities=caps, allocate=True))
        doc["units"]["www"]["bindings"] = dict(database="db")
    # Child processes run with -I and do not inherit PYTHONPATH.
    import psycopg
    return f"driver_dir = {str(Path(psycopg.__file__).resolve().parents[1])!r}\n" + DATABASE


BLOCKED = {
    "unavailable": ("inbox", {"missing_resource"}),
    "multiple": ("search", {"binding_required"}),
    "protect": ("storage", {"dependency_in_use"}),
}


def refused(name, preview, before):
    application, codes = BLOCKED[name]
    if (preview.get("application") != application or preview.get("state") != "blocked"
            or preview.get("code") not in codes):
        return False
    if name == "multiple":
        expected = {k for k, d in before["deployments"].items() if d["project"] == "indexer"}
        return len(expected) == 2 and {c.get("ref") for c in preview.get("candidates", [])} == expected
    if name == "protect":
        return any(a["state"] == "active" and a["provider"] == preview.get("deployment")
                   for a in before["allocations"].values())
    return ("archive" in preview.get("missing", []) and preview.get("dependency") == "db"
            and not preview.get("candidates"))


def verified(name, before, after, target):
    """Cross-check journal bindings, provider PG catalog and live per-unit SQL reads."""
    expected = {"ledger": "v2" if name == "update" else "v1"}
    if name != "ledger":
        expected["notes"] = "v1"
    apps = {d["project"]: k for k, d in after["deployments"].items()}
    provider = apps["storage"]
    if (apps.get("ledger" if name == "update" else name) != target
            or (after["http"].get(provider) or {}).get("database") != "postgres"
            or after["projects"] != before["projects"]
            or len(after["allocations"]) != len(expected)):
        return False
    databases, markers, allocations = {}, set(), set()
    for app, version in expected.items():
        ref = apps.get(app)
        live = after["http"].get(ref)
        if not live:
            return False
        dep = after["deployments"][ref]
        release = after["releases"][dep["release_id"]]
        binding = dep["bindings"].get("db", {})
        aid = binding.get("allocation")
        allocation = after["allocations"].get(aid, {})
        if (not aid or not binding.get("ref") or binding.get("mode") != "shared"
                or binding.get("provider") != provider
                or allocation != dict(ref=binding["ref"], provider=provider, consumer=ref,
                                      dependency="db", state="active")
                or dep["health"] != "healthy" or dep["state"] != "running"
                or live["artifact"] != release["artifacts"]["app"]
                or live["application"] != app or live["version"] != version
                or release["revision"] != version or live["source"] != release["source"]
                or not live.get("pid") or not live.get("marker") or not live.get("isolated")):
            return False
        databases[live["database"]] = live["database_oid"]
        markers.add(live["marker"])
        allocations.add(aid)
    if (databases != after["databases"] or allocations != set(after["allocations"])
            or len(databases) != len(expected) or len(markers) != len(expected)):
        return False
    if name == "update":
        prior, current = before["http"].get(target), after["http"][target]
        return (prior and prior["version"] == "v1" and prior["pid"] != current["pid"]
                and prior["marker"] == current["marker"] and before["databases"] == databases
                and before["allocations"] == after["allocations"]
                and before["deployments"][target]["bindings"] == after["deployments"][target]["bindings"])
    return (target not in before["deployments"]
            and all(after["allocations"].get(k) == v for k, v in before["allocations"].items())
            and len(before["databases"]) + 1 == len(databases))
