"""Read-only source matching for existing deployments.

Only the site's registered sources can be proposed. A name, tag or revision
string is never evidence. The host must first verify the live release, then
run the normal save_project preview/apply (including resolve and its CAS).
"""

from pathlib import PurePosixPath, PureWindowsPath
import re

from manager.provenance import unit_digests
from providers.github import canonical
from sdk.contract import Refusal, label, require


HINTS = {
    "bound": "应用已绑定更新来源。请另行检查线上版本和候选。",
    "matched": "已找到与运行制品相符的已核准来源。预览更换来源只影响后续构建。",
    "ambiguous": "多个已核准来源与运行制品相符，请核对后指定其中一个。",
    "unbound": "尚无可匹配的持续来源。请先登记同一应用的来源及已核验的历史制品。",
    "unverified": "缺少与线上版本一致的快照或制品回执。请先核对运行版本。",
    "conflict": "来源、清单或历史制品记录有冲突，请先核对再接管。",
}


def _path(value, *, absolute=False):
    require(isinstance(value, str) and value and "\x00" not in value, "invalid_path")
    posix, win = PurePosixPath(value), PureWindowsPath(value)
    require(".." not in win.parts and ".." not in posix.parts, "invalid_path")
    if absolute:
        require(posix.is_absolute() or (win.is_absolute() and re.fullmatch("[a-zA-Z]:", win.drive)),
                "invalid_path")
    else:
        require(not win.anchor and not posix.anchor and posix.parts and ":" not in value, "invalid_path")


def _row(source, revision):
    label(revision)
    record = source.get("revisions", {}).get(revision)
    require(record and revision not in source.get("retired", ())
            and re.fullmatch("[0-9a-f]{64}", record.get("digest", "")), "unknown_revision")
    _path(record.get("path"), absolute=True)
    return record


def _anchor(site, project, release, grant):
    name = label(project["project"])
    current = label(project["source"])
    old = label(release["source"])
    require(grant is None or (grant.has("projects", name) and grant.has("sources", current)
                              and grant.has("sources", old)), "source_denied")
    require(not project.get("removed") and not release.get("pruned")
            and release["project"] == name and release.get("release_id")
            and type(project["revision"]) is int and project["revision"] > 0, "bad_release")
    active = site["sources"][current]
    origin = site["sources"][old]
    require(active["project"] == origin["project"] == name, "source_denied")
    _path(project["manifest"])
    require(project["manifest"] == release["manifest"], "invalid_manifest")
    row = _row(origin, release["revision"])
    require(row["digest"] == release["digest"], "source_changed")
    return active, origin, row


def _units(site, source, release):
    """Check operator attestations against this exact release and unit mapping."""
    rid = release["release_id"]
    claims = site.get("provenance", {}).get(rid, {})
    index = source.get("provenance", {})
    units = unit_digests(release)
    require(set(claims) <= units.keys(), "provenance_conflict")
    evidence = []
    for unit, value in units.items():
        claim = claims.get(unit)
        item = index.get(value)
        identity = dict(project=release["project"], source=release["source"],
                        release_id=rid, unit=unit, digest=value)
        if claim is not None:
            require(all(claim.get(k) == v for k, v in identity.items()), "provenance_conflict")
        if item is not None:
            require(all(item.get(k, v) == v for k, v in identity.items()), "provenance_conflict")
        if claim is not None and item is not None:
            require(all(claim[k] == item[k] for k in ("repository", "commit", "package_sha256")
                        if k in claim and k in item), "provenance_conflict")
        evidence.append((value, claim if claim is not None else item))
    return evidence


def _receipt(upstream, row):
    proof = row.get("origin", {})
    kind = upstream.get("kind")
    if proof.get("verified") is not True or proof.get("kind") != kind:
        return None
    if not re.fullmatch("[a-f0-9]{64}", proof.get("sha256", "")):
        return None
    if kind == "github_release":
        if (all(proof.get(k) == upstream[k] for k in ("repository", "ref", "artifact"))
                and re.fullmatch("[a-f0-9]{40}", proof.get("commit", ""))):
            return proof
    elif kind == "image" and proof.get("location") == upstream["location"]:
        return proof
    elif kind == "workspace" and proof["sha256"] == row["digest"]:
        return proof
    return None


def _target(candidate, manifest):
    upstream = candidate["upstream"]
    require(not candidate.get("github") and upstream.get("mode", "auto") == "auto",
            "source_denied")
    require(candidate.get("manifest", manifest) == manifest
            and (candidate.get("format") == "compose") == (manifest == "rollout.json"),
            "invalid_manifest")
    if upstream["kind"] == "github_release":
        require(canonical(upstream["repository"]) == upstream["repository"] and upstream["ref"],
                "invalid_github_url")
        label(upstream["artifact"])
        if not upstream.get("manager"):
            _row(candidate, upstream["template"])
            if not upstream.get("layout"):
                require(PurePosixPath(upstream["replace"]).name == upstream["artifact"], "wrong_artifact")
    elif upstream["kind"] == "workspace":
        _path(upstream["workspace"], absolute=True)
    elif upstream["kind"] == "image":
        _row(candidate, upstream["ref"])
        require(upstream.get("manifest", "deploy/deployment.yaml") == manifest, "invalid_manifest")
    for key in ("inbox", "store"):
        if key in upstream:
            _path(upstream[key], absolute=True)
    for key in ("replace", "relative", "manifest", "context"):
        if key in upstream:
            _path(upstream[key])
    proof = _receipt(upstream, _row(candidate, candidate["current"]))
    require(proof and ("pin" not in upstream or upstream["pin"] == proof.get("commit")),
            "source_unverified")
    return upstream


def _match(candidate, release, old, units):
    upstream = _target(candidate, release["manifest"])
    origins = [p for p in (release.get("origin"), old.get("origin")) if p and p.get("verified") is True]
    for proof in origins:
        keys = ("repository", "ref", "artifact") if proof.get("kind") == "github_release" else ("repository",)
        require(all(proof[k] == upstream.get(k) for k in keys if k in proof), "provenance_conflict")
    for _, item in units:
        if item and item.get("repository"):
            require(item["repository"] == upstream.get("repository"), "provenance_conflict")

    # A single package receipt cannot vouch for an entire multi-service stack.
    single = len(units) == 1 and len(release.get("spec", {}).get("sequence", ())) == 1
    for key in candidate["revisions"]:
        if key in candidate.get("retired", ()):
            continue
        row = _row(candidate, key)
        proof = _receipt(upstream, row)
        if not proof:
            continue
        if row["digest"] == release["digest"] and proof["kind"] != "image":
            if all(p[k] == proof.get(k) for p in origins for k in ("commit", "sha256") if k in p):
                return "snapshot"
            continue
        if not single:
            continue
        value, item = units[0]
        if proof["kind"] == "image" and value == "sha256:" + proof["sha256"]:
            return "image"
        if (item and proof["kind"] == "github_release"
                and (item.get("github_verified") is True or item.get("verified") is True)
                and item.get("repository") == proof["repository"]
                and item.get("commit") == proof["commit"]
                and item.get("package_sha256", value.removeprefix("sha256:")) == proof["sha256"]):
            return "package"
    raise Refusal("source_unverified")


def _select(site, project, release, source, grant):
    active, origin, old = _anchor(site, project, release, grant)
    if (active.get("upstream") or {}).get("kind") not in (None, "manual"):
        require(active["upstream"]["kind"] in ("github", "github_release", "image", "workspace"),
                "source_denied")
        return dict(state="bound", source=project["source"])
    require(not active.get("github"), "github_managed")
    units = _units(site, origin, release)
    matches = []
    state = "unbound"
    for key, candidate in site["sources"].items():
        if source is not None and source != key:
            continue
        if grant is not None and not grant.has("sources", key):
            continue
        if candidate.get("project") != project["project"] or not candidate.get("upstream"):
            continue
        if candidate["upstream"].get("kind") not in ("github_release", "workspace", "image"):
            continue
        try:
            label(key)
            evidence = _match(candidate, release, old, units)
            matches.append(dict(state="matched", source=key, evidence=evidence))
        except (Refusal, KeyError, TypeError, AttributeError) as exc:
            if isinstance(exc, Refusal) and exc.code == "source_unverified" and state != "conflict":
                state = "unverified"
            else:
                state = "conflict"
    if len(matches) == 1:
        return matches[0]
    return dict(state="ambiguous" if matches else state)


def suggest(site, project, release, grant=None):
    """Metadata only. No I/O or disclosure of paths or inaccessible sources."""
    try:
        result = _select(site, project, release, None, grant)
    except (KeyError, TypeError, AttributeError, Refusal):
        result = dict(state="conflict")
    return dict(result, hint=HINTS[result["state"]])


def plan(site, project, release, source=None, *, grant=None):
    """Generate only save_project inputs. Re-run when applying a host preview."""
    if source is not None:
        label(source)
    try:
        result = _select(site, project, release, source, grant)
    except (KeyError, TypeError, AttributeError):
        raise Refusal("source_binding_conflict") from None
    require(result["state"] == "matched", "source_binding_" + result["state"])
    return dict(mode="update", project=project["project"], source=result["source"],
                expected_revision=project["revision"], manifest=project["manifest"])
