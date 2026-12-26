"""Follow tests/cluster_rollout.py on the SAME isolated HA site.

LOOM_DISPOSABLE_TEST=1 python3 tests/cluster_recovery.py ./dc
Stops only this project's Redis service. The client has no Docker access.
"""
from collections import Counter
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from zipfile import ZipFile


BAD = "trial-unbootable"


def exercise(wrapper):
    dc = str(Path(wrapper).resolve(strict=True))

    def run(*args, data=b""):
        return subprocess.run([dc, *args], input=data, stdout=subprocess.PIPE,
                              check=True, timeout=60).stdout

    cfg = json.loads(run("config", "--format", "json"))
    project = cfg["name"]
    assert "devcheck" in project or "trial" in project, "refusing non-test project"
    required = {"edge", "executor-a", "executor-b", "devops-a", "devops-b", "redis", "db"}
    assert required <= cfg["services"].keys()
    for volume in cfg["volumes"].values():
        assert not volume.get("external") and volume["name"].startswith(project + "_")
    for service in cfg["services"].values():
        assert all(volume["type"] != "bind" for volume in service.get("volumes", []))
    required.update(s for s in cfg["services"] if s.startswith(("devops-", "executor-")))

    def check(redis):
        rows = run("ps", "-a", "--format", "{{.Name}} {{.Service}} {{.State}}").decode().splitlines()
        rows = [row.split(maxsplit=1)[1] for row in rows if row.split()[0] != project + "-probe"]
        state = dict(row.split() for row in rows)
        assert len(state) == len(rows)
        assert state["redis"] == redis and all(state[s] == "running" for s in required - {"redis"})

    def stage_failure():
        # A valid archive and checksum that fails only when the candidate starts.
        original = run("exec", "-T", "devops-a", "cat", "/opt/loom/dist/manager.zip")
        buf = BytesIO()
        with ZipFile(BytesIO(original)) as base, ZipFile(buf, "w") as archive:
            for info in base.infolist():
                data = base.read(info)
                if info.filename == "web/server.py":
                    data += b"\nraise RuntimeError('disposable startup failure')\n"
                archive.writestr(info, data)
        digest = sha256(buf.getvalue()).hexdigest()
        result = json.loads(run("exec", "-T", "devops-a", "python", "-I", "-B",
                                "/opt/loom/host/main.py", "stage", BAD, digest, data=buf.getvalue()))
        assert result["state"] == "registered" and result["artifact"] == digest

    check("running")
    client = Path(__file__).with_name("cluster_client.py").read_bytes()
    body = Path(__file__).read_bytes()
    entry = (
        "import sys,types; m=types.ModuleType('cluster_client'); sys.modules[m.__name__]=m; "
        f"exec(compile(sys.stdin.buffer.read({len(client)}),'cluster_client.py','exec'),vars(m)); "
        f"exec(compile(sys.stdin.buffer.read({len(body)}),'cluster_recovery.py','exec'))"
    )
    protocol = ["stop", "start", "stage"]
    down = passed = False
    with subprocess.Popen([dc, "run", "--rm", "--no-deps", "--name", project+"-probe", "-T",
                           "-e", "LOOM_DISPOSABLE_TEST=1", "--entrypoint", "python", "devops-a", "-I", "-B", "-u", "-c", entry, "client"],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        try:
            proc.stdin.write(client + body)
            proc.stdin.flush()
            for line in proc.stdout:
                record = json.loads(line)
                print(line.decode().strip(), flush=True)
                if "control" not in record:
                    if record.get("recovery") == "verified":
                        passed = True
                    continue
                action = record["control"]
                assert action == protocol.pop(0)
                if action == "stop":
                    down = True
                    run("stop", "--timeout", "5", "redis")
                    check("exited")
                elif action == "start":
                    check("exited")
                    run("start", "redis")
                    check("running")
                    down = False
                else:
                    stage_failure()
                proc.stdin.write(b"ok\n")
                proc.stdin.flush()
                if not protocol:
                    proc.stdin.close()
            assert proc.wait(timeout=10) == 0 and not protocol and not down and passed
        finally:
            if proc.poll() is None:
                proc.terminate()
            if down:
                run("start", "redis")
    print(json.dumps(dict(result="passed", project=project)), flush=True)


def verify():
    import psycopg
    from cluster_client import BASE, HOME, MARKER, NODES, VERSION, call, control, output, revision, send, traffic, wait_for

    site = (HOME / "site/site.id").read_text().strip()
    db = psycopg.connect(host="db", dbname="loom_devops", user="loom_devops",
                         password=(HOME / "db.token").read_text().strip(), autocommit=True, connect_timeout=5)
    db.read_only = True
    agent = {"Authorization": "Bearer " + (HOME / "oi.token").read_text().strip(),
             "Content-Type": "application/json"}

    def api(action, **args):
        return call(agent, "interaction." + action, **args)[0]

    def query(sql, *params):
        return db.execute(sql, (site, *params)).fetchall()

    def executions(key):
        return query("""SELECT target,status,attempts,activated,artifact FROM loom_devops.executions
                          WHERE site_id=%s AND operation_id=%s ORDER BY target""", key)

    def versions():
        return json.loads((HOME / "site/site.json").read_text())["sources"]["devops"]["revisions"]

    initial = sha256(BASE.read_bytes()).hexdigest()
    original = "initial-" + initial[:12]
    assert set(versions()) == {original, VERSION} and versions()[original]["artifact"] == initial
    current = versions()[VERSION]["artifact"]
    assert current != initial and all(revision(node)[0] == current for node in NODES)
    assert all(MARKER in send("/", node=node)[0] for node in NODES)
    # The test site must contain exactly the bootstrap and the two-owner exercise.
    bootstrap, trial = query("""SELECT data FROM loom_devops.documents
                                 WHERE site_id=%s AND kind='operation' ORDER BY seq""")
    for (op,) in (bootstrap, trial):
        assert op["status"] == "succeeded" and op["project"] == "devops"
    prior = trial[0]["operation_id"]
    terms = query("""SELECT owner,epoch FROM loom_devops.executions
                     WHERE site_id=%s AND operation_id=%s ORDER BY epoch""", prior)
    assert len({t[0] for t in terms}) >= 2 and terms[0][1] < terms[-1][1], "rollout takeover required"
    assert executions(prior) == [(n, "succeeded", 1, True, current) for n in sorted(NODES)]
    page = api("inspect")
    assert not page.get("cursor") and {r["application"] for r in page["items"] if "application" in r} == {"devops"}
    deployment, = [r["deployment"] for r in page["items"] if r["kind"] == "deployment"]
    assert api("inspect", deployment=deployment)["version"] == VERSION

    def submit(intent, version):
        choices = api("options", intent=intent, application="devops", environment="local")["items"]
        if intent == "rollback":
            selected, = [r for r in choices if r["revision"] == version]
            plan = api("preview", ref=selected["ref"])
        else:
            selected, = [r for r in choices if version in r["revisions"]]
            plan = api("preview", ref=selected["ref"], revision=version)
        assert plan["state"] == "ready" and plan["approval"] == "approved"
        ref = plan["plan_ref"]
        key = api("apply", plan_ref=ref, confirm=True)["operation_id"]
        output(intent=intent, version=version, plan_ref=ref, operation=key)
        return ref, key

    def finish(ref, key, expected):
        def done():
            op = api("get_operation", plan_ref=ref)
            assert op["operation_id"] == key and op["status"] in ("queued", "running", expected), (
                op["status"], op.get("code"))
            return op if op["status"] == expected else None

        result = wait_for(done, "settlement of original plan", timeout=100 + 10 * len(NODES))
        by_id = api("get_operation", operation_id=key)
        assert by_id["plan_ref"] == ref and by_id["status"] == expected
        visible = api("inspect", deployment=deployment)
        assert visible["version"] == original and visible["health"] == "healthy"
        assert all(revision(n)[0] == initial and MARKER not in send("/", node=n)[0] for n in NODES)
        return result

    stop = threading.Event()
    samples = {"health": [], "authorized": []}
    errors = []
    workers = [threading.Thread(target=traffic, args=(lane, agent, samples, errors, stop)) for lane in samples]
    for t in workers:
        t.start()
    try:
        control("stop", "redis")
        offline = time.monotonic()
        ref, key = submit("rollback", original)
        wait_for(lambda: query("""SELECT id FROM loom_devops.bus_outbox WHERE site_id=%s
                                  AND payload->>'operation_id'=%s AND kind='command'""", key), "outbox")
        until = time.monotonic() + 4
        while time.monotonic() < until:
            pending = api("get_operation", plan_ref=ref)
            assert pending["operation_id"] == key and pending["status"] == "running"
            assert not executions(key) and all(revision(n)[0] == current for n in NODES)
            time.sleep(.2)
        offline_executions = executions(key)
        assert not offline_executions
        assert not query("""SELECT id FROM loom_devops.bus_inbox WHERE site_id=%s
                           AND payload->>'operation_id'=%s""", key)
        output(redis="offline", seconds=round(time.monotonic() - offline, 3), operation=key,
               status=pending["status"], executions=len(offline_executions))
        control("start", "redis")
        resumed = time.monotonic()
        finish(ref, key, "succeeded")
        confirmed = executions(key)
        assert confirmed == [(n, "succeeded", 1, True, initial) for n in sorted(NODES)]
        delivered = query("""SELECT kind,count(*) FROM loom_devops.bus_inbox WHERE site_id=%s
                              AND payload->>'operation_id'=%s AND kind IN ('command','receipt')
                              GROUP BY kind""", key)
        assert dict(delivered) == {"command": len(NODES), "receipt": len(NODES)}
        output(redis="recovered", operation=key, plan_ref=ref, status="succeeded",
               seconds=round(time.monotonic() - resumed, 3), attempts={row[0]: row[2] for row in confirmed})
        control("stage", "devops-a")
        bad = versions()[BAD]["artifact"]
        ref, key = submit("update", BAD)
        rejected = finish(ref, key, "failed")
        assert rejected["recovery"] == "restored" and rejected["code"] == "candidate_failed"
        row, = executions(key)
        assert row[1:] == ("failed", 1, False, bad)
        output(operation=key, status="failed", recovery=rejected["recovery"], still_serving=initial)
    finally:
        stop.set()
        for t in workers:
            t.join()
        db.close()
        for lane, results in samples.items():
            output(probe=lane, successes=len(results),
                   max_ms=round(1000 * max((end - start for start, end, _ in results), default=0), 1))
        output(failures=Counter(errors))
    assert not errors and all(samples.values())
    output(recovery="verified")


if __name__ == "__main__":
    if not __debug__ or os.environ.get("LOOM_DISPOSABLE_TEST") != "1":
        raise RuntimeError("requires LOOM_DISPOSABLE_TEST=1 on a disposable trial")
    if sys.argv[0] == "-c":
        verify()
    else:
        exercise(sys.argv[1])
