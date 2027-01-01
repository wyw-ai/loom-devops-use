"""Opt-in transport from the site publisher to a pinned OI build-use recipe.

Dispatch runs on the site; package runs inside the node's detached Git worktree.
The builder never receives the OIS configuration or the Registry publish key.
"""
import base64
import hashlib
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import time

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from catalog import build, registry_build
from providers import build_oi
from sdk.contract import digest, loads, require

FILE = "registry-release.tar"


def package(recipe, publisher, *platforms):
    root = Path.cwd()
    task = dict(recipe=recipe, publisher=publisher, platforms=platforms, source_path=str(root),
                source=build.bound_source(root, build.APPS[recipe]),
                version=os.environ["LOOM_BUILD_VERSION"], commit=build.git(root, "rev-parse", "HEAD"))
    with (root / FILE).open("xb") as archive:
        registry_build.execute(task, archive)


def dispatch(task, config, out):
    require(not task.get("source_path") and task["publisher"] == config["publisher"])
    route = config["recipes"][task["recipe"]]
    require(task["source"] == route["repository"] and task["platforms"] == route["platforms"])
    conf = config["build_oi"]
    nodes = build_oi.matches(build_oi.discover(conf), route)
    node, = [n for n in nodes if n["id"] == route["instance_ref"] and n["host"] == route["host"]]
    job_id = "registry-" + digest([task, route, conf["instance_id"]])
    args = dict(job_id=job_id, recipe=route["recipe"], repository=route["repository"],
                commit=task["commit"], version=task["version"])
    reply = build_oi.invoke(conf, node, "build", **args)
    deadline = time.monotonic() + 850
    while True:
        require(all(reply.get(k) == v for k, v in args.items()), "invalid_build_receipt")
        if reply["state"] == "succeeded":
            break
        require(reply["state"] in ("queued", "running") and time.monotonic() < deadline, "build_failed")
        time.sleep(1)
        reply = build_oi.invoke(conf, node, "status", job_id=job_id)
    item, = reply["artifacts"]
    require(item["name"] == FILE and type(item["size"]) is int and 0 < item["size"] <= 2 << 30
            and re.fullmatch("[0-9a-f]{64}", item["sha256"]), "invalid_build_receipt")
    with tempfile.TemporaryFile() as f:
        check = hashlib.sha256()
        while f.tell() < item["size"]:
            limit = min(192 * 1024, item["size"] - f.tell())
            packet = build_oi.invoke(conf, node, "read_artifact", job_id=job_id,
                                     name=FILE, offset=f.tell(), limit=limit)
            chunk = base64.b64decode(packet["data"], validate=True)
            require(len(chunk) == limit, "invalid_artifact_chunk")
            check.update(chunk)
            f.write(chunk)
        require(check.hexdigest() == item["sha256"], "artifact_corrupt")
        f.seek(0)
        shutil.copyfileobj(f, out)


if __name__ == "__main__":
    if sys.argv[1] == "package":
        package(*sys.argv[2:])
    else:
        require(sys.argv[1] == "dispatch" and len(sys.argv) == 3)
        dispatch(loads(sys.stdin.buffer.readline(8192)), loads(Path(sys.argv[2]).read_bytes()), sys.stdout.buffer)
