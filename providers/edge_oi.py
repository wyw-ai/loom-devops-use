"""DevOps consumer of a site-approved edge-use instance. No OIS admin access."""
import http.client
import ipaddress
import os
from pathlib import Path
import stat
from urllib.parse import urlsplit

from sdk.contract import Refusal, compact, label, loads, require

ACTIONS = frozenset(("inspect", "options", "preview", "apply", "get_operation",
                     "rollback", "traffic", "diagnose"))
LIMIT = 4 << 20


def _endpoint(config):
    try:
        url = urlsplit(config["url"])
        port = url.port
        require(url.hostname and url.username is None and url.password is None
                and not url.query and not url.fragment and url.path in ("", "/"),
                "invalid_edge_oi")
        secure = url.scheme == "https"
        if not secure:
            require(url.scheme == "http" and ipaddress.ip_address(url.hostname).is_loopback,
                    "invalid_edge_oi")
        label(config["instance_id"])
        return secure, url.hostname, port
    except (ValueError, AttributeError, KeyError, TypeError):
        raise Refusal("invalid_edge_oi") from None


def _credential(config):
    # Never allow an Action to supply a credential path, authority or extra headers.
    try:
        path = Path(config["grant_file"])
        require(path.is_absolute() and path.resolve() == path, "invalid_edge_oi_grant")
        st = path.stat()
        require(stat.S_ISREG(st.st_mode) and (os.name == "nt" or not st.st_mode & 0o077)
                and 16 <= st.st_size <= 4096, "invalid_edge_oi_grant")
        token = path.read_text("ascii").strip()
        require(16 <= len(token) and all(32 < ord(c) < 127 for c in token), "invalid_edge_oi_grant")
        return token
    except (KeyError, TypeError, OSError, ValueError, RuntimeError):
        raise Refusal("invalid_edge_oi_grant") from None


def _request(config, path, body=None):
    secure, host, port = _endpoint(config)
    headers = {"Authorization": "Bearer " + _credential(config),
               "Loom-Expected-Instance": config["instance_id"],
               "Content-Type": "application/json"}
    # Connect directly, without proxy discovery, redirects, or automatic retries.
    connection = (http.client.HTTPSConnection if secure else http.client.HTTPConnection)(
        host, port, timeout=5 if body is None else 20)
    uncertain = body and body["action"] in ("apply", "rollback")
    try:
        connection.request("GET" if body is None else "POST", path,
                           None if body is None else compact(body).encode(), headers)
        reply = connection.getresponse()
        if reply.status in (401, 403):
            raise Refusal("edge_oi_denied")
        if reply.status == 409:
            raise Refusal("edge_oi_changed")
        if reply.status != 200:
            raise Refusal("edge_oi_outcome_unknown" if uncertain else "edge_oi_unavailable")
        raw = reply.read(LIMIT + 1)
        require(len(raw) <= LIMIT, "edge_oi_response_too_large")
        data = loads(raw)
        require(isinstance(data, dict), "invalid_edge_oi_receipt")
        return data
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        raise Refusal("edge_oi_outcome_unknown" if uncertain else "edge_oi_unavailable") from None
    finally:
        connection.close()


def discover(config):
    """Project only pinned Host/App pairs. Missing members never become callable."""
    if not config:
        return []
    require(isinstance(config, dict) and isinstance(config.get("gateways", {}), dict),
            "invalid_edge_oi")
    if not config.get("gateways"):
        return []
    catalog = _request(config, "/api/v1/consumer/instances")
    require(catalog.get("instance_id") == config["instance_id"], "edge_oi_changed")
    items = catalog.get("instances")
    require(isinstance(items, list) and not catalog.get("next_cursor"), "invalid_edge_oi_catalog")
    out, seen = [], set()
    for gateway, approved in config["gateways"].items():
        require(isinstance(approved, dict), "invalid_edge_oi")
        host, ref = label(approved.get("host")), label(approved.get("instance_ref"))
        require(ref not in seen, "duplicate_edge_oi_instance")
        seen.add(ref)
        matches = [r for r in items if isinstance(r, dict) and r.get("id") == ref]
        info = dict(gateway=label(gateway), host=host, instance_ref=ref,
                    ready=False, actions=[])
        if matches:
            r = matches[0]
            require(len(matches) == 1 and r.get("host") == r.get("channel") == host
                    and r.get("app") == r.get("package") == "edge-use", "edge_oi_changed")
            actions = r.get("actions")
            require(isinstance(actions, list), "invalid_edge_oi_catalog")
            for member in actions:
                require(isinstance(member, dict), "invalid_edge_oi_catalog")
                key = member.get("name")
                require(isinstance(key, str) and key in ACTIONS and key not in info["actions"] and
                        member.get("source") == dict(channel=host, app="edge-use", action=key),
                        "edge_oi_changed")
                info["actions"].append(key)
            info["ready"] = r.get("ready") is True and "inspect" in info["actions"]
            if r.get("revision"):
                info["revision"] = r["revision"]
        out.append(info)
    return out


def invoke(config, gateway, action, arguments, *, request_id=None, catalog=None):
    require(isinstance(action, str) and action in ACTIONS and isinstance(arguments, dict),
            "invalid_edge_oi_action")
    require(isinstance(config, dict) and isinstance(config.get("gateways", {}), dict),
            "invalid_edge_oi")
    require(isinstance(gateway, str) and gateway in config.get("gateways", {}), "unknown_gateway")
    # A single network inventory may reuse the pinned catalog only for read calls.
    # Each mutation resolves the current native source and permissions again.
    if catalog is None or action not in ("inspect","options"):
        catalog = discover(config)
    info = next(i for i in catalog if i["gateway"] == gateway)
    approved = config["gateways"][gateway]
    require(info["instance_ref"] == approved["instance_ref"] and info["host"] == approved["host"],
            "edge_oi_changed")
    require(info["ready"], "edge_oi_offline")
    require(action in info["actions"], "edge_oi_denied")
    body = dict(instance_ref=info["instance_ref"], action=action, arguments=arguments,
                expected_source=dict(channel=info["host"], app="edge-use", action=action))
    if info.get("revision"):
        body["expected_revision"] = info["revision"]
    if request_id:
        require(isinstance(request_id, str) and len(request_id.encode()) <= 200, "invalid_request_id")
        body["idempotency_key"] = request_id
    result = _request(config, "/api/v1/exec", body)
    require(result.get("call_id") and result.get("result_format", "json") == "json"
            and isinstance(result.get("result"), dict), "invalid_edge_oi_receipt")
    return result["result"]
