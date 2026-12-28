"""Outbound host protocol. No remote shell, database URL or site grant on a runner."""
import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path
import re
from time import monotonic
from urllib import request, parse

from manager import fleet
from manager.state import Grant, now
from providers import edge_oi
from sdk.contract import Refusal, digest, fields, label, require

ROOT = Path(__file__).resolve().parents[1]


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise Refusal("denied")


def issuer(cfg):
    """Resolve exactly one local credential reference. Never copy it into the site or job."""
    if ("issuer_env" in cfg) == ("issuer_file" in cfg):
        return ""
    try:
        if "issuer_env" in cfg:
            value = os.getenv(cfg["issuer_env"], "")
        else:
            path = Path(cfg["issuer_file"])
            if not path.is_absolute() or not path.is_file():
                return ""
            with path.open("r", encoding="ascii") as stream:
                value = stream.read(8193)
            if len(value) > 8192:
                return ""
            value = value.removesuffix("\n")
        return value if re.fullmatch(r"[!-~]+", value) else ""
    except (OSError, TypeError, ValueError):
        return ""


def configured(cfg, *, discovery=False):
    try:
        for key in (("ois_url",) if discovery else ("url", "ois_url")):
            url = parse.urlsplit(cfg[key])
            if not (re.fullmatch(r"https?://[a-zA-Z0-9.:\[\]-]+(?:/[\w./-]*)?", cfg[key])
                    and url.hostname and (url.scheme == "https" or url.hostname in ("127.0.0.1", "::1"))):
                return False
        if not cfg["instance_id"] or not issuer(cfg):
            return False
        return discovery or bool(cfg["oic"] and all(Path(p).is_absolute() and Path(p).is_file()
                                                     for p in cfg["oic"].values()))
    except (KeyError, ValueError, TypeError, AttributeError):
        return False


def _catalog_config(cfg):
    # Deliberately independent of issuer(), including on authentication failure.
    return dict(url=cfg["ois_url"], instance_id=cfg["instance_id"], grant_file=cfg["catalog_grant_file"])


def catalog_configured(cfg):
    try:
        conf = _catalog_config(cfg)
        edge_oi._endpoint(conf)
        edge_oi._credential(conf)
        return True
    except (KeyError, TypeError, Refusal):
        return False


def _catalog_hosts(page, hosts):
    """Keep only OIC connection hints. Neither app names nor channels identify a machine."""
    def observe(host, channel, name, ready):
        for value in (host, channel):
            require(isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", value))
        require(isinstance(name, str) and type(ready) is bool)
        row = hosts.setdefault((host, channel), dict(host_id=host, channel_id=channel,
                                                     name=host, online=False, status="unknown"))
        if name.strip():
            row["name"] = name.strip()[:80]
        # Missing or unavailable actions are not evidence of disconnection.
        if ready:
            row.update(online=True, status="online")

    require(type(page["instances"]) is list and type(page.get("workspace_hosts", [])) is list)
    for workspace in page.get("workspace_hosts", []):
        observe(workspace["host"], workspace["channel"], "", workspace["ready"])
    for row in page["instances"]:
        require(isinstance(row, dict) and type(row.get("actions", [])) is list)
        host, channel = row.get("host_id", row.get("host")), row.get("channel")
        if host and channel:
            require(row.get("host", host) == host)
        # SDK peers publish ordinary-looking rows, including ready=true. OIS
        # supplies device names/OS and channel routing keys only for OICs.
        if host and channel and (row.get("host_name") or row.get("host_os") or row.get("app") == "oic"):
            observe(host, channel, row.get("host_name", ""), row.get("ready", False))
        for action in row.get("actions", []):
            require(isinstance(action, dict) and isinstance(action.get("source", {}), dict))
            source = action.get("source", {}).get("channel")
            origin = action.get("host")
            if not (origin and source):
                continue
            if (action.get("routing_key") == "channel:" + source
                    or action.get("host_os") or action.get("host_name")):
                # Static bindings may span multiple devices. Their schema
                # readiness alone never proves that a channel is connected.
                published = (host, channel) == (origin, source)
                observe(origin, source, action.get("host_name", ""), published and row.get("ready", False))


def ois_catalog(cfg):
    """Read a single consistent, authorized catalog. Never execute an OI action."""
    try:
        conf = _catalog_config(cfg)
        deadline = monotonic() + 5
        endpoint = "/api/v1/consumer/instances?limit=100"
        for attempt in range(2):
            hosts, cursors = {}, set()
            path = endpoint
            while True:
                require(len(cursors) < 64 and monotonic() < deadline)
                try:
                    page = edge_oi._request(conf, path)
                except Refusal as exc:
                    if not attempt and cursors and exc.code == "edge_oi_changed":
                        break  # OIS changed the catalog. Discard the previous pages.
                    raise
                require(page["instance_id"] == conf["instance_id"])
                if not cursors:
                    revision = page.get("revision")
                require(page.get("revision") == revision)
                _catalog_hosts(page, hosts)
                if "next_cursor" not in page:
                    return [hosts[key] for key in sorted(hosts)]
                cursor = page["next_cursor"]
                require(isinstance(cursor, str) and 0 < len(cursor) <= 1024 and cursor not in cursors)
                cursors.add(cursor)
                path = endpoint + "&" + parse.urlencode(dict(cursor=cursor))
    except (KeyError, TypeError, ValueError, Refusal, OSError):
        pass
    raise Refusal("ois_unavailable")


def ois(cfg, body=None, *, verify=False):
    require(configured(cfg, discovery=body is None and not verify), "host_configuration")
    url = cfg["ois_url"].rstrip("/") + "/api/v1/host/enrollments"
    if verify:
        url += "/verify"
    token = issuer(cfg)
    require(token, "host_configuration")
    headers = {"Content-Type": "application/json", "Authorization": "Bearer "+token,
               "Loom-Expected-Instance": cfg["instance_id"]}
    req = request.Request(url, data=json.dumps(body).encode() if body else None, headers=headers)
    try:
        with request.build_opener(NoRedirect).open(req, timeout=5) as res:
            data = json.load(res)
        require(data["instance_id"] == cfg["instance_id"], "ois_unavailable")
        return data
    except (OSError, ValueError, KeyError, TypeError):
        raise Refusal("ois_unavailable") from None


def valid(job, token):
    require(fleet.live(job) and job["intent"] == "host_join" and job.get("status") == "waiting"
            and isinstance(token, str) and hmac.compare_digest(job["ticket"], digest(token)), "denied")


def package(db, path, headers):
    cfg = db.base_site().get("host_management", {})
    _, _, op, part = path.split("/")
    job = db.get("fleet_job", label(op))
    require(configured(cfg) and job.get("config") == digest(cfg), "denied")
    if part in cfg["oic"]:
        require(fleet.live(job) and matches(job, headers), "denied")
        return Path(cfg["oic"][part]).read_bytes()
    valid(job, part)
    args = dict(url=cfg["url"].rstrip("/"), op=op, ticket=part, instance=cfg["instance_id"],
                ois_url=cfg["ois_url"].rstrip("/"), expected=job["oi_host"],
                binaries={k: hashlib.sha256(Path(p).read_bytes()).hexdigest() for k, p in cfg["oic"].items()})
    boot = (ROOT / "executor/host.py").read_text(encoding="utf8")
    adapter = (ROOT / "providers/store_host.py").read_text(encoding="utf8")
    return (boot + "\ninstall(%r, %r, %r)\n" % (args, boot, adapter)).encode()


def bearer(headers):
    value = headers.get("Authorization", "")
    require(re.fullmatch(r"Bearer [a-zA-Z0-9_-]{40,100}", value), "denied")
    return digest(value[7:])


def matches(record, headers):
    return hmac.compare_digest(record.get("credential", ""), bearer(headers))


def claim(db, cfg, headers, req):
    fields(req, "operation_id ticket", "oi_host hostname")
    op = label(req["operation_id"])
    credential = bearer(headers)
    with db.atomic():
        j = db.get("fleet_job", op)
        valid(j, req["ticket"])
        require(j["config"] == digest(cfg), "host_conflict")
        Grant(db.site(), j["actor"]).approved("manage_hosts", j)
        require(j.get("oi_host") == req.get("oi_host"), "host_conflict")
        hostname = req.get("hostname")
        if j.get("auto_name") and isinstance(hostname, str) and re.fullmatch(r"[a-zA-Z0-9_.-]{1,80}", hostname):
            j.update(name=hostname)
        j.update(status="running", ticket=None, credential=credential, hint="核对 OIS 和执行器能力")
        db.put("fleet_job", op, j)
    data = {}
    if j["oi_host"]:
        require(req.get("oi_host") == j["oi_host"], "host_conflict")
        existing = [h for h in ois(cfg)["hosts"] if h["host_id"] == j["oi_host"] and h["online"]]
        require(len(existing) == 1, "host_not_ready")
        j["channel"] = existing[0]["channel_id"]
        data["challenge"] = j["challenge"] = secrets.token_urlsafe(32)
    else:
        require(not req.get("oi_host"), "host_conflict")
        invitation = ois(cfg, dict(name=j["name"]))
        j.update(oi_host=invitation["host_id"], channel=invitation["channel_id"])
        data["invitation"] = dict(invitation, url=cfg["ois_url"].rstrip("/"))
    with db.atomic():
        require(fleet.live(j), "expired")
        db.put("fleet_job", op, j)
    return dict(data, host=j["host"], oi_host=j["oi_host"], channel=j["channel"],
                capabilities=j["capabilities"],
                profiles={platform: {cap: profile.get(cap, {}) for cap in j["capabilities"]}
                          for platform, profile in cfg.get("toolkits", {}).items()})


def fail(db, job, code):
    hint = "缺少能力 " + code[8:] + "，请核对工具包的探测和安装策略。" if code.startswith("missing_") else (
        fleet.HINT.get(code, "请核对 OIC、工具包和执行器状态。"))
    job.update(status="failed", code=code, hint=hint)
    db.put("fleet_job", job["operation_id"], job)
    return dict(status="failed", code=code)


def validate_report(req):
    fields(req, "host platform resources capabilities channel", "operation_id error results health machine")
    machine = req.get("machine", "")
    require(isinstance(machine, str) and (not machine or re.fullmatch("[0-9a-f]{64}", machine)))
    r = req["resources"]
    fields(r, "cpu memory_mb disk_free_mb")
    require(all(type(n) is int and 0 <= n < 2**60 for n in r.values()))
    require(req["platform"] in ("windows", "linux", "darwin") and type(req["capabilities"]) is list
            and len(req["capabilities"]) <= 32 and all(label(x) for x in req["capabilities"]))
    return dict(platform=req["platform"], resources=r, capabilities=req["capabilities"], last_seen=now(),
                machine=machine)


def finish(db, cfg, headers, req):
    op = label(req["operation_id"])
    j = db.get("fleet_job", op)
    require(j["intent"] == "host_join" and matches(j, headers), "denied")
    if not fleet.live(j):
        return receipt_status(j)
    if req.get("error"):
        with db.atomic():
            j = db.get("fleet_job", op)
            if not fleet.live(j):
                return receipt_status(j)
            return fail(db, j, label(req["error"]))
    report = validate_report(req)
    require(j["host"] == req["host"] and j["channel"] == req["channel"]
            and cfg["instance_id"] == j["instance_id"], "denied")
    if j.get("challenge"):
        verified = ois(cfg, dict(host_id=j["oi_host"], channel_id=j["channel"],
                                 challenge=j["challenge"]), verify=True)
        require(verified.get("verified") is True and verified["host_id"] == j["oi_host"]
                and verified["channel_id"] == j["channel"], "denied")
        with db.atomic():
            j = db.get("fleet_job", op)
            j.pop("challenge", None)
            db.put("fleet_job", op, j)
    if not any(h["host_id"] == j["oi_host"] and h["channel_id"] == j["channel"] and h["online"]
               for h in ois(cfg)["hosts"]):
        return dict(status="running")
    with db.atomic():
        j = db.get("fleet_job", op)
        if not fleet.live(j):
            return receipt_status(j)
        Grant(db.site(), j["actor"]).approved("manage_hosts", j)
        if set(j["capabilities"]) != set(report["capabilities"]):
            return fail(db, j, "capabilities_missing")
        if any(h["instance_id"] == j["instance_id"] and h["oi_host"] == j["oi_host"]
               for h in fleet.active(db).values()):
            return fail(db, j, "host_duplicate")
        host = {k: j[k] for k in ("host", "oi_host", "instance_id", "channel", "name", "source", "credential")}
        host.update(report, assigned=j["capabilities"], executor=new_executor(j), maintenance=False, revision=1,
                    environments=[j["environment"]] if j.get("environment") else [])
        db.put("fleet_host", j["host"], host)
        j.update(status="succeeded", hint="执行器与所需能力已就绪。请核对原会话中的扩容目标。")
        db.put("fleet_job", op, j)
        return receipt_status(j)


def new_executor(job):
    return "executor-" + digest([job["host"], job["credential"]])[:24]


def receipt_status(job):
    return dict(status=job["status"], host=job["host"])


def assignment(db, cfg, host, j, req):
    try:
        g = Grant(db.site(), j["actor"])
        g.approved("manage_hosts", dict(j, project=j["application"]))
        view, profile = fleet.deployment(db, cfg, j["deployment"], retiring=j.get("retire", ()))
        require(j["profile"] == digest(profile) and view["replicas"] == j["previous"]
                and view["environment"] == j["environment"] and j["revision"] == host["revision"]
                and (j.get("retire") or not host["maintenance"]) and j["environment"] in host["environments"]
                and (profile["runtime"] != "docker" or "docker" in host["capabilities"]), "host_conflict")
    except Refusal as exc:
        return fail(db, j, exc.code)
    op = j["operation_id"]
    ids = ["loom-" + digest([op, n])[:24] for n in range(j["replicas"] - j["previous"])]
    if req.get("operation_id") == op and j["status"] == "running":
        if req.get("error"):
            return fail(db, j, "replica_unhealthy")
        results = req.get("results", {})
        require(type(results) is dict and set(results) == set(ids)
                and all(type(n) is int and 0 < n <= 65535 for n in results.values())
                and len(set(results.values())) == len(results)
                and all(req.get("health", {}).get(k) == port for k, port in results.items()))
        for key, port in results.items():
            db.put("fleet_instance", key, dict(view, host=host["host"], replica=key, port=port,
                                             status="healthy", operation_id=op))
        for key in j.get("retire", []):
            row = db.get("fleet_instance", key)
            require(row["host"] == host["host"] and row["deployment"] == j["deployment"]
                    and key not in req.get("health", {}), "host_conflict")
            db.put("fleet_instance", key, dict(row, retired=True))
        j.update(status="succeeded", hint="已收回指定主机上的副本。" if j.get("retire") else "新增副本已通过健康检查。")
        db.put("fleet_job", op, j)
        return dict(status="succeeded", acknowledged=op)
    j["status"] = "running"
    db.put("fleet_job", op, j)
    return dict(task=dict(operation_id=op, ids=ids, retire=j.get("retire", []), expires_at=j["expires_at"],
                          profile={k: profile[k] for k in ("runtime", "image", "port", "health", "content",
                                                           "release_id") if k in profile}))


def callback(db, headers, route, req):
    cfg = db.base_site().get("host_management", {})
    require(configured(cfg), "host_configuration")
    require(type(req) is dict)
    if route == "claim":
        try:
            return claim(db, cfg, headers, req)
        except Refusal as exc:
            with db.atomic():
                j = db.get("fleet_job", req.get("operation_id"), False)
                if j and matches(j, headers) and j["status"] == "running" and not j.get("channel"):
                    fail(db, j, exc.code)
            raise
    if route == "finish":
        return finish(db, cfg, headers, req)
    require(route == "sync", "denied")
    report = validate_report(req)
    with db.atomic():
        host = db.get("fleet_host", label(req["host"]))
        require(not host.get("removed") and matches(host, headers)
                and host["instance_id"] == cfg["instance_id"] and host["channel"] == req["channel"], "denied")
        require(set(report["capabilities"]).issubset(host["assigned"]), "denied")
        host.update(report)
        db.put("fleet_host", host["host"], host)
        if "health" in req:
            require(type(req["health"]) is dict)
            for row in fleet.instances(db, host["host"]):
                key = row["replica"]
                state = "healthy" if req["health"].get(key) == row["port"] else "unhealthy"
                if state != row["status"]:
                    db.put("fleet_instance", key, dict(row, status=state))
        queued = db.get("fleet_queue", host["host"], False)
        if queued:
            j = db.get("fleet_job", queued["operation_id"])
            if j["host"] == host["host"] and j["intent"] == "host_scale" and fleet.live(j):
                return assignment(db, cfg, host, j, req)
    return dict(status="idle")
