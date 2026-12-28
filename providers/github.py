"""Materialize a pinned snapshot or a verified successful Actions artifact."""

from contextlib import closing
import gzip
import hashlib
import io
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
import re
import shutil
import stat
import tarfile
import tempfile
import time
import zlib
import zipfile

from providers import github_access, github_app

from sdk.contract import Refusal, compact, label, require
from sdk.manifest import manifest, snapshot


MAX_DOWNLOAD = 32 << 20
MAX_ARCHIVE = 128 << 20
MAX_ENTRIES = 10000
MAX_SECONDS = 90
MANIFEST = "deployment.yaml"
STATIC = ".loom-static"


def canonical(url):
    """Only repository URLs. Never forward a submitted authority or query."""
    require(isinstance(url, str), "invalid_github_url")
    match = re.fullmatch(
        r"https://github\.com/([a-z0-9][a-z0-9-]{0,38})/([a-z0-9._-]{1,104})/?",
        url, re.ASCII | re.IGNORECASE,
    )
    require(match, "invalid_github_url")
    owner, repo = match.groups()
    repo = re.sub(r"(?i)\.git$", "", repo)
    require(not owner.endswith("-") and "--" not in owner and 0 < len(repo) <= 100
            and repo not in (".", "..") and not repo.lower().endswith(".git"),
            "invalid_github_url")
    return f"https://github.com/{owner}/{repo}"


def _commit(value):
    require(isinstance(value, str) and re.fullmatch("[a-fA-F0-9]{40}", value),
            "invalid_github_revision")
    return value.lower()


def _copy(src, dst, limit, deadline):
    size = 0
    while block := src.read1(65536):
        require(time.monotonic() < deadline, "github_timeout")
        size += len(block)
        require(size <= limit, "github_source_too_large")
        dst.write(block)
    return size


def _download(slug, revision, output, deadline):
    # A direct HTTPS connection has no redirects, ambient proxy or auth handlers.
    try:
        with closing(HTTPSConnection("codeload.github.com", timeout=15)) as conn:
            conn.request("GET", f"/{slug}/tar.gz/{revision or 'HEAD'}",
                         headers={"User-Agent": "Loom-DevOps"})
            with conn.getresponse() as response:
                require(response.status != 404, "github_not_found")
                require(response.status == 200, "github_unavailable")
                length = response.length
                require(length is None or length <= MAX_DOWNLOAD, "github_source_too_large")
                size = _copy(response, output, MAX_DOWNLOAD, deadline)
                require(length is None or size == length, "github_incomplete_download")
    except TimeoutError:
        raise Refusal("github_timeout") from None
    except (HTTPException, OSError):
        raise Refusal("github_unavailable") from None


def _parts(name):
    require(len(name) <= 1024, "invalid_github_path")
    parts = name.split("/")
    require(len(parts) <= 40, "invalid_github_path")
    for part in parts:
        require(
            part and len(part.encode("utf8")) <= 255
            and not part.endswith((".", " "))
            and not re.search(r'[\\:*?"<>|\x00-\x1f\x7f]', part)
            and not re.match(r"(?i)^(?:aux|prn|nul|con|com[1-9]|lpt[1-9])(?:\.|$)", part)
            and part.casefold() not in (".git", STATIC),
            "invalid_github_path",
        )
    return parts


def _unpack(archive, root, revision, deadline):
    # GitHub's git archive carries the resolved commit in the global PAX header.
    sha = _commit(archive.pax_headers.get("comment"))
    require(revision is None or sha == revision, "github_revision_changed")
    seen = set()
    prefix = None
    for entry in archive:
        require(time.monotonic() < deadline, "github_timeout")
        require(len(seen) < MAX_ENTRIES, "github_source_too_large")
        require(entry.type in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE)
                and not entry.sparse and 0 <= entry.size <= MAX_ARCHIVE,
                "invalid_github_entry")
        parts = _parts(entry.name)
        key = entry.name.casefold()
        if prefix is None:
            prefix = parts[0]
        require(parts[0] == prefix and key not in seen and (len(parts) > 1 or entry.isdir()),
                "invalid_github_path")
        seen.add(key)
        target = root.joinpath(*parts[1:])
        if entry.isdir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(entry) as src, target.open("xb") as dst:
                shutil.copyfileobj(src, dst)
            target.chmod(0o755 if entry.mode & 0o111 else 0o644)
    require(any(root.iterdir()), "empty_github_source")
    return sha


def _direct(path):
    info = path.lstat()
    require(not stat.S_ISLNK(info.st_mode)
            and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
            "invalid_github_path")
    return info


def validate_options(build_provider="devops", branch="HEAD", workflow=None, artifact=None):
    require(build_provider in ("devops", "github_actions"), "invalid_build_provider")
    require(isinstance(branch, str) and re.fullmatch("[A-Za-z0-9._/-]{1,160}", branch)
            and ".." not in branch and all(part and not part.startswith((".", "-"))
            and not part.endswith((".", ".lock")) for part in branch.split("/")), "invalid_github_branch")
    if build_provider == "devops":
        require(workflow is None and artifact is None, "invalid_build_options")
    else:
        require(isinstance(workflow, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,100}\.ya?ml", workflow)
                and isinstance(artifact, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", artifact)
                and artifact not in (".", ".."), "invalid_build_options")


def unpack_zip(data, root, *, source, deadline, commit=None):
    """No extractall. Reject links, reparse paths, duplicates and expansion bombs."""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if source and commit:
            require(z.comment == commit.encode("ascii"), "github_revision_changed")
        require(0 < len(z.filelist) <= MAX_ENTRIES and
                sum(i.file_size for i in z.filelist) <= MAX_ARCHIVE, "github_source_too_large")
        prefix, seen = None, set()
        for e in z.infolist():
            require(time.monotonic() < deadline, "github_timeout")
            mode = e.external_attr >> 16
            require(not e.flag_bits & 1 and e.filename == e.orig_filename
                    and stat.S_IFMT(mode) in (0, stat.S_IFDIR if e.is_dir() else stat.S_IFREG)
                    and e.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED),
                    "invalid_github_entry")
            parts = _parts(e.filename.removesuffix("/"))
            if source:
                prefix = prefix or parts[0]
                require(prefix == parts.pop(0), "invalid_github_path")
            key = "/".join(parts).casefold()
            require(key not in seen and (parts or e.is_dir()), "invalid_github_path")
            seen.add(key)
            target = root.joinpath(*parts)
            if e.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with z.open(e) as stream, target.open("xb") as out:
                    require(_copy(stream, out, e.file_size, deadline) == e.file_size,
                            "github_incomplete_download")
                target.chmod(0o755 if mode & 0o111 else 0o644)
    require(any(root.iterdir()), "empty_github_source")


def _broker_snapshot(bound, slug, root, revision, branch, workflow, artifact, proof, deadline):
    info = github_access.metadata(bound, "resolve", dict(repository=slug, ref=revision or branch),
                                  deadline=deadline)
    commit = _commit(info.get("commit"))
    require(not revision or revision == commit, "github_revision_changed")
    args = dict(repository=slug, commit=commit)
    if workflow:
        args.update(workflow=workflow, artifact=artifact)
    data, run = github_access.invoke(bound, "artifact" if workflow else "archive", args,
                                     limit=MAX_ARCHIVE if workflow else MAX_DOWNLOAD, deadline=deadline)
    if workflow:
        require(isinstance(run, str) and re.fullmatch("[1-9][0-9]{0,20}", run), "github_run_required")
        proof["run_id"] = run
    proof.update(commit=commit, private=info.get("private") is not False,
                 sha256=hashlib.sha256(data).hexdigest())
    unpack_zip(data, root, source=not workflow, deadline=deadline, commit=commit)
    return commit


def fetch(url, destination, *, revision=None, actor=None, scope=None, branch="HEAD", build_provider="devops",
          workflow=None, artifact=None, provenance=None, service=None):
    """Publish a complete tree into an empty or absent site-owned directory."""
    slug = canonical(url).removeprefix("https://github.com/")
    validate_options(build_provider, branch, workflow, artifact)
    proof = {} if provenance is None else provenance
    app, match = (None, {}) if service else github_app.match(actor, slug, scope=scope)
    bound = app or github_access.binding(service or actor, service=bool(service))
    if service:
        require(bound and github_access.metadata(bound, "status", {}).get("mode") == "installation",
                "github_service_authorization_required")
    elif bound and not app:
        try:
            status = github_access.metadata(bound, "status", {})
            require(status.get("mode") != "installation", "github_access_denied")
            if not status.get("authenticated"):
                bound = None
        except Refusal as exc:
            if exc.code != "github_unavailable" or workflow:
                raise
            bound = None
    if workflow:
        require(bound, {"scope": "github_app_scope", "disconnected": "github_app_disconnected",
                        "unmatched": "github_app_required"}.get(match.get("reason"), "github_login_required"))
    if revision is not None:
        revision = _commit(revision)
    dst = Path(destination)
    deadline = time.monotonic() + MAX_SECONDS
    try:
        if dst.exists() or dst.is_symlink():
            require(stat.S_ISDIR(_direct(dst).st_mode) and not any(dst.iterdir()),
                    "github_destination_not_empty")
        with tempfile.TemporaryDirectory(dir=dst.parent) as tmp:
            root = Path(tmp) / "source"
            root.mkdir(mode=0o700)
            if bound:
                sha = _broker_snapshot(bound, slug, root, revision, branch, workflow, artifact, proof, deadline)
                if app or service:
                    proof["authorization"] = "github_app"
            else:
                with tempfile.TemporaryFile(dir=tmp) as data, tempfile.TemporaryFile(dir=tmp) as raw:
                    ref = revision or (None if branch == "HEAD" else "refs/heads/" + branch)
                    try:
                        _download(slug, ref, data, deadline)
                    except Refusal as exc:
                        if exc.code != "github_not_found" or github_app.public(slug):
                            raise
                        reason = {"scope": "github_app_scope", "disconnected": "github_app_disconnected"}
                        raise Refusal(reason.get(match.get("reason"), "github_app_required")) from None
                    data.seek(0)
                    with gzip.GzipFile(fileobj=data, mode="rb") as gzip_stream:
                        _copy(gzip_stream, raw, MAX_ARCHIVE, deadline)
                    raw.seek(0)
                    with tarfile.open(fileobj=raw, mode="r:") as archive:
                        sha = _unpack(archive, root, revision, deadline)
                proof.update(commit=sha, private=False)
            if dst.exists():
                dst.rmdir()
            root.rename(dst)
            return sha
    except (OSError, EOFError, ValueError, tarfile.TarError, zipfile.BadZipFile, zlib.error,
            OverflowError, RecursionError, NotImplementedError):
        raise Refusal("invalid_github_archive") from None


def _validate_dockerfile(dockerfile):
    # Trusted projects only. Keep this subset small even when a port is supplied.
    # Docker's --network=none applies to RUN, not frontend or image resolution.
    require(0 < dockerfile.stat().st_size <= 1 << 20, "invalid_dockerfile")
    allowed = set(b"from arg copy run env label workdir user entrypoint cmd "
                  b"healthcheck stopsignal shell expose".split())
    stages, pending = set(), bytearray()
    count = 0
    for raw in dockerfile.read_bytes().removeprefix(b"\xef\xbb\xbf").splitlines():
        line = raw.strip()
        if not line or line.startswith(b"#"):
            require(not re.match(rb"(?i)#\s*(syntax|escape)\s*=", line), "unsupported_dockerfile")
            continue
        if line.endswith(b"\\"):
            pending.extend(line[:-1])
            continue
        words = (bytes(pending) + line).lower().split()
        pending.clear()
        op, args = words[0], words[1:]
        require(args and op in allowed, "unsupported_dockerfile")
        if op == b"from":
            stages.add(str(count).encode())
            if len(args) >= 3 and args[-2] == b"as":
                stages.add(args[-1])
            count += 1
        elif op == b"run":
            require(not args[0].startswith(b"--"), "unsupported_dockerfile")
        elif op == b"copy":
            for arg in args:
                if not arg.startswith(b"--"):
                    break
                if arg.startswith(b"--from"):
                    require(arg.removeprefix(b"--from=") in stages, "unsupported_dockerfile")
    require(count and not pending, "invalid_dockerfile")


def _static(root, image):
    require(isinstance(image, str) and re.fullmatch(
        r"[a-z0-9][a-z0-9._:/-]*(?:@sha256:[0-9a-f]{64}|:(?!latest$)[A-Za-z0-9_][A-Za-z0-9_.-]*)",
        image,
    ), "invalid_static_image")
    # Isolate Docker's build files from repository-controlled ignore rules.
    context = root / STATIC
    context.mkdir()
    shutil.copytree(root, context / "public", ignore=shutil.ignore_patterns(".*"))
    (context / "Dockerfile").write_bytes(
        f"FROM {image}\nCOPY public/ /usr/share/nginx/html/\n".encode()
    )


def _application(root, project, port, allowed, implicit, select=None):
    from sdk.applications import candidates, compile_spec, describe
    from sdk.manifest import inside
    rows = candidates(root, project)
    if not rows:
        return
    if select:
        project = select([describe(r) for r in rows])
        implicit = False
    chosen = rows[0] if implicit and len(rows) == 1 else next(
        (r for r in rows if not implicit and r["project"] == project), None)
    if not chosen:
        raise Refusal("application_selection_required", candidates=[describe(r) for r in rows])
    doc, path = chosen["manifest"], chosen["path"]
    if chosen["inferred"] and "dockerfile" in doc["units"].get("web", {}):
        require(allowed is True, "github_dockerfile_disabled")
        target = inside(root, doc["units"]["web"]["dockerfile"]["file"])
        endpoints = doc.get("endpoints", {})
        if len(endpoints) != 1:
            _validate_dockerfile(target)
            require(port is not None, "github_port_required")
            require(type(port) is int and 0 < port <= 65535, "invalid_port")
            match = next((v for v in endpoints.values() if v["port"] == port
                          and v["protocol"] != "udp"), None)
            require(not endpoints or match, "endpoint_port_mismatch")
            doc["endpoints"] = {"web": dict(match or dict(unit="web", protocol="tcp", port=port),
                                            default=True)}
            chosen["missing"] = [v for v in chosen["missing"] if v != "default_endpoint"]
    spec = compile_spec(chosen) if doc["version"] == 2 else manifest(root, path, chosen["project"])
    resolved = spec["document"]
    if not resolved["units"] and resolved.get("build"):
        require(port is None, "endpoint_port_mismatch")
        return dict(kind="package", port=None, health=None, manifest=path,
                    digest=snapshot(root), discovery=describe(chosen))
    # Restrict imports to the site's build policy, including explicit manifests.
    # Never interpret a repository's native command, OIC package or host path.
    require(allowed is True, "github_dockerfile_disabled")
    for item in resolved["artifacts"].values():
        if item["kind"] != "image" or item["source"] != "project":
            continue
        target = (inside(root, item["dockerfile"]) if "dockerfile" in item else
                  inside(inside(inside(root, path).parent, item["build"]), "Dockerfile"))
        _validate_dockerfile(target)
    endpoints = resolved.get("endpoints", {})
    primary = next((v for v in endpoints.values() if v.get("default")), None)
    if not primary and len(endpoints) == 1:
        primary = next(iter(endpoints.values()))
    number = primary["port"] if primary else None
    require(port is None or type(port) is int and port == number, "endpoint_port_mismatch")
    summary = describe(chosen)
    summary["missing"] = spec.get("missing", summary["missing"])
    summary["endpoints"] = list(endpoints)
    summary["unit"] = primary["unit"] if primary else None
    summary["protocol"] = primary["protocol"] if primary else None
    # A restricted, untrusted GitHub pool has no credential delivery adapter.
    # Never approve a deployment that would silently omit the declared bindings.
    if (any(u.get("bindings") for u in resolved["units"].values())
            or any(d.get("allocate") for d in resolved.get("dependencies", {}).values())):
        summary["missing"] = sorted(set(summary["missing"] + ["approved_binding_delivery"]))
    if (len(resolved["units"]) != 1 or not primary or len(endpoints) != 1
            or primary["protocol"] not in ("http", "tcp", "websocket")
            or any(a["kind"] != "image" for a in resolved["artifacts"].values())):
        summary["missing"] = sorted(set(summary["missing"] + ["approved_runtime_slot"]))
    if chosen["inferred"]:
        # Freeze just the validated candidate in the private snapshot.
        destination = root / path
        require(not destination.exists(), "invalid_github_path")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("xb") as f:
            f.write(compact(doc).encode())
    for p in root.rglob("*"):
        p.chmod(0o755 if p.is_dir() or p.stat().st_mode & 0o111 else 0o644)
    return dict(kind="dockerfile", port=number, health=(primary or {}).get("health"),
                manifest=path, digest=snapshot(root), discovery=summary)


def prepare(root, project, *, port=None, static_image, allow_dockerfile=False,
            repository=None, provenance=None, implicit=False, select=None):
    """Select a single release boundary, including repositories with several apps."""
    root = Path(root)
    label(project)
    require(root.is_dir() and stat.S_ISDIR(_direct(root).st_mode), "missing_source")
    for path in root.rglob("*"):
        _parts(path.relative_to(root).as_posix())
        info = _direct(path)
        require(stat.S_ISDIR(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1),
                "invalid_github_entry")
    if any(p.name in ("deployment.yaml", "deployment.yml", "compose.yaml", "compose.yml",
                      "docker-compose.yaml", "docker-compose.yml", "Dockerfile")
           and (p.parent == root or
                p.is_relative_to(root / "deploy") and len(p.relative_to(root).parts) <= 3)
           for p in root.rglob("*")):
        selected = _application(root, project, port, allow_dockerfile, implicit, select)
        if selected:
            return selected
    health = "/"
    require((root / "index.html").is_file(), "unsupported_github_project")
    require(port is None or type(port) is int and port == 80, "invalid_port")
    kind, build, port = "static", STATIC, 80
    _static(root, static_image)
    # Site state is private (umask 0077). Set container-readable permissions only
    # inside the static build context.
    for path in (root / build).rglob("*"):
        path.chmod(0o755 if path.is_dir() else 0o644)
    doc = dict(
        version=1, project=project,
        artifacts=dict(web=dict(kind="image", source="project", build=build)),
        units=dict(web=dict(provider="docker", artifact="web")),
        endpoints=dict(web=dict(unit="web", protocol="http", port=port, health=health, default=True)),
        maintenance=dict(on_failure="rollback"),
    )
    with (root / MANIFEST).open("xb") as output:
        output.write(compact(doc).encode())
    manifest(root, MANIFEST, project)
    return dict(kind=kind, port=port, health=health, manifest=MANIFEST, digest=snapshot(root))
