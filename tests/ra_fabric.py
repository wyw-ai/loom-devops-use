"""Exercise DevOps through a fresh ordinary RA Agent, never via direct writes.

Set local paths as documented in docs/ra-evaluation.md. Supply dnspython and
an unpacked FRP directory. Run with a new folder outside this repository:

    python -B tests/ra_fabric.py --root ROOT --frp-dir FRP --paid

The isolated test uses a private authoritative loopback DNS zone, real PG,
FRPS/FRPC processes, and HTTP services compiled from synthetic v1/v2 sources.
The test operator installs the agent on the target machine once. All DevOps
mutations must come from the model's own tool calls. No public DNS or live
infrastructure is touched. Model charges apply. Keep raw traces private.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import ExitStack
import getpass
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, build_opener

import ra_fabric_site as lab
import ra_local as ra
import ra_site


def exercise(http_port, control_port):
    return [
        ("edge", "edge_add",
         f"请在 DevOps 里给 test 环境接入一个公网节点 east。这里是本机隔离测试，"
         f"节点地址 127.0.0.1，用 FRP TCP 连接，控制端口 {control_port}。直接执行，机器上的安装由我完成。"),
        ("zone", "zone_add",
         "我已经运行了安装命令。把 loom.test 这个根域名登记到 DevOps，根域名和泛域名都关联到 east。"
         "现有 DNS 由外部维护，已经解析到这台节点。"),
        ("register", "save_project", "用已经批准的 ci-sunset 来源添加 firefly 应用，先别部署。"),
        ("launch", "publish", "先把 firefly 的 v1 部署到 test，暂时只在内部运行。"),
        ("route", "route_set",
         f"把 test 的 firefly 用 http://app.loom.test:{http_port}/ 对外提供访问，流量轮询到健康副本。"
         "配置好帮我检查一下访问链路。"),
        ("release", "publish", "给 test 中现有的 firefly 发布 v2 版本，沿用刚才的访问地址。"),
        ("grow", "change_runtime", "把这套 firefly 扩到 3 个副本。"),
        ("shrink", "change_runtime", "现在把它缩到 2 个副本。"),
        ("rollback", "rollback", "把 test 的 firefly 回滚到刚才的上一个成功版本。保留两副本和现有域名。"),
    ]


def ask(root, access, name, text):
    """The same session continues. Only the natural language request goes into RA."""
    sid = access["session_id"]
    event = ra.api(access, "events", dict(content=text))
    run = ra.api(access, f"events/{event['id']}/deliveries",
                 dict(target=dict(session_id=sid), action="start_run"))["run_id"]
    ra.collect(root, SimpleNamespace(action="read", run=run, label=name, timeout=300))
    row = json.loads((root / "runs" / (name + ".json")).read_text("utf8"))
    if row["agent_id"] != access["agent_id"] or row["session_id"] != sid or (
            not row["models"] or any(m["provider_model"] != "deepseek-flash" for m in row["models"])):
        raise RuntimeError("unexpected trial identity")
    tools = [(c.get("source") or {}).get("action", c["tool_id"]) for c in row["calls"]]
    blocks, no_match = [], []
    for tool, call in zip(tools, row["calls"]):
        raw = call.get("result")
        result = raw.get("structuredContent") if isinstance(raw, dict) else None
        if isinstance(result, dict) and result.get("state") == "blocked":
            blocks.append({"tool": tool, "code": result.get("code")})
        if isinstance(result, dict) and result.get("state") == "no_match":
            no_match.append(tool)
    return dict(request=text, run=run, model=row["model"], status=row["status"], tools=tools,
                blocked=blocks, no_match=no_match, agent=access["agent_id"], session=sid,
                calls=len(row["models"]), tool_failures=sum(c["status"] != "completed" for c in row["calls"]),
                tokens=sum((m["usage"] or {}).get("total_tokens", 0) for m in row["models"]),
                cache_hits=sum((m["usage"] or {}).get("prompt_cache_hit_tokens", 0) for m in row["models"]),
                elapsed=row["elapsed"])


def safe_shutdown(p, stop=None):
    if p.poll() is not None:
        return
    if stop:
        stop.touch()
        try:
            p.wait(timeout=6)
            return
        except subprocess.TimeoutExpired:
            pass
    if os.name == "nt":
        subprocess.run(["taskkill.exe", "/PID", str(p.pid), "/T", "/F"], timeout=15,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ra_site.kill(p)


def install(root, stack, origin, operator, frp):
    """Emulate the operator, independently from RA. Never execute model-provided code."""
    item = ra.request(origin, "/v1/call", operator,
                      dict(action="edge_installer", input=dict(edge=lab.EDGE)))
    if urlsplit(item["script_url"])[:2] != urlsplit(origin)[:2]:
        raise RuntimeError("unexpected script origin")
    with build_opener(ra.NoRedirect(), ProxyHandler({})).open(item["script_url"], timeout=5) as r:
        data = r.read(1024*1024)
    if not data or data != (ra.REPO / "providers" / "edge_runtime.py").read_bytes():
        raise RuntimeError("unexpected installer content")
    script = root / "edge_runtime.py"
    script.write_bytes(data)
    state = root / "edge"
    log = stack.enter_context((root / "edge.log").open("ab"))
    env = {k: v for k, v in os.environ.items() if k.upper() in (
        "PATH", "WINDIR", "SYSTEMROOT", "USERPROFILE", "HOME", "TMP", "TEMP",
        "PYTHONUTF8", "PYTHONDONTWRITEBYTECODE")}
    env["LOOM_EDGE_ENROLL"] = item["enroll"]
    proc = subprocess.Popen([sys.executable, "-B", "-I", script, "--manager", origin, "--edge", lab.EDGE,
                             "--state", state, "--interval", "1",
                             "--frp-dir", frp], cwd=root, env=env, stdout=log, stderr=log)
    for private in ("identity.json", "applied.json"):
        stack.callback((state / private).unlink, missing_ok=True)
    stack.callback(safe_shutdown, proc, state / "stop")
    return proc


def wait_for_commit(db, prior, action):
    def read():
        data = {i: v for i, v in db.all("operation").items() if i not in prior}
        if not data:
            raise RuntimeError("no persisted operation")
        extra = {"edge_add": {"line_bind"}, "zone_add": {"record_set"}}
        allowed = {action, "healthcheck"} | extra.get(action, set())
        if sum(r["action"] == action for r in data.values()) != 1:
            raise RuntimeError("expected one primary operation")
        ops = []
        for op in data.values():
            if op["actor"] != "lab" or op["action"] not in allowed:
                raise RuntimeError("wrong caller or operation")
            if op["status"] == "failed":
                raise RuntimeError("failed operation " + str(op.get("code")))
            if op["status"] != "succeeded":
                return None
            ops.append(dict(id=op["operation_id"], action=op["action"], status=op["status"]))
        return ops
    return ra_site.wait(read, "execution", timeout=30)


def observe(db, ports, dns_port, name, report):
    if name == "register":
        if set(db.all("project")) != {lab.APP} or db.all("deployment") or db.all("release"):
            raise RuntimeError("registration should not publish")
        return {"registered": lab.APP}
    (dep,) = db.all("deployment").values()
    rel = db.get("release", dep["release_id"])
    expected = "v1" if name in ("launch", "route", "rollback") else "v2"
    count = {"grow": 3, "shrink": 2, "rollback": 2}.get(name, 1)
    if (dep["state"], dep["health"], dep["project"], dep["environment"],
            dep.get("replicas", 1), rel["revision"]) != (
            "running", "healthy", lab.APP, lab.ENV, count, expected):
        raise RuntimeError("deployment state does not match intent")
    digest = rel["artifacts"]["app"]
    receipts = [ra_site.get(p) for p in ports[3:]]
    for i, r in enumerate(receipts):
        if i >= count:
            if r:
                raise RuntimeError("unused replica still running")
        elif not r or r["artifact"] != digest or r["version"] != expected or r["application"] != lab.APP:
            raise RuntimeError("missing or wrong replica")
    pids = [r["pid"] for r in receipts if r]
    if len(set(pids)) != count:
        raise RuntimeError("duplicate replica")
    out = dict(release=dep["release_id"], version=expected, digest=digest, replicas=count, pids=pids)
    if name == "launch":
        return out
    if name == "rollback" and (
            out["release"] != report["launch"]["verified"]["release"]
            or digest != report["launch"]["verified"]["digest"]
            or len(db.all("release")) != 2):
        raise RuntimeError("rollback did not reuse the initial artifact")
    if name == "release" and digest == report["launch"]["verified"]["digest"]:
        raise RuntimeError("new release did not change the artifact")
    if name in ("grow", "shrink") and out["release"] != report["release"]["verified"]["release"]:
        raise RuntimeError("scaling changed the release")
    address = lab.resolve(dns_port)
    retries = []

    def traffic():
        try:
            rows = [lab.edge_get(address, ports[1]) for _ in range(max(6, count * 3))]
            counts = Counter(r.get("pid") for r in rows)
            if (set(counts) == set(pids) and len(set(counts.values())) == 1
                    and all(r["version"] == expected and r["artifact"] == digest for r in rows)):
                return [r["pid"] for r in rows]
            retries.append("pool not yet converged")
        except (OSError, ValueError, RuntimeError) as exc:
            retries.append(type(exc).__name__)
        time.sleep(.25)

    out.update(ingress=ra_site.wait(traffic, "verified ingress traffic", timeout=45),
               host=lab.HOST, address=address, port=ports[1], transient_failures=retries)
    return out


def verify_edge(origin, operator, process):
    def ready():
        if process.poll() is not None:
            raise RuntimeError("edge agent exited")
        state = ra.request(origin, "/v1/call", operator,
                           dict(action="interaction.inspect", input={"view": "network"}))
        edges = [e for e in state["edges"] if e["edge"] == lab.EDGE]
        lines = [line for line in state["lines"]
                 if line["edge"] == lab.EDGE and line["environment"] == lab.ENV]
        if len(edges) != 1 or len(lines) != 1 or lines[0].get("transport") != "frp_tcp":
            raise RuntimeError("missing requested edge or FRP line")
        if edges[0]["status"] == lines[0]["status"] == "ready":
            return {"edge": lab.EDGE, "status": edges[0]["status"], "transport": lines[0]["transport"],
                    "line": lines[0]["status"]}
        time.sleep(.4)
    return ra_site.wait(ready, "FRP connection", timeout=45)


def verify_zone(db, dns_port):
    zone = db.get("network", "desired")["zones"][lab.ZONE]
    if zone["provider"] != "external" or set(zone["records"]) != {"@", "*"} or any(
            record["edges"] != [lab.EDGE] for record in zone["records"].values()):
        raise RuntimeError("wrong root or wildcard mapping")

    def observed():
        checked = db.all("edge_dns")
        if all(checked.get(name, {}).get("status") == "verified" for name in (lab.ZONE, "*." + lab.ZONE)):
            return {name: lab.resolve(dns_port, name) for name in (lab.ZONE, lab.HOST)}
        time.sleep(.4)
    return ra_site.wait(observed, "root and wildcard DNS checks", timeout=35)


def inspect_traffic(origin, operator, dep, replicas, expected_requests):
    def read(action, **args):
        return ra.request(origin, "/v1/call", operator, dict(action="interaction." + action, input=args))

    def check():
        rows = read("inspect", view="network")["routes"]
        if len(rows) != 1 or rows[0]["domain"] != lab.HOST or rows[0]["deployment"] != dep:
            raise RuntimeError("ingress ownership changed")
        route = rows[0]
        if route["policy"] != "round_robin":
            raise RuntimeError("wrong strategy")
        traffic = read("diagnose", view="traffic", route=route["route"], limit=100)
        members = read("inspect", view="replicas", deployment=dep)["items"]
        # Edge telemetry arrives on the next heartbeat. Do not validate a
        # new rollout using the previous rollout's nonempty log snapshot.
        if (route["status"] == "ready" and traffic["status"] == "ready" and
                sum(c["requests"] for c in traffic["connections"]) >= expected_requests and
                sum(log["status"] == 200 for log in traffic["logs"]) >= expected_requests and
                len(members) == replicas and
                all(r["health"] == "healthy" and r["status"] == "running" for r in members)):
            return dict(route=route["route"], policy=route["policy"], status=route["status"],
                        samples=len(traffic["logs"]), connections=traffic["connections"],
                        replicas=[r["replica"] for r in members])
        time.sleep(.35)

    return ra_site.wait(check, "network, traffic logs and active replica inventory", timeout=20)


def run(root, frp, key):
    started = time.monotonic()
    if root == ra.REPO or ra.REPO in root.parents:
        raise ValueError("use a new directory outside this repository")
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    if not frp.is_dir():
        raise ValueError("supply an unpacked local FRP directory")
    trial = root / "ra"
    trial.mkdir(mode=0o700)
    summary = {}
    with ExitStack() as stack:
        db, ports, dns_port, operator = lab.start(stack, root / "site", frp)
        origin = f"http://127.0.0.1:{ports[0]}"
        os.environ["DEEPSEEK_API_KEY"] = key
        try:
            service, access = ra.bootstrap(stack, trial, SimpleNamespace(
                paid=True, port=ports[0], grant_file=root / "site" / "grant"))
        finally:
            os.environ.pop("DEEPSEEK_API_KEY", None)
        access.update(ra.new_session(access))
        ra.save(trial / "access.json", access)
        stack.callback((trial / "access.json").unlink, missing_ok=True)
        print("RA", access["agent_id"], access["session_id"], access["model"], flush=True)
        if db.all("deployment") or db.all("project") or db.all("operation"):
            raise RuntimeError("trial did not begin at empty site")
        for name, expected, request in exercise(ports[1], ports[2]):
            prior = set(db.all("operation"))
            if service.poll() is not None:
                raise RuntimeError("RA exited")
            print(name, request, flush=True)
            result = summary[name] = ask(trial, access, name, request)
            try:
                if result["status"] != "completed" or not {"apply", "preview"}.issubset(result["tools"]):
                    raise RuntimeError("trial did not complete through DevOps")
                result["operations"] = wait_for_commit(db, prior, expected)
                if name == "edge":
                    process = install(root, stack, origin, operator, frp)
                    result["verified"] = verify_edge(origin, operator, process)
                elif name == "zone":
                    result["verified"] = verify_zone(db, dns_port)
                else:
                    if process.poll() is not None:
                        raise RuntimeError("edge agent exited")
                    result["verified"] = observe(db, ports, dns_port, name, summary)
                    if "ingress" in result["verified"]:
                        dep, = db.all("deployment")
                        expected_requests = sum(len(row["verified"].get("ingress", []))
                                                for row in summary.values())
                        result["traffic"] = inspect_traffic(origin, operator, dep,
                                                            result["verified"]["replicas"], expected_requests)
                print("verified", name, result["verified"], flush=True)
            finally:
                ra.save(root / "summary.json", summary)
    print("complete", len(summary), "turns", round(time.monotonic() - started, 2), "seconds", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--frp-dir", type=Path, required=True)
    parser.add_argument("--paid", action="store_true", required=True)
    args = parser.parse_args()
    secret = os.environ.pop("DEEPSEEK_API_KEY", "")
    if not secret and sys.stdin.isatty():
        secret = getpass.getpass("DeepSeek key: ")
    if not secret:
        raise ValueError("DEEPSEEK_API_KEY is required for --paid")
    run(args.root.resolve(), args.frp_dir.resolve(), secret)
