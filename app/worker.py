"""No Docker access. Map a trusted OIC identity and explicit actions to a site grant."""

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ACTIONS = json.loads(Path(__file__).with_name("app.yaml").read_text("utf8"))["actions"]
MAX_FRAME_BYTES = 1 << 20


def emit(**packet):
    body = json.dumps(packet, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
    if len(body) > MAX_FRAME_BYTES and packet.get("type") == "result":
        packet = dict(
            type="error",
            call_id=packet.get("call_id"),
            error=dict(code="RESULT_TOO_LARGE", message="result exceeds the frame budget"),
        )
        body = json.dumps(packet, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
    sys.stdout.buffer.write(body)
    sys.stdout.buffer.flush()


class LocalOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


def distribution_input(name, args):
    """Choose a small first page when the caller has not requested a page size."""
    if name in ("inspect","history") and args.get("view") == "distribution":
        return {"limit": 4 if name == "inspect" else 5, **args}
    if name == "options" and args.get("intent") == "distribute":
        return {"limit": 6, **args}
    return args


def distribution_result(data):
    """Keep approval, operation handles and package pins together in the tool result.

    OI serializes JSON as both text and structuredContent. Repeating the same CI
    provenance on every platform can move the entire result into a private Note.
    Hoist only identical source fields. Keep distinct sources on their rows.
    """
    if not isinstance(data, dict) or not data.get("items"):
        return data
    if all(isinstance(row, dict) and row.get("action") == "distribute"
           and row.get("operation_id") for row in data["items"]):
        fields = ("operation_id", "registry", "kind", "application", "version", "commit",
                  "status", "code", "created", "finished", "refresh_error", "platforms", "dependents")
        return dict(data, items=[{k:row[k] for k in fields if k in row} for row in data["items"]],
                    next="get_operation", hint="按 operation_id 读取这一批的制品、摘要、依赖和回执。")
    if not (data.get("intent") == "distribute" or data.get("action") == "distribute"
            or str(data.get("plan_ref", "")).startswith("dist-plan-")
            or all(isinstance(row, dict) and row.get("registry") and
                   row.get("kind") in ("app", "bundle") for row in data["items"])):
        return data
    result = {k:v for k,v in data.items() if k not in ("key","fingerprint")}
    rows = [dict(item) for item in data["items"]]
    result["items"] = rows
    for row in rows:
        row.pop("key",None)
        row.pop("fingerprint",None)
    if all("platform" in row for row in rows):
        for field in ("publisher", "repository", "run_id", "builder", "builder_repository"):
            value = rows[0].get(field)
            if value is not None and result.get(field, value) == value and all(r.get(field)==value for r in rows):
                result[field] = value
                for row in rows:
                    del row[field]
    return result


def host_request(name, args):
    if name == "options":
        return args.get("area") == "system" or args.get("intent") in ("initialize", "adopt_system")
    if name in ("inspect", "history"):
        return args.get("view") in ("system", "inventory")
    fields = {"preview": ["ref"], "apply": ["plan_ref"], "get_operation": ["operation_id", "plan_ref"]}
    return any(str(args.get(key, "")).startswith(("host-choice-", "host-plan-", "host-op-"))
               for key in fields.get(name, []))


def invoke(config, frame):
    ctx = frame["context"]
    ref = ctx["instance_ref"]
    name = frame["handler"]
    identity = ctx["access_identity"]
    if not identity or not ref or name not in ACTIONS:
        raise ValueError()
    (grant,) = [
        g
        for g in config["allowed_callers"]
        if identity == g["identity"] and ref == g["instance_ref"]
        and isinstance(g["actions"], list) and name in g["actions"]
    ]
    system = host_request(name, frame["input"])
    if system and not (config.get("host_port") and grant.get("host_grant_file")):
        if name == "inspect" and frame["input"].get("view") == "inventory":
            return dict(state="blocked", code="host_not_connected", next="inspect",
                        hint="宿主清单未连接。应用查重可用 inspect(query=GitHub 仓库地址或应用名)，省略 view，"
                             "再用 inspect(application=应用标识) 核对 update_source.repository。结果仅限已授权范围。")
        return dict(state="blocked", code="host_not_connected", next="stop",
                    hint="请设备管理员连接 DevOps 宿主并授权系统操作。未配置宿主不代表没有部署。")
    path = Path(grant["host_grant_file" if system else "grant_file"])
    if not path.is_absolute() or path.is_symlink():
        raise ValueError()
    token = path.read_text(encoding="utf8").strip()
    body = dict(
        action="interaction." + name,
        input=distribution_input(name, frame["input"]),
        request_id=ctx.get("idempotency_key") or frame["call_id"],
    )
    url = "http://127.0.0.1:%d/v1/call" % int(config["host_port" if system else "port"])
    request = urllib.request.Request(
        url,
        json.dumps(body).encode(),
        headers={
            "Authorization": "Bearer " + token,
            "Content-Type": "application/json",
        },
    )
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), LocalOnly)
    try:
        snapshot = name == "preview" or name == "inspect" and body["input"].get("updates") is True
        with client.open(request, timeout=120 if snapshot else 25) as r:
            return distribution_result(json.load(r))
    except urllib.error.HTTPError as e:
        detail = json.load(e)
        code = detail.get("error", "request_rejected")
        if code in ("invalid_fields", "invalid_input", "bad_reference", "bad_target", "stale_option",
                    "stale_plan", "not_found", "plan_expired", "approval_required"):
            result = dict(state="blocked", code=code)
            if code in ("stale_option", "stale_plan", "plan_expired"):
                result["hint"] = "重新查询 options，核对变化后重新预览。"
            elif code == "bad_target":
                result["hint"] = ("查看详情只指定一个 application、environment 或 deployment。"
                                  "要按多个条件选择变更，请用 options。")
            elif code == "invalid_fields":
                props = ACTIONS[name]["input_schema"]["properties"]
                result["missing"] = detail.get("missing", [])
                result["extra"] = detail.get("extra", [])
                result["hint"] = "对照候选 required、optional。仅标注 parameter=changes 的字段放在 changes 中。"
                result["allowed_fields"] = list(props)
            return result
        return dict(error=code)


def main():
    stream = sys.stdin.buffer
    packet = json.loads(stream.readline(MAX_FRAME_BYTES))
    if packet.get("type") != "start" or packet.get("protocol") != 1:
        return 2
    config = packet["config"]
    emit(
        type="ready",
        protocol=1,
        handlers=list(ACTIONS),
        result_formats=["json"],
    )
    for line in stream:
        frame = json.loads(line)
        if frame["type"] == "cancel":
            continue
        cid = frame.get("call_id", "")
        try:
            if frame["type"] != "invoke" or not cid:
                raise ValueError()
            result = invoke(config, frame)
            if "error" not in result:
                emit(type="result", call_id=cid, result=result)
                continue
            code = result["error"]
        except (KeyError, ValueError, TypeError):
            code = "access_denied"
        except OSError:
            code = "manager_unavailable"
        emit(type="error", call_id=cid, error=dict(code=code.upper(), message=code))


if __name__ == "__main__":
    sys.exit(main())
