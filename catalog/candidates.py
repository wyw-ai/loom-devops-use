"""Accept an authenticated build as an immutable candidate. Never contact OIS here."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil

if __package__:
    from . import publish
else:
    import publish


def permit(policy, entry, claims):
    # A separately dispatched cross-repository build requires an explicit two-commit pin.
    # Do not trust an upload's assertion about the source of the build.
    rule = publish.checked(entry, policy)
    builder = claims["repository"]
    spec = policy.get("candidate_builds", {}).get(builder, {})
    if not spec or rule["visibility"] != "public":
        raise PermissionError("unapproved candidate build")
    flow = builder + "/.github/workflows/registry-build.yml@" + claims["ref"]
    m = entry["manifest"]
    if not (claims["event_name"]=="workflow_dispatch" and claims["runner_environment"]=="github-hosted"
            and claims["repository_id"]==str(spec["id"]) and claims["repository_visibility"]==spec["visibility"]
            and claims["workflow_ref"]==flow and claims.get("job_workflow_ref",flow)==flow
            and claims["sha"]==spec["builder"] and claims["ref"]==spec["ref"]
            and rule["repository"]==spec["source"]
            and entry["commit"]==spec["commit"] and m["version"]==spec["version"]
            and entry["kind"]+"/"+m["name"] in spec["packages"] and m["platform"] in spec["platforms"]):
        raise PermissionError("unapproved candidate build")


def managed(policy, entry):
    rule = policy["repositories"][entry["repo"]]
    return entry["kind"]+"/"+entry["manifest"]["name"] in rule.get("managed", [])


def normalized(entry, claims):
    row = {k:entry[k] for k in ("repo","kind","commit","manifest","path","sha256","size_bytes")}
    row.update(run_id=int(claims["run_id"]),builder=claims["sha"],builder_repository=claims["repository"])
    return row


def release_id(row):
    m = row["manifest"]
    return (m["publisher"], row["kind"], m["name"], m["platform"], m["arch"],
            tuple(map(int, m["version"].split("."))))


def published(policy):
    """Read only releases that passed the Registry receipt and ACL barrier."""
    directory = Path(policy["directory"])
    acl = directory / "access.json"
    if not acl.exists():
        return
    for sha, channels in json.loads(acl.read_bytes()).items():
        if not re.fullmatch("[a-f0-9]{64}", sha):
            raise ValueError("invalid release index")
        path = directory / (sha + ".json")
        if not path.exists():
            continue
        row = json.loads(path.read_bytes())
        if row.get("manifest", {}).get("publisher") != policy["publisher"]:
            continue
        if sha != row["sha256"] or row["kind"] not in ("app", "bundle"):
            raise ValueError("invalid release index")
        yield row, channels


def metadata(root, entry):
    return root / (hashlib.sha256(entry["path"].encode()).hexdigest() + ".json")


def conflicts(old, new):
    return old["sha256"] != new["sha256"] or old["manifest"] != new["manifest"]


def check_available(policy, entries):
    requested = {release_id(row): row for row in entries}
    for row, _ in published(policy):
        other = requested.get(release_id(row))
        if other and conflicts(row, other):
            raise ValueError("immutable_conflict")


def store(policy, entry, source):
    publish.checked(entry,policy)
    publish.verify(source,entry)
    root = Path(policy["spool"])/"candidates"
    root.mkdir(mode=0o700,exist_ok=True)
    target = root/(entry["sha256"]+".zip")
    meta = metadata(root, entry)
    # A Bundle may also be created by the site publisher. Its coordinates
    # are immutable even if there has never been a CI candidate for them.
    with publish.publish_lock(Path(policy["directory"])/".publish.lock"):
        check_available(policy, [entry])
        if meta.exists():
            old=json.loads(meta.read_bytes())
            if any(old[k]!=entry[k] for k in ("sha256","repo","commit","manifest","path","kind","size_bytes")):
                raise ValueError("candidate version is immutable")
        if not target.exists():
            with publish.atomic(target) as f,source.open("rb") as src:
                shutil.copyfileobj(src,f)
        publish.verify(target,entry)
        if not meta.exists():
            with publish.atomic(meta) as f:
                f.write(json.dumps(entry,sort_keys=True).encode())
    return entry["size_bytes"]
