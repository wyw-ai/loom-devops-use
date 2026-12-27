"""One resumable build-use step per Executor tick, never a second job queue."""
import base64
import hashlib
import os
from pathlib import Path
import re
import tempfile

from manager.builds import file_path
from manager.state import now
from providers import build_oi
from sdk.contract import Refusal, require
from sdk.manifest import sha

CHUNK = 192 * 1024
MAX_SIZE = 2 << 30


def receive(db, invoke, item):
    size = item.get("size")
    require(type(size) is int and 0 < size <= MAX_SIZE and isinstance(item.get("sha256"), str),
            "invalid_build_receipt")
    dest = file_path(db, item["sha256"])
    dest.parent.mkdir(mode=0o700, exist_ok=True)
    if dest.exists():
        require(not dest.is_symlink() and dest.stat().st_size == size and sha(dest) == dest.name,
                "artifact_corrupt")
        return
    temp = tempfile.NamedTemporaryFile(dir=dest.parent, delete=False)
    try:
        with temp:
            checksum = hashlib.sha256()
            while temp.tell() < size:
                limit = min(CHUNK, size - temp.tell())
                packet = invoke("read_artifact", name=item["name"], offset=temp.tell(), limit=limit)
                try:
                    data = base64.b64decode(packet["data"], validate=True)
                except (ValueError, KeyError, TypeError):
                    raise Refusal("invalid_artifact_chunk") from None
                require(len(data) == limit, "invalid_artifact_chunk")
                checksum.update(data)
                temp.write(data)
            require(checksum.hexdigest() == dest.name, "artifact_corrupt")
            temp.flush()
            os.fsync(temp.fileno())
        os.replace(temp.name, dest)
    finally:
        Path(temp.name).unlink(missing_ok=True)


def tick(db, site, op, package, candidate):
    from executor.jobs import save
    conf = site.get("build_oi")
    require(conf, "build_oi_unavailable")
    node, target = package["node"], package["definition"]
    job_id = op["operation_id"]
    request = dict(job_id=job_id, recipe=target["recipe"], commit=package["commit"],
                   repository=package["repository"])

    def invoke(action, **kwargs):
        return build_oi.invoke(conf, node, action, job_id=job_id, **kwargs)

    try:
        if not op.get("submitted"):
            # A lost response can only retry this exact job on this exact instance.
            matches = build_oi.matches(build_oi.discover(conf), target)
            require(any(all(n[k] == v for k, v in node.items()) for n in matches), "build_node_changed")
            receipt = build_oi.invoke(conf, node, "build", **request)
            op.update(submitted=True)
            save(db, op, "submitted", node=node["id"])
        else:
            receipt = invoke("status")
        require(all(receipt.get(k) == v for k, v in request.items()), "invalid_build_receipt")
        state = receipt.get("state")
        if state not in ("running", "queued") or now() >= op.get("read_logs_at", 0):
            log = invoke("logs").get("text", "")
            require(type(log) is str, "invalid_build_log")
            db.put("build_log", job_id, dict(text=log[-4096:]))
            op["read_logs_at"] = now() + 5000
        if state in ("running", "queued"):
            require(now() - op["created"] < 7100000, "build_timeout")
            op["poll_after"] = now() + 1200
            save(db, op, None)
            return False
        if state in ("failed", "cancelled"):
            code = receipt.get("error") or "BUILD_FAILED"
            raise Refusal(code.lower() if re.fullmatch("[A-Z_]{1,64}", code) else "build_failed")
        files = receipt.get("artifacts")
        require(state == "succeeded" and type(files) is list and all(
            isinstance(f, dict) and set(f) == {"name", "size", "sha256"} and isinstance(f["name"], str)
            for f in files) and sorted(f["name"] for f in files) == sorted(target["outputs"]),
            "invalid_build_receipt")
        for item in files:
            receive(db, invoke, item)
    except Refusal as error:
        if error.code != "build_oi_unavailable" or op.get("retries", 0) >= 5:
            raise
        op["retries"] = op.get("retries", 0) + 1
        op["poll_after"] = now() + 1000 * 2 ** op["retries"]
        save(db, op, "reconnecting")
        return False
    candidate.update(package=dict(platform=target["platform"], target=package["target"],
                                  recipe=target["recipe"], node=node["id"]),
                     files=files, artifacts={f["name"]: f["sha256"] for f in files})
    return True
