"""Server-side github-use transport. No request can select a credential or URL."""
from http.client import HTTPConnection, HTTPSConnection, HTTPException
import json
import os
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

from sdk.contract import Refusal, loads, require


def configuration():
    filename = os.environ.get("LOOM_GITHUB_BINDINGS_FILE")
    if not filename:
        return {}
    try:
        path = Path(filename)
        require(path.is_absolute() and path.stat().st_size < 1 << 20, "github_configuration")
        cfg = loads(path.read_bytes())
        require(isinstance(cfg, dict), "github_configuration")
        return cfg
    except (OSError, TypeError, ValueError):
        raise Refusal("github_configuration") from None


def endpoint(cfg, filename, interactive=False):
    try:
        url = urlsplit(cfg["base_url"])
        require(url.scheme in ("https", "http") and url.hostname
                and (url.scheme == "https" or url.hostname in ("127.0.0.1", "::1"))
                and not url.username and not url.password and not url.query and not url.fragment
                and url.path in ("", "/"), "github_configuration")
        key = Path(filename)
        require(key.is_absolute() and key.stat().st_size <= 256, "github_configuration")
        token = key.read_text(encoding="ascii").strip()
        require(re.fullmatch("[a-zA-Z0-9_-]{32,128}", token), "github_configuration")
        return url, token, interactive
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        raise Refusal("github_configuration") from None


def binding(subject, *, service=False):
    if not subject:
        return None
    cfg = configuration()
    entries = cfg.get("services" if service else "actors", {})
    require(isinstance(entries, dict), "github_configuration")
    entry = entries.get(subject)
    if entry is None:
        return None
    require(isinstance(entry, dict), "github_configuration")
    return endpoint(cfg, entry.get("key_file"), entry.get("interactive") is True and not service)


def invoke(bound, action, args, *, limit=65536, deadline=None):
    require(bound is not None, "github_login_required")
    url, token, _ = bound
    deadline = deadline or time.monotonic() + 80
    require(time.monotonic() < deadline, "github_timeout")
    connection = HTTPSConnection if url.scheme == "https" else HTTPConnection
    conn = connection(url.hostname, url.port, timeout=max(1, deadline-time.monotonic()))
    try:
        conn.request("POST", "/v1/" + action, json.dumps(args).encode(),
                     {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        with conn.getresponse() as response:
            ok = response.status == 200
            cap = limit if ok else 4096
            data = bytearray()
            while chunk := response.read1(min(65536, cap + 1 - len(data))):
                require(time.monotonic() < deadline, "github_timeout")
                data.extend(chunk)
                require(len(data) <= cap, "github_source_too_large")
            if not ok:
                try:
                    code = json.loads(data).get("code")
                except (ValueError, AttributeError):
                    code = None
                if isinstance(code, str):
                    code = {
                        "ACCESS_DENIED": "github_access_denied", "NOT_FOUND": "github_not_found",
                        "AUTH_REQUIRED": "github_login_required", "LOGIN_DENIED": "github_access_denied",
                        "LOGIN_EXPIRED": "github_login_expired", "RATE_LIMITED": "github_rate_limited",
                        "TOO_LARGE": "github_source_too_large", "NO_MATCHING_RUN": "github_no_matching_run",
                    }.get(code, code)
                # Never return upstream bodies, OAuth headers or signed redirect URLs.
                if isinstance(code, str) and code in {
                    "github_login_required", "github_access_denied", "github_unavailable",
                    "github_timeout", "github_revision_changed", "github_not_found",
                    "github_artifact_not_found", "github_workflow_not_found",
                    "github_authorization_pending", "github_source_too_large",
                    "github_login_expired", "github_not_authorized", "github_artifact_unavailable",
                    "github_rate_limited", "github_account_changed", "github_no_matching_run",
                }:
                    raise Refusal(code)
                raise Refusal("github_access_denied" if response.status in (401,403) else "github_unavailable")
            return bytes(data), response.getheader("X-GitHub-Run-Id")
    except TimeoutError:
        raise Refusal("github_timeout") from None
    except (HTTPException, OSError):
        raise Refusal("github_unavailable") from None
    finally:
        conn.close()


def metadata(bound, action, args, *, deadline=None, limit=65536):
    try:
        reply = loads(invoke(bound, action, args, deadline=deadline, limit=limit)[0])
    except (ValueError, RecursionError):
        raise Refusal("github_unavailable") from None
    require(isinstance(reply, dict), "github_unavailable")
    return reply


def account(actor, action, args):
    bound = binding(actor)
    require(action in ("status", "login", "logout", "poll") and isinstance(args, dict), "denied")
    if action == "status" and (not bound or not bound[2]):
        return dict(mode="anonymous", authenticated=False, methods=[])
    require(bound and bound[2], "denied")
    require((action != "login" and args == {}) or
            (action == "login" and args == {"method": "device"}), "denied")
    result = metadata(bound, action, args)
    require(result.get("mode") != "installation", "github_access_denied")
    # CLI access is local to an explicitly trusted workstation. Never enable a
    # server's shell identity through a remote console.
    status = {k: v for k, v in result.items() if k in (
        "authenticated", "login", "mode", "pending", "user_code", "interval", "expires_in")}
    status["methods"] = [m for m in result.get("methods", []) if m == "device"]
    return status
