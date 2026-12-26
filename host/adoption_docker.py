"""Local Docker primitives for an explicitly enrolled single Manager.

All container control targets are immutable IDs. Only descendants created by this
operation can be removed. We do not enumerate containers or inspect their Env.
"""
import os
from http.client import HTTPConnection, HTTPException
from pathlib import Path
import re
import socket
import subprocess
import time

from sdk.contract import Refusal, digest, loads, require


def _docker(*args, data=None, timeout=45):
    # Only propagate variables explicitly selected for the child. In particular
    # ignore ambient Docker contexts and Compose configuration on this host.
    env = {k: os.environ[k] for k in ("PATH", "HOME", "SYSTEMROOT", "USERPROFILE") if k in os.environ}
    for i, flag in enumerate(args[:-1]):
        if flag == "--env" and "=" not in args[i+1]:
            name = args[i+1]
            require(name in os.environ and not name.startswith(("DOCKER_", "COMPOSE_", "LD_")),
                    "grant_environment_required")
            env[name] = os.environ[name]
    try:
        result = subprocess.run(["docker", "--host=unix:///var/run/docker.sock", *args],
                                input=data or b"", capture_output=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        raise Refusal("docker_timeout") from None
    except OSError:
        raise Refusal("docker_unavailable") from None
    require(result.returncode == 0, "docker_operation_failed")
    return result.stdout.decode("utf8").strip()


def wait(check, timeout, code):
    stop = time.monotonic() + timeout
    while not check():
        require(time.monotonic() < stop, code)
        time.sleep(.25)


def health(port):
    connection = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request("GET", "/health")
        response = connection.getresponse()
        if response.status == 200:
            reply = loads(response.read(8192).decode("utf8"))
            if reply.get("status") == "ok" and reply.get("worker") == "alive":
                return reply.get("release")
    except (ValueError, OSError, HTTPException):
        pass
    finally:
        connection.close()


def free(port):
    with socket.socket(socket.AF_INET) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            raise Refusal("manager_port_busy") from None


def inspect(name):
    fmt = ("{{json .Id}}\n{{json .Name}}\n{{json .Image}}\n{{json .State.Running}}\n"
           "{{json .HostConfig.NetworkMode}}\n{{json .HostConfig.RestartPolicy.Name}}\n"
           '{{json (index .Config.Labels "com.docker.compose.project")}}\n'
           '{{json (index .Config.Labels "com.docker.compose.service")}}\n'
           "{{json .Mounts}}\n{{json .Args}}")
    values = _docker("container", "inspect", "--format", fmt, name).splitlines()
    return dict(zip(("id", "name", "image", "running", "network", "restart", "project",
                     "service", "mounts", "args"), map(loads, values), strict=True))


def check_identity(profile, old):
    require(old["running"] and old["name"] == "/" + profile["container"]
            and old["project"] == profile["project"]
            and old["service"] == profile.get("service", "manager")
            and old["network"] == "host" and old["restart"] in ("no", "unless-stopped", "always")
            and re.fullmatch("[0-9a-f]{64}", old["id"]), "manager_identity_conflict")
    args = old["args"]
    require(args.count("--state") == args.count("--port") == 1 and "serve" in args
            and args[args.index("--port")+1] == str(profile["port"]),
            "manager_listener_unverified")
    target = args[args.index("--state")+1]
    require(any(m["Type"] == "bind" and m["Source"] == profile["site"] and m["RW"]
                and m["Destination"] == target == profile["site"] for m in old["mounts"]),
            "state_mount_unverified")
    mounts = []
    for m in old["mounts"]:
        if m["Destination"] == target:
            continue
        # Only reuse individually attested, unchanged business dependencies.
        source, dest = Path(m["Source"]), Path(m["Destination"])
        require(m["Type"] == "bind" and source.is_absolute() and dest.is_absolute()
                and (source.is_file() or source.is_dir()) and source.resolve() == source
                and str(dest) not in ("/", "/opt/loom")
                and "," not in str(source) + str(dest), "dependency_mount_review_required")
        mounts.append(dict(source=str(source), destination=str(dest), read_only=not m["RW"]))
    require(profile.get("mounts", []) == mounts, "dependency_mount_review_required")


class Docker:
    def __init__(self, profile):
        self.profile = profile
        self.home = Path(profile["home"])
        self.nodes = profile.get("nodes", ["a", "b"])
        self.created = {}
        self.grants = set()
        self.stop_requested = False

    def observe(self):
        p = self.profile
        self.old = inspect(p["container"])
        check_identity(p, self.old)
        members = _docker("ps", "--no-trunc", "--filter", "label=com.docker.compose.project=" + p["project"],
                          "--filter", "label=com.docker.compose.service=" + self.old["service"],
                          "--format", "{{.ID}}")
        require(members.splitlines() == [self.old["id"]], "manager_identity_conflict")
        self.previous = health(p["port"])
        require(self.previous, "legacy_manager_unhealthy")
        image = _docker("image", "inspect", "--format", "{{.Id}}", p["runtime_image"])
        require(image == p["runtime_image"], "runtime_image_changed")
        for port in p["ports"]:
            free(port)
        return digest([self.old, self.previous, image])

    def stop_old(self):
        # Disable daemon auto-restart first. Keep the original container and
        # image as the rollback target. Never time out into a forcible kill.
        name = self.old["id"]
        require(inspect(name) == self.old, "manager_identity_changed")
        _docker("update", "--restart=no", name)
        self.stop_requested = True
        _docker("stop", "--time=-1", name, timeout=90)
        require(not inspect(name)["running"], "legacy_manager_still_running")

    def start_old(self):
        name = self.old["id"]
        live = inspect(name)
        require(self.stop_requested and live == dict(self.old, restart="no", running=live["running"]),
                "manager_identity_changed")
        _docker("update", "--restart=" + self.old["restart"], name)
        if not inspect(name)["running"]:
            _docker("start", name)
        wait(lambda: health(self.profile["port"]) == self.previous, 35, "old_manager_unavailable")

    def run(self, role, *args, node=None, port=None, data=None):
        p = self.profile
        long_running = role in ("serve", "executor", "feeds", "edge")
        env = {}
        mounts = []
        if role == "rehearse":
            env.update(LOOM_CLUSTER_NODES=",".join(self.nodes), LOOM_RESTORE_DATABASE_URL=None)
            mounts = [dict(source=str(self.backup), destination="/backup", read_only=True)]
            for file in ("origin.json", "upstream.json"):
                mounts.append(dict(source=str(self.home / file), destination="/input/" + file,
                                   read_only=True))
        elif role != "edge":
            env.update(LOOM_NATIVE_SITE=p["site"], LOOM_NATIVE_HOME=p["home"],
                       LOOM_CLUSTER_NODES=",".join(self.nodes), LOOM_DEVOPS_DATABASE_URL=None)
            mounts.extend([dict(source=x, destination=x, read_only=False)
                           for x in (p["site"], p["home"])])
            mounts.extend(p.get("mounts", []))
        if role == "executor":
            env["LOOM_BUS_REDIS"] = None
        if role in ("feeds", "adopt-with-feed", "rehearse") and p["upstream"].get("inbox"):
            path = p["upstream"]["inbox"]
            mounts.append(dict(source=path, destination=path, read_only=True))
        if role in ("serve", "executor"):
            env.update({name: None for name in self.grants})
        if role == "edge":
            env["LOOM_UPSTREAMS"] = ",".join("127.0.0.1:" + str(n) for n in p["ports"])
        if node:
            env["LOOM_NODE"] = node
        if port:
            env["LOOM_PORT"] = str(port)
        name = "loom-" + self.tag + "-" + role + ("-" + node if node else "")
        flags = ["--name", name, "--label", "loom.adoption=" + self.tag,
                 "--network=host", "--read-only", "--tmpfs=/tmp:mode=1777",
                 "--cap-drop=ALL", "--security-opt=no-new-privileges",
                 "--user", f"{os.geteuid()}:{os.getegid()}"]
        for m in mounts:
            spec = "type=bind,src=" + m["source"] + ",dst=" + m["destination"]
            flags.extend(["--mount", spec + (",readonly" if m["read_only"] else "")])
        for k, v in env.items():
            flags.extend(["--env", k if v is None else k + "=" + v])
        module = ["host.adoption_backup"] if role == "rehearse" else ["host.native", role]
        command = ["--entrypoint=python", p["runtime_image"], "-B", "-m", *module, *args]
        if not long_running:
            response = _docker("run", "--rm", "-i", *flags, *command, data=data, timeout=120)
            return loads(response)
        cid = _docker("create", "--restart=unless-stopped", *flags, *command)
        require(re.fullmatch("[0-9a-f]{64}", cid), "docker_receipt_invalid")
        self.created[name] = cid
        _docker("start", cid)

    def undo(self):
        for name, cid in reversed(self.created.items()):
            tag = _docker("container", "inspect", "--format",
                          '{{index .Config.Labels "loom.adoption"}}', cid)
            require(tag == self.tag, "adoption_owner_changed")
            _docker("update", "--restart=no", cid)
            _docker("stop", "--time=-1", cid, timeout=65)
            require(not inspect(cid)["running"], "replica_still_running")
            _docker("rm", cid)
