"""Site-local github-use. Each Manager owns its child, replicas share the private state."""
import atexit
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
from urllib.parse import urlsplit

from sdk.contract import Refusal, loads, require


SCRIPT = Path(__file__).resolve().parents[1] / "vendor/github_use/managed.py"
_lock = threading.Lock()
_children = {}


def scope(db, site, actor, *, read_only=False):
    """Only a site administrator or the built-in console operator. Never infer from actor names."""
    grant = site.get("grants", {}).get(actor, {})
    actions, approvals = grant.get("actions", []), grant.get("approvals", [])
    if not ("*" in actions or "discover" in actions):
        return None
    capability = ("save_project" if grant.get("token_env") == "LOOM_DEVOPS_LOCAL_CONSOLE"
                  else "manage_github_app")
    if (read_only and ("read_github_app" in actions or "*" in actions)
            and ("read_github_app" in approvals or "*" in approvals)):
        return db.path / ("github-app-" + db.site_id.hex)
    if (capability in actions or "*" in actions) and (capability in approvals or "*" in approvals):
        return db.path / ("github-app-" + db.site_id.hex)
    return None


def read_scope(db, site, actor):
    return scope(db, site, actor, read_only=True)


def _validate(origin):
    try:
        url = urlsplit(origin)
        require(origin == f"{url.scheme}://{url.netloc}"
                and re.fullmatch(r"(?:[a-z0-9.-]+|\[::1\])(?::[0-9]+)?", url.netloc)
                and (url.port is None or url.port > 0)
                and (url.scheme == "https" or (url.scheme == "http" and
                     url.hostname in ("127.0.0.1", "localhost", "::1"))), "github_https_required")
    except ValueError:
        raise Refusal("github_https_required") from None


def _stop(child):
    child.stdin.close()
    try:
        child.wait(timeout=2)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()
    child.stdout.close()


@atexit.register
def close():
    with _lock:
        while _children:
            _stop(_children.popitem()[1][0])


def _launch(root, origin):
    # No site tokens, PG connection or Python import overrides in the broker.
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "SYSTEMROOT", "WINDIR", "PROGRAMFILES", "PATH", "LANG", "SSL_CERT_FILE", "SSL_CERT_DIR"}}
    env["PYTHONUTF8"] = "1"
    child = subprocess.Popen([sys.executable, "-B", "-s", str(SCRIPT),
                              "--state", str(root), "--origin", origin],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, env=env, cwd=SCRIPT.parent)
    try:
        ready = queue.Queue()
        threading.Thread(target=lambda: ready.put(child.stdout.readline(8192)), daemon=True).start()
        info = loads(ready.get(timeout=10))
        require(isinstance(info, dict) and re.fullmatch(
            r"http://127\.0\.0\.1:[1-9][0-9]{0,4}", info["base_url"]), "github_configuration")
        for name in ("control_key_file", "read_key_file"):
            require(Path(info[name]).resolve().parent == root / "manager", "github_configuration")
        return child, info
    except BaseException:
        _stop(child)
        raise


def _endpoint(root, origin):
    with _lock:
        key = (root, origin)
        for old, (child, _) in list(_children.items()):
            if child.poll() is not None or (old[0] == root and old != key):
                del _children[old]
                _stop(child)
        if key not in _children:
            _children[key] = _launch(root, origin)
        return _children[key][1]


def configuration(root, actor, origin=None):
    """Use the exact registered origin for future non-interactive reads."""
    if root is None:
        return {}
    try:
        require(root.resolve() == root, "github_configuration")
        records = [root / "registration/registration.json"]
        records.extend((root / "apps").glob("*/registration/registration.json"))
        for record in records:
            if not record.is_file():
                continue
            require(record.resolve() == record, "github_configuration")
            callback = loads(record.read_bytes())["callback"]
            require(isinstance(callback, str) and callback.endswith("/github/callback"),
                    "github_configuration")
            pinned = callback.removesuffix("/github/callback")
            require(origin is None or origin == pinned, "github_origin_mismatch")
            origin = pinned
        if origin is None:
            # Anonymous import before binding doesn't even start a broker.
            return {}
        _validate(origin)
        info = _endpoint(root, origin)
        return dict(_managed=True, base_url=info["base_url"],
                    services={"managed": dict(key_file=info["read_key_file"])},
                    web_app=dict(service="managed", admins=[actor], origin=origin,
                                 control_key_file=info["control_key_file"]))
    except Refusal:
        raise
    except (KeyError, TypeError, ValueError, OSError, queue.Empty):
        raise Refusal("github_configuration") from None
