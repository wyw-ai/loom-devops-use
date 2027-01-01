"""Per-unit private state. Only the site declares paths, volumes and device details."""

import os
import re
import secrets
from pathlib import Path, PurePosixPath

from providers import runtime as rt
from sdk.contract import Refusal, digest, fields, label, loads, require


def _path(value, *, target=False):
    cls = PurePosixPath if target else Path
    require(isinstance(value, str) and not re.search(r'[,"\x00-\x1f]', value)
            and not value.startswith("//"), "invalid_state_path")
    path = cls(value)
    require(path.is_absolute() and path.parent != path and ".." not in path.parts
            and str(path) == value, "invalid_state_path")
    return path


def _overlap(a, b):
    return a.is_relative_to(b) or b.is_relative_to(a)


def _validate(spec):
    fields(spec, "kind", "new candidates target targets")
    identity = spec["kind"] == "identity"
    require(identity or spec["kind"] == "data", "invalid_state_kind")
    targets = spec.get("targets") if identity else [spec.get("target")]
    require(("target" if identity else "targets") not in spec
            and type(targets) is list and 0 < len(targets) <= 8, "invalid_state_target")
    for target in targets:
        _path(target, target=True)
    if "new" in spec:
        new = spec["new"]
        if identity:
            fields(new, "root")
            _path(new["root"])
        else:
            fields(new, "type", "root")
            if new["type"] == "bind":
                _path(new.get("root"))
            else:
                require(new == {"type": "volume"}, "invalid_state_type")
    candidates = spec.get("candidates", {})
    require(type(candidates) is dict and (candidates or "new" in spec), "invalid_state_candidates")
    for ref, entry in candidates.items():
        label(ref)
        fields(entry, "source hostname mac" if identity else "source type", "name")
        name = entry.get("name", ref)
        require(isinstance(name, str) and 0 < len(name.strip()) <= 128, "invalid_state_name")
        if identity:
            _path(entry["source"])
            require(isinstance(entry["hostname"], str)
                    and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]{0,62}", entry["hostname"])
                    and isinstance(entry["mac"], str)
                    and re.fullmatch(r"[a-fA-F0-9][02468aceACE](?::[a-fA-F0-9]{2}){5}", entry["mac"])
                    and entry["mac"] != "00:00:00:00:00:00", "invalid_state_identity")
        elif entry["type"] == "bind":
            _path(entry["source"])
        else:
            require(entry["type"] == "volume" and isinstance(entry["source"], str)
                    and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{1,126}", entry["source"]),
                    "invalid_state_volume")


def _entry(spec, selection):
    """Rebuild the runtime details from a pinned selection, never from user arguments."""
    identity = spec["kind"] == "identity"
    fresh = selection["strategy"] == "new"
    if fresh:
        template = spec.get("new")
        name = selection["id"]
        require(template and re.fullmatch("ld-state-[a-f0-9]{28}", name), "state_mount_changed")
        source = str(_path(template["root"]) / name) if "root" in template else name
    else:
        template = spec.get("candidates", {}).get(selection["ref"])
        require(template, "state_mount_changed")
        source = template["source"]
    entry = dict(source=source, fresh=fresh, type=template.get("type", "bind"),
                 targets=spec["targets"] if identity else [spec["target"]])
    if identity:
        if fresh:
            mac = "02:" + ":".join(re.findall("..", digest(name)[:10]))
            entry.update(hostname=name, mac=mac)
        else:
            entry.update(hostname=template["hostname"], mac=template["mac"].lower())
    return entry


def layout(dep, unit, conf, mounts):
    """Check both preview and execution, including config drift and scale changes."""
    specs = conf.get("state_mounts", {})
    pinned = dep.get("state_mounts", {}).get(unit, {})
    require(type(specs) is dict and specs.keys() == pinned.keys(), "state_mount_changed")
    if not specs:
        return []
    require(conf.get("provider") == "docker" and not {"managed_compose", "observation"} & conf.keys()
            and dep.get("replicas", len(conf.get("members", [None]))) == 1,
            "state_requires_single_instance")
    entries = []
    targets = [PurePosixPath(t) for t in mounts]
    for key, spec in specs.items():
        _validate(spec)
        entry = _entry(spec, pinned[key])
        require(digest(entry) == pinned[key]["fingerprint"], "state_mount_changed")
        entry["pin"] = pinned[key]
        for target in entry["targets"]:
            path = PurePosixPath(target)
            require(not any(_overlap(path, t) for t in targets), "overlapping_state_targets")
            targets.append(path)
        entries.append(entry)
    require(sum("mac" in e for e in entries) <= 1, "duplicate_state_identity")
    _validate_paths(entries, mounts)
    return entries


def _validate_paths(entries, mounts, volumes=None):
    paths = [Path(path) for path, _ in mounts.values()]
    for e in entries:
        path = e["source"] if e["type"] == "bind" else (volumes or {}).get(e["source"])
        if path:
            path = Path(path)
            require(not any(_overlap(path, p) for p in paths), "overlapping_state_sources")
            paths.append(path)
    return paths[len(mounts):]


def resolve(db, site, grant, slot, dep, requested):
    """Preview without accessing Docker. Only opaque refs and names leave this API."""
    units = slot.get("units", {})
    specs = {u: c["state_mounts"] for u, c in units.items() if c.get("state_mounts")}
    previous = dep.get("state_mounts", {})
    if not specs and not previous and not requested:
        return {}, []
    require(grant.sees(dep), "denied")
    choices, selected = [], {}
    try:
        for unit, items in specs.items():
            label(unit)
            require(type(items) is dict, "invalid_state_mounts")
            for key, spec in items.items():
                label(key)
                _validate(spec)
                options = ["auto"]
                if "new" in spec:
                    options.append("new")
                candidates = [dict(ref=r, name=v.get("name", r))
                              for r, v in spec.get("candidates", {}).items()]
                if candidates:
                    options.append("reuse")
                choices.append(dict(unit=unit, key=key, kind=spec["kind"], strategy="auto",
                                    options=options, candidates=candidates))
        if requested is None:
            requested = {}
        require(type(requested) is dict and requested.keys() <= specs.keys()
                and all(type(v) is dict and v.keys() <= specs[u].keys()
                        for u, v in requested.items()), "invalid_state_selection")
        require(not ("compose" in slot or "data_service" in slot or "local_service" in slot),
                "unsupported_state_provider")
        deployments = db.all("deployment")
        old = deployments.get(dep["deployment"], {})
        claims = {claim for ref, d in deployments.items()
                  if ref != dep["deployment"] and d["state"] != "removed"
                  for group in d.get("state_mounts", {}).values()
                  for pin in group.values() for claim in pin["claims"]}
        for choice in choices:
            unit, key = choice["unit"], choice["key"]
            spec = specs[unit][key]
            value = requested.get(unit, {}).get(key, {"strategy": "auto"})
            fields(value, "strategy", "ref")
            strategy = value["strategy"]
            require(strategy in choice["options"] and ("ref" not in value or strategy == "reuse"),
                    "invalid_state_selection")
            prior = previous.get(unit, {}).get(key)
            if prior:
                choice.update(retained=True, strategy="auto", options=["auto"])
                require(strategy == "auto" or strategy == "reuse" and prior["strategy"] == "reuse"
                        and value.get("ref") == prior["ref"], "state_change_requires_handoff")
                pin = prior
            else:
                if strategy == "auto":
                    require(not choice["candidates"], "state_selection_required")
                    strategy = "new"
                pin = dict(kind=spec["kind"], strategy=strategy)
                if strategy == "reuse":
                    refs = spec["candidates"]
                    ref = value.get("ref", next(iter(refs)) if len(refs) == 1 else None)
                    require(isinstance(ref, str) and ref in refs, "invalid_state_selection")
                    pin["ref"] = ref
                else:
                    seed = [str(db.site_id), dep["deployment"], unit, key, old.get("state_mounts")]
                    pin["id"] = "ld-state-" + digest(seed)[:28]
                entry = _entry(spec, pin)
                pin.update(fingerprint=digest(entry), claims=[digest([k, entry[k]])
                           for k in ("source", "mac") if k in entry])
            if not prior:
                choice["strategy"] = pin["strategy"]
            if "ref" in pin:
                choice["ref"] = pin["ref"]
            require(not claims.intersection(pin["claims"]), "state_in_use")
            claims.update(pin["claims"])
            selected.setdefault(unit, {})[key] = pin
        require(dep.get("state") == "new" or previous == selected, "state_change_requires_handoff")
        for unit in specs:
            layout(dict(dep, state_mounts=selected), unit, units[unit], {})
        return selected, choices
    except Refusal as error:
        error.details["state_choices"] = choices
        raise


def flags(entries):
    result = []
    for entry in entries:
        if "mac" in entry:
            result.extend(["--hostname", entry["hostname"], "--mac-address", entry["mac"]])
        for target in entry["targets"]:
            mount = f'type={entry["type"]},source={entry["source"]},target={target}'
            result.extend(["--mount", mount + (",readonly" if "mac" in entry else "")])
    return result


def verify(entries, row, mounts):
    """Pin the existing container before replacement, and verify again on admit."""
    expected = {t: ("bind", path, rw) for t, (path, rw) in mounts.items()}
    for entry in entries:
        if "mac" in entry:
            networks = row["NetworkSettings"]["Networks"]
            # A stopped Docker container can have an empty runtime network address.
            macs = {n.get("MacAddress", "").lower() for n in networks.values()} - {""}
            require(row["Config"]["Hostname"] == entry["hostname"]
                    and (macs == {entry["mac"]} or not row["State"]["Running"] and not macs),
                    "state_mount_changed")
        for target in entry["targets"]:
            expected[target] = entry["type"], entry["source"], "mac" not in entry
    actual = row.get("Mounts", [])
    require(len(actual) == len(expected)
            and {m["Destination"]: (m["Type"], m.get("Name" if m["Type"] == "volume" else "Source"),
                                    m["RW"]) for m in actual} == expected, "state_mount_changed")


def _inventory():
    # Read only mount and network metadata. A stopped peer can still be restarted.
    ids = rt.docker("ps", "-aq", "--no-trunc").splitlines()
    if not ids:
        return []
    fmt = ('{"id":{{json .Id}},"mounts":{{json .Mounts}},'
           '"networks":{{json .NetworkSettings.Networks}}}')
    return [loads(line) for line in rt.docker("inspect", "--type", "container", "--format",
                                               fmt, *ids).splitlines()]


def _volumes(entries, peers):
    names = {e["source"] for e in entries if e["type"] == "volume"}
    names.update(m["Name"] for peer in peers for m in peer["mounts"] or []
                 if m["Type"] == "volume")
    if not names:
        return {}, {}
    existing = names.intersection(rt.docker("volume", "ls", "-q").splitlines())
    if not existing:
        return {}, {}
    paths, metadata = {}, {}
    for v in loads(rt.docker("volume", "inspect", *sorted(existing))):
        opts = v.get("Options") or {}
        if any(e["type"] == "volume" and e["source"] == v["Name"] for e in entries):
            require(v["Driver"] == "local" and (not opts or (
                opts.get("type") == "none" and opts.get("o") == "bind" and opts.get("device"))),
                "invalid_state_volume")
            if opts:
                _path(opts["device"])
            metadata[v["Name"]] = v
        # Local named volumes can be an alias for a plain bind mount.
        paths[v["Name"]] = opts.get("device") or v["Mountpoint"]
    return paths, metadata


def _existing(path, identity=False):
    require(path.resolve(strict=True) == path and (path.is_file() if identity else path.is_dir()),
            "invalid_state_path")
    if identity:
        require(path.stat().st_size in (32, 33), "invalid_state_identity")
        content = path.read_bytes()
        require(re.fullmatch(b"[a-fA-F0-9]{32}\n?", content), "invalid_state_identity")
        return digest(content.strip().decode("ascii"))
    metadata = path.stat()
    return digest([metadata.st_dev, metadata.st_ino])


def _pin_source(entry, volumes):
    """Pin source identity on first use. A reused name alone cannot prove continuity."""
    name = entry["source"]
    if entry["type"] == "volume":
        require(name in volumes, "state_missing")
        row = volumes[name]
        if entry["fresh"]:
            require((row.get("Labels") or {}).get("loom.state") == name, "state_mount_changed")
        proof = digest([row.get(k) for k in ("Name", "CreatedAt", "Mountpoint", "Driver", "Options")])
    else:
        proof = _existing(_path(name), "mac" in entry)
    pin = entry["pin"]
    require(pin.setdefault("proof", proof) == proof, "state_mount_changed")


def prepare(entries, row, mounts, *, initial):
    """Executor leader only. Check every source before provisioning any new state."""
    if not entries:
        return
    if row:
        verify(entries, row, mounts)
    peers = [p for p in _inventory() if not row or p["id"] != row["Id"]]
    volumes, existing = _volumes(entries, peers)
    paths = _validate_paths(entries, mounts, volumes)
    names = {e["source"] for e in entries if e["type"] == "volume"}
    macs = {e["mac"] for e in entries if "mac" in e}
    for peer in peers:
        require(not any(n.get("MacAddress", "").lower() in macs
                        for n in (peer["networks"] or {}).values()), "state_in_use")
        for mount in peer["mounts"] or []:
            if mount["Type"] not in ("volume", "bind"):
                continue
            name = mount.get("Name")
            path = volumes.get(name, mount["Source"])
            require(name not in names and not any(_overlap(Path(path), p) for p in paths),
                    "state_in_use")
    create = []
    try:
        for entry in entries:
            source = entry["source"]
            fresh = initial and entry["fresh"] and not row
            if entry["type"] == "volume":
                if fresh:
                    require(source not in existing, "state_in_use")
            else:
                path = _path(source)
                if fresh:
                    _existing(path.parent)
                    require(not os.path.lexists(path), "state_in_use")
            if fresh:
                create.append(entry)
            else:
                _pin_source(entry, existing)
        for entry in create:
            source = entry["source"]
            if entry["type"] == "volume":
                rt.docker("volume", "create", "--driver", "local", "--label", "loom.state=" + source,
                          source)
                existing[source] = loads(rt.docker("volume", "inspect", source))[0]
            elif "mac" in entry:
                with Path(source).open("xb") as f:
                    f.write(secrets.token_hex(16).encode("ascii") + b"\n")
                Path(source).chmod(0o444)
            else:
                Path(source).mkdir(mode=0o700)
            _pin_source(entry, existing)
    except (OSError, RuntimeError):
        raise Refusal("state_path_unavailable") from None
