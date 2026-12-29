"""Networkless process isolation for Shell and read-only rendering toolchains.

Run as the entry point of the sandbox service with only the private bus and
project volumes attached. No source credentials, database or Docker socket.
The two workers have different users and never run as the service owner.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
from time import monotonic

BUS = Path("/bus")
PROJECT = Path("/project")
SHELL = "/opt/oi/bundle/apps/shell/runtime/oiapp-shell"
CLIENT, LAB, RENDER = 10001, 10002, 10003
MAX_RESULT = 24 * 1024 * 1024
MAX_REQUEST = 2 * 1024 * 1024
SCRIPTS = ("core/archify/bin/archify.mjs", "tools/render.mjs")


def render_command(request, work):
    """Map a renderer's three logical paths into a fresh private directory."""
    ref, argv = request["version"], request["argv"]
    if (not re.fullmatch("[a-f0-9]{64}", ref) or not isinstance(argv, list)
            or not 2 <= len(argv) <= 30 or argv[0] != "node"
            or not all(isinstance(arg, str) and len(arg) <= 4096 for arg in argv)
            or argv[1] not in ["/app/" + name for name in SCRIPTS]):
        raise ValueError("unsupported renderer")
    source = BUS / "renderers" / ref
    script = source / argv[1].removeprefix("/app/")
    if script.resolve(strict=True) != script or not script.is_file():
        raise ValueError("missing renderer")
    paths = {"/work": work, "/out": work / "out", "/work/input.json": work / "input.json"}
    env = dict(PATH=os.environ["PATH"], LANG="C.UTF-8", HOME=str(work), TMPDIR=str(work),
               ARCHIFY_CORE=str(source / "core/archify"))
    return ["node", script, *(paths.get(arg, arg) for arg in argv[2:])], env


def render():
    """Run without privileges. Only the declared, verified outputs cross back."""
    message = sys.stdin.buffer.read(MAX_REQUEST + 1)
    if len(message) > MAX_REQUEST:
        raise ValueError("renderer request too large")
    req = json.loads(message)
    with tempfile.TemporaryDirectory(prefix="render-") as name:
        work = Path(name)
        cmd, env = render_command(req, work)
        out = work / "out"
        out.mkdir(mode=0o700)
        if req.get("input") is not None:
            (work / "input.json").write_text(req["input"], encoding="utf8")
        run = subprocess.run(cmd, cwd=work, env=env, capture_output=True, stdin=subprocess.DEVNULL)
        if len(run.stdout) + len(run.stderr) > MAX_REQUEST:
            raise ValueError("renderer reply too large")
        files = {}
        if run.returncode == 0 and req["argv"][1] == "/app/tools/render.mjs":
            limit = MAX_RESULT
            for item in json.loads(run.stdout).get("files", {}).values():
                leaf = item["path"]
                p = out / leaf
                if (not re.fullmatch(r"[a-zA-Z0-9_.-]+\.(html|svg|png)", leaf)
                        or p.is_symlink() or not p.is_file() or p.stat().st_size > limit):
                    raise ValueError("unexpected file")
                data = p.read_bytes()
                if hashlib.sha256(data).hexdigest() != item["sha256"] or len(data) != item["sizeBytes"]:
                    raise ValueError("receipt mismatch")
                files[leaf] = base64.b64encode(data).decode("ascii")
                limit -= len(data)
        print(json.dumps(dict(status=run.returncode, stdout=run.stdout.decode("utf8"),
                              stderr=run.stderr.decode("utf8", "replace"), files=files)))


def execute(client, role, stop):
    worker = LAB if role == "shell" else RENDER
    command = [SHELL] if role == "shell" else [sys.executable, "-I", "-B", __file__, "render"]
    with client:
        proc = subprocess.Popen(
            command, env=dict(PATH=os.environ["PATH"], HOME="/tmp", TMPDIR="/tmp", LANG="C.UTF-8",
                              SHELL="/bin/bash"), cwd="/tmp",
            user=worker, group=worker, extra_groups=(), start_new_session=True,
            stdin=client, stdout=client, stderr=subprocess.DEVNULL)
        try:
            started = monotonic()
            while proc.poll() is None and not stop.wait(.25):
                if role == "render" and monotonic() - started >= 180:
                    break
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()


def serve():
    if set(os.listdir("/sys/class/net")) - {"lo"} or Path("/state/seed.json").exists():
        raise RuntimeError("The execution sandbox requires a private offline container")
    os.umask(0o077)
    if PROJECT.stat().st_uid == 0:
        PROJECT.chmod(0o700)
        os.chown(PROJECT, LAB, LAB)
    BUS.chmod(0o711)
    renderers = BUS / "renderers"
    renderers.mkdir(exist_ok=True)
    if renderers.is_symlink():
        raise RuntimeError("unexpected sandbox volume")
    if renderers.stat().st_uid == 0:
        renderers.chmod(0o750)
        os.chown(renderers, CLIENT, RENDER)
    if PROJECT.stat().st_uid != LAB or renderers.stat().st_uid != CLIENT:
        raise RuntimeError("incorrect sandbox owner")
    if not shutil.which("node") or not os.access(SHELL, os.X_OK):
        raise RuntimeError("missing process runtime")
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    with ExitStack() as stack:
        pool = stack.enter_context(ThreadPoolExecutor(max_workers=6))
        poll = stack.enter_context(selectors.DefaultSelector())
        active = set()
        for role in ("shell", "render"):
            path = BUS / (role + ".sock")
            path.unlink(missing_ok=True)
            server = stack.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
            server.bind(str(path))
            stack.callback(path.unlink, missing_ok=True)
            path.chmod(0o600)
            os.chown(path, CLIENT, CLIENT)
            server.listen(4)
            poll.register(server, selectors.EVENT_READ, role)
        try:
            while not stop.is_set():
                for key, _ in poll.select(.4):
                    client, _ = key.fileobj.accept()
                    active = {item for item in active if not item.done()}
                    if len(active) < 6:
                        active.add(pool.submit(execute, client, key.data, stop))
                    else:
                        client.close()
        finally:
            stop.set()


if __name__ == "__main__":
    render() if sys.argv[1:] == ["render"] else serve()
