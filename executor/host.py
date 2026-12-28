"""Standalone outbound Executor. Installer delivered as a single Python program."""
import hashlib
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from urllib import request, error
from uuid import UUID


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValueError("redirect refused")


def call(state, route, data=None):
    headers = {"Authorization": "Bearer "+state["credential"], "Content-Type": "application/json"}
    req = request.Request(state["url"]+"/host-join/"+route, headers=headers,
                          data=json.dumps(data).encode() if data is not None else None)
    with request.build_opener(NoRedirect).open(req, timeout=45) as response:
        return json.load(response) if data is not None else response.read()


def save(path, value):
    part = path.with_suffix(".tmp")
    part.write_text(json.dumps(value), encoding="utf8")
    part.replace(path)


def read(path):
    return json.loads(path.read_bytes())


def _boot_uuid():
    if sys.platform == "linux":
        return UUID(Path("/proc/sys/kernel/random/boot_id").read_text(encoding="ascii").strip())
    if sys.platform == "win32":
        import ctypes
        # SYSTEM_BOOT_ENVIRONMENT_INFORMATION begins with the boot session GUID.
        info = ctypes.create_string_buffer(64)
        if ctypes.windll.ntdll.NtQuerySystemInformation(90, info, len(info), None) == 0:
            return UUID(bytes_le=info.raw[:16])
    if sys.platform == "darwin":
        return UUID(subprocess.check_output(["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"],
                                            stderr=subprocess.DEVNULL, timeout=1).decode("ascii").strip())


@lru_cache(maxsize=1)
def machine_key():
    """A display hint shared by executors on one kernel, never an access credential."""
    try:
        boot = _boot_uuid()
        if boot and boot.int:
            return hashlib.sha256(b"loom-devops:boot:v1\0" + boot.bytes).hexdigest()
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        pass
    return ""


def report(home, state):
    memory = 0
    if hasattr(os, "sysconf") and "SC_PHYS_PAGES" in os.sysconf_names:
        memory = max(0, os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") // 1048576)
    elif sys.platform == "win32":
        import ctypes
        buf = ctypes.create_string_buffer(64)
        buf[0] = b"\x40"
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(buf):
            memory = int.from_bytes(buf[8:16], "little") // 1048576
    return dict(host=state["host"], channel=state["channel"], capabilities=state["capabilities"],
                machine=machine_key(),
                platform="windows" if os.name=="nt" else sys.platform, resources=dict(cpu=os.cpu_count() or 1, memory_mb=memory,
                                                       disk_free_mb=shutil.disk_usage(home).free//1048576))


def oic(state, *args):
    result = subprocess.run([state["bin"], "--config", state["config"], *args],
                            stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=90)
    return result.stdout


def connection(state):
    try:
        info = json.loads(oic(state, "--json", "connections"))
        return next((c for c in info["connections"] if c.get("registered") and c.get("connected")
                     and not c.get("paused") and info["host"] == state["oi_host"]
                     and c.get("instance_id") == state["instance"] and c.get("channel_id") == state["channel"]), None)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def provision(home, state, profiles):
    # Same Store adapter, local policy and install journal as an App Center toolkit.
    policy = home/"toolkit.json"
    if not policy.exists():
        profile = dict(python={}, docker={})
        profile.update(profiles.get(state["platform"], {}))
        save(policy, dict(version=1, platform="windows" if os.name == "nt" else sys.platform,
                          capabilities=profile))

    def adapter(data):
        proc = subprocess.run([sys.executable, "-I", "-B", str(home/"store_host.py"), str(policy)],
                              input=json.dumps(data).encode(), capture_output=True, timeout=900, check=True)
        return json.loads(proc.stdout)

    for cap in state["capabilities"]:
        args = dict(action="inspect", capabilities=[cap])
        info = adapter(args)
        status = info["capabilities"][cap]
        if status["state"] == "missing":
            key = hashlib.sha256((state["op"] + "/" + cap).encode()).hexdigest()
            adapter(dict(args, action="install", request_id=key, policy=info["policy"]))
            status = adapter(args)["capabilities"][cap]
        if status["state"] != "ready":
            raise RuntimeError("missing_" + cap[:80])


def install(args, program, adapter):
    if os.name != "nt":
        os.umask(0o077)
    home = Path(os.environ.get("LOOM_HOST_HOME", Path.home()/".loom-host")).absolute()
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    if home.is_symlink() or (os.name != "nt" and
                             (home.stat().st_uid != os.getuid() or home.stat().st_mode & 0o077)):
        raise SystemExit("Use a private host directory")
    if (home/"state.json").exists():
        prev = read(home/"state.json")
        if prev["op"] != args["op"] or prev["url"] != args["url"]:
            raise SystemExit("This directory already belongs to another host")
        print("Already registered", prev["host"])
        return
    osname = "windows" if os.name == "nt" else sys.platform
    arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64"}.get(platform.machine().lower(),
                                                                          platform.machine().lower())
    key = osname + "-" + arch
    if key not in args["binaries"]:
        raise SystemExit("No approved OIC package for "+key)
    local = home/("oic.exe" if os.name == "nt" else "oic")
    existing = os.environ.get("LOOM_OIC_CONFIG")
    if args["expected"] and not existing:
        raise SystemExit("Set LOOM_OIC_CONFIG to the existing OIC configuration")
    if existing and not args["expected"]:
        raise SystemExit("Select the existing OIS device before importing an OIC")
    state = dict(url=args["url"], instance=args["instance"], ois_url=args["ois_url"], op=args["op"],
                 credential=secrets.token_urlsafe(40), bin=str(local), platform=key,
                 config=str(Path(existing).resolve(strict=True) if existing else home/"oic.yaml"))
    try:
        data = call(state, "claim", dict(operation_id=state["op"], ticket=args["ticket"], oi_host=args["expected"],
                                          hostname=platform.node()))
    except (OSError, ValueError):
        raise SystemExit("Invitation no longer available or controller unreachable") from None
    invite = home/"invitation.json"
    try:
        state.update({k: data[k] for k in ("host", "oi_host", "channel", "capabilities")})
        blob = local.read_bytes() if local.is_file() else call(state, state["op"]+"/"+key)
        if hashlib.sha256(blob).hexdigest() != args["binaries"][key]:
            raise RuntimeError("oic_digest_mismatch")
        if not local.is_file():
            local.write_bytes(blob)
            local.chmod(0o700)
        if "invitation" in data:
            save(invite, data["invitation"])
            oic(state, "--non-interactive", "connect", "--invite", str(invite))
            invite.unlink(missing_ok=True)
        for _ in range(30):
            if connection(state):
                break
            time.sleep(1)
        else:
            raise RuntimeError("oic_not_connected")
        (home/"store_host.py").write_text(adapter, encoding="utf8")
        (home/"executor.py").write_text(program, encoding="utf8")
        provision(home, state, data["profiles"])
        if "challenge" in data:
            profile = connection(state)
            if not profile:
                raise RuntimeError("oic_not_connected")
            subprocess.run([state["bin"], "--config", state["config"], "--json", "--non-interactive",
                            "prove", "--connection", profile["name"], "--expect-instance", state["instance"],
                            "--expect-host", state["oi_host"], "--input", "-"],
                           input=json.dumps(dict(challenge=data["challenge"])).encode(),
                           capture_output=True, check=True, timeout=30)
        save(home/"state.json", state)
        options = dict(creationflags=0x08000000) if os.name == "nt" else dict(start_new_session=True)
        with (home/"executor.log").open("ab") as stream:
            process = subprocess.Popen([sys.executable, "-I", "-B", str(home/"executor.py"), "--serve"],
                                       cwd=home, stdin=subprocess.DEVNULL, stdout=stream, stderr=stream, **options)
        for _ in range(60):
            if process.poll() is not None:
                raise RuntimeError("executor_failed")
            if (home/"ready").exists():
                print("Connected", state["host"])
                return
            time.sleep(1)
        print("Waiting for controller", state["host"])
    except Exception as problem:
        code = str(problem) if isinstance(problem, RuntimeError) else "host_install_failed"
        call(state, "finish", dict(operation_id=state["op"], error=code))
        raise SystemExit(code) from None
    finally:
        invite.unlink(missing_ok=True)


def probe(port, path):
    try:
        with request.build_opener(request.ProxyHandler({}), NoRedirect).open(
                "http://127.0.0.1:%d%s" % (port, path), timeout=2) as response:
            return 200 <= response.status < 300
    except (OSError, ValueError):
        return False


def docker(*args):
    return subprocess.run(["docker", *args], capture_output=True, timeout=180, check=True,
                          stdin=subprocess.DEVNULL).stdout.decode().strip()


def container(name, profile, owner):
    image, port = profile["image"], profile["port"]
    if (not re.fullmatch(r"[a-z0-9][a-z0-9_./:-]*@sha256:[0-9a-f]{64}", image)
            or type(port) is not int or not 1 <= port <= 65535):
        raise ValueError("invalid image")
    names = docker("ps", "-a", "--format", "{{.Names}}").splitlines()
    if name not in names:
        docker("run", "-d", "--name", name, "--label", "loom.executor="+owner,
               "--cap-drop=ALL", "--security-opt=no-new-privileges", "--restart=unless-stopped",
               "-p", "127.0.0.1::%d" % port, image)
    info = json.loads(docker("inspect", name))[0]
    if info["Config"]["Labels"].get("loom.executor") != owner or info["Config"]["Image"] != image:
        raise ValueError("identity conflict")
    return int(info["NetworkSettings"]["Ports"][str(port)+"/tcp"][0]["HostPort"])


def static(content, port=0):
    body = content.encode("utf8")

    class Static(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            self.send_response(200 if self.path == "/" else 404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    server = ThreadingHTTPServer(("127.0.0.1", port), Static)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def retire(key, profile, owner, journal, replicas, servers):
    """Only a replica previously journalled for this executor and exact release."""
    if not re.fullmatch(r"loom-[0-9a-f]{24}", key):
        raise ValueError()
    if key not in replicas:
        return
    if replicas[key]["profile"] != profile:
        raise ValueError()
    if profile["runtime"] == "docker":
        if key in docker("ps", "-a", "--format", "{{.Names}}").splitlines():
            info = json.loads(docker("inspect", key))[0]
            if (info["Config"]["Labels"].get("loom.executor") != owner
                    or info["Config"]["Image"] != profile["image"]):
                raise ValueError()
            if info["State"]["Running"]:
                docker("stop", info["Id"])
            docker("rm", info["Id"])
    else:
        server = servers.pop(key)
        server.shutdown()
        server.server_close()
    del replicas[key]
    save(journal, replicas)


def serve(home):
    # A restarted supervisor must never race a live executor in this directory.
    lock = (home/"executor.lock").open("a+b")
    if os.name == "nt":
        import msvcrt
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    state = read(home/"state.json")
    if not (home/"ready").exists() and not connection(state):
        raise SystemExit("OIC unavailable")
    (home/"executor.pid").write_text(str(os.getpid()))
    journal = home/"replicas.json"
    replicas = read(journal) if journal.exists() else {}
    servers = {}
    for key, row in replicas.items():
        if row["profile"]["runtime"] == "static":
            servers[key] = static(row["profile"]["content"], row["port"])
    response = {}
    ready = (home/"ready").exists()
    while True:
        try:
            if not connection(state):
                time.sleep(5)
                continue
            if not ready:
                out = call(state, "finish", dict(report(home, state), operation_id=state["op"]))
                if out["status"] in ("expired", "failed", "cancelled"):
                    return
                if out["status"] != "succeeded":
                    time.sleep(3)
                    continue
                ready = True
                (home/"ready").touch()
            health = {key: row["port"] for key, row in replicas.items()
                      if probe(row["port"], row["profile"].get("health", "/"))}
            out = call(state, "sync", dict(report(home, state), health=health, **response))
            response = {}
            task = out.get("task")
            if task and task["expires_at"] > time.time()*1000:
                results = {}
                try:
                    profile = task["profile"]
                    for key in task["retire"]:
                        retire(key, profile, state["host"], journal, replicas, servers)
                    for key in task["ids"]:
                        if task["expires_at"] <= time.time()*1000:
                            raise ValueError()
                        if not re.fullmatch(r"loom-[0-9a-f]{24}", key):
                            raise ValueError()
                        if key not in replicas:
                            if profile["runtime"] == "docker":
                                port = container(key, profile, state["host"])
                            elif profile["runtime"] == "static":
                                servers[key] = static(profile["content"])
                                port = servers[key].server_port
                            else:
                                raise ValueError()
                            replicas[key] = dict(profile=profile, port=port)
                            save(journal, replicas)
                        row = replicas[key]
                        if row["profile"] != profile:
                            raise ValueError()
                        for _ in range(25):
                            if probe(row["port"], profile.get("health", "/")):
                                results[key] = row["port"]
                                break
                            time.sleep(1)
                        else:
                            raise ValueError()
                    response = dict(operation_id=task["operation_id"], results=results)
                except (ValueError, KeyError, OSError, subprocess.SubprocessError):
                    # The task owns only these additions. Never roll back the original
                    # deployment or another task's healthy replicas.
                    for key in task["ids"]:
                        try:
                            retire(key, task["profile"], state["host"], journal, replicas, servers)
                        except (ValueError, KeyError, OSError, subprocess.SubprocessError):
                            print("Could not verify removal of", key, flush=True)
                    response = dict(operation_id=task["operation_id"], error="unhealthy")
        except error.HTTPError as e:
            if e.code in (401, 403):
                return
        except (OSError, ValueError):
            pass
        time.sleep(1 if response else 5)


if __name__ == "__main__" and sys.argv[1:] == ["--serve"]:
    serve(Path(__file__).resolve().parent)
