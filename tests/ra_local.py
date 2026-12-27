"""Local, disposable RA + OIS + OIC exercise for the DevOps OIApp.

Run from the DevOps checkout. Requires LOOM_TEST_BIN (Remote Agent),
LOOM_OI_BIN (folder with oic and ois), LOOM_CODE_MODE_APP (manifest),
LOOM_MINIREDIS (a loopback, stdin-supervised miniredis launcher as used by
RA's environment_targets_e2e.py). Use only an isolated manager's grant.

serve --root <empty-dir> --grant-file <local-grant> --port <manager-port>
      [--paid] [--max-rounds N]   Only --paid enables Flash. Default limit 16.
ask   --root <same-dir> --label <id> --message <text>
read  --root <same-dir> --label <id> --run <run-id>
stop  --root <same-dir>

The web UI gets its own blank Session. ask creates a separate standard
Agent and empty Session for every trial. Never pre-fill a prompt or send
model fixtures to the paid provider. Keep access.json outside the repo.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from urllib.error import URLError, HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from providers.oic import instance_ref
from sdk.contract import compact


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def save(path, obj):
    temp = path.with_suffix(".partial")
    with os.fdopen(os.open(temp, os.O_EXCL | os.O_CREAT | os.O_WRONLY, 0o600), "w", encoding="utf8") as f:
        f.write(compact(obj))
    temp.replace(path)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


def request(origin, route, token=None, data=None, method=None):
    if not re.fullmatch(r"http://127\.0\.0\.1:\d+", origin):
        raise ValueError("local only")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = Request(origin + route, data=compact(data).encode() if data is not None else None,
                  headers=headers, method=method)
    with build_opener(NoRedirect(), ProxyHandler({})).open(req, timeout=15) as res:
        return json.loads(res.read() or "{}")


def poll(fn, what):
    until = time.monotonic() + 30
    while time.monotonic() < until:
        try:
            item = fn()
            if item:
                return item
        except URLError as exc:
            if isinstance(exc, HTTPError):
                exc.close()
        time.sleep(0.15)
    raise TimeoutError(what)


class Probe(BaseHTTPRequestHandler):
    """Offline plumbing check. Never started for an actual trial."""
    code = "return tools.call('loom_devops_options', {})"

    def log_message(self, *_):
        pass

    def message(self, req):
        last = req["messages"][-1]
        msg = {"role": "assistant", "content": "probe complete"}
        if last["role"] == "user":
            tool, args = "search_tools", {"query": "loom-devops"}
        elif last["role"] == "tool" and sum(x["role"] == "tool" for x in req["messages"]) == 1:
            tool, args = "code_exec", {"code": self.code}
        else:
            tool = None
        if tool:
            msg = dict(role="assistant", tool_calls=[
                dict(id=secrets.token_hex(4), type="function",
                     function=dict(name=tool, arguments=compact(args)))])
        return msg

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        msg = self.message(req)
        finish = "tool_calls" if "tool_calls" in msg else "stop"
        payload = compact(dict(choices=[dict(message=msg, finish_reason=finish)])).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def shutdown(proc):
    if proc.poll() is None:
        proc.terminate()
        proc.wait(timeout=15)


def start(stack, root, tag, cmd, env):
    log = stack.enter_context((root / (tag + ".log")).open("ab"))
    proc = subprocess.Popen(cmd, cwd=root, env=env, stdout=log, stderr=log)
    stack.callback(shutdown, proc)
    if tag in ("oic", "ois"):
        def stop():
            if proc.poll() is None:
                try:
                    subprocess.run([*cmd[:-2], "stop"], cwd=root, env=env, timeout=10,
                                   capture_output=True, check=True)
                    proc.wait(timeout=10)
                except (OSError, subprocess.SubprocessError):
                    shutdown(proc)
        stack.callback(stop)
    return proc


def redis(stack, root, env):
    proc = subprocess.Popen([os.environ["LOOM_MINIREDIS"]], cwd=root, env=env,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    def stop():
        proc.stdin.close()
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            shutdown(proc)
        proc.stdout.close()
    stack.callback(stop)
    addr = proc.stdout.readline().strip()
    if not re.fullmatch(r"redis://127\.0\.0\.1:\d+", addr):
        raise RuntimeError("miniredis failed to start on loopback")
    return addr


def bootstrap(stack, root, cfg, *, actions=None, devops_config=None, install=False,
              probe_handler=Probe, after_publish=None):
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "PATH", "WINDIR", "HOME", "USERPROFILE", "TEMP", "TMP", "SYSTEMROOT",
        "APPDATA", "LOCALAPPDATA", "TMPDIR", "PYTHONUTF8", "PYTHONDONTWRITEBYTECODE"}}
    realm = "lab-" + secrets.token_hex(8)
    shared = dict(TEST_REDIS=redis(stack, root, env), TEST_USER=secrets.token_hex(32),
                  TEST_LINK=secrets.token_hex(32))
    device = {"TEST_CHANNEL": secrets.token_hex(32)}
    origin = f"http://127.0.0.1:{port()}"
    app = root / "app"
    shutil.copytree(REPO / "app", app, ignore=shutil.ignore_patterns("__pycache__"))
    manifest = app / "app.yaml"
    doc = json.loads(manifest.read_text("utf8"))
    doc["runtime"]["command"][0] = sys.executable
    save(manifest, doc)
    if actions is None:
        actions = list(doc["actions"])
    ref = instance_ref("lab", "lab", "loom-devops", "loom-devops" if install else "")
    grants = [dict(channel="lab", app=code, actions=names, access=dict(credential_env="TEST_USER"))
              for code, names in [("loom-devops", actions), ("code-mode", ["execute"])]]
    server = dict(
        version=1, state_dir="./ois",
        server=dict(listen=origin.split("//")[1], public_url=origin, data_file="./ois/state.json"),
        admin=dict(token_env="TEST_ADMIN"),
        channels=dict(lab=dict(expected_host_id="lab", credential_env="TEST_CHANNEL",
                               delegate_actions=["code-mode.execute"])),
        core=dict(realm=realm, endpoint="ois", redis_url_env="TEST_REDIS",
                  peers=dict(ra=dict(key_env="TEST_LINK", consumer_token_env="TEST_USER"))),
        instance_grants=grants,
    )
    client = dict(
        version=1, state_dir="./oic", host=dict(id="lab", name="Lab"), channel=dict(id="lab"),
        ois=dict(url=origin, credential_env="TEST_CHANNEL"),
        app_config={"code-mode": dict(state_dir=str(root / "programs"))})
    suffix = ".exe" if os.name == "nt" else ""
    def launch(tag, obj, settings):
        conf = root / (tag + ".yaml")
        save(conf, obj)
        cmd = [Path(os.environ["LOOM_OI_BIN"]) / (tag + suffix), "--config", conf]
        start(stack, root, tag, [*cmd, "start", "--foreground"], settings)
        return cmd
    ois_admin = secrets.token_hex(32)
    launch("ois", server, dict(env, **device, **shared, TEST_ADMIN=ois_admin))
    instance = poll(lambda: request(origin, "/.well-known/loom-oi"), "OIS startup")["instance_id"]
    if not install:
        if devops_config is None:
            devops_config = dict(port=cfg.port, allowed_callers=[dict(
                instance_ref=ref, identity=f"consumer:{ref}:TEST_USER",
                actions=actions, grant_file=str(cfg.grant_file.resolve(strict=True)))])
        client["app_config"]["loom-devops"] = devops_config
    client["ois"]["instance_id"] = instance
    oicenv = dict(env, **device)
    cmd = launch("oic", client, oicenv)
    def ctl(*args):
        return subprocess.run([*cmd, *args], cwd=root, env=oicenv, capture_output=True, timeout=35)
    poll(lambda: (root / "oic/control.json").is_file() and ctl("status").returncode == 0, "OIC startup")
    mode = Path(os.environ["LOOM_CODE_MODE_APP"]).resolve(strict=True)
    setup = ("install", manifest, "--run") if install else ("load", manifest)
    for args in [("load", mode), setup]:
        result = ctl(*args)
        if result.returncode:
            raise RuntimeError(f"cannot {args[0]} {args[1].name} " + result.stderr.decode(errors="replace")[:360])

    def executor():
        rows = request(origin, "/api/v1/consumer/instances", shared["TEST_USER"])["instances"]
        by_app = {r["app"]: r["id"] for r in rows if r["ready"] and r["actions"]}
        if by_app.get("loom-devops") == ref:
            return by_app.get("code-mode")

    peer = dict(realm=realm, origin=origin, endpoint="ois", peer="ra", key_env="TEST_LINK",
                redis_url_env="TEST_REDIS", consumer_token_env="TEST_USER",
                executor=dict(instance_ref=poll(executor, "OI app registration"), action="execute",
                              expected_source=dict(channel="lab", app="code-mode", action="execute")))
    if after_publish:
        after_publish(origin, ois_admin, ref)
    auth = secrets.token_hex(24)
    bind = f"127.0.0.1:{port()}"
    settings = dict(env, **shared, LOOM_BIND=bind, LOOM_HOME=str(root / "home"),
                    LOOM_NAMESPACE=realm, LOOM_OI_LOCAL_URL=origin, LOOM_OI_LOCAL_OWNER="test",
                    LOOM_OI_LOCAL_INSTANCE_ID=instance, LOOM_OI_LOCAL_WORKSPACE_TOKEN=shared["TEST_USER"],
                    LOOM_OI_PEERS=compact({instance:peer}),
                    LOOM_MAX_ROUNDS=str(getattr(cfg, "max_rounds", 16)), LOOM_WORKERS="3",
                    LOOM_AUTH_JSON=compact({auth:dict(owner="test", admin=True)}))
    if cfg.paid:
        settings["DEEPSEEK_API_KEY"] = os.environ["DEEPSEEK_API_KEY"]
        model = "deepseek-flash"
    else:
        model = "offline"
        probe = ThreadingHTTPServer(("127.0.0.1", 0), probe_handler)
        stack.callback(probe.server_close)
        threading.Thread(target=probe.serve_forever, daemon=True).start()
        stack.callback(probe.shutdown)
        settings["LOOM_MODEL_ROUTES"] = compact({model:dict(
            base_url=f"http://127.0.0.1:{probe.server_port}", model=model)})
    proc = start(stack, root, "ra", [os.environ["LOOM_TEST_BIN"]], settings)
    url = "http://" + bind
    poll(lambda: request(url, "/health", auth).get("status") == "ok", "RA startup")
    access = dict(url=url, token=auth, model=model, instance_ref=ref, actions=actions,
                  ois_instance_id=instance)
    return proc, access

def api(access, path, data=None, method=None):
    return request(access["url"], "/api/" + path, access["token"], data, method)


def new_session(access):
    agent = "test-" + secrets.token_hex(5)
    path = "agents/" + agent
    api(access, "agents", dict(id=agent, template="standard", name=agent, model=access["model"]))
    def ready():
        rows = api(access, path + "/capabilities?all=true")
        return next((r for r in rows if r["instance_ref"] == access["instance_ref"] and r["ready"]
                     and {a["name"] for a in r["actions"]} == set(access["actions"])), None)
    row = poll(ready, "RA OI catalog")
    selection = [dict(ref=row["ref"])]
    api(access, path, dict(allowed_selection=selection, default_selection=selection), "PATCH")
    sid = api(access, "sessions", dict(agent_id=agent))["id"]
    tools = api(access, path + "/tools/preview", dict(session_id=sid))
    external = [t for t in tools if t["source"] == "oi"]
    if len(external) != len(access["actions"]) or any(
            t["binding"]["instance_ref"] != access["instance_ref"] for t in external):
        raise RuntimeError("Session must select exactly the DevOps OIApp")
    return dict(agent_id=agent, session_id=sid)


def serve(root, cfg):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if any(root.iterdir()) or root == REPO or REPO in root.parents:
        raise ValueError("use a clean temporary directory outside this repository")
    if cfg.paid and not os.environ.get("DEEPSEEK_API_KEY"):
        raise ValueError("DEEPSEEK_API_KEY required for --paid")
    with ExitStack() as stack:
        proc, access = bootstrap(stack, root, cfg)
        access.update(new_session(access))
        save(root / "access.json", access)
        stack.callback((root / "access.json").unlink, missing_ok=True)
        print("Ready", access["url"] + "/webui/", access["model"], access["agent_id"], flush=True)
        start = time.monotonic()
        while not (root / "stop").exists() and time.monotonic() - start < cfg.lifetime:
            if proc.poll() is not None:
                raise RuntimeError("RA exited")
            time.sleep(0.3)


def collect(root, cfg, access=None):
    if access is None:
        access = json.loads((root / "access.json").read_text("utf8"))
    folder = root / "runs"
    folder.mkdir(exist_ok=True)
    path = folder / (cfg.label + ".json")
    if path.exists() and cfg.action == "ask":
        raise ValueError("label already used")
    begin = time.monotonic()
    if cfg.action == "ask":
        trial = new_session(access)
        sid = trial["session_id"]
        event = api(access, "events", dict(content=cfg.message))
        rid = api(access, f"events/{event['id']}/deliveries",
                  dict(target=dict(session_id=sid), action="start_run"))["run_id"]
        trial.update(run_id=rid, message=cfg.message)
        save(path, trial)
    else:
        rid = cfg.run
        trial = dict(run_id=rid)
    print("Run", rid, flush=True)
    route = "runs/" + rid
    while True:
        run = api(access, route)
        if run["status"] in {"completed", "cancelled", "failed", "waiting", "expired"}:
            break
        if time.monotonic() - begin > cfg.timeout:
            break
        time.sleep(0.4)
    models = api(access, route + "/model-calls")
    calls = api(access, route + "/tool-calls")
    if any(m.get("provider_model") not in (None, access["model"]) for m in models):
        raise RuntimeError("unexpected model")
    if run["owner"] != "test" or run["id"] != rid or (
            cfg.action == "ask" and any(run[k]!=trial[k] for k in ("agent_id", "session_id"))):
        raise RuntimeError("unexpected Run")
    trial.update(
        model=access["model"], agent_id=run["agent_id"], session_id=run["session_id"],
        status=run["status"], error=run.get("error"), output=run.get("output"),
        models=[{k:m.get(k) for k in ("status","provider_model","usage","error","created_at","finished_at")} for m in models],
        calls=[dict(source=(c.get("binding") or {}).get("source"), **{
            k:c.get(k) for k in ("id","parent_id","tool_id","arguments","status","error","result","target")}) for c in calls],
        elapsed=round(time.monotonic()-begin, 3))
    save(path, trial)
    print(trial["status"], len(models), "model calls", trial["elapsed"], "seconds",
          [((c["source"] or {}).get("action") or c["tool_id"], c["status"]) for c in trial["calls"]], flush=True)
    return trial


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("serve", "ask", "read", "stop"):
        p = actions.add_parser(action)
        p.add_argument("--root", type=Path, required=True)
        if action == "serve":
            p.add_argument("--grant-file", type=Path, required=True)
            p.add_argument("--port", type=int, required=True)
            p.add_argument("--lifetime", type=int, default=3600)
            p.add_argument("--paid", action="store_true")
            p.add_argument("--max-rounds", type=int, default=16,
                           help="Model-call budget per run, including multi-application rollouts")
        if action in ("ask", "read"):
            p.add_argument("--label", required=True)
            p.add_argument("--timeout", type=int, default=240)
            p.add_argument("--message" if action == "ask" else "--run", required=True)
    cfg = parser.parse_args()
    root = cfg.root.resolve()
    if cfg.action == "serve":
        if cfg.max_rounds < 1:
            parser.error("--max-rounds must be positive")
        serve(root, cfg)
    elif cfg.action == "stop":
        if not (root / "access.json").is_file():
            raise ValueError("no active RA")
        (root / "stop").touch()
    else:
        if not re.fullmatch(r"[-\w]+", cfg.label) or (
                cfg.action == "read" and not re.fullmatch(r"[-\w]+", cfg.run)):
            raise ValueError("invalid run or label")
        collect(root, cfg)


if __name__ == "__main__":
    main()
