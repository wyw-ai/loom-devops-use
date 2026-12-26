"""Bind verified GitHub sources to immutable artifacts. Metadata only; runtime is untouched."""

import json
import re
import urllib.request
from pathlib import PurePosixPath, PureWindowsPath

from providers import github
from sdk.contract import Refusal, compact, label, new, require
from manager.state import now

COMMIT = re.compile("[0-9a-f]{40}")
ARTIFACT = re.compile(r"(?:sha256:)?[0-9a-f]{64}")
FIELDS = {"digest", "repository", "commit", "version", "source_path", "package_sha256",
          "note", "release_id"}


def validate(record):
    """Allow an explicit release ID to resolve two live versions of the same unit."""
    require(
        isinstance(record, dict)
        and {"digest", "repository"} <= record.keys()
        and record.keys() <= FIELDS,
        "invalid_provenance",
    )
    digest = record["digest"]
    require(isinstance(digest, str) and ARTIFACT.fullmatch(digest), "invalid_artifact_digest")
    item = dict(digest=digest, repository=github.canonical(record["repository"]))
    if "release_id" in record:
        item["release_id"] = label(record["release_id"])
    commit = record.get("commit")
    if commit is not None:
        require(isinstance(commit, str) and COMMIT.fullmatch(commit), "invalid_github_revision")
        item["commit"] = commit
    version = record.get("version")
    if version is not None:
        require(
            isinstance(version, str)
            and 0 < len(version) <= 128
            and version == version.strip()
            and "\n" not in version,
            "invalid_version",
        )
        item["version"] = version
    source_path = record.get("source_path")
    if source_path is not None:
        paths = (PurePosixPath(source_path), PureWindowsPath(source_path)) if isinstance(source_path, str) else ()
        require(
            isinstance(source_path, str)
            and any(path.is_absolute() for path in paths)
            and all(".." not in path.parts for path in paths),
            "invalid_path",
        )
        item["source_path"] = source_path
    package_sha256 = record.get("package_sha256")
    if package_sha256 is not None:
        require(
            isinstance(package_sha256, str) and re.fullmatch("[0-9a-f]{64}", package_sha256),
            "invalid_package_digest",
        )
        item["package_sha256"] = package_sha256
    note = record.get("note")
    if note is not None:
        require(
            isinstance(note, str) and 0 < len(note) <= 256 and note == note.strip()
            and "\n" not in note,
            "invalid_note",
        )
        item["note"] = note
    return item


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def verify_github(item):
    """Resolve the commit through the public API. Any outage or mismatch fails closed."""
    slug = item["repository"].removeprefix("https://github.com/")
    request = urllib.request.Request(
        "https://api.github.com/repos/" + slug + "/commits/" + item["commit"],
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "loom-devops-provenance",
        },
    )
    opener = urllib.request.build_opener(_NoRedirect(), urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=15) as response:
            require(response.status == 200, "github_unavailable")
            body = json.loads(response.read(1 << 20))
    except Refusal:
        raise
    except (OSError, ValueError):
        raise Refusal("github_unavailable") from None
    require(isinstance(body, dict) and body.get("sha") == item["commit"], "github_revision_changed")


def unit_digests(release):
    """Follow the same service → built artifact mapping the runtime applies."""
    spec = release.get("spec") or {}
    built = release.get("artifacts") or {}
    result = {}
    if not isinstance(spec, dict) or not isinstance(built, dict):
        return result

    def add(unit, key, pin=None):
        if not isinstance(key, str):
            return
        value = built.get(key)
        if (isinstance(value, str) and ARTIFACT.fullmatch(value)
                and (pin is None or value == pin)):
            result[unit] = value

    if "compose" in spec:
        compose = spec["compose"]
        if not isinstance(compose, dict) or not isinstance(compose.get("steps"), list):
            return result
        for step in compose["steps"]:
            if isinstance(step, dict) and "service" in step:
                add(step["service"], step["service"], step.get("image"))
    else:
        doc = spec.get("document") or {}
        if (not isinstance(doc, dict) or not isinstance(doc.get("units"), dict)
                or not isinstance(doc.get("artifacts"), dict)):
            return result
        for name, unit in doc["units"].items():
            if not isinstance(unit, dict):
                continue
            key = unit.get("artifact")
            artifact = doc["artifacts"].get(key) if isinstance(key, str) else None
            if not isinstance(artifact, dict):
                continue
            pin = (artifact.get("version") if unit.get("provider") == "oic"
                   and artifact.get("source") == "offline" else None)
            add(name, key, pin)
    return result


def current_artifacts(db, project):
    """Return every matching live release. Never pick one by iteration order."""
    known = {}
    for dep in db.all("deployment").values():
        if (
            dep.get("project") != project
            or dep.get("state") != "running"
            or not dep.get("release_id")
        ):
            continue
        rid = dep["release_id"]
        release = db.get("release", rid)
        require(release.get("project") == project and release.get("release_id") == rid
                and release.get("source") and not release.get("pruned"), "bad_release")
        for unit, value in unit_digests(release).items():
            known.setdefault((unit, value), {})[rid] = release["source"]
    return known


def annotate(db, project, records, *, verify=False):
    """Record operator-verified sources for a project's current immutable artifacts.

    Every digest must belong to a running release of the same project, so a stale or
    foreign artifact can never acquire a repository identity here.
    """
    project = label(project)
    require(isinstance(records, dict) and records, "invalid_provenance")
    require(not db.pending(), "pending_operations")
    site = db.base_site()
    known = current_artifacts(db, project)
    require(known, "not_running")
    index = site.setdefault("provenance", {})
    require(isinstance(index, dict), "invalid_provenance")
    annotated = []
    changed = False
    for unit, raw in records.items():
        label(unit)
        item = validate(raw)
        options = known.get((unit, item["digest"]), {})
        rid = item.get("release_id")
        require(options and (not rid or rid in options), "artifact_not_current", unit=unit)
        require(rid or len(options) == 1, "ambiguous_release", unit=unit,
                candidates=sorted(options))
        rid = rid or next(iter(options))
        bound = index.setdefault(rid, {})
        require(isinstance(bound, dict), "invalid_provenance")
        prior = bound.get(unit, {})
        identity = dict(item, unit=unit, project=project, source=options[rid], release_id=rid)
        require(isinstance(prior, dict) and all(
            k == "note" or k not in prior or prior[k] == v for k, v in identity.items()
        ), "provenance_conflict")
        # A sparse resubmission must never erase a known field or its verification.
        record = {**prior, **identity}
        if verify:
            require("commit" in record, "commit_required")
            verify_github(record)
            record["github_verified"] = True
        if record != prior:
            record["recorded_at"] = now()
            bound[unit] = record
            changed = True
        annotated.append(record)
    if changed:
        tmp = db.path / new("config")
        tmp.write_text(compact(site), encoding="utf8")
        tmp.replace(db.path / "site.json")
    return dict(project=project, annotated=annotated)
