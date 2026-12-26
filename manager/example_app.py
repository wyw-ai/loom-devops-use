"""Optional local example. Only the manager serves HTTP. Sources are data, never code."""
from contextlib import contextmanager
from hashlib import sha256
from html import escape
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
from threading import Thread

_VERSIONS = {"v1": "第一份应用已上线", "v2": "版本更新成功"}


def _write(path, content):
    tmp = NamedTemporaryFile(dir=path.parent, delete=False)
    staged = Path(tmp.name)
    try:
        with tmp:
            tmp.write(content)
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def example(home: Path, *, ingress=False):
    """Install two offline snapshots during initialization. Never launch on registration."""
    from sdk.contract import compact, require
    from sdk.manifest import snapshot

    root = home.resolve() / "hello"
    revisions = {}
    for version, message in _VERSIONS.items():
        source = root / "sources" / version
        folder = source / "deploy"
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        doc = dict(version=1, project="hello", artifacts=dict(
            page=dict(kind="binary", source="project", build="content.json")),
            units=dict(web=dict(provider="native", artifact="page")),
            maintenance=dict(on_failure="rollback"))
        if ingress:
            doc["endpoints"] = dict(web=dict(unit="web", protocol="http", port=8080,
                                             health="/health", default=True))
        files = {"deployment.yaml": doc, "content.json": dict(version=version, message=message)}
        for name, body in files.items():
            path = folder / name
            data = compact(body).encode("utf-8")
            if path.exists():
                require(path.read_bytes() == data, "example_source_changed")
            else:
                _write(path, data)
        revisions[version] = dict(path=str(source), digest=snapshot(source))
    (root / "artifacts").mkdir(exist_ok=True, mode=0o700)
    argv = [sys.executable, "-I", "-B", str(Path(__file__).resolve()), str(root)]
    source = dict(project="hello", current="v1", revisions=revisions, builder=dict(argv=argv))
    slot = dict(project="hello", units=dict(web=dict(provider="native", argv=argv)))
    return {"hello-example": source}, {"web": slot}


def _artifact(root, ref):
    if not re.fullmatch(r"[0-9a-f]{64}", ref):
        raise ValueError("invalid_artifact")
    raw = (root / "artifacts" / ref).read_bytes()
    if sha256(raw).hexdigest() != ref:
        raise ValueError("artifact_changed")
    content = json.loads(raw)
    if not isinstance(content, dict) or not all(
        isinstance(content.get(key), str) for key in ("message", "version")
    ):
        raise ValueError("invalid_artifact")
    return content


class _Page(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path not in ("/", "/health"):
            self.send_error(404)
            return
        try:
            root = self.server.root
            ref = (root / "active").read_text("ascii")
            content = _artifact(root, ref)
        except (ValueError, OSError):
            self.send_error(503, "Example offline")
            return
        version = content["version"]
        if self.path == "/health":
            media = "application/json"
            body = json.dumps(dict(status="ok", application="hello", version=version, artifact=ref))
        else:
            media = "text/html"
            body = f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Hello · Loom DevOps</title><style>
body{{margin:0;min-height:100vh;display:grid;place-items:center;font:16px system-ui;
background:#f7f8fd;color:#242344}}
main{{max-width:32rem;margin:1rem;padding:clamp(1.5rem,6vw,4rem);border-radius:1.5rem;
background:white;border:1px solid #e6e6f2;box-shadow:0 1rem 3rem #3026960a}}
strong,a{{color:#5848de}}h1{{font-size:clamp(1.5rem,5vw,2.4rem)}}p{{color:#656581;margin-bottom:2rem}}
</style><main><strong>Loom DevOps</strong><h1>{escape(content['message'])}</h1>
<p>local / web &nbsp; · &nbsp; hello &nbsp; {escape(version)}</p>
<a href="/health">查看健康检查和制品摘要 →</a></main></html>"""
        data = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", media + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'")
        self.end_headers()
        self.wfile.write(data)


@contextmanager
def started(home: Path, port=0):
    """On network-enabled sites the approved backend must survive a restart."""
    root = home.resolve() / "hello"
    if not (root / "artifacts").is_dir():
        yield None
        return
    with ThreadingHTTPServer(("127.0.0.1", port), _Page) as server:
        server.root = root
        thread = Thread(target=server.serve_forever, args=(.1,), daemon=True)
        thread.start()
        try:
            _write(root / "port", str(server.server_port).encode("ascii"))
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()
            (root / "port").unlink(missing_ok=True)


def _adapter(root, task):
    """Trusted native builder/runner. Only fixed revisions and verified artifacts are used."""
    action = task["action"]
    if action == "build":
        version = task["revision"]
        if version not in _VERSIONS or task["artifact"] != "page":
            return False
        raw = (root / "sources" / version / "deploy" / "content.json").read_bytes()
        content = json.loads(raw)
        if content != dict(version=version, message=_VERSIONS[version]):
            return False
        ref = sha256(raw).hexdigest()
        _write(root / "artifacts" / ref, raw)
        return dict(ok=True, digest=ref)
    if task.get("unit") != "web" or action not in ("apply", "start", "restart", "probe", "stop", "undeploy"):
        return False
    port = int((root / "port").read_text("ascii"))
    active = root / "active"
    if action in ("stop", "undeploy"):
        active.unlink(missing_ok=True)
        return dict(ok=True)
    ref = task["artifact"]
    _artifact(root, ref)
    if action != "probe":
        _write(active, ref.encode("ascii"))
    conn = HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request("GET", "/health")
        response = conn.getresponse()
        return dict(ok=response.status == 200 and json.load(response)["artifact"] == ref)
    finally:
        conn.close()


if __name__ == "__main__":
    result = _adapter(Path(sys.argv[1]), json.load(sys.stdin))
    print(json.dumps(result or dict(ok=False)))
