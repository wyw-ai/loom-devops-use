"""Run only against a fresh, disposable compose project. See docs/self-host.md."""
from collections import Counter
from contextlib import closing
import hashlib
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


def test():
    assert os.environ.get("LOOM_DISPOSABLE_TEST") == "1" and __debug__
    root = Path("/opt/loom")
    state = Path("/state")
    auth = {"Authorization": "Bearer " + (state / "oi.token").read_text("ascii")}
    base = (root / "dist/manager.zip").read_bytes()
    first = hashlib.sha256(base).hexdigest()
    assert (state / "active").read_text("ascii") == first
    assert len(json.loads((state / "site/site.json").read_text())["sources"]["devops"]["revisions"]) == 1
    checks = Counter()
    errors = []
    stop = threading.Event()

    def prepare(version, failed=False):
        buf = BytesIO()
        with ZipFile(BytesIO(base)) as original, ZipFile(buf, "w") as archive:
            for name in original.namelist():
                data = original.read(name)
                if name == "web/index.html":
                    data += b"\n<!-- test-visible-change -->\n"
                if name == "web/server.py" and failed:
                    data += b"\nraise RuntimeError('reject this disposable release')\n"
                archive.writestr(name, data)
        digest = hashlib.sha256(buf.getvalue()).hexdigest()
        proc = subprocess.run([sys.executable, "-I", "-B", "host/main.py", "stage", version, digest],
                              input=buf.getvalue(), capture_output=True, check=True)
        assert json.loads(proc.stdout)["state"] == "registered"
        return digest

    def send(method, path, data=None, headers=None):
        with closing(HTTPConnection("127.0.0.1", 8850, timeout=6)) as client:
            client.request(method, path, data, headers or {})
            response = client.getresponse()
            body = response.read()
            assert response.status == 200, (path, response.status)
            return body, response.getheader("Set-Cookie")

    def health():
        data = json.loads(send("GET", "/health")[0])
        assert data["status"] == "ok" and data["worker"] == "alive"
        return data["release"]

    def call(action, **args):
        return json.loads(send("POST", "/v1/call",
            json.dumps(dict(action="interaction." + action, input=args)),
            dict(auth, **{"Content-Type": "application/json"}))[0])

    assert health() == first
    headers = {"Origin": "http://127.0.0.1:8850", "X-Loom-Console": "1", "Content-Type": "application/json"}
    _, cookie = send("POST", "/v1/call", json.dumps(dict(action="browser_login", input=dict(remember=False))),
                     dict(headers, Authorization="Bearer " + (state / "console.token").read_text("ascii")))
    browser = dict(headers, Cookie=cookie.partition(";")[0])

    def traffic():
        while not stop.is_set():
            try:
                checks[health()[:12]] += 1
                assert any(r["application"] == "devops" for r in call("inspect")["items"] if "application" in r)
                checks["authenticated"] += 1
            except Exception as exc:
                errors.append(type(exc).__name__)
            stop.wait(.025)

    def change(intent, version=None, expected="succeeded"):
        before = health()
        rows = call("options", application="devops", environment="local", intent=intent)["items"]
        row, = [r for r in rows if version is None or version in r.get("revisions", [])]
        choice = dict(ref=row["ref"])
        if version:
            choice["revision"] = version
        preview = call("preview", **choice)
        assert preview["state"] == "ready" and preview["approval"] == "approved", preview.get("code")
        receipt = call("apply", plan_ref=preview["plan_ref"], confirm=True)
        key = receipt["operation_id"]
        start = time.monotonic()
        while True:
            result = call("get_operation", operation_id=key)
            if result["status"] not in ("queued", "running"):
                break
            assert time.monotonic() - start < 90
            time.sleep(.075)
        assert result["status"] == expected, (result["status"], result.get("code"))
        assert call("get_operation", operation_id=key)["status"] == expected
        data = json.loads(send("POST", "/v1/call", json.dumps(dict(action="browser_resume", input={})), browser)[0])
        assert data["authenticated"]
        print(json.dumps(dict(intent=intent, operation=key, before=before[:12], after=health()[:12],
                              status=expected, recovery=result.get("recovery"), seconds=round(time.monotonic()-start, 2))), flush=True)
        return result

    second = prepare("test-v2")
    worker = threading.Thread(target=traffic)
    worker.start()
    try:
        # An old connection is already pinned when we flip the routing pointer.
        with closing(HTTPConnection("127.0.0.1", 8850, timeout=15)) as client:
            slow = b'{"action":"interaction.inspect","input":{}}'
            client.putrequest("POST", "/v1/call")
            client.putheader("Authorization", auth["Authorization"])
            client.putheader("Content-Type", "application/json")
            client.putheader("Content-Length", str(len(slow)))
            client.endheaders(slow[:1])
            time.sleep(.2)
            change("update", "test-v2")
            assert health() == second and b"test-visible-change" in send("GET", "/")[0]
            time.sleep(3.25)
            client.send(slow[1:])
            reply = client.getresponse()
            assert reply.status == 200 and json.loads(reply.read())["items"]
            checks["old_request_drained"] += 1
        time.sleep(3)
        prepare("test-bad", failed=True)
        failed = change("update", "test-bad", expected="failed")
        assert failed["recovery"] == "restored" and health() == second
        change("rollback")
        assert health() == first and b"test-visible-change" not in send("GET", "/")[0]
        time.sleep(.25)
        assert call("inspect", deployment=failed["deployment"])["health"] == "healthy"
    finally:
        stop.set()
        worker.join()
        print(json.dumps({"checks": checks, "failures": Counter(errors)}), flush=True)
    assert not errors and checks[second[:12]] and checks[first[:12]]


if __name__ == "__main__":
    test()
