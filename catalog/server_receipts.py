"""Receive server binaries separately from public OIApp packages.

Run by the existing single-writer OIDC receiver. A receipt never authorizes rollout.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time


def require(ok):
    if not ok:
        raise ValueError("server delivery outside policy")


def authorize(policy, entry, claims):
    require(type(entry) is dict and set(entry) == {
        "kind", "schema", "repository", "commit", "artifact", "sha256", "size",
        "size_bytes", "path", "platform", "dependencies"})
    repo = claims["repository"]
    rule = policy["servers"][repo]
    ref = claims["ref"]
    flow = repo + "/.github/workflows/server-build.yml@" + ref
    # Branch validation is explicit and bound to a reviewed commit. Main can
    # be followed by policy once operators elect to trust its CI.
    pin = rule["refs"].get(ref)
    artifacts = rule["artifacts"]
    require(isinstance(artifacts, list) and 0 < len(artifacts) <= 64 and
            all(isinstance(name, str) for name in artifacts) and len(set(artifacts)) == len(artifacts))
    if not (entry["kind"] == "server" and entry["schema"] == 1
            and entry["repository"] == "https://github.com/" + repo
            and str(rule["id"]) == claims["repository_id"]
            and rule["visibility"] == claims["repository_visibility"]
            and claims["event_name"] in ("push", "workflow_dispatch")
            and claims["workflow_ref"] == flow and claims.get("job_workflow_ref", flow) == flow
            and claims["runner_environment"] == "github-hosted"
            and claims["sha"] == entry["commit"]
            and (pin == claims["sha"] or (ref == "refs/heads/main" and pin == "follow"))
            and entry["platform"] == "linux/amd64"
            and entry["artifact"] == entry["path"] and entry["artifact"] in artifacts):
        raise PermissionError("unexpected delivery identity")
    require(re.fullmatch(r"[a-zA-Z0-9_.-]+", entry["artifact"]) and
            re.fullmatch("[a-f0-9]{40}", entry["commit"]) and
            re.fullmatch("[a-f0-9]{64}", entry["sha256"]))
    require(type(entry["size"]) is int and 0 < entry["size"] == entry["size_bytes"] <= 128 << 20)
    require(type(entry["dependencies"]) is dict and len(entry["dependencies"]) <= 20 and all(
        re.fullmatch("[a-zA-Z0-9_.-]{1,64}", k) and re.fullmatch("[a-f0-9]{40}", v)
        for k, v in entry["dependencies"].items()))
    for field in ("run_id", "run_number", "run_attempt"):
        require(re.fullmatch("[0-9]{1,20}", str(claims[field])))
    return dict(entry, ref=ref, run_id=int(claims["run_id"]),
                sequence=[int(claims["run_number"]), int(claims["run_attempt"])])


def save(path, record):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(json.dumps(record, sort_keys=True).encode())
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)


def receive(policy, msg, data):
    item = msg["entry"]
    root = Path(policy["spool"]) / "servers" / str(item["run_id"])
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    size, sha = item["size"], item["sha256"]
    part, target = root / (sha + ".part"), root / sha
    offset, op = msg["offset"], msg["operation"]
    require(type(offset) is int and 0 <= offset <= size)
    n = part.stat().st_size if part.exists() else 0
    if op == "begin":
        for p in root.parent.glob("*/*.part"):
            if time.time() - p.stat().st_mtime > 86400:
                p.unlink()
        return size if target.exists() else (part.stat().st_size if part.exists() else 0)
    if op == "append":
        end = offset + len(data)
        require(data and end <= size)
        if end <= n:
            with part.open("rb") as f:
                f.seek(offset)
                require(f.read(len(data)) == data)
        else:
            require(offset == n and sum(p.stat().st_size for p in root.parent.glob("*/*")) + len(data) <= 8 << 30)
            with part.open("ab") as f:
                f.write(data)
        return end
    require(op == "publish" and not data and offset == size)
    src = target if target.exists() else part
    require(src.is_file())
    if src.stat().st_size != size or hashlib.sha256(src.read_bytes()).hexdigest() != sha:
        part.unlink(missing_ok=True)
        raise ValueError("digest mismatch")
    if src == part:
        part.replace(target)
    receipt = root / ("receipt-%d-%s.json" % (item["sequence"][1], item["artifact"]))
    if receipt.exists():
        require(json.loads(receipt.read_bytes()) == item)
    else:
        save(receipt, item)
    return size
