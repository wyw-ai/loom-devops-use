"""Client side of cluster_rollout.py. Executed by the driver inside test containers."""
from collections import Counter
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from zipfile import ZipFile

HOME = Path("/state")
BASE = Path("/opt/loom/dist/manager.zip")
MARKER = b"<!-- cluster-rollout-v2 -->"
VERSION = "trial-v2"
NODES = {"a", "b"}


def output(**fields):
    print(json.dumps(fields), flush=True)


def control(action, node):
    output(control=action, node=node)
    assert sys.stdin.buffer.readline() == b"ok\n", "compose driver disconnected"


def stage(database, site):
    # Require a pristine self-host site even if someone reused the project name.
    config = json.loads((HOME / "site/site.json").read_text())
    assert set(config["sources"]) == {"devops"}
    assert set(config["environments"]) == {"local"}
    assert set(config["environments"]["local"]["slots"]) == {"manager"}
    assert len(config["sources"]["devops"]["revisions"]) == 1
    facts = database.execute("""
        SELECT kind, data->>'project', data->>'status'
          FROM loom_devops.documents
         WHERE site_id=%s AND kind IN ('project','deployment','operation')
         ORDER BY kind""", (site,)).fetchall()
    assert facts == [("deployment", "devops", None), ("operation", "devops", "succeeded"),
                     ("project", "devops", None)], "requires a fresh self-host only site"

    buf = BytesIO()
    with ZipFile(BASE) as original, ZipFile(buf, "w") as archive:
        for file in original.infolist():
            data = original.read(file)
            if file.filename == "web/index.html":
                data += b"\n" + MARKER + b"\n"
            archive.writestr(file, data)
    digest = sha256(buf.getvalue()).hexdigest()
    proc = subprocess.run([sys.executable, "-I", "-B", "/opt/loom/host/main.py", "stage", VERSION, digest],
                          input=buf.getvalue(), capture_output=True, check=True)
    assert json.loads(proc.stdout)["state"] == "registered"
    output(state="registered", artifact=digest, site=site)


def send(path, data=None, headers=None, node=None):
    host = "devops-" + node if node else "127.0.0.1"
    with closing(HTTPConnection(host, 8850, timeout=8)) as client:
        client.request("POST" if data else "GET", path, data, headers or {})
        response = client.getresponse()
        body = response.read()
        assert response.status == 200, (path, response.status)
        if not node:
            upstream = response.getheader("X-DevOps-Upstream")
            assert upstream in {"devops-a:8850", "devops-b:8850"}, "no upstream proof"
            node = upstream.split(":")[0][-1]
        return body, node, response.getheader("Set-Cookie")


def call(headers, action, **args):
    body, node, cookie = send("/v1/call", json.dumps(dict(action=action, input=args)), headers)
    return json.loads(body), node, cookie


def revision(node=None):
    data, upstream, _ = send("/health", node=node)
    health = json.loads(data)
    assert health["status"] == "ok" and health["worker"] == "alive"
    return health["release"], upstream


def wait_for(check, label, timeout=50):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = check()
        if result:
            return result
        time.sleep(.075)
    raise AssertionError("timeout: " + label)


def traffic(name, headers, samples, errors, stop):
    # No client retry. Each stream is independent so one blocked request
    # cannot conceal a simultaneous failure on a different path.
    while not stop.is_set():
        start = time.monotonic()
        try:
            if name == "health":
                _, node = revision()
            else:
                page, node, _ = call(headers, "interaction.inspect")
                assert any(row.get("application") == "devops" and row.get("kind") == "deployment"
                           for row in page["items"])
            samples[name].append((start, time.monotonic(), node))
        except Exception as error:
            errors.append(name + ":" + type(error).__name__)
        stop.wait(.075)


def probe(database, site, digest):
    initial = sha256(BASE.read_bytes()).hexdigest()
    assert digest != initial and all(revision(node)[0] == initial for node in NODES)
    headers = {"Content-Type": "application/json"}
    agent = dict(headers, Authorization="Bearer " + (HOME / "oi.token").read_text("ascii").strip())
    browser = dict(headers, Origin="http://127.0.0.1:8850", **{"X-Loom-Console": "1"})
    login = dict(browser, Authorization="Bearer " + (HOME / "console.token").read_text("ascii").strip())
    user, _, cookie = call(login, "browser_login", remember=False)
    assert user["authenticated"]
    browser.update({"Cookie": cookie.partition(";")[0], "X-Loom-Console": user["ref"]})

    def api(action, **args):
        return call(agent, "interaction." + action, **args)[0]

    def coordinator():
        return database.execute("""
            SELECT node, epoch FROM loom_devops.coordinator
             WHERE site_id=%s AND expires_at>clock_timestamp()""", (site,)).fetchone()

    def executions():
        return database.execute("""
            SELECT target, status, attempts, owner, epoch, artifact, request_id
              FROM loom_devops.executions
             WHERE site_id=%s AND operation_id=%s ORDER BY epoch""", (site, key)).fetchall()

    def commands():
        return database.execute("""
            SELECT recipient FROM loom_devops.bus_outbox
             WHERE site_id=%s AND payload->>'operation_id'=%s AND kind='command'""", (site, key)).fetchall()

    def deliveries():
        return database.execute("""
            SELECT o.kind, o.request_id, o.raw, i.id IS NOT NULL AND o.payload=i.payload
                   AND o.kind=i.kind AND o.sender=i.sender AND o.recipient=i.recipient
                   AND o.request_id=i.request_id AND o.sent_at IS NOT NULL
              FROM loom_devops.bus_outbox o
              LEFT JOIN loom_devops.bus_inbox i USING(site_id,id)
             WHERE o.site_id=%s AND o.payload->>'operation_id'=%s""", (site, key)).fetchall()

    stopped = threading.Event()
    errors = []
    lanes = {"health": None, "authorized": agent, "browser": browser}
    samples = {name: [] for name in lanes}
    threads = [threading.Thread(target=traffic, args=(name, auth, samples, errors, stopped))
               for name, auth in lanes.items()]
    for thread in threads:
        thread.start()

    down = up = None
    try:
        wait_for(lambda: {x[2] for lane in samples.values() for x in lane} == NODES, "both upstreams")
        options = api("options", application="devops", environment="local", intent="update")
        choice, = [r for r in options["items"] if VERSION in r["revisions"]]
        plan = api("preview", ref=choice["ref"], revision=VERSION)
        assert plan["state"] == "ready" and plan["approval"] == "approved"
        start = time.monotonic()
        key = api("apply", plan_ref=plan["plan_ref"], confirm=True)["operation_id"]
        output(operation=key, before=initial, after=digest)

        def first_success():
            rows = executions()
            if not rows:
                return
            assert len(rows) == 1 and rows[0][1] in ("running", "succeeded"), "missed first batch"
            return rows[0] if rows[0][1] == "succeeded" else None

        first, _, count, owner, old_epoch, release, req1 = wait_for(first_success, "first replica")
        assert {owner, first} == NODES and release == digest and count == 1
        assert revision(first)[0] == digest and revision(owner)[0] == initial
        assert api("get_operation", operation_id=key)["status"] == "running"
        assert commands() == [("executor-" + first,)] and coordinator() == (owner, old_epoch)
        output(first_target=first, owner=owner, epoch=old_epoch)
        fault = time.monotonic()
        control("stop", owner)
        down = time.monotonic()

        def takeover():
            active = coordinator()
            if active and active[0] == first and active[1] > old_epoch:
                return active

        new_owner, new_epoch = wait_for(takeover, "coordinator takeover")
        output(takeover=new_owner, epoch=new_epoch, since_fault_seconds=round(time.monotonic() - fault, 3))
        wait_for(lambda: ("executor-" + owner,) in commands(), "successor dispatch")
        same = api("get_operation", plan_ref=plan["plan_ref"])
        assert same["operation_id"] == key and same["status"] == "running"
        assert revision() == (digest, new_owner)
        time.sleep(.5)
        up = time.monotonic()
        control("start", owner)

        def finished():
            op = api("get_operation", operation_id=key)
            assert op["operation_id"] == key and op["status"] in ("running", "succeeded"), (
                op["status"], op.get("code"))
            return op if op["status"] == "succeeded" else None

        result = wait_for(finished, "release completion", timeout=100)
        deployment = api("inspect", deployment=result["deployment"])
        assert deployment["version"] == VERSION and deployment["health"] == "healthy"
        assert api("get_operation", plan_ref=plan["plan_ref"])["operation_id"] == key
        assert call(browser, "browser_resume")[0]["ref"] == user["ref"]
        for node in NODES:
            assert revision(node)[0] == digest and MARKER in send("/", node=node)[0]
        assert MARKER in send("/")[0]
        verified = time.monotonic()
        wait_for(lambda: {x[2] for lane in samples.values() for x in lane if x[0] > verified} == NODES,
                 "both upgraded nodes serving via ingress")
        rows = executions()
        assert len(rows) == 2
        second, _, _, _, _, _, req2 = rows[1]
        assert second == owner and req1 != req2
        assert rows == [(first, "succeeded", 1, owner, old_epoch, digest, req1),
                        (owner, "succeeded", 1, new_owner, new_epoch, digest, req2)], "execution mismatch"
        acknowledged = database.execute("""
            SELECT count(*) FROM loom_devops.executions x
              JOIN loom_devops.dispatch d USING(site_id,request_id)
              JOIN loom_devops.target_fence f ON f.site_id=x.site_id AND f.target=x.target
             WHERE x.site_id=%s AND x.operation_id=%s AND x.activated
               AND d.settled_at IS NOT NULL AND x.epoch=f.epoch""", (site, key)).fetchone()
        assert acknowledged == (2,), "missing activation, fence or receipt"
        wait_for(lambda: all(done for _, _, _, done in deliveries()), "Core delivery")
        received = deliveries()
        counts = Counter(kind for kind, _, _, _ in received)
        assert counts["event"] == counts["command"] == counts["receipt"] == 2
        streams = {}
        for kind, request, raw, done in received:
            envelope = json.loads(bytes(raw))
            assert done and envelope["v"] == 1 and envelope["kind"] == kind
            assert envelope["realm"] == "devops-" + site and envelope["payload"]["operation_id"] == key
            route = envelope["from"] + ":" + envelope["to"]
            streams.setdefault(route, []).append(sha256(bytes(raw)).hexdigest())
            if kind != "event":
                assert request in (req1, req2) and request == envelope["request_id"]
        for kind in ("command", "receipt"):
            assert {req for k, req, _, _ in received if k == kind} == {req1, req2}
        output(core_deliveries=counts, attempts={r[0]: r[2] for r in rows},
               elapsed_seconds=round(time.monotonic() - start, 3))
    finally:
        stopped.set()
        for thread in threads:
            thread.join()
        for name, lane in samples.items():
            offline = Counter(node for start, end, node in lane if down and up and down <= start <= end <= up)
            output(probe=name, successes=len(lane), while_stopped=offline,
                   max_ms=round(max((end - start for start, end, _ in lane), default=0) * 1000, 1),
                   max_gap_ms=round(max((b[1] - a[1] for a, b in zip(lane, lane[1:])), default=0) * 1000, 1))
        output(failures=Counter(errors))
    assert not errors
    assert all(any(down <= start <= end <= up and node == first for start, end, node in lane)
               for lane in samples.values())
    output(streams=streams)


if __name__ == "__main__":
    if not __debug__ or os.environ.get("LOOM_DISPOSABLE_TEST") != "1":
        raise RuntimeError("requires LOOM_DISPOSABLE_TEST=1")
    import psycopg
    password = (HOME / "db.token").read_text("ascii").strip()
    site = (HOME / "site/site.id").read_text("ascii").strip()
    with psycopg.connect(host="db", dbname="loom_devops", user="loom_devops",
                         password=password, autocommit=True, connect_timeout=5) as database:
        database.read_only = True
        if sys.argv[1] == "stage":
            stage(database, site)
        else:
            probe(database, site, sys.argv[2])
