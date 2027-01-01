"""Site-allocated Docker replicas. No container names, ports or Docker flags from callers."""

import http.client
import ipaddress
import socket
import time
import re
import ssl
from contextlib import nullcontext
from pathlib import Path

from manager.ingress import path
from providers import runtime as rt, state_mounts
from sdk.contract import Refusal, digest, label, require


def _name(value):
    require(isinstance(value, str) and re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", value)
            and len(value) <= 63, "invalid_replica_name")
    return value


def _port(value):
    require(type(value) is int and 0 < value <= 65535, "invalid_port")
    return value


def _directory(value):
    # Docker parses --mount as CSV. Only accept an existing, unambiguous site path.
    require(isinstance(value, str) and not re.search(r'[,"\x00-\x1f]', value),
            "invalid_replica_directory")
    root = Path(value)
    try:
        require(root.is_absolute() and root.parent != root and root.is_dir()
                and root.resolve(strict=True) == root, "invalid_replica_directory")
    except (OSError, RuntimeError):
        raise Refusal("invalid_replica_directory") from None
    return root


def _mounts(conf, members):
    config = _directory(conf["config_dir"]) if "config_dir" in conf else None
    configs = {config} if config else set()
    writable, mounts = [], []
    for member in members:
        own = _directory(member["config_dir"]) if "config_dir" in member else config
        binds = {}
        if own:
            configs.add(own)
            binds["/run/loom"] = (str(own), False)
        if "data_dir" in member:
            data = _directory(member["data_dir"])
            writable.append(data)
            binds["/var/lib/loom"] = (str(data), True)
        mounts.append(binds)
    # A writable mount must not expose a peer's state or bypass a read-only mount.
    for index, data in enumerate(writable):
        for other in (*configs, *writable[:index]):
            require(not data.is_relative_to(other) and not other.is_relative_to(data),
                    "overlapping_replica_directories")
    return mounts


def _probe_tls(conf):
    ca = conf.get("probe_ca")
    require(isinstance(ca, str) and Path(ca).is_absolute(), "invalid_probe_ca")
    try:
        # Supplying the CA explicitly avoids fallback to the host trust store.
        return ssl.create_default_context(cafile=ca)
    except (OSError, ValueError):
        raise Refusal("invalid_probe_ca") from None


def validate(conf, shape):
    """Validate all slots before touching even the first member."""
    require(type(shape) is dict and (shape.get("protocol", "http") in ("http", "https", "websocket")
            or shape.get("protocol") == "tcp" and conf.get("internal")),
            "unsupported_replica_probe")
    port = _port(shape.get("port"))
    require(_port(conf.get("container_port", port)) == port, "endpoint_port_mismatch")
    if shape.get("protocol") != "tcp":
        path(shape.get("health"))
    _name(conf.get("network"))
    members = conf.get("members")
    require(type(members) is list and members, "invalid_replicas")
    if "graceful_stop_seconds" in conf:
        seconds = conf["graceful_stop_seconds"]
        require(len(members) >= 2 and type(seconds) is int and 0 < seconds <= 120,
                "invalid_graceful_stop")
    hosts, ports = set(), set()
    for member in members:
        require(type(member) is dict, "invalid_replicas")
        hosts.add(_name(member.get("name")))
        if conf.get("internal"):
            require("port" not in member and shape.get("protocol") != "https", "invalid_port")
        else:
            ports.add(_port(member.get("port")))
    require(len(hosts) == len(members) and (conf.get("internal") or len(ports) == len(members)),
            "duplicate_replica")
    wait = conf.get("wait", 12)
    require(type(wait) is int and 0 < wait <= 120, "invalid_wait")
    tls = _probe_tls(conf) if shape.get("protocol") == "https" else None
    return _mounts(conf, members), tls


def _slots(site, dep, unit, conf, shape):
    mounts, tls = validate(conf, shape)
    scheme = "https" if tls else "http"
    namespace = _name(site["network"].get("namespace"))
    require(conf["network"].startswith(namespace + "-"), "foreign_network")
    require(shape.get("unit", unit) == unit, "endpoint_unit_mismatch")
    count = dep.get("replicas", len(conf["members"]))
    require(type(count) is int and 0 < count <= len(conf["members"]), "scale_unsupported")
    entries = state_mounts.layout(dep, unit, conf, mounts[0])
    owner = label(dep["deployment"])
    base = namespace + "-app-" + digest([owner, label(unit)])[:16]
    result = []
    for index, member in enumerate(conf["members"]):
        name = _name(base + "-" + member["name"])
        labels = {
            "loom.deployment": name, "loom.namespace": namespace,
            "loom.owner": owner, "loom.unit": unit, "loom.member": member["name"],
            "loom.project": label(dep["project"]), "loom.environment": label(dep["environment"]),
        }
        result.append(dict(
            name=name, member=member["name"], labels=labels, active=index < count,
            state=entries if index == 0 else [],
            address=f'{name}:{shape["port"]}', network=conf["network"],
            port=shape["port"], local=member.get("port"), wait=conf.get("wait", 12),
            graceful_stop_seconds=dep.get("rolling", {}).get(
                "drain_timeout", conf.get("graceful_stop_seconds", 90 if entries else None)),
            stable=dep.get("rolling", {}).get("min_ready_seconds", 0),
            mounts=mounts[index], tls=tls, restricted=conf.get("restricted", False),
            probe=(shape.get("health") if conf.get("internal") else
                   f'{scheme}://127.0.0.1:{member["port"]}{shape["health"]}'),
        ))
    return result


def backends(site, dep, unit, conf, shape):
    """Stable, internal gateway targets. Call verify before admitting traffic."""
    return {s["member"]: s["address"] for s in _slots(site, dep, unit, conf, shape)
            if s["active"]}


def _image(value):
    require(isinstance(value, str) and re.fullmatch("sha256:[0-9a-f]{64}", value), "bad_image")
    return value


def _owned(slot):
    row = rt.current(slot["name"])
    if row is None:
        return None
    labels = row["Config"].get("Labels") or {}
    host = row["HostConfig"]
    require(
        row.get("Name") == "/" + slot["name"] and re.fullmatch("[0-9a-f]{64}", row.get("Id", ""))
        and all(labels.get(k) == v for k, v in slot["labels"].items()), "foreign_container",
    )
    expected = {} if slot["local"] is None else {
        f'{slot["port"]}/tcp': [{"HostIp": "127.0.0.1", "HostPort": str(slot["local"])}]
    }
    require(
        host["NetworkMode"] == slot["network"] and (host["PortBindings"] or {}) == expected,
        "replica_slot_changed",
    )
    if slot.get("state"):
        state_mounts.verify(slot["state"], row, slot["mounts"])
    else:
        mounts = row.get("Mounts", [])
        require(
            len(mounts) == len(slot["mounts"])
            and all(m.get("Type") == "bind" and type(m.get("RW")) is bool for m in mounts)
            and {m.get("Destination"): (m.get("Source"), m["RW"]) for m in mounts} == slot["mounts"],
            "replica_mount_changed",
        )
    _image(row["Image"])
    return row


def _internal_probe(row, slot):
    # Only the address Docker assigned to the verified replica on its single
    # internal bridge is eligible. No DNS, proxy, redirects or published ports.
    networks = row["NetworkSettings"]["Networks"]
    require(set(networks) == {slot["network"]}, "replica_slot_changed")
    try:
        ip = ipaddress.IPv4Address(networks[slot["network"]]["IPAddress"])
    except ValueError:
        raise Refusal("invalid_probe") from None
    require(any(ip in ipaddress.ip_network(net) for net in (
        "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")), "invalid_probe")
    end = time.monotonic() + slot["wait"]
    while True:
        if slot["probe"] is None:
            try:
                with socket.create_connection((str(ip), slot["port"]), timeout=1):
                    return
            except OSError:
                require(time.monotonic() < end, "health_failed")
                time.sleep(.25)
                continue
        client = http.client.HTTPConnection(str(ip), slot["port"], timeout=1)
        try:
            client.request("GET", slot["probe"])
            if 200 <= client.getresponse().status < 300:
                return
        except (OSError, http.client.HTTPException):
            pass
        finally:
            client.close()
        require(time.monotonic() < end, "health_failed")
        time.sleep(0.25)


def _check(slot, image=None, expected_id=None):
    row = _owned(slot)
    require(row and row["State"]["Running"], "health_failed")
    require(image is None or row["Image"] == image, "wrong_image")
    require(expected_id is None or row["Id"] == expected_id, "replica_changed")
    if slot["local"] is None:
        _internal_probe(row, slot)
    elif slot["tls"] is None:
        rt.probe(slot["probe"], slot["wait"])
    else:
        rt.probe(slot["probe"], slot["wait"], tls=slot["tls"])
    actual = _owned(slot)
    require(actual and actual["Id"] == row["Id"] and actual["State"]["Running"],
            "replica_changed")
    return actual


def verify(site, dep, unit, conf, shape):
    for slot in _slots(site, dep, unit, conf, shape):
        if slot["active"]:
            _check(slot)


def _create(slot, artifact):
    labels = [v for k, value in slot["labels"].items() for v in ("--label", k + "=" + value)]
    mounts = state_mounts.flags(slot.get("state", []))
    for target, (source, writable) in slot["mounts"].items():
        flags = "" if writable else ",readonly"
        mounts.extend(("--mount", f"type=bind,source={source},target={target}{flags}"))
    if slot["local"] is None:
        verified = rt.docker("network", "inspect", "--format",
                             "{{.Internal}} {{.Driver}} {{.Name}}", slot["network"])
        require(verified == "true bridge " + slot["network"], "invalid_replica_network")
    return rt.docker(
        "run", "-d", "--name", slot["name"], "--network", slot["network"],
        "--restart", "unless-stopped", "--security-opt", "no-new-privileges",
        "--pull", "never",
        *([] if slot["local"] is None else
          ["-p", f'127.0.0.1:{slot["local"]}:{slot["port"]}']),
        *(["--memory", "512m", "--cpus", "1", "--pids-limit", "256",
           "--log-opt", "max-size=10m", "--log-opt", "max-file=3"]
          if slot.get("restricted") else []),
        *mounts, *labels, artifact,
    )


def _stop_gracefully(slot, row):
    # Bound the client only. Docker must never escalate a slow exit to SIGKILL.
    if row["State"]["Running"]:
        rt.docker("stop", "--time", "-1", row["Id"], timeout=slot["graceful_stop_seconds"])
    stopped = _owned(slot)
    require(stopped and stopped["Id"] == row["Id"] and not stopped["State"]["Running"],
            "replica_changed")


def _roll(slot, old, artifact, op, config, peers=()):
    from providers import gateway

    previous = old and old["Image"]
    if old and previous == artifact and old["State"]["Running"] and op != "restart":
        return _check(slot, artifact, old["Id"])
    if old and previous != artifact:
        require(op == "apply", "wrong_image")
    graceful = slot["graceful_stop_seconds"] is not None
    drain_options = {}

    def verify_capacity():
        require(peers, "health_failed")
        for other, row in peers:
            require(row, "health_failed")
            _check(other, row["Image"], row["Id"])

    def admit(cid):
        result = _check(slot, artifact, cid)
        if slot["stable"]:
            time.sleep(slot["stable"])
            result = _check(slot, artifact, cid)
        return result

    if graceful and old and old["State"]["Running"]:
        require(config, "gateway_not_configured")
        verify_capacity()
        drain_options["graceful_id"] = old["Id"]
    # Stop/undeploy and scale-in are pre-drained by the ingress controller.
    with gateway.drain(config, slot["address"], **drain_options) if config else nullcontext():
        if drain_options:
            verify_capacity()
        if graceful and old:
            _stop_gracefully(slot, old)
        if old and previous == artifact:
            rt.docker("restart" if old["State"]["Running"] and not graceful else "start", old["Id"])
            return admit(old["Id"])
        flags = () if graceful else ("-f",)
        if old:
            rt.docker("rm", *flags, old["Id"])
        try:
            cid = _create(slot, artifact)
            return admit(cid)
        except Refusal as error:
            if not old or error.code == "outcome_unknown":
                raise
            # Restore this slot before re-admitting traffic. The executor decides
            # whether the other successful slots must roll back too.
            try:
                failed = _owned(slot)
                if failed:
                    require(failed["Image"] == artifact, "replica_changed")
                    if graceful:
                        _stop_gracefully(slot, failed)
                    rt.docker("rm", *flags, failed["Id"])
                cid = _create(slot, previous)
                _check(slot, previous, cid)
            except Refusal:
                raise Refusal("outcome_unknown") from None
            raise


def action(site, dep, unit, conf, op, artifact, shape):
    """Roll one member at a time. Only mutate pinned IDs of fully owned slots."""
    require(op in ("apply", "probe", "scale", "start", "restart", "stop", "undeploy"),
            "unsupported_replica_operation")
    _image(artifact)
    slots = _slots(site, dep, unit, conf, shape)
    existing = [(slot, _owned(slot)) for slot in slots]
    if op == "probe":
        for slot, row in existing:
            if slot["active"]:
                _check(slot, artifact)
            else:
                require(not row, "replica_count_changed")
        return
    if op not in ("stop", "undeploy"):
        gateway = site["network"].get("gateway")
        require(gateway or not dep.get("ingress"), "gateway_not_configured")
        for index, (slot, row) in enumerate(existing):
            if slot["active"]:
                state_mounts.prepare(slot["state"], row, slot["mounts"],
                                     initial=op == "apply" and dep.get("state") == "new")
                # The previous member may already be running a new image and ID.
                peers = [p for i, p in enumerate(existing) if i != index and p[0]["active"]]
                actual = _roll(slot, row, artifact, op, gateway, peers)
                existing[index] = slot, actual
    for slot, row in reversed(existing):
        if not row:
            continue
        if op == "stop":
            if row["State"]["Running"]:
                rt.docker("stop", row["Id"])
        elif op == "undeploy" or not slot["active"]:
            rt._discard_container(row, slot.get("state"))
