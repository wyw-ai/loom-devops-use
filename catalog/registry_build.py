"""Operator-owned source builds. Only verified candidate ZIPs cross the executor boundary.

The publisher pins main, using the Manager's GitHub App for private repositories.
The executor receives a JSON line, optionally followed by a commit ZIP, and
replies with a tar stream. It receives no policy, release directory,
OIS credential, or user-supplied path/command. Invoke this module as a script
under the site's isolated build account, not the publication service account.
"""
import contextlib
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from types import SimpleNamespace
import urllib.request
import zipfile

if __package__:
    from . import build, candidates, distribution, publish
    from .registry_lane import check, digest, encode, save, version
else:
    import build, candidates, distribution, publish
    from registry_lane import check, digest, encode, save, version


def _name(recipe):
    return {"workspace-bundle": "workspace", "computer-use-linux": "computer-use"}.get(recipe, recipe)


def _members(recipe):
    if recipe == "workspace-bundle":
        return build.CHILDREN
    if recipe == build.KIT:
        return build.KIT_CHILDREN
    return ()


def _kind(recipe):
    return "bundle" if build.APPS[recipe].worker == "bundle" else "app"


def _github(repo):
    return bool(re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_][A-Za-z0-9_.-]*", repo))


def _private(rule):
    return (rule.get("visibility") == "private" and rule.get("github_app") is True
            and not rule.get("source_path"))


def _receive_archive(stream, dest, header, commit):
    """Read exactly one bounded ZIP. Never persist a path or GitHub credential."""
    remaining, sha = header.get("archive_size"), header.get("archive_sha256")
    check(stream is not None and type(remaining) is int and 0 < remaining <= 64 << 20
          and isinstance(sha, str) and re.fullmatch("[a-f0-9]{64}", sha))
    digest = hashlib.sha256()
    while remaining:
        chunk = stream.read(min(remaining, 1 << 20))
        check(chunk)
        remaining -= len(chunk)
        digest.update(chunk)
        dest.write(chunk)
    check(digest.hexdigest() == sha)
    dest.seek(0)
    with zipfile.ZipFile(dest) as z:
        # GitHub's zipball root can contain an abbreviated SHA. Only the
        # git-archive end-record comment denotes the complete commit.
        check(z.comment == commit.encode("ascii") and 0 < len(z.filelist) <= 50000
              and sum(i.file_size for i in z.filelist) <= 256 << 20)
        root, seen = None, set()
        for item in z.filelist:
            name = item.filename.removesuffix("/")
            parts = name.split("/")
            root = root or parts[0]
            check(item.filename == item.orig_filename and len(name) <= 1024
                  and root == parts[0] and (len(parts) > 1 or item.is_dir())
                  and not re.search(r'[\\:*?"<>|\x00-\x1f\x7f]', name)
                  and all(p and not p.endswith((".", " ")) and p.casefold() != ".git" for p in parts)
                  and name.casefold() not in seen and not item.flag_bits & 1
                  and stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG)
                  and item.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED))
            seen.add(name.casefold())
    dest.seek(0)
    return root + "/"


def _read_head(rule):
    try:
        if rule.get("source_path"):
            path = Path(rule["source_path"])
            check(path.is_absolute())
            value = subprocess.check_output(
                ["git", "-C", str(path), "rev-parse", "--verify", "refs/heads/main^{commit}"],
                stderr=subprocess.DEVNULL, timeout=8, text=True).strip()
        else:
            check(rule["visibility"] == "public" and _github(rule["repository"]))
            url = "https://api.github.com/repos/" + rule["repository"] + "/commits/main"
            request = urllib.request.Request(url, headers={"Accept": "application/vnd.github.sha"})
            with urllib.request.urlopen(request, timeout=9) as resp:
                data = resp.read(1024 * 1024).strip()
                value = json.loads(data)["sha"] if data.startswith(b"{") else data.decode("ascii")
        check(re.fullmatch("[a-f0-9]{40}", value))
        return value
    except Exception as exc:
        raise ValueError("source_unavailable") from exc


def _snapshot(repo, commit, work, dest, paths):
    """GitHub archives have a single root named after the repository and commit."""
    check(_github(repo) and re.fullmatch("[a-f0-9]{40}", commit))
    prefix = repo.split("/")[1] + "-" + commit + "/"
    url = f"https://codeload.github.com/{repo}/zip/{commit}"
    archive = work / "source.zip"
    with urllib.request.urlopen(url, timeout=60) as source, archive.open("xb") as target:
        while chunk := source.read(1 << 20):
            check(target.tell() + len(chunk) <= 1 << 30)
            target.write(chunk)
    _extract(archive, prefix, dest, paths)


def _extract(archive, prefix, dest, paths):
    with zipfile.ZipFile(archive) as z:
        check(len(z.filelist) < 200000 and sum(i.file_size for i in z.filelist) < 2 << 30)
        paths = build.with_documentation(paths, lambda name: z.read(prefix + name))
        for info in z.filelist:
            check(info.filename.startswith(prefix))
            if info.is_dir():
                continue
            name = info.filename[len(prefix):]
            # A literal "." selects the repository root, just as in git archive.
            if "." not in paths and not any(name == p or name.startswith(p + "/") for p in paths):
                continue
            parts = PurePosixPath(name).parts
            check(parts and all(p not in ("", ".", "..") for p in parts)
                  and not re.search(r"[:\\]", name) and not name.startswith("/")
                  and stat.S_IFMT(info.external_attr >> 16) in (0, stat.S_IFREG))
            path = dest.joinpath(*parts)
            path.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, path.open("xb") as dst:
                shutil.copyfileobj(src, dst)


def execute(task, out, stream=None):
    """The executor only builds a compiled-in recipe from the pinned tree."""
    recipe, commit = task["recipe"], task["commit"]
    app = build.APPS[recipe]
    repo = app.repo
    check(not app.repository or task.get("source") == app.repository)
    check(build.TAG.fullmatch(task["publisher"]) and build.RELEASE.fullmatch(task["version"])
          and re.fullmatch("[a-f0-9]{40}", commit)
          and task["platforms"] and set(task["platforms"]) <= set(build.APPS[recipe].platforms))
    with tempfile.TemporaryDirectory(prefix="oi-build-") as tmp:
        work = Path(tmp)
        args = SimpleNamespace(platform=task["platforms"], only=recipe, repo=[repo],
                               browser=False, out=work / "out", publisher=task["publisher"])
        args.out.mkdir()
        recipes = build.select_recipes(args, args.platform, sys.platform.replace("win32", "windows"), {})
        paths = build.source_paths(repo, recipes)
        if "archive_size" in task or "archive_sha256" in task:
            check(_github(task["source"]) and not task.get("source_path"))
            with tempfile.TemporaryFile(dir=work) as archive:
                prefix = _receive_archive(stream, archive, task, commit)
                _extract(archive, prefix, work / repo, paths)
        elif task.get("source_path"):
            path = Path(task["source_path"])
            check(path.is_absolute() and build.snapshot(path, commit, work / repo, paths) == commit)
        else:
            _snapshot(task["source"], commit, work, work / repo, paths)
        with contextlib.redirect_stdout(sys.stderr):
            manifest = build.build_from_sources(args, work, recipes, {repo: (commit, task["version"])}, {})
        with tarfile.open(fileobj=out, mode="w|") as tar:
            data = encode(manifest["releases"])
            info = tarfile.TarInfo("manifest.json")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
            for row in manifest["releases"]:
                tar.add(args.out / row["path"], arcname=row["sha256"] + ".zip", recursive=False)


def _read_output(stream, target, spec, policy):
    """Never extract arbitrary tar paths; require exactly the planned matrix."""
    expected = {(kind, name, platform)
                for package in spec["packages"] for kind, name in [package.split("/")]
                for platform in spec["platforms"]}
    with tarfile.open(fileobj=stream, mode="r|") as tar:
        item = tar.next()
        check(item and item.isfile() and item.name == "manifest.json" and 0 < item.size < 2 << 20)
        rows = json.load(tar.extractfile(item))
        check(isinstance(rows, list) and len(rows) == len(expected))
        for entry in rows:
            check(set(entry) == {"kind", "repo", "commit", "manifest", "sha256", "size_bytes", "path"})
            m = entry["manifest"]
            check(entry["repo"] == spec["repo"] and entry["commit"] == spec["commit"]
                  and m["version"] == spec["version"] and candidates.managed(policy, entry))
            publish.checked(entry, policy)
            expected.remove((entry["kind"], m["name"], m["platform"]))
            item = tar.next()
            filename = entry["sha256"] + ".zip"
            check(item and item.isfile() and item.name == filename and item.size == entry["size_bytes"])
            with (target / filename).open("xb") as f:
                shutil.copyfileobj(tar.extractfile(item), f)
            publish.verify(target / filename, entry)
        check(not expected and tar.next() is None)
    for entry in rows:
        distribution.verify(entry, target / (entry["sha256"] + ".zip"), target)
    return rows


def _reuse_members(rows, target, spec, publisher):
    """Repackage a new Bundle template with existing recommended members pinned.
    New members are emitted as candidates first. No running package is touched.
    """
    pins = spec["pins"]
    if not pins:
        return rows
    active, _ = publisher.recommendations(publisher.released())
    apps, bundles = {}, []
    for row in rows:
        m = row["manifest"]
        if row["kind"] == "bundle":
            bundles.append(row)
        else:
            apps[m["name"], m["platform"]] = row
    result = [row for (name, _), row in apps.items() if name not in pins]
    for row in bundles:
        m = row["manifest"]
        members = {}
        for key in _members(spec["recipe"]):
            name, platform = _name(key), m["platform"]
            if name in pins:
                child = active["app", name, platform, "amd64"]
                check(child["sha256"] == pins[name][platform], "stale_option")
                source = publisher.art / (child["sha256"] + ".zip")
                distribution.verify(child, source, publisher.art)
                # A read-only artifact volume need not share a filesystem with the spool.
                shutil.copyfile(source, target / (child["sha256"] + ".zip"))
            else:
                child = apps[name, platform]
                source = target / (child["sha256"] + ".zip")
            with zipfile.ZipFile(source) as z:
                members[key] = {i.filename: (z.read(i), (i.external_attr >> 16) & 0o777)
                                for i in z.infolist()}, child
        with zipfile.ZipFile(target / (row["sha256"] + ".zip")) as template:
            (target / "bundle.yaml").write_bytes(template.read("bundle.yaml"))
        files, m["packages"] = build.bundle(target, m["version"], members, spec["recipe"])
        entry = build.save_zip(target, "bundle", m, files)
        entry.update(repo=row["repo"], commit=row["commit"])
        path = target / entry["path"]
        distribution.verify(entry, path, target)
        os.replace(path, target / (entry["sha256"] + ".zip"))
        result.append(entry)
    return result


def _outputs(policy, spec, work, archive=None, metadata=None):
    """Do not forward the publisher's environment or CLI arguments to the builder."""
    cfg = policy["source_build"]
    task = {k: spec[k] for k in ("publisher", "version", "commit", "platforms", "recipe")}
    rule = policy["repositories"][spec["repo"]]
    task.update(source=rule["repository"])
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TMPDIR", "TMP", "TEMP", "LANG") if k in os.environ}
    with tempfile.TemporaryFile(dir=work) as stream, contextlib.ExitStack() as stack:
        if _private(rule):
            check(archive is not None, "source_unavailable")
            # stdin carries only the fixed build task and an opaque ZIP body.
            payload = stack.enter_context(tempfile.TemporaryFile(dir=work))
            payload.write(encode(dict(task, **metadata)) + b"\n")
            shutil.copyfileobj(archive, payload, 1 << 20)
            payload.seek(0)
            data = dict(stdin=payload)
        else:
            task.update(source_path=rule.get("source_path"))
            data = dict(input=encode(task) + b"\n")
        subprocess.run(cfg["argv"], **data, env=env, stdout=stream,
                       stderr=subprocess.DEVNULL, timeout=cfg.get("timeout", 900), check=True)
        stream.seek(0)
        return _read_output(stream, work, spec, policy)


def _public(spec):
    return {k: v for k, v in spec.items() if k not in ("recipe", "pins", "repo", "policy")}


class SourceBuild:
    def __init__(self, publisher):
        self.publisher = publisher
        self.policy = publisher.policy
        self.cfg = self.policy.get("source_build", {})
        self.work = publisher.spool / "source-builds"

    def catalog(self):
        if not self.cfg.get("argv"):
            return
        workers = self.cfg.get("workers", ("go", "python", "bundle"))
        for key, recipe in build.APPS.items():
            if recipe.repo not in self.cfg.get("repositories", []):
                continue
            rule = self.policy["repositories"].get(recipe.repo)
            if not rule or not _github(rule["repository"]):
                continue
            if recipe.repository and rule["repository"] != recipe.repository:
                continue
            if rule.get("visibility") != "public" and not rule.get("source_path") and not _private(rule):
                continue
            platforms = set(recipe.platforms)
            packages = []
            for member in (key, *_members(key)):
                name, kind = _name(member), _kind(member)
                package = kind + "/" + name
                if (build.APPS[member].worker not in workers
                        or package not in rule.get("managed", []) or name not in rule.get(kind, [])
                        or package not in self.cfg.get("packages", rule["managed"])):
                    break
                packages.append(package)
                platforms.intersection_update(rule.get("platforms", {}).get(name, build.PLATFORMS))
            else:
                required = set().union(*(rule.get("required_platforms", {}).get(p, []) for p in packages))
                # Native browser and MSVC builds require a separately matched runner.
                # Do not offer an incomplete multi-platform group as a local build.
                if recipe.worker in ("rust", "browser") and len(platforms) > 1:
                    continue
                if platforms and required <= platforms:
                    item = dict(application=_name(key), kind=_kind(key), recipe=key, repo=recipe.repo,
                                repository="https://github.com/" + rule["repository"],
                                publisher=self.policy["publisher"], packages=packages, platforms=sorted(platforms))
                    if _private(rule):
                        item["github_app"] = True
                    yield item

    def option(self, recipe, msg):
        rule = self.policy["repositories"][recipe["repo"]]
        if _private(rule):
            commit = msg.get("source_commit")
            check(msg.get("source_repository") == rule["repository"]
                  and isinstance(commit, str) and re.fullmatch("[a-f0-9]{40}", commit), "source_unavailable")
        else:
            check(not {"source_commit", "source_repository"}.intersection(msg))
            commit = _read_head(rule)
        released = self.publisher.released()
        active, _ = self.publisher.recommendations(released)
        pins = {}
        for member in _members(recipe["recipe"]):
            name = _name(member)
            selected = {p: active.get(("app", name, p, "amd64")) for p in recipe["platforms"]}
            if all(selected.values()):
                pins[name] = {p: row["sha256"] for p, row in selected.items()}
        today = datetime.now(timezone(timedelta(hours=8)))
        previous = (today.year, today.month * 100 + today.day, 0)
        for row in (*released.values(), *self.publisher.pending()):
            if row["kind"] + "/" + row["manifest"]["name"] in recipe["packages"]:
                previous = max(previous, version(row))
        year, date, number = previous
        spec = dict(recipe, commit=commit, pins=pins, policy=digest(self.policy),
                    version=f"{year}.{date}.{number + 1}")
        check(build.RELEASE.fullmatch(spec["version"]))
        key = digest(spec)
        path = self.work / (key + ".plan")
        save(path, spec)
        return dict(_public(spec), key=key)

    def request(self, msg, stream=None):
        action = msg["action"]
        if action == "build_catalog":
            return dict(items=[_public(r) for r in self.catalog()])
        self.work.mkdir(mode=0o700, exist_ok=True)
        if action == "build_options":
            if not self.cfg.get("argv"):
                return dict(items=[], code="build_unavailable")
            for plan in self.work.glob("*.plan"):
                if plan.stat().st_mtime < time.time() - 86400:
                    plan.unlink(missing_ok=True)
            options = [self.option(r, msg) for r in self.catalog() if r["application"] == msg["application"]
                       and (not msg.get("package_kind") or msg["package_kind"] == r["kind"])]
            return dict(items=options)
        key, oid = msg["key"], msg["operation_id"]
        check(re.fullmatch(r"reg-build-op-[a-f0-9]{32}", oid) and re.fullmatch("[a-f0-9]{64}", key))
        path = self.work / (oid + ".json")
        with contextlib.ExitStack() as stack:
            archive, metadata = None, {}
            if action == "build_submit" and {"archive_size", "archive_sha256", "source_commit",
                                              "source_repository"}.intersection(msg):
                check(set(msg) == {"action", "operation_id", "key", "source_commit", "source_repository",
                                   "archive_size", "archive_sha256"})
                commit = msg["source_commit"]
                check(isinstance(commit, str) and re.fullmatch("[a-f0-9]{40}", commit))
                # Read before taking the publication mutex. Unlinked private
                # scratch cannot become a candidate or survive process exit.
                archive = stack.enter_context(tempfile.TemporaryFile(dir=self.work))
                _receive_archive(stream, archive, msg, commit)
                metadata = {k: msg[k] for k in ("archive_size", "archive_sha256")}
            return self._submit(msg, path, archive, metadata, stack)

    def _submit(self, msg, path, archive, metadata, stack):
        key, action = msg["key"], msg["action"]
        with self.publisher.mutex:
            if path.exists():
                job = json.loads(path.read_bytes())
                check(job["key"] == key)
                spec = job["spec"]
            else:
                check(action == "build_submit", "not_accepted")
                plan = self.work / (key + ".plan")
                check(plan.exists() and plan.stat().st_mtime >= time.time() - 600, "stale_option")
                spec = json.loads(plan.read_bytes())
                check(key == digest(spec) and spec["policy"] == digest(self.policy), "stale_option")
                job = None
            if action == "build_submit":
                if spec.get("github_app"):
                    check(archive is not None, "source_unavailable")
                    check(msg["source_commit"] == spec["commit"] and
                          "https://github.com/" + msg["source_repository"] == spec["repository"], "stale_option")
                    check(not job or job["archive"] == metadata, "stale_option")
                else:
                    check(archive is None)
            if job is None:
                job = dict(key=key, spec=spec, status="queued")
                if metadata:
                    job["archive"] = metadata
                save(path, job)
                threading.Thread(target=self.run, args=(path, archive)).start()
                stack.pop_all()  # The worker now owns the one-use file handle.
            return {k: job[k] for k in ("status", "code", "items") if k in job}

    def run(self, path, archive=None):
        # A separate build lock avoids blocking Registry inventory/publication while compiling.
        with contextlib.ExitStack() as stack:
            if archive is not None:
                stack.enter_context(archive)
            stack.enter_context(publish.publish_lock(self.work / ".build.lock"))
            job = json.loads(path.read_bytes())
            if job["status"] not in ("queued", "running"):
                return
            spec = job["spec"]
            try:
                check(digest(spec) == job["key"] and spec["policy"] == digest(self.policy), "stale_option")
                job["status"] = "running"
                # Serialize only the replacement with build_status, never compilation.
                with self.publisher.mutex:
                    save(path, job)
                with tempfile.TemporaryDirectory(dir=self.work) as tmp:
                    scratch = Path(tmp)
                    rows = _outputs(self.policy, spec, scratch, archive, job.get("archive"))
                    rows = _reuse_members(rows, scratch, spec, self.publisher)
                    items = []
                    for row in rows:
                        candidates.store(self.policy, row, scratch / (row["sha256"] + ".zip"))
                        m = row["manifest"]
                        items.append(dict(application=m["name"], kind=row["kind"], platform=m["platform"],
                                          version=m["version"], sha256=row["sha256"]))
                    job.update(status="succeeded", items=items)
            except Exception as exc:
                code = str(exc) if str(exc) in ("stale_option", "invalid_candidate", "immutable_conflict",
                                                "source_unavailable") else "build_failed"
                job.update(status="failed", code=code)
                print(path.stem, type(exc).__name__, code, file=sys.stderr, flush=True)
            with self.publisher.mutex:
                save(path, job)

    def recover(self):
        for path in self.work.glob("reg-build-op-*.json"):
            if json.loads(path.read_bytes())["status"] in ("queued", "running"):
                threading.Thread(target=self.run, args=(path,)).start()


if __name__ == "__main__":
    # Native compilers can write to fd 1 directly. Reserve a separate handle
    # for the response so their progress logs never corrupt the tar stream.
    with os.fdopen(os.dup(sys.stdout.fileno()), "wb") as response:
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        line = sys.stdin.buffer.readline(8193)
        check(len(line) <= 8192 and line.endswith(b"\n"))
        execute(json.loads(line), response, sys.stdin.buffer)
