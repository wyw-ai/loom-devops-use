"""Site policy, endpoint allocation and safe diagnostics for managed return paths."""
import base64
import ipaddress
import re

from sdk.contract import Refusal, digest, label, require


TRANSPORTS = ("wireguard", "frp_tcp", "frp_websocket", "direct")
PRIVATE = tuple(ipaddress.IPv4Network(cidr) for cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def method(line):
    name = line.get("transport", "frp")
    return "frp_tcp" if name == "frp" else name


def direct_origin(conf, env):
    value = conf.get("direct_origins", {}).get(env)
    try:
        address = ipaddress.IPv4Address(value) if isinstance(value, str) else None
    except ValueError:
        return None
    if address and (any(address in net for net in PRIVATE) or
                    (conf.get("allow_loopback") and address.is_loopback)):
        return str(address)


def transport_options(site, grant):
    conf = site.get("edge_control", {})
    choices = conf.get("transports", list(TRANSPORTS))
    default = conf.get("default_transport", "wireguard")
    require(isinstance(choices, list) and choices and all(t in TRANSPORTS for t in choices)
            and len(set(choices)) == len(choices) and default in choices, "invalid_transport_settings")
    envs = site.get("environments", {})
    direct = [k for k in conf.get("environments", envs) if k in envs and not envs[k].get("taken_over")
              and grant.has("environments", k) and direct_origin(conf, k)] if "direct" in choices else []
    return dict(transports=choices, default_transport=default, direct_environments=direct,
                default_control_port=conf.get("control_port", 7000))


def _pair(conf, net):
    try:
        pool = ipaddress.IPv4Network(conf.get("wireguard_pool", "10.245.0.0/16"))
    except (TypeError, ValueError):
        raise Refusal("invalid_wireguard_pool") from None
    require(pool.prefixlen <= 30 and any(pool.subnet_of(n) for n in PRIVATE), "invalid_wireguard_pool")
    taken = {line[k] for line in net["lines"].values() for k in ("edge_ip", "origin_ip") if k in line}
    taken.update(conf.get("direct_origins", {}).values())
    taken.update(r["address"] for r in net["edges"].values())
    for block in pool.subnets(new_prefix=30):
        a, b = str(block[1]), str(block[2])
        if a not in taken and b not in taken:
            return a, b
    raise Refusal("wireguard_pool_exhausted")


def line_id(edge, env, dedicated=""):
    return "line-" + digest([edge, env, dedicated])[:18]


def occupied(net, edge):
    ports = {net["edges"][edge]["control_port"]}
    for row in net["lines"].values():
        if row["edge"] == edge:
            ports.update((row["control_port"], row["remote_port"]))
    return ports


def control_port(conf, port):
    require(type(port) is int and 1 <= port <= 65535, "invalid_port")
    require(port >= conf.get("min_port", 1024) and port not in (22, 65533)
            and port not in conf.get("reserved_ports", []), "port_denied")
    require(port not in conf.get("ports", [80, 443]), "port_conflict")
    return port


def _free(net, conf, edge, exclude=()):
    start = conf.get("tunnel_port_start", 24300)
    busy = occupied(net, edge) | set(exclude) | {22, 65533}
    busy.update(l["local_port"] for l in net["lines"].values())
    busy.update(r["port"] for r in net["routes"].values())
    busy.update(conf.get("reserved_ports", []))
    busy.update(conf.get("ports", [80, 443]))
    for port in range(max(start, conf.get("min_port", 1024)), min(start+1024, 65536)):
        if port not in busy:
            yield port
    raise Refusal("tunnel_capacity_exhausted")


def _allocate(net, conf, edge, env, dedicated, mode, port, old=None, parent=None, reserved=()):
    key = line_id(edge, env, dedicated)
    if mode == "direct":
        require(port is None, "direct_has_no_control_port")
        port = 0
    elif parent and mode == "wireguard":
        port = parent["control_port"]
    else:
        default = net["edges"][edge]["control_port"]
        taken = set(reserved)
        for line in net["lines"].values():
            if line["edge"] == edge:
                taken.update((line["control_port"], line["remote_port"]))
            taken.add(line["local_port"])
        if port is None:
            port = default if default not in taken else next(_free(net, conf, edge, reserved))
        control_port(conf, port)
        require(port not in taken, "port_conflict")
    free = _free(net, conf, edge, [port, *reserved])
    local = old["local_port"] if old else next(free)
    remote = old["remote_port"] if old else next(free)
    line = dict(id=key, edge=edge, environment=env, transport=mode, dedicated=dedicated,
                local_port=local, remote_port=remote, control_port=port)
    if mode == "wireguard":
        owner = parent or (old if old and method(old) == mode else None)
        a, b = (owner["edge_ip"], owner["origin_ip"]) if owner else _pair(conf, net)
        line.update(peer_id=line_id(edge, env), edge_ip=a, origin_ip=b)
    elif mode == "direct":
        addr = direct_origin(conf, env)
        require(addr, "direct_origin_required")
        line.update(origin_address=addr)
    net["lines"][key] = line
    return line


def bind(net, site, grant, edge, env, dedicated="", *, changes=None, authorize_route=None):
    """All routes share the association's method. Raw listeners own their data port."""
    require(grant.has("edges", label(edge)), "edge_denied")
    require(edge in net["edges"] and label(env) in site["environments"]
            and grant.has("environments", env), "line_denied")
    conf = site["edge_control"]
    require(env in conf.get("environments", site["environments"])
            and not site["environments"][env].get("taken_over"), "line_denied")
    lines = net["lines"]
    key = line_id(edge, env)
    old = lines.get(key)
    group = [v for v in lines.values() if v["edge"] == edge and v["environment"] == env]
    existing = old or (group[0] if group else None)
    changes = changes or {}
    opts = transport_options(site, grant)
    mode = changes.get("transport", method(existing) if existing else opts["default_transport"])
    require(mode in TRANSPORTS, "unsupported_transport")
    require(mode in opts["transports"], "transport_denied")
    port = changes.get("control_port")
    if "control_port" in changes:
        require(mode != "direct", "direct_has_no_control_port")
        control_port(conf, port)
    if port is None and old and mode != "direct" and old["control_port"]:
        port = old["control_port"]
    if not old or method(old) != mode or port != (old["control_port"] or None) or (
            mode == "direct" and old.get("origin_address") != direct_origin(conf, env)):
        grant.approved("manage_network", dict(environment=env))
        if group:
            for rule in net["routes"].values():
                if rule["environment"] == env and edge in rule["edges"]:
                    require(authorize_route is not None, "route_denied")
                    authorize_route(rule)
        reserved = {p for v in group for p in (v["local_port"], v["remote_port"])}
        for v in group:
            del lines[v["id"]]
        parent = _allocate(net, conf, edge, env, "", mode, port, old, reserved=reserved)
        for v in sorted(group, key=lambda x: x["id"]):
            if v["dedicated"]:
                _allocate(net, conf, edge, env, v["dedicated"], mode, None, v, parent, reserved)
    if dedicated:
        child = line_id(edge, env, dedicated)
        if child not in lines:
            grant.approved("manage_network", dict(environment=env))
            _allocate(net, conf, edge, env, dedicated, mode, None, parent=lines[key])
        return child
    return key


def line_effect(before, net, changes):
    if not changes.get("environment") or not changes.get("edge"):
        return {}
    edge, env = changes["edge"], changes["environment"]
    key = line_id(edge, env)
    if key not in net["lines"]:
        return {}
    line = net["lines"][key]
    ports = sorted({l["control_port"] for l in net["lines"].values()
                    if l["edge"] == edge and l["environment"] == env and l["control_port"]})
    effect = dict(control_ports=ports, edge=edge, environment=env, transport=method(line),
                  control_port=line["control_port"], local_port=line["local_port"],
                  affected_routes=sum(edge in r["edges"] and r["environment"] == env
                                      for r in net["routes"].values()))
    old = before["lines"].get(key)
    if old:
        effect.update(previous_transport=method(old), previous_control_port=old["control_port"])
    return dict(line=effect)


def valid_public_key(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9+/]{43}=", value):
        return False
    raw = base64.b64decode(value)
    return raw != bytes(32) and base64.b64encode(raw).decode("ascii") == value


HINTS = {
    "awaiting_install": "请在公网节点执行一次性安装命令，等待首次回调。",
    "edge_runtime_upgrade": "节点运行端版本过旧，请升级节点程序后再核验。",
    "wireguard_linux_required": "WireGuard 需要 Linux 内核支持。可显式改选 FRP TCP。",
    "wireguard_tools_missing": "请在缺少工具的一端安装 wireguard-tools 和 iproute2，或改选 FRP TCP。",
    "wireguard_permission": "请为专用网关提供网络管理权限（NET_ADMIN），或改选 FRP TCP。",
    "wireguard_key_error": "请检查网关状态目录的写入权限。不要上传私钥。",
    "wireguard_peer_pending": "等待对端交换公钥，请检查两端接入状态。",
    "wireguard_peer_invalid": "对端公钥无效，请核对节点身份和网关状态。",
    "wireguard_address_conflict": "隧道网段与已有路由冲突，请调整站点地址池并重新分配。",
    "wireguard_interface_conflict": "发现不属于本线路的同名网卡，请检查节点配置。",
    "wireguard_config_failed": "请核对两端 WireGuard 内核支持、工具和网络管理权限。",
    "wireguard_port_busy": "UDP 监听端口被占用，请选择其他端口。",
    "wireguard_unreachable": "请检查公网节点的 UDP 入站、环境出口及 WireGuard 握手。",
    "direct_unreachable": "请检查公网节点到环境的私网路由和回源端口。",
    "direct_bind_failed": "环境网关无法绑定准入地址，请检查地址及端口占用。",
    "frp_exit": "FRP 退出，请检查端口占用及程序版本。",
    "frp_install_retry": "FRP 暂不可用，请检查下载条件或配置离线程序。",
    "frp_binary_missing": "未找到可信 FRP 程序，请检查站点安装目录。",
    "line_unreachable": "线路尚未连通，请检查对应入站端口、环境出口及网关状态。",
    "syncing": "等待两端应用最新配置并完成端到端探测。",
}


def added_lines(before, net):
    """Expose only the new paths needed by an implicit route or DNS change."""
    paths = {}
    for key in net["lines"].keys() - before["lines"].keys():
        line = net["lines"][key]
        pair = (line["edge"], line["environment"], method(line))
        ports = paths.setdefault(pair, set())
        if line["control_port"]:
            ports.add(line["control_port"])
    return [dict(edge=edge, environment=env, transport=mode, control_ports=sorted(ports))
            for (edge, env, mode), ports in sorted(paths.items())]
