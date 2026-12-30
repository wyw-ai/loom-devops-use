"""Assemble the standard OI Registry publisher, reusing the issuer's private binding."""
import json
import os
from pathlib import Path
import sys
import threading
from contextlib import ExitStack
from urllib.parse import urlparse

from manager import registry_recipes, store_sources
from sdk.contract import label, require

EXECUTOR = "/run/registry-build/executor.sock"
SOCKET = "distribution.sock"
DEV = Path(__file__).resolve().parents[1]


def approved_repositories(channels, recipes=None):
    from catalog import build
    repos = {}
    for url, packages in (recipes or registry_recipes.read(registry_recipes.BUNDLED)).items():
        repo = url.rsplit("/", 1)[1]
        require(repo not in repos, "ambiguous_registry_repository")
        rule = dict(repository=url.removeprefix("https://github.com/"), managed=packages, channels=channels,
                    visibility="public", app=[], bundle=[], platforms={}, required_platforms={})
        for package in packages:
            kind, name = package.split("/")
            keys = [key for key, spec in build.APPS.items() if spec.repo == repo
                    and ("bundle" if spec.worker == "bundle" else "app") == kind
                    and {"workspace-bundle": "workspace", "computer-use-linux": "computer-use"}.get(key, key) == name]
            require(len(keys) == 1, "unsupported_registry_recipe")
            platforms = sorted(build.APPS[keys[0]].platforms)
            rule[kind].append(name)
            rule["platforms"][name] = platforms
            rule["required_platforms"][package] = platforms
        repos[repo] = rule
    return repos


def enable_build(policy, executor, script=DEV / "catalog/build_socket.py", python=sys.executable):
    """Extend an operator-owned publisher without changing any CI or device policy."""
    # Private sources require a site-provided verified checkout or a CI candidate.
    sources = sorted(k for k, rule in policy["repositories"].items()
                     if rule.get("managed") and rule.get("visibility") == "public" and not rule.get("source_path"))
    policy.setdefault("source_build", dict(
        argv=[python, "-Bu", str(script), "forward", str(executor)], repositories=sources, timeout=900))
    return policy


def policy_for(lane):
    require(lane.is_absolute() and lane.resolve() == lane, "invalid_registry_root")
    path = lane / "connection.json"
    require(path.is_file() and not path.is_symlink(), "registry_connection_missing")
    policy = json.loads(path.read_bytes())
    origin = urlparse(policy["origin"])
    require(origin.hostname == "127.0.0.1" and origin.port and
            policy["origin"] == f"http://127.0.0.1:{origin.port}" and
            policy["ois"].startswith("https://127.0.0.1:"), "invalid_registry_origin")
    require(policy["directory"] == str(lane / "artifacts") and policy["spool"] == str(lane / "incoming"),
            "invalid_registry_root")
    channels = policy.pop("channels", [policy["channel"]])
    require(channels and all(label(c) and c != "*" for c in channels), "invalid_registry_channel")
    policy["repositories"] = approved_repositories(channels)
    return enable_build(policy, EXECUTOR)


def configure(site, lane):
    """Pure projection. Only a standard site's two original roles are provisioned here."""
    policy = policy_for(lane)
    require(site.get("standard_oi"), "standard_site_required")
    rid = label(policy["publisher"])
    packages = sorted({pkg for rule in policy["repositories"].values() for pkg in rule["managed"]})
    cfg = dict(socket=str(lane / SOCKET), packages=packages, title="OI Registry",
               recipe_sources={"loom": store_sources.OFFICIAL})
    require(site.setdefault("distributions", {}).setdefault(rid, cfg) == cfg, "registry_binding_changed")
    for name in ("agent", "console"):
        grant = site["grants"][name]
        for field, values in (("actions", ["distribution_read", "distribute", "build"]),
                              ("approvals", ["distribute", "build"]),
                              ("registries", [rid]), ("packages", packages)):
            grant[field] = list(dict.fromkeys([*grant.get(field, []), *values]))
    return site


def _run(stack, server):
    stack.callback(server.server_close)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    stack.callback(thread.join, 5)
    stack.callback(server.shutdown)


def start(lane):
    """Owned by the single standard runtime, under its exclusive startup lock."""
    import socketserver
    from catalog import publish, registry_lane
    policy = policy_for(lane)
    for name in ("ca", "credential"):
        require(Path(policy[name]).is_file(), "registry_connection_missing")
    for name in ("spool", "directory"):
        folder = Path(policy[name])
        folder.mkdir(exist_ok=True, mode=0o700)
        require(folder.resolve() == folder and folder.is_dir(), "invalid_registry_root")
    path = lane / SOCKET
    require(not path.is_symlink() and (not path.exists() or path.is_socket()), "invalid_registry_socket")
    with ExitStack() as stack:
        # Start the reader first. A second owner cannot remove our live socket.
        _run(stack, publish.artifact_server(Path(policy["directory"]), urlparse(policy["origin"]).port))
        if path.is_socket():
            path.unlink()
        publisher = registry_lane.Publisher(policy)
        server = socketserver.ThreadingUnixStreamServer(str(path), registry_lane.Handler)
        stack.callback(path.unlink, missing_ok=True)
        os.chmod(path, 0o600)
        server.publisher = publisher
        _run(stack, server)
        publisher.recover()
        return stack.pop_all()
