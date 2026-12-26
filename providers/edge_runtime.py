"""Loom public edge and environment connector. Standalone Python 3.10+.

This file is the downloadable client. The manager sends typed routing data,
never shell commands, binary locations or local filenames. Environment
channels use WireGuard, trusted direct IPs, or supervised FRP pairs.
"""
import argparse
import asyncio
import base64
import collections
import contextlib
import hashlib
import hmac
import ipaddress
import json
import os
import platform
import re
import secrets
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path


VERSION = "3.0"
FRP = "0.72.1"
# Immutable release asset checksums from fatedier/frp v0.72.1.
CHECKSUMS = {
    "windows_amd64": "a84999c49c57a6a984b294b569b4432529a526d3772e213da21eb8a2802f4e25",
    "windows_arm64": "3f32faa3c893a044372fd028f4fd52458d5b048337692d92bad812525e41a758",
    "linux_amd64": "2cd1ea94ad059d457d52a74a5346fa7807ed196187405e834f5547df20ee4394",
    "linux_arm64": "3e871c34999cc25a20078fe3ccd3e58c6bdd339abe7a07320c5431cb08f0ce2d",
    "darwin_amd64": "01fd607f73775a79dc7dd4288413b5e0f8efcf790182f05b6ea979e7d88ae039",
    "darwin_arm64": "05b04f1b23ada78c1bd683f510914e4631e8726a3c069a2ab0327600b0aea6cc",
}
LOOPBACK = "127.0.0.1"
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
WEB = {"http", "https", "websocket"}
TRANSPORT = {"tcp", "udp"}
POLICIES = {"round_robin", "least_conn", "weighted"}
FRP_LINKS = {"frp_tcp", "frp_websocket"}


class Invalid(ValueError):
    pass


def check(condition, code):
    if not condition:
        raise Invalid(code)


def pack(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False, sort_keys=True).encode()


def write_private(path, data, mode=0o600):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(data)
    try:
        tmp.chmod(mode)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def frp_binary(state, directory, edge):
    exe = ("frps" if edge else "frpc") + (".exe" if os.name == "nt" else "")
    directory = directory or os.environ.get("LOOM_EDGE_FRP_DIR")
    if directory:
        candidate = Path(directory).absolute() / exe
        check(candidate.is_file(), "frp_binary_missing")
        return candidate
    machine = platform.machine().lower()
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(machine, machine)
    target = platform.system().lower() + "_" + arch
    check(target in CHECKSUMS, "frp_platform_unsupported")
    stem = f"frp_{FRP}_{target}"
    binary = state / stem / exe
    if binary.is_file():
        return binary
    filetype = ".zip" if os.name == "nt" else ".tar.gz"
    url = f"https://github.com/fatedier/frp/releases/download/v{FRP}/{stem}{filetype}"
    with tempfile.TemporaryFile(dir=state) as archive:
        checksum = hashlib.sha256()
        with urllib.request.urlopen(url, timeout=30) as stream:
            while chunk := stream.read(1 << 18):
                checksum.update(chunk)
                archive.write(chunk)
                check(archive.tell() <= 96 << 20, "frp_asset_size")
        check(checksum.hexdigest() == CHECKSUMS[target], "frp_asset_digest")
        archive.seek(0)
        reader = zipfile.ZipFile(archive) if os.name == "nt" else tarfile.open(fileobj=archive, mode="r:gz")
        with reader:
            for name in ("LICENSE", exe):
                member = f"{stem}/{name}"
                with (reader.open(member) if os.name == "nt" else reader.extractfile(member)) as src:
                    write_private(binary.parent / name, src.read(), 0o700 if name == exe else 0o600)
    return binary


def frp_settings(line, edge, udp):
    port, remote = line["control_port"], line["remote_port"]
    lines = ['auth.method = "token"', 'auth.token = ' + json.dumps(line["token"]),
             'auth.additionalScopes = ["NewWorkConns", "HeartBeats"]']
    if udp:
        lines.append("udpPacketSize = 65507")
    if edge:
        lines += ["bindAddr = " + json.dumps(line.get("bind", "0.0.0.0")),
                  f"bindPort = {port}", 'proxyBindAddr = "127.0.0.1"',
                  f"allowPorts = [{{single = {remote}}}]", "transport.tls.force = true"]
    else:
        name = hashlib.sha256(line["id"].encode()).hexdigest()[:24]
        protocol = "websocket" if line.get("transport") == "frp_websocket" else "tcp"
        lines += ["serverAddr = " + json.dumps(line["server"]), f"serverPort = {port}",
                  f'transport.protocol = "{protocol}"',
                  "loginFailExit = false", "transport.tls.enable = true", "[[proxies]]",
                  f'name = "loom-{name}"', 'type = "udp"' if udp else 'type = "tcp"',
                  'localIP = "127.0.0.1"', f'localPort = {line["local_port"]}',
                  f"remotePort = {remote}"]
    return ("\n".join(lines) + "\n").encode()


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


class Supervisors:
    def __init__(self, state, edge):
        self.edge = edge
        self.state = state
        self.children = {}

    def reconcile(self, desired, binary):
        for name, (proc, settings, path) in list(self.children.items()):
            if proc.poll() is not None or settings != desired.get(name):
                stop(proc)
                del self.children[name]
                path.unlink(missing_ok=True)
        for name, settings in desired.items():
            if name in self.children:
                continue
            path = self.state / ("line-" + hashlib.sha256(name.encode()).hexdigest()[:24] + ".toml")
            write_private(path, settings)
            self.children[name] = (subprocess.Popen(
                [str(binary), "-c", str(path)], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=HIDDEN,
            ), settings, path)


def valid_port(port):
    return type(port) is int and 1 <= port <= 65535


def channel(line):
    # Initial managed-line configurations only carried FRP ports.
    return line.get("transport", "frp_tcp")


def return_endpoint(line):
    if channel(line) == "wireguard":
        return line["origin_ip"], line["local_port"]
    if channel(line) == "direct":
        return line["origin_address"], line["local_port"]
    return LOOPBACK, line["remote_port"]


def private_ip(value, loopback=False):
    addr = ipaddress.IPv4Address(value)
    valid = any(addr in ipaddress.ip_network(net) for net in
                ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
    return str(addr) == value and (valid or loopback and addr.is_loopback)


def check_line(line, edge):
    mode = channel(line)
    if mode in FRP_LINKS:
        for key in ("control_port", "remote_port") if edge else ("control_port", "remote_port", "local_port"):
            check(valid_port(line[key]), "invalid_line_port")
        ipaddress.ip_address(line.get("bind", "0.0.0.0") if edge else line["server"])
        return
    check(valid_port(line["local_port"]), "invalid_line_port")
    if mode == "direct":
        check(private_ip(line["origin_address"], loopback=True), "direct_bind_failed")
        return
    check(mode == "wireguard", "invalid_transport")
    check(valid_port(line["control_port"]) and line["control_port"] != 65533, "invalid_line_port")
    check(isinstance(line["peer_id"], str) and line["peer_id"], "wireguard_peer_invalid")
    check(private_ip(line["origin_ip"]) and private_ip(line["edge_ip"])
          and line["origin_ip"] != line["edge_ip"], "wireguard_address_conflict")
    server = ipaddress.IPv4Address(line["server"])
    check(str(server) == line["server"] and not server.is_unspecified and not server.is_multicast
          and line["server"] not in (line["edge_ip"], line["origin_ip"]), "wireguard_peer_invalid")


def manager_caps(enabled):
    """Linux opt-in container only. Limit ambient NET_ADMIN to ip/wg execs.

    capset and prctl operate on this thread. Clearing inheritable also clears
    ambient, so ordinary manager children and their descendants have no grant.
    """
    import ctypes
    net_admin = 12
    libc = ctypes.CDLL(None)
    # Linux capability ABI v3: header(version, current thread), two 32-bit
    # sets of (effective, permitted, inheritable). Keep only NET_ADMIN pending.
    header = (ctypes.c_uint32 * 2)(0x20080522, 0)
    caps = (ctypes.c_uint32 * 6)(0, 1 << net_admin, (1 << net_admin) if enabled else 0)
    check(os.getuid() == os.getgid() == 10001 and libc.capset(header, caps) == 0,
          "wireguard_permission")
    if enabled:
        # PR_CAP_AMBIENT, PR_CAP_AMBIENT_RAISE
        check(libc.prctl(47, 2, net_admin, 0, 0) == 0, "wireguard_permission")


def wg_command(*argv, data=None):
    """Run only local utilities. Never forward stderr, key material or shell input."""
    restricted = os.environ.get("LOOM_MANAGER_WIREGUARD") == "1"
    try:
        if restricted:
            check(argv[0] in ("wg", "ip"), "wireguard_permission")
            manager_caps(True)
        result = subprocess.run(argv, input=data or b"", capture_output=True, timeout=5,
                                env={**os.environ, "LC_ALL": "C"})
    except FileNotFoundError:
        raise Invalid("wireguard_tools_missing") from None
    except PermissionError:
        raise Invalid("wireguard_permission") from None
    except (OSError, subprocess.TimeoutExpired):
        raise Invalid("wireguard_config_failed") from None
    finally:
        if restricted:
            manager_caps(False)
    if result.returncode:
        detail = result.stderr.lower()
        if b"not permitted" in detail or b"permission denied" in detail:
            raise Invalid("wireguard_permission")
        if b"address already in use" in detail:
            raise Invalid("wireguard_port_busy")
        if b"file exists" in detail:
            raise Invalid("wireguard_address_conflict")
        raise Invalid("wireguard_config_failed")
    return result.stdout.strip()


class WireGuard:
    """One kernel device per edge/environment pair, shared across transport routes.

    Keep keys in the connector's locked state directory. An interface is ours
    only when both the ownership mark and the kernel public key match.
    """
    def __init__(self, state, edge):
        self.directory = state / "wireguard"
        self.edge = edge
        self.known = {}
        self.live = {}
        self.recover = {p.stem for p in self.directory.glob("ldw*.key")
                        if re.fullmatch("ldw[0-9a-f]{12}", p.stem)}

    def interface(self, peer):
        digest = hashlib.sha256(pack([str(self.directory), self.edge, peer])).hexdigest()
        return "ldw" + digest[:12]

    def public(self, iface, *, generate=False):
        path = self.directory / (iface + ".key")
        check(not path.is_symlink(), "wireguard_key_error")
        try:
            if generate and not path.exists():
                write_private(path, wg_command("wg", "genkey") + b"\n")
            if not path.is_file() or os.name == "posix" and path.stat().st_mode & 0o077:
                raise Invalid("wireguard_key_error")
            return wg_command("wg", "pubkey", data=path.read_bytes()).decode("ascii")
        except (OSError, ValueError):
            raise Invalid("wireguard_key_error") from None

    def identity(self, peer):
        if peer not in self.known:
            check(sys.platform.startswith("linux"), "wireguard_linux_required")
            check(shutil.which("ip") and shutil.which("wg"), "wireguard_tools_missing")
            iface = self.interface(peer)
            self.known[peer] = iface, self.public(iface, generate=True)
            self.recover.discard(iface)
        return self.known[peer]

    @staticmethod
    def owned(iface, pub):
        existing = json.loads(wg_command("ip", "-j", "link", "show"))
        row = next((item for item in existing if item["ifname"] == iface), None)
        if not row:
            return False
        check(row.get("ifalias") == "loom-devops:" + pub and
              wg_command("wg", "show", iface, "public-key") == pub.encode(),
              "wireguard_interface_conflict")
        return True

    def configure(self, peer, line):
        iface, pub = self.identity(peer)
        remote = line.get("peer_public_key")
        check(remote, "wireguard_peer_pending")
        check(isinstance(remote, str) and re.fullmatch(r"[A-Za-z0-9+/]{43}=", remote)
              and base64.b64decode(remote) != bytes(32) and remote != pub
              and base64.b64encode(base64.b64decode(remote)).decode("ascii") == remote,
              "wireguard_peer_invalid")
        local, other = line["edge_ip"], line["origin_ip"]
        if not self.edge:
            local, other = other, local
        port = line["control_port"]
        signature = (remote, local, other, line["server"], port)
        previous, checked = self.live.get(peer, (None, 0))
        if previous == signature and time.monotonic() - checked < 10:
            return
        owned = self.owned(iface, pub)
        if owned and previous == signature:
            self.live[peer] = signature, time.monotonic()
            return
        routes = json.loads(wg_command("ip", "-j", "-4", "route", "show", "table", "all"))
        for route in routes:
            dst = route.get("dst", "default")
            if dst in ("default", "0.0.0.0/0") or route.get("dev") == iface:
                continue
            prefix = ipaddress.IPv4Network(dst, strict=False)
            check(all(ipaddress.IPv4Address(addr) not in prefix for addr in (local, other)),
                  "wireguard_address_conflict")
        if owned:
            wg_command("ip", "link", "del", "dev", iface)
        self.live.pop(peer, None)
        wg_command("ip", "link", "add", "dev", iface, "type", "wireguard")
        try:
            args = ["wg", "set", iface, "private-key", str(self.directory / (iface + ".key")),
                    "listen-port", str(port if self.edge else 0), "peer", remote, "allowed-ips", other + "/32"]
            if not self.edge:
                args.extend(["endpoint", f'{line["server"]}:{port}', "persistent-keepalive", "25"])
            wg_command(*args)
            wg_command("ip", "link", "set", "dev", iface, "alias", "loom-devops:" + pub)
            wg_command("ip", "-4", "addr", "add", local + "/32", "dev", iface)
            wg_command("ip", "link", "set", "dev", iface, "mtu", "1420", "up")
            wg_command("ip", "-4", "route", "add", other + "/32", "dev", iface, "src", local)
        except Exception:
            with contextlib.suppress(Invalid):
                wg_command("ip", "link", "del", "dev", iface)
            raise
        self.live[peer] = signature, time.monotonic()

    def prepare(self, lines, errors):
        groups = collections.defaultdict(list)
        keys = {}
        for line in lines:
            if channel(line) == "wireguard" and line["id"] not in errors:
                groups[line["peer_id"]].append(line)
        for peer, group in groups.items():
            try:
                line = group[0]
                fields = ("edge_ip", "origin_ip", "server", "control_port", "peer_public_key")
                check(all(item.get(k) == line.get(k) for item in group for k in fields),
                      "wireguard_peer_invalid")
                keys[peer] = self.identity(peer)[1]
                self.configure(peer, line)
            except (Invalid, OSError, ValueError, KeyError, TypeError) as exc:
                reason = str(exc) if isinstance(exc, Invalid) else "wireguard_config_failed"
                errors.update((x["id"], reason) for x in group)
        return keys

    def prune(self, peers=(), *, forget=False):
        # After a crash the desired channel may already have changed. Retire
        # only devices proven to belong to this state directory.
        if forget and self.recover:
            keep = {self.interface(p) for p in peers}
            for iface in self.recover.difference(keep):
                try:
                    if self.owned(iface, self.public(iface)):
                        wg_command("ip", "link", "del", "dev", iface)
                    (self.directory / (iface + ".key")).unlink(missing_ok=True)
                    self.recover.remove(iface)
                except (OSError, ValueError):
                    pass
        for peer in set(self.known).difference(peers):
            iface, pub = self.known[peer]
            try:
                if self.owned(iface, pub):
                    wg_command("ip", "link", "del", "dev", iface)
                if forget:
                    (self.directory / (iface + ".key")).unlink(missing_ok=True)
                self.live.pop(peer, None)
                self.known.pop(peer, None)
            except (OSError, ValueError):
                # Never delete a device we cannot identify. Retry next reconcile.
                pass


def canonical_host(host):
    return host.lower().rstrip(".")


def match_dns(pattern, host):
    if pattern.startswith("*."):
        return host.endswith(pattern[1:]) and host.count(".") == pattern.count(".")
    return host == pattern


def choose_route(routes, host, path):
    """Choose hostname first. Never fall back from an exact host to a wildcard."""
    matches = [r for r in routes if match_dns(r.get("host", ""), host)]
    exact = [r for r in matches if r.get("host") == host]
    scope = exact or matches or [r for r in routes if not r.get("host")]
    for r in sorted(scope, key=lambda d: len(d.get("path", "/")), reverse=True):
        prefix = r.get("path", "/").rstrip("/")
        if path == prefix or path.startswith(prefix + "/"):
            return r
    return None


def validate(config, edge, errors=None):
    errors = {} if errors is None else errors
    lines = {x["id"]: x for x in config["lines"]}
    routes = {x["id"]: dict(x) for x in config["routes"]}
    check(len(lines) == len(config["lines"]) and len(routes) == len(config["routes"]),
          "duplicate_edge_object")
    listeners, keys, transports = {}, set(), {}
    for lid, line in lines.items():
        check(isinstance(lid, str) and lid and isinstance(line["token"], str) and line["token"],
              "invalid_line")
        try:
            check_line(line, edge)
        except (ValueError, KeyError, TypeError) as exc:
            errors[lid] = str(exc) if isinstance(exc, Invalid) else "invalid_line"
    for r in routes.values():
        lid, proto = r["line"], r["protocol"]
        check(lid in lines and proto in WEB | TRANSPORT, "invalid_route")
        key = "web" if proto in WEB else r["id"]
        check(lid not in transports or key == transports[lid] == "web" and proto in WEB,
              "dedicated_transport_required")
        transports[lid] = key
        check(r.get("policy", "round_robin") in POLICIES, "invalid_policy")
        if edge:
            bind, port = r.get("bind", "0.0.0.0"), r["port"]
            ipaddress.ip_address(bind)
            check(valid_port(port), "invalid_listener_port")
            r["host"] = canonical_host(r.get("host") or "")
            r["path"] = r.get("path") or "/"
            check(r["path"].startswith("/"), "invalid_path")
            endpoint = (bind, port, proto == "udp")
            previous = listeners.setdefault(endpoint, [])
            tls = bool(r.get("cert"))
            check(proto != "https" or tls, "missing_cert")
            if previous:
                check(proto in WEB and previous[0]["protocol"] in WEB and r["host"]
                      and previous[0]["host"] and bool(previous[0].get("cert")) == tls,
                      "listener_collision")
            key = endpoint, r["host"], r["path"]
            check(key not in keys, "duplicate_match")
            keys.add(key)
            previous.append(r)
        else:
            for b in r["backends"]:
                check(valid_port(b["port"]) and isinstance(b["host"], str) and b["host"], "invalid_backend")
                check(type(b.get("weight", 1)) is int and 0 <= b.get("weight", 1) <= 10000, "invalid_weight")
                check(not b.get("health") or re.fullmatch(r"/[A-Za-z0-9_./~-]*", b["health"]),
                      "invalid_health")
    udp = {r["line"] for r in routes.values() if r["protocol"] == "udp"}
    if not edge:
        for lid, line in lines.items():
            if lid in errors:
                continue
            bind = LOOPBACK if channel(line) in FRP_LINKS else return_endpoint(line)[0]
            key = bind, line["local_port"], lid in udp
            check(key not in listeners, "listener_collision")
            listeners[key] = lid
    return lines, routes, listeners, udp


# Each channel transports authenticated route references.
# There is no caller-controlled upstream address, including for raw TCP/UDP.
def frame(line, payload):
    data = pack(payload)
    return frame_mac(line, data) + b" " + data + b"\n"


def unpack(line, packet):
    mac, _, data = packet.rstrip(b"\n").partition(b" ")
    check(len(data) <= 4096 and hmac.compare_digest(mac, frame_mac(line, data)), "frame_auth")
    return json.loads(data)


def frame_mac(line, data):
    return hmac.digest(line["token"].encode(), data, "sha256").hex().encode()


async def read_frame(line, reader):
    data = await asyncio.wait_for(reader.readuntil(b"\n"), 4)
    return unpack(line, data)


async def send_frame(line, writer, payload):
    writer.write(frame(line, payload))
    await writer.drain()


async def dial(host, port, tls_name=None, timeout=2):
    kw = {"ssl": ssl.create_default_context(), "server_hostname": tls_name} if tls_name else {}
    return await asyncio.wait_for(asyncio.open_connection(host, port, **kw), timeout)


async def bound_socket(line, kind, timeout):
    """Pin probes and data to the WG device even if its route disappears."""
    check(hasattr(socket, "SO_BINDTODEVICE"), "wireguard_config_failed")
    sock = socket.socket(socket.AF_INET, kind)
    try:
        sock.setblocking(False)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, line["_device"].encode() + b"\0")
        sock.bind((line["edge_ip"], 0))
        loop = asyncio.get_running_loop()
        await asyncio.wait_for(loop.sock_connect(sock, return_endpoint(line)), timeout)
        return sock
    except BaseException:
        sock.close()
        raise


async def dial_channel(line, timeout=2):
    if channel(line) != "wireguard":
        return await dial(*return_endpoint(line), timeout=timeout)
    sock = await bound_socket(line, socket.SOCK_STREAM, timeout)
    try:
        return await asyncio.open_connection(sock=sock)
    except BaseException:
        sock.close()
        raise


def keepalive(sock):
    """Refresh each TCP leg independently. Tunnel keepalive cannot protect a client NAT."""
    if sock is None:
        return
    idle = getattr(socket, "TCP_KEEPIDLE", getattr(socket, "TCP_KEEPALIVE", None))
    for level, option, value in ((socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1),
                                 (socket.IPPROTO_TCP, idle, 25),
                                 (socket.IPPROTO_TCP, getattr(socket, "TCP_KEEPINTVL", None), 15),
                                 (socket.IPPROTO_TCP, getattr(socket, "TCP_KEEPCNT", None), 6)):
        if option is not None:
            # Not all kernels implement every optional timer.
            with contextlib.suppress(OSError):
                sock.setsockopt(level, option, value)


@contextlib.contextmanager
def managed_stream(writer):
    try:
        keepalive(writer.get_extra_info("socket"))
        yield writer
    finally:
        writer.close()


async def upstream(b):
    return await dial(b["host"], b["port"], b.get("server_name", b["host"])
                      if b.get("protocol") == "https" else None)


def backend_key(route, b):
    return route["id"], str(b.get("id", f'{b["host"]}:{b["port"]}'))


class Pool:
    def __init__(self):
        self.unhealthy = {}
        self.active = collections.Counter()
        self.turn = collections.Counter()
        self.scores = collections.Counter()

    async def check(self, route, b):
        key = backend_key(route, b)
        try:
            uri = b["health"]
            reader, writer = await upstream(b)
            with managed_stream(writer):
                writer.write(f'GET {uri} HTTP/1.1\r\nHost: {b["host"]}\r\nConnection: close\r\n\r\n'.encode())
                await writer.drain()
                first = await asyncio.wait_for(reader.readline(), 2)
                if first.startswith(b"HTTP/") and 200 <= int(first.split()[1]) < 400:
                    self.unhealthy.pop(key, None)
                    return
        except (OSError, ValueError, IndexError, asyncio.TimeoutError):
            pass
        self.unhealthy[key] = float("inf")

    def candidates(self, route):
        alive = [b for b in route["backends"] if b.get("weight", 1)
                 and self.unhealthy.get(backend_key(route, b), 0) <= time.monotonic()]
        if not alive:
            return []
        policy = route.get("policy", "round_robin")
        key = route["id"]
        start = self.turn[key] % len(alive)
        self.turn[key] += 1
        alive = alive[start:] + alive[:start]
        if policy == "least_conn":
            alive.sort(key=lambda b: self.active[backend_key(route, b)])
        if policy == "weighted":
            for b in alive:
                self.scores[backend_key(route, b)] += b.get("weight", 1)
            alive.sort(key=lambda b: -self.scores[backend_key(route, b)])
            self.scores[backend_key(route, alive[0])] -= sum(b.get("weight", 1) for b in alive)
        return alive

    async def connect(self, route):
        for b in self.candidates(route):
            key = backend_key(route, b)
            try:
                pair = await upstream(b)
                return key, pair
            except (OSError, asyncio.TimeoutError):
                self.unhealthy[key] = time.monotonic() + 3
        raise Invalid("no_backend")


async def copy_stream(src, dst):
    while data := await src.read(65536):
        dst.write(data)
        await dst.drain()
    if dst.can_write_eof():
        dst.write_eof()


async def duplex(upload, download):
    up, down = asyncio.create_task(upload), asyncio.create_task(download)
    try:
        await asyncio.wait({up, down}, return_when=asyncio.FIRST_COMPLETED)
        if up.done():
            await up
        await down
    finally:
        for task in (up, down):
            task.cancel()
        await asyncio.gather(up, down, return_exceptions=True)


async def request_header(reader, writer):
    """One ordinary request per downstream HTTP connection. Upgrades keep duplex I/O."""
    raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 12)
    check(len(raw) < 65536, "headers_too_large")
    first, *rest = raw[:-4].split(b"\r\n")
    method, target, version = first.split(b" ")
    check(method not in (b"CONNECT", b"TRACE") and re.fullmatch(rb"[A-Z]+", method)
          and version in (b"HTTP/1.0", b"HTTP/1.1") and target.startswith(b"/"), "bad_request")
    path = target.split(b"?", 1)[0].decode("ascii")
    check(not re.search(r"(?i)%(?:2e|2f|5c|25|00)|\\|//|(?:^|/)\.\.?(?:$|/)", path), "bad_path")
    headers = collections.defaultdict(list)
    for item in rest:
        k, sep, v = item.partition(b":")
        check(sep and re.fullmatch(rb"[A-Za-z0-9!#$%&'*+.^_~|-]+", k)
              and not re.search(rb"[\x00-\x08\x0a-\x1f\x7f]", v), "bad_header")
        headers[k.lower()].append(v.strip())
    authority, = headers[b"host"]
    authority = authority.decode("ascii")
    check(re.fullmatch(r"(?:[A-Za-z0-9._-]+|\[[0-9a-fA-F:]+\])(?::[0-9]{1,5})?", authority), "bad_host")
    host = canonical_host(urllib.parse.urlsplit("//" + authority).hostname)
    client = writer.get_extra_info("peername")[0]
    tls = writer.get_extra_info("ssl_object")
    if tls and getattr(tls, "_loom_name", None):
        check(host == tls._loom_name, "host_mismatch")
    for forbidden in (b"transfer-encoding", b"te", b"trailer"):
        check(not headers.get(forbidden), "unsupported_transfer")
    check(len(headers.get(b"content-length", [])) <= 1, "ambiguous_length")
    length = headers.get(b"content-length", [b"0"])[0]
    check(re.fullmatch(rb"[0-9]{1,16}", length), "bad_length")
    websocket = headers.get(b"upgrade", [b""])[0].lower() == b"websocket"
    skip = {b"connection", b"proxy-connection", b"keep-alive", b"upgrade", b"forwarded",
            b"x-real-ip", b"x-original-url", b"x-rewrite-url", b"proxy-authorization"}
    for connection in headers.get(b"connection", []):
        tokens = {token.strip().lower() for token in connection.split(b",")}
        check(not tokens.intersection({b"host", b"content-length"}), "bad_hop_header")
        skip.update(tokens)
    out = [first] + [key + b": " + v for key, group in headers.items()
                     if key not in skip and not key.startswith((b"x-forwarded-", b"x-loom-"))
                     for v in group]
    out += [b"X-Forwarded-For: " + client.encode(),
            b"X-Forwarded-Proto: " + (b"https" if tls else b"http")]
    out += [b"Connection: Upgrade", b"Upgrade: websocket"] if websocket else [b"Connection: close"]
    return host, path, b"\r\n".join(out) + b"\r\n\r\n", int(length), websocket


async def upload_body(reader, writer, remaining, websocket):
    while remaining:
        data = await reader.read(min(remaining, 65536))
        if not data:
            raise Invalid("short_body")
        remaining -= len(data)
        writer.write(data)
        await writer.drain()
    if websocket:
        await copy_stream(reader, writer)


async def reject(writer, code):
    reason = {400: "Bad Request", 404: "Not Found", 502: "Bad Gateway", 503: "Service Unavailable"}
    writer.write(f"HTTP/1.1 {code} {reason[code]}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())
    await writer.drain()


def certificates(path, records, previous):
    """Build new TLS contexts before making any of this revision visible."""
    indexes = {}
    for r in records:
        name = r["cert"]
        check(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", name), "invalid_certificate")
        files = (path / (name + ".crt"), path / (name + ".key"))
        item = name, tuple(f.stat().st_mtime_ns for f in files)
        check(indexes.setdefault(r["host"], item) == item, "certificate_conflict")
    if previous and previous[0] == indexes:
        return previous
    contexts = {}
    for name, _ in set(indexes.values()):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(path / (name + ".crt"), path / (name + ".key"), password="")
        contexts[name] = ctx
    return indexes, {host: contexts[name] for host, (name, _) in indexes.items()}


def ssl_context(lookup):
    """Keep a stable listening socket across SNI additions and certificate renewal."""
    dispatcher = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)

    def choose(sock, server_name, _):
        contexts = lookup()
        if not server_name:
            if "" in contexts:
                sock.context = contexts[""]
                return
            return ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME
        name = canonical_host(server_name)
        for host in sorted(contexts, key=lambda h: (not h, h.startswith("*."))):
            if not host or match_dns(host, name):
                sock.context = contexts[host]
                sock._loom_name = name
                return
        return ssl.ALERT_DESCRIPTION_UNRECOGNIZED_NAME

    dispatcher.sni_callback = choose
    return dispatcher


class Datagram(asyncio.DatagramProtocol):
    def __init__(self, engine, key):
        self.engine, self.key = engine, key

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        task = asyncio.create_task(self.engine.datagram(self.key, data, self.transport, addr))
        self.engine.tasks.add(task)
        task.add_done_callback(self.engine.tasks.discard)


class Response(asyncio.DatagramProtocol):
    def __init__(self):
        self.future = asyncio.get_running_loop().create_future()

    def datagram_received(self, data, addr):
        if not self.future.done():
            self.future.set_result(data)


async def exchange_udp(host, port, data, timeout=2, *, line=None):
    loop = asyncio.get_running_loop()
    if line and channel(line) == "wireguard":
        sock = await bound_socket(line, socket.SOCK_DGRAM, timeout)
        try:
            transport, protocol = await loop.create_datagram_endpoint(Response, sock=sock)
        except BaseException:
            sock.close()
            raise
    else:
        transport, protocol = await loop.create_datagram_endpoint(Response, remote_addr=(host, port))
    try:
        transport.sendto(data)
        return await asyncio.wait_for(protocol.future, timeout)
    finally:
        transport.close()


RUNTIME_ERRORS = (Invalid, OSError, ValueError, KeyError, IndexError, TypeError,
                  asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError)


class Engine:
    def __init__(self, state, edge):
        self.state, self.edge = state, edge
        self.children = Supervisors(state, edge)
        self.pool = Pool()
        self.servers, self.lines, self.routes, self.listeners = {}, {}, {}, {}
        self.tls = {}
        self.tasks = set()
        self.counters = collections.defaultdict(collections.Counter)
        self.logs = collections.deque(maxlen=100)
        self.revision = ""
        self.last_probed = 0

    def record(self, rid, start, status, backend):
        self.counters[rid]["requests"] += 1
        self.counters[rid]["errors"] += int(status == "error" or isinstance(status, int) and status >= 500)
        self.logs.append({"id": rid, "at": int(time.time() * 1000), "ms": int(1000 * (time.monotonic() - start)),
                          "status": status, "backend": backend, "seq": secrets.token_hex(10)})

    async def env_stream(self, lid, reader, writer):
        line = self.lines[lid]
        if channel(line) == "wireguard":
            check(writer.get_extra_info("peername")[0] == line["edge_ip"], "line_mismatch")
        hello = await read_frame(line, reader)
        rid = hello.get("route")
        reply = {"answer": hello["nonce"], "line": lid}
        if not rid:
            await send_frame(line, writer, reply)
            return
        r = self.routes[rid]
        check(r["line"] == lid, "route_line")
        try:
            key, (up, down) = await self.pool.connect(r)
        except Invalid:
            await send_frame(line, writer, dict(reply, error="no_backend"))
            return
        self.pool.active[key] += 1
        try:
            with managed_stream(down):
                await send_frame(line, writer, dict(reply, backend=key[1]))
                await duplex(copy_stream(reader, down), copy_stream(up, writer))
        finally:
            self.pool.active[key] -= 1

    async def edge_stream(self, candidates, reader, writer):
        web = candidates[0]["protocol"] in WEB
        if web:
            try:
                host, path, raw, length, ws = await request_header(reader, writer)
            except RUNTIME_ERRORS:
                return await reject(writer, 400)
            route = choose_route(candidates, host, path)
            if not route:
                return await reject(writer, 404)
        else:
            route = candidates[0]
        line, rid = self.lines[route["line"]], route["id"]
        self.counters[rid]["active"] += 1
        start, status, backend = time.monotonic(), "error", ""
        try:
            check(line["id"] not in self.blocked, "line_unreachable")
            recv, send = await dial_channel(line)
            with managed_stream(send):
                nonce = secrets.token_hex(16)
                await send_frame(line, send, {"nonce": nonce, "route": rid})
                reply = await read_frame(line, recv)
                check(reply["answer"] == nonce and reply["line"] == line["id"], "line_mismatch")
                if "error" in reply:
                    if web:
                        status = 503
                        await reject(writer, status)
                    return
                backend = reply["backend"]
                if web:
                    send.write(raw)
                    await send.drain()

                    async def response():
                        nonlocal status
                        while True:
                            first = await asyncio.wait_for(recv.readline(), 60)
                            check(first.startswith(b"HTTP/"), "bad_response")
                            status = int(first.split()[1])
                            writer.write(first)
                            if status != 100:
                                break
                            writer.write(await recv.readuntil(b"\r\n"))
                            await writer.drain()
                        await copy_stream(recv, writer)

                    await duplex(upload_body(reader, send, length, ws), response())
                else:
                    await duplex(copy_stream(reader, send), copy_stream(recv, writer))
                    status = "ok"
        except RUNTIME_ERRORS:
            if web and status == "error":
                status = 502
                await reject(writer, status)
        finally:
            self.counters[rid]["active"] -= 1
            self.record(rid, start, status, backend)

    async def stream(self, key, reader, writer):
        task = asyncio.current_task()
        self.tasks.add(task)
        try:
            with managed_stream(writer):
                target = self.listeners[key]
                if self.edge:
                    await self.edge_stream(target, reader, writer)
                else:
                    await self.env_stream(target, reader, writer)
        except RUNTIME_ERRORS:
            pass
        finally:
            self.tasks.discard(task)

    async def datagram(self, key, data, transport, addr):
        try:
            target = self.listeners[key]
            if self.edge:
                route = target[0]
                rid, line = route["id"], self.lines[route["line"]]
                nonce = secrets.token_hex(16)
                start, status, backend = time.monotonic(), "error", ""
                self.counters[rid]["active"] += 1
                try:
                    header = frame(line, {"nonce": nonce, "route": rid})
                    check(len(header) + len(data) <= 65507, "datagram_too_large")
                    check(line["id"] not in self.blocked, "line_unreachable")
                    reply = await exchange_udp(*return_endpoint(line), header + data, 5, line=line)
                    token, payload = reply.split(b"\n", 1)
                    info = unpack(line, token)
                    check(info["answer"] == nonce and info["line"] == line["id"], "line_mismatch")
                    backend = info["backend"]
                    transport.sendto(payload, addr)
                    status = "ok"
                finally:
                    self.counters[rid]["active"] -= 1
                    self.record(rid, start, status, backend)
            else:
                line = self.lines[target]
                if channel(line) == "wireguard":
                    check(addr[0] == line["edge_ip"], "line_mismatch")
                token, payload = data.split(b"\n", 1)
                hello = unpack(line, token)
                answer = {"answer": hello["nonce"], "line": target}
                if hello.get("route"):
                    route = self.routes[hello["route"]]
                    check(route["line"] == target, "route_line")
                    b = self.pool.candidates(route)[0]
                    answer["backend"] = backend_key(route, b)[1]
                    payload = await exchange_udp(b["host"], b["port"], payload)
                transport.sendto(frame(line, answer) + payload, addr)
        except RUNTIME_ERRORS:
            pass

    async def probe(self, line, udp):
        lid = line["id"]
        if lid in self.blocked:
            return {"id": lid, "status": "pending", "error": self.blocked[lid]}
        mode = channel(line)
        try:
            if mode in FRP_LINKS:
                check(self.children.children[lid][0].poll() is None, "frp_exit")
            if not self.edge:
                return {"id": lid, "status": "ready"}
            nonce = secrets.token_hex(16)
            request = {"nonce": nonce}
            if udp:
                raw = await exchange_udp(*return_endpoint(line), frame(line, request), 1, line=line)
                reply = unpack(line, raw)
            else:
                reader, writer = await dial_channel(line, timeout=1)
                with managed_stream(writer):
                    await send_frame(line, writer, request)
                    reply = await asyncio.wait_for(read_frame(line, reader), 1)
            check(reply["line"] == lid and reply["answer"] == nonce, "bad_probe")
            return {"id": lid, "status": "ready"}
        except RUNTIME_ERRORS as exc:
            error = {"wireguard": "wireguard_unreachable", "direct": "direct_unreachable"}
            reason = error.get(mode, str(exc) if isinstance(exc, Invalid) else "line_unreachable")
            return {"id": lid, "status": "pending", "error": reason}

    async def listen(self, key, tls):
        ip, port, udp = key
        if udp:
            loop = asyncio.get_running_loop()
            server, _ = await loop.create_datagram_endpoint(
                lambda: Datagram(self, key), local_addr=(ip, port))
        else:
            context = ssl_context(lambda: self.tls[key][1]) if tls else None
            server = await asyncio.start_server(lambda r, w: self.stream(key, r, w), ip, port, ssl=context,
                                                start_serving=False)
        return server

    async def update(self, config, binary, validated, blocked):
        lines, routes, listeners, udp = validated
        settings = {lid: frp_settings(line, self.edge, lid in udp) for lid, line in lines.items()
                    if channel(line) in FRP_LINKS and lid not in blocked}
        tls = {k: certificates(self.state / "certs", rows, self.tls.get(k))
               for k, rows in listeners.items() if self.edge and rows[0].get("cert")}
        added = {}
        try:
            for key, target in list(listeners.items()):
                if not self.edge and target in blocked:
                    del listeners[key]
                    continue
                if key not in self.servers:
                    try:
                        added[key] = await self.listen(key, key in tls)
                    except OSError:
                        if self.edge:
                            raise
                        mode = channel(lines[target])
                        blocked[target] = {"wireguard": "wireguard_config_failed",
                                           "direct": "direct_bind_failed"}.get(mode, "line_unreachable")
                        del listeners[key]
                else:
                    check((key in tls) == (key in self.tls), "listener_tls_rebind_required")
            self.children.reconcile(settings, binary)
        except Exception:
            for server in added.values():
                server.close()
            raise
        for key in set(self.servers) - set(listeners):
            self.servers.pop(key).close()
        self.servers.update(added)
        self.blocked = blocked
        self.lines, self.routes, self.listeners, self.tls = lines, routes, listeners, tls
        for key, srv in added.items():
            if not key[2]:
                await srv.start_serving()
        if not self.edge and (self.revision != config["revision"] or time.monotonic() - self.last_probed >= 5):
            await asyncio.gather(*(self.pool.check(r, b) for r in routes.values()
                                   for b in r["backends"] if b.get("health")))
            self.last_probed = time.monotonic()
        self.revision = config["revision"]
        reports = await asyncio.gather(*(self.probe(line, lid in udp) for lid, line in lines.items()))
        ready = {l["id"] for l in reports if l["status"] == "ready"}
        stats = []
        for rid, r in routes.items():
            valid = r["line"] in ready
            if not self.edge:
                valid = valid and any(self.pool.unhealthy.get(backend_key(r, b), 0) <= time.monotonic()
                                      for b in r["backends"] if b.get("weight", 1))
            stats.append({"id": rid, "status": "ready" if valid else "pending",
                          **{k: self.counters[rid][k] for k in ("active", "requests", "errors")}})
        logs = list(self.logs)
        self.logs.clear()
        ok = len(ready) == len(reports) and all(r["status"] == "ready" for r in stats)
        return {"status": "ready" if ok else "pending", "revision": self.revision,
                "lines": reports, "routes": stats, "logs": logs}

    async def shutdown(self):
        for server in self.servers.values():
            server.close()
        for task in list(self.tasks):
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        self.children.reconcile({}, None)


def state_lock(state):
    """Keep a second process out even while the DB ownership session reconnects."""
    lock = (state / "runtime.lock").open("a+b")
    try:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return lock
    except OSError:
        lock.close()
        raise Invalid("runtime_busy") from None


class Connector:
    """Synchronous control plane facade. Socket and relay work runs on a dedicated loop."""

    def __init__(self, workdir, frp_dir=None, *, edge=False):
        self.state = Path(workdir).resolve()
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.lease = state_lock(self.state)
        self.frp_dir = frp_dir
        self.engine = Engine(self.state, edge)
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True, name="loom-ingress")
        self.thread.start()
        self.lock = threading.Lock()
        self.retry_at = 0
        self.binary = None
        self.wireguard = WireGuard(self.state, edge)

    def apply(self, config):
        with self.lock:
            check(not self.loop.is_closed(), "connector_closed")
            try:
                blocked = {}
                validated = validate(config, self.engine.edge, blocked)
                lines = config["lines"]
                public_keys = self.wireguard.prepare(lines, blocked)
                for line in lines:
                    if channel(line) == "wireguard" and line["id"] not in blocked:
                        iface = self.wireguard.known[line["peer_id"]][0]
                        validated[0][line["id"]] = dict(line, _device=iface)
                frp_ids = [line["id"] for line in lines if channel(line) in FRP_LINKS]
                if frp_ids and self.binary is None:
                    try:
                        check(time.monotonic() >= self.retry_at, "frp_install_retry")
                        self.retry_at = time.monotonic() + 15
                        self.binary = frp_binary(self.state, self.frp_dir, self.engine.edge)
                    except RUNTIME_ERRORS as exc:
                        reason = str(exc) if isinstance(exc, Invalid) else "frp_binary_missing"
                        blocked.update((lid, reason) for lid in frp_ids)
                update = self.engine.update(config, self.binary, validated, blocked)
                result = asyncio.run_coroutine_threadsafe(update, self.loop).result()
                peers = {l["peer_id"] for l in lines if channel(l) == "wireguard"
                         and isinstance(l.get("peer_id"), str)}
                self.wireguard.prune(peers, forget=True)
                return dict(result, public_keys=public_keys)
            except RUNTIME_ERRORS as exc:
                error = str(exc) if isinstance(exc, Invalid) else type(exc).__name__
                return {"status": "error", "error": error, "revision": self.engine.revision,
                        "lines": [], "routes": [], "logs": []}

    def close(self):
        with self.lock:
            if not self.loop.is_closed():
                try:
                    asyncio.run_coroutine_threadsafe(self.engine.shutdown(), self.loop).result()
                finally:
                    self.loop.call_soon_threadsafe(self.loop.stop)
                    self.thread.join()
                    self.loop.close()
                    self.wireguard.prune()
                    self.lease.close()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request(manager, path, token, body):
    req = urllib.request.Request(manager + "/edge/" + path, data=pack(body), headers={
        "Authorization": "Bearer " + token, "Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with opener.open(req, timeout=8) as res:
        check(res.status == 200, "callback_status")
        return json.loads(res.read(8 << 20))


def bootstrap(args):
    url = args.manager.rstrip("/")
    parsed = urllib.parse.urlsplit(url)
    check(parsed.hostname and not parsed.username and not parsed.password and not parsed.query and not parsed.fragment,
          "invalid_manager")
    check(parsed.scheme == "https" or (parsed.scheme == "http" and
          parsed.hostname in {"localhost", "127.0.0.1", "::1"}), "manager_requires_https")
    check(0.2 <= args.interval <= 300, "invalid_interval")
    state = Path(args.state).resolve()
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = state / "identity.json"
    if path.is_file():
        record = json.loads(path.read_bytes())
        check(record["edge"] == args.edge and record["manager"] == url, "edge_already_bound")
        return state, record
    code = args.enroll or os.environ.pop("LOOM_EDGE_ENROLL", "")
    check(code, "missing_enrollment")
    identity = secrets.token_hex(24)
    info = {"edge": args.edge, "identity": identity, "platform": platform.system().lower(), "version": VERSION}
    result = request(url, "enroll", code, info)
    record = dict(info, manager=url, token=result["token"])
    write_private(path, pack(record))
    return state, record


def serve_client(state, record, interval, frp_dir):
    event = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: event.set())
    runtime = Connector(state, frp_dir, edge=True)
    profile = {**{k: record[k] for k in ("edge", "identity", "platform")}, "version": VERSION}
    last = state / "applied.json"
    report = {"revision": "", "status": "pending", "lines": [], "routes": [], "logs": []}
    cached = None
    stop_file = state / "stop"
    try:
        if last.is_file():
            cached = json.loads(last.read_bytes())
            report = runtime.apply(cached)
        while not event.is_set() and not stop_file.exists():
            try:
                desired = request(record["manager"], "sync", record["token"], {**profile, **report})
            except urllib.error.HTTPError as exc:
                if exc.code in (401, 403):
                    last.unlink(missing_ok=True)
                    raise Invalid("edge_binding_revoked") from None
            except RUNTIME_ERRORS:
                pass
            else:
                report = runtime.apply(desired)
                if report["status"] != "error" and cached != desired:
                    write_private(last, pack(desired))
                    cached = desired
            event.wait(interval)
    finally:
        stop_file.unlink(missing_ok=True)
        runtime.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manager", required=True)
    parser.add_argument("--edge", required=True)
    parser.add_argument("--state", required=True)
    parser.add_argument("--enroll", help="One-use invitation. Prefer LOOM_EDGE_ENROLL.")
    parser.add_argument("--frp-dir", help="Local directory with a trusted FRP executable.")
    parser.add_argument("--interval", type=float, default=2)
    parser.add_argument("--install", action="store_true", help="Install and run in background.")
    args = parser.parse_args()
    state, record = bootstrap(args)
    if not args.install:
        return serve_client(state, record, args.interval, args.frp_dir)
    try:
        state_lock(state).close()
    except Invalid as exc:
        if str(exc) != "runtime_busy":
            raise
        print(json.dumps({"status": "already_running", "edge": args.edge}))
        return
    script = state / "edge_runtime.py"
    write_private(script, Path(__file__).read_bytes())
    command = [sys.executable, str(script), "--state", str(state), "--manager", args.manager,
               "--edge", args.edge, "--interval", str(args.interval)]
    if args.frp_dir:
        command.extend(["--frp-dir", str(Path(args.frp_dir).resolve())])
    os.environ.pop("LOOM_EDGE_ENROLL", None)
    proc = subprocess.Popen(command, cwd=state, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, start_new_session=os.name != "nt", creationflags=HIDDEN)
    print(json.dumps({"status": "started", "edge": args.edge, "pid": proc.pid}))


if __name__ == "__main__":
    try:
        main()
    except RUNTIME_ERRORS as failure:
        print(json.dumps({"status": "error", "error": str(failure) if isinstance(failure, Invalid)
                          else type(failure).__name__}), file=sys.stderr)
        sys.exit(1)
