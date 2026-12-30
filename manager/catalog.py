"""Public service descriptions. Only a site operator can bind a trusted source."""

import re
import subprocess

from sdk.contract import Refusal, digest, fields, label, require

from manager.store_sources import default

# Kept offline for template rendering and for existing source identity checks.
SERVICES = {
    row["id"]: dict(title=row["name"], icon=row.get("icon", "box"),
                    description=row["description"], setup=row.get("requirements", ""),
                    group=row.get("group", "infra"),
                    **({"launch": row["launch"]} if "launch" in row else {}))
    for row in default()["items"] if row["kind"] == "app"
}


def official_id(source):
    """Never trust a repository name, project name or the contents of a manifest."""
    service = source.get("official")
    if ("github" in source or not isinstance(service, str)
            or "store_key" in source and source["store_key"] != "loom/" + service):
        return None
    return service if service in SERVICES else None


def annotate(item, source, grant):
    service = official_id(source)
    if not service:
        return
    item["official"] = service
    needs = ["publish"] + ([] if item["registered"] else ["save_project"])
    item["can_launch"] = (
        "current" in item and not source.get("approve_digest")
        and all(grant.has("actions", a) for a in [*needs, "build", "deploy", "get_operation"])
        and all(grant.has("approvals", a) for a in needs)
    )


def _can_view(grant, environment):
    return (
        grant.has("catalog_links", environment)
        and grant.has("environments", environment)
        and grant.has("actions", "discover")
        and grant.has("actions", "status")
    )


def _links(env):
    """Ignore malformed entries without making the rest of discovery unavailable."""
    links = env.get("catalog_links")
    if not isinstance(links, dict):
        return
    for key, item in links.items():
        try:
            label(key)
            fields(item, "official name", "container unit")
        except Refusal:
            continue
        name = item["name"]
        if not (official_id(item) and isinstance(name, str) and name.strip() and name.isprintable()):
            continue
        if ("container" in item) == ("unit" in item):
            continue
        if "container" in item:
            target, pattern = item["container"], r"[A-Za-z0-9][A-Za-z0-9_.-]+"
        else:
            target, pattern = item["unit"], r"[A-Za-z0-9][A-Za-z0-9_.:@-]*\.service"
        if isinstance(target, str) and re.fullmatch(pattern, target):
            yield key, item


def link_choices(site, grant):
    """Return public descriptions only. Discovery never queries the host."""
    result = []
    for environment, env in site["environments"].items():
        if not env.get("catalog_links") or not _can_view(grant, environment):
            continue
        try:
            label(environment)
        except Refusal:
            continue
        for key, item in _links(env):
            result.append(dict(id=key, environment=environment,
                               official=item["official"], name=item["name"]))
    return result


def _read_states(command):
    try:
        # Both tools can return valid rows and a nonzero exit code for a
        # partially missing batch. Never forward diagnostics to the browser.
        return subprocess.run(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=3, encoding="utf-8", errors="replace",
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _containers(names, instances=None):
    states = {}
    if names:
        # Docker omits Health without a HEALTHCHECK. Direct field access can
        # discard just those rows from an otherwise valid multi-container batch.
        output = _read_states([
            "docker", "inspect", "--type", "container", "--format",
            '{{.Name}} {{if and (eq .State.Status "running") (index .State "Health")}}'
            '{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}'
            + (' {{.Id}}' if instances is not None else ''), "--", *names,
        ])
        for line in output.splitlines():
            name, _, status = line.partition(" ")
            name = name.removeprefix("/")
            if name in names:
                if instances is not None:
                    status, _, cid = status.partition(" ")
                    if re.fullmatch("[a-f0-9]{64}", cid):
                        instances[digest(name)] = digest(cid)
                states[name] = {"running": "running", "healthy": "running", "unhealthy": "failed", "exited": "stopped",
                                "created": "stopped", "dead": "failed"}.get(status, "unknown")
    return states


def _units(names):
    states = {}
    if names:
        output = _read_states([
            "systemctl", "show", "--no-pager", "--property=Id,LoadState,ActiveState",
            "--", *names,
        ])
        for record in output.split("\n\n"):
            row = dict(line.split("=", 1) for line in record.splitlines() if "=" in line)
            name = row.get("Id")
            if name in names and row.get("LoadState") == "loaded":
                states[name] = {"active": "running", "inactive": "stopped",
                                "failed": "failed"}.get(row.get("ActiveState"), "unknown")
    return states


def official_status(site, grant, args, *, instances=None):
    """Read only the explicitly linked names in one authorized environment."""
    fields(args, "environment")
    environment = label(args["environment"])
    require(_can_view(grant, environment), "denied")
    require(environment in site["environments"], "not_found")
    links = dict(_links(site["environments"][environment]))
    containers = _containers(sorted({v["container"] for v in links.values() if "container" in v}),
                             instances=instances)
    units = _units(sorted({v["unit"] for v in links.values() if "unit" in v}))
    return dict(states={
        key: (containers.get(v["container"], "unknown") if "container" in v
              else units.get(v["unit"], "unknown"))
        for key, v in links.items()
    })
