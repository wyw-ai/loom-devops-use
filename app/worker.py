"""No Docker access. Map a trusted OIC identity and explicit actions to a site grant."""

import json
import os
import re
import stat
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

ACTIONS = json.loads(Path(__file__).with_name("app.yaml").read_text("utf8"))["actions"]
MAX_FRAME_BYTES = 1 << 20
WAIT_SECONDS = 18
OUTPUT_LOCK = threading.Lock()


def emit(**packet):
    body = json.dumps(packet, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
    if len(body) > MAX_FRAME_BYTES and packet.get("type") == "result":
        packet = dict(
            type="error",
            call_id=packet.get("call_id"),
            error=dict(code="RESULT_TOO_LARGE", message="result exceeds the frame budget"),
        )
        body = json.dumps(packet, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
    with OUTPUT_LOCK:
        sys.stdout.buffer.write(body)
        sys.stdout.buffer.flush()


class LocalOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


def distribution_input(name, args):
    """Choose a small first page when the caller has not requested a page size."""
    if name in ("inspect","history") and args.get("view") == "distribution":
        return {"limit": 4 if name == "inspect" else 5, **args}
    if name == "inspect" and args.get("view") in ("artifacts", "releases", "dependencies", "builds"):
        return {"limit": 4, **args}
    if name == "options" and (args.get("intent") in ("distribute", "withdraw")
                              or args.get("target") == "registry" and args.get("intent") == "build"):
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
    if all(isinstance(row, dict) and row.get("action") in ("distribute", "withdraw", "build")
           and row.get("operation_id", "").startswith(("dist-op-", "reg-build-op-")) for row in data["items"]):
        fields = ("operation_id", "action", "release_id", "registry", "kind", "application", "version", "commit",
                  "status", "code", "created", "finished", "refresh_error", "platforms", "dependents")
        return dict(data, items=[{k:row[k] for k in fields if k in row} for row in data["items"]],
                    next="get_operation", hint="按 operation_id 读取这一批的制品、摘要、依赖和回执。")
    if not (data.get("intent") in ("distribute", "withdraw") or data.get("action") in ("distribute", "withdraw")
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


class BindingError(ValueError):
    """A fixed diagnostic code, never an exception containing paths or secrets."""


def private_text(name, limit):
    path = Path(name)
    if not path.is_absolute() or path.resolve(strict=True) != path or not stat.S_ISREG(path.stat().st_mode):
        raise BindingError("binding_invalid")
    with path.open("rb") as f:
        info = os.fstat(f.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_size > limit
            or (os.name != "nt" and (info.st_uid not in (0, os.geteuid()) or info.st_mode & 0o077))
        ):
            raise BindingError("binding_invalid")
        data = f.read(limit + 1)
    if len(data) > limit:
        raise BindingError("binding_invalid")
    return data.decode("utf8")


def policy_path(issuer, ref):
    # The OIC process account owns this directory. No path comes from action arguments.
    if not (
        isinstance(issuer, str)
        and re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", issuer)
        and isinstance(ref, str)
        and re.fullmatch(r"inst-[0-9a-f]{30}", ref)
    ):
        raise BindingError("binding_required")
    return Path.home() / ".loom-devops-oi" / (issuer + "." + ref + ".json")


def caller_id(ref, row):
    fields = set(row)
    common = {"actions", "grant_file"}
    if not common <= fields or fields - common - {
        "grant_id",
        "consumer_env",
        "connection_scope",
        "host_grant_file",
    }:
        raise BindingError("binding_invalid")
    scope = row.get("connection_scope")
    if "connection_scope" in row and not re.fullmatch("[0-9a-f]{64}", scope):
        raise BindingError("binding_invalid")
    prefix = "connection:" + scope + ":" if scope else ""
    if "grant_id" in row and "consumer_env" not in row and re.fullmatch("grant_[0-9a-f]{32}", row["grant_id"]):
        return prefix + "paired:" + row["grant_id"] + ":" + ref
    if (
        "consumer_env" in row
        and "grant_id" not in row
        and re.fullmatch("[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", row["consumer_env"])
    ):
        return prefix + "consumer:" + ref + ":" + row["consumer_env"]
    raise BindingError("binding_invalid")


def validate_policy(policy):
    if (
        not isinstance(policy, dict)
        or type(policy.get("version")) is not int
        or policy["version"] != 1
        or set(policy) - {"version", "instance_ref", "ois_instance_id", "grants", "port", "host_port"}
        or not re.fullmatch("inst-[0-9a-f]{30}", policy.get("instance_ref", ""))
        or not isinstance(policy.get("grants"), list)
    ):
        raise BindingError("binding_invalid")
    policy_path(policy.get("ois_instance_id"), policy["instance_ref"])
    for key in ("port", "host_port"):
        if key in policy and not (type(policy[key]) is int and 1024 <= policy[key] <= 65535):
            raise BindingError("binding_invalid")
    bindings = {}
    for row in policy["grants"]:
        if not isinstance(row, dict):
            raise BindingError("binding_invalid")
        who = caller_id(policy["instance_ref"], row)
        actions = row["actions"]
        if (
            who in bindings
            or not isinstance(actions, list)
            or not actions
            or len(actions) != len(set(actions))
            or not set(actions) <= ACTIONS.keys()
            or any(
                not isinstance(row[k], str) or not Path(row[k]).is_absolute()
                for k in ("grant_file", "host_grant_file")
                if k in row
            )
        ):
            raise BindingError("binding_invalid")
        bindings[who] = row
    return bindings


def resolve(config, ctx, name):
    ref, who = ctx["instance_ref"], ctx["access_identity"]
    if not who or not ref or name not in ACTIONS:
        raise ValueError()
    if "allowed_callers" in config:
        if "binding_file" in config:
            raise BindingError("binding_invalid")
        if not config["allowed_callers"]:
            raise BindingError("binding_required")
        (grant,) = [
            g
            for g in config["allowed_callers"]
            if who == g["identity"]
            and ref == g["instance_ref"]
            and isinstance(g["actions"], list)
            and name in g["actions"]
        ]
        return config, grant
    issuer = ctx.get("ois_instance_id")
    try:
        explicit = "binding_file" in config
        path = config["binding_file"] if explicit else policy_path(issuer, ref)
        doc = read_policy(path)
        grants = validate_policy(doc)
        if doc["instance_ref"] != ref or doc["ois_instance_id"] != issuer:
            raise BindingError("binding_mismatch")
        grant = grants.get(who)
        if grant is None or name not in grant["actions"]:
            raise BindingError("access_denied")
        cfg = {}
        for key in ("port", "host_port"):
            if key in config and key in doc and config[key] != doc[key]:
                raise BindingError("binding_mismatch")
            if key in config or key in doc:
                cfg[key] = config.get(key, doc.get(key))
        if "port" not in cfg:
            raise BindingError("binding_invalid")
        if any(type(port) is not int or not 1024 <= port <= 65535 for port in cfg.values()):
            raise BindingError("binding_invalid")
        return cfg, grant
    except FileNotFoundError:
        raise BindingError("binding_required") from None
    except BindingError:
        raise
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        raise BindingError("binding_invalid") from None


def read_policy(path):
    def unique(entries):
        obj = dict(entries)
        if len(entries) != len(obj):
            raise BindingError("binding_invalid")
        return obj

    return json.loads(private_text(path, 65536), object_pairs_hook=unique)


def field_error(name, detail):
    # Missing fields originate in the manager schema. Unknown keys can contain user data.
    result = dict(state="blocked", code="invalid_fields",
                  allowed_fields=list(ACTIONS[name]["input_schema"]["properties"]),
                  hint="对照候选 required、optional。仅标注 parameter=changes 的字段放在 changes 中。")
    missing = detail.get("missing")
    if isinstance(missing, list) and all(isinstance(key, str) for key in missing):
        result["missing"] = missing
    count = detail.get("unexpected_count")
    if type(count) is int and count >= 0:
        result["unexpected_count"] = count
    return result


def invoke(config, frame, timeout=None):
    ctx = frame["context"]
    name = frame["handler"]
    config, grant = resolve(config, ctx, name)
    system = host_request(name, frame["input"])
    if system and not (config.get("host_port") and grant.get("host_grant_file")):
        if name == "inspect" and frame["input"].get("view") == "system":
            return dict(state="unavailable", code="host_not_connected", scope="host", next="inspect",
                        suggested_input=dict(view="manager"),
                        hint="仅宿主初始化和接管入口未连接。查 DevOps 自身或更新用 inspect(view=manager)。"
                             "已有部署可继续按原预览和授权发布，其他应用用 inspect(query=应用名)。")
        if name == "inspect" and frame["input"].get("view") == "inventory":
            return dict(state="unavailable", code="host_not_connected", scope="host", next="inspect",
                        hint="仅宿主清单未连接，不影响受管应用。用 inspect(query=GitHub 仓库地址或应用名)，省略 view，"
                             "再用 inspect(application=应用标识) 核对 update_source.repository。结果仅限已授权范围。")
        return dict(state="blocked", code="host_not_connected", next="stop",
                    hint="请设备管理员连接 DevOps 宿主并授权系统操作。未配置宿主不代表没有部署。")
    path = Path(grant["host_grant_file" if system else "grant_file"])
    if not path.is_absolute() or path.is_symlink():
        raise ValueError()
    try:
        token = (path.read_text(encoding="utf8") if "allowed_callers" in config
                 else private_text(path, 4096)).strip()
    except (OSError, UnicodeError, RuntimeError):
        raise BindingError("grant_unavailable") from None
    if not token or not token.isascii() or not token.isprintable():
        raise BindingError("grant_unavailable")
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
        with client.open(request, timeout=timeout or (120 if snapshot else 25)) as r:
            result = json.load(r)
            if isinstance(result, dict) and result.get("code") == "invalid_fields":
                return field_error(name, result)
            return distribution_result(result)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            e.close()
            raise BindingError("host_grant_denied" if system else "manager_grant_denied") from None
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
                return field_error(name, detail)
            return result
        return dict(error=code)


def wait_for_operation(config, frame, cancel):
    """Bounded OI wait. Each read authenticates anew and releases its DB transaction."""
    started = time.monotonic()
    end = started + WAIT_SECONDS
    last = None
    delay = 1
    while not cancel.is_set():
        remaining = end - time.monotonic()
        if remaining < 0.5:
            break
        try:
            result = invoke(config, frame, timeout=min(5, remaining))
        except OSError:
            if last is None:
                raise
            # A rolling Manager may close a read. Keep the last confirmed receipt.
            return dict(last, next="get_operation", hint="本次读取中断。用原操作号继续等待，不要重提。")
        if result.get("status") not in ("queued", "running") or not result.get("operation_id"):
            return result
        if last is not None and last["operation_id"] != result["operation_id"]:
            return dict(error="operation_changed")
        # Multi-step operations have useful progress even before the terminal
        # receipt. Leave room for the gateway on a 15-second consumer request.
        if isinstance(result.get("steps"), list):
            end = min(end, started + 10)
        last = result
        if end - time.monotonic() < delay + 0.5 or cancel.wait(delay):
            break
        delay = min(3, delay + 1)
    return last


def main():
    stream = sys.stdin.buffer
    packet = json.loads(stream.readline(MAX_FRAME_BYTES))
    if packet.get("type") != "start" or packet.get("protocol") != 1:
        return 2
    config = packet.get("config") or {}
    emit(
        type="ready",
        protocol=1,
        handlers=list(ACTIONS),
        result_formats=["json"],
    )
    pending = {}
    lock = threading.Lock()

    def reply(frame, cancel=None):
        cid = frame.get("call_id", "")
        try:
            if frame["type"] != "invoke" or not cid:
                raise ValueError()
            result = wait_for_operation(config, frame, cancel) if cancel else invoke(config, frame)
            if cancel and cancel.is_set():
                return
            if "error" not in result:
                emit(type="result", call_id=cid, result=result)
                return
            code = result["error"]
        except BindingError as e:
            code = str(e)
        except (KeyError, ValueError, TypeError):
            code = "access_denied"
        except OSError:
            code = "manager_unavailable"
        hint = {
            "binding_required": ("本机固定调用名单为空。请设备所有者核对当前 OIS 身份并配置调用方，或切换到动态绑定。"
                                 if "allowed_callers" in config else
                                 "应用已发布，尚未绑定站点授权。请设备所有者核对固定 OIS 连接后使用 host.oi_binding。"),
            "access_denied": "当前调用方、实例或操作不在本机允许范围。请核对原身份的授权，勿重复安装。",
            "binding_mismatch": "绑定与当前 OIS、实例或管理端口不匹配。请核对本机发布回执。",
            "binding_invalid": "本机绑定文件无效，请设备所有者核对权限和配置。",
            "manager_grant_denied": "Manager 拒绝了当前站点授权。请核对站点角色和操作范围。重复申请 RA 权限无效。",
            "host_grant_denied": "宿主拒绝了当前授权，请核对接管权限。",
            "grant_unavailable": "本机站点授权文件不可用，请设备所有者检查。",
            "busy": "相关操作尚未结束。已有操作号时用 get_operation 查询，否则先查目标状态。请勿循环重提。",
            "outcome_unknown": "先核实上一操作的实际结果，暂停提交新操作。",
        }.get(code, code)
        if not cancel or not cancel.is_set():
            emit(type="error", call_id=cid, error=dict(code=code.upper(), message=hint))

    def watch(frame, cancel):
        try:
            reply(frame, cancel)
        finally:
            with lock:
                pending.pop(frame["call_id"], None)

    for line in stream:
        frame = json.loads(line)
        cid = frame.get("call_id")
        if frame["type"] == "cancel":
            with lock:
                if cid in pending:
                    pending[cid].set()
            continue
        # Never queue mutations behind a long read. Beyond the bound, return an
        # immediate snapshot, preserving one response per original OI call.
        if frame.get("handler") == "get_operation" and cid:
            with lock:
                if len(pending) < 4 and cid not in pending:
                    cancel = pending[cid] = threading.Event()
                    threading.Thread(target=watch, args=(frame, cancel), daemon=True).start()
                    continue
        reply(frame)
    with lock:
        for event in pending.values():
            event.set()


if __name__ == "__main__":
    sys.exit(main())
