"""Install trusted source profiles on a local Executor.

Only the operator or the shipped profile chooses the driver, input capabilities
and exact source revision. The store and the model only select registered items.
"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import re
import shutil
import sys
import tempfile

from manager.plan import deployment_ref
from providers import github, github_access
from sdk.contract import Refusal, digest, label, loads, require
from sdk.manifest import inside, read_document, snapshot
from start import save


def git_tree(folder):
    """Verify an archive against its published Git tree, including executable bits."""
    def oid(kind, data):
        return hashlib.sha1(kind + b" " + str(len(data)).encode() + b"\0" + data).digest()
    def tree(path):
        records = []
        for child in path.iterdir():
            require(not child.is_symlink() and child.name != ".git", "invalid_github_path")
            name = child.name.encode("utf8")
            if child.is_dir():
                mode, ref, sort = b"40000", tree(child), name + b"/"
            else:
                require(child.is_file(), "invalid_github_entry")
                mode = b"100755" if child.stat().st_mode & 0o111 else b"100644"
                ref, sort = oid(b"blob", child.read_bytes()), name
            records.append((sort, mode + b" " + name + b"\0" + ref))
        return oid(b"tree", b"".join(row for _, row in sorted(records)))
    return tree(folder).hex()


def source_path(root, row, scope, included, actor="console"):
    repo = github.canonical(row["repository"])
    name = repo.split("/")[-1]
    require(name not in ("", ".", "..") and re.fullmatch("[0-9a-f]{40}", row["commit"]), "invalid_recipe")
    path = root / name
    key = root / ("." + name + ".json")
    pin = dict(repository=repo, commit=row["commit"], tree=row["tree"])
    if path.exists():
        require(path.resolve() == path and key.is_file() and not key.is_symlink(), "source_unmanaged")
        record = loads(key.read_bytes())
        require(record == dict(pin, digest=snapshot(path)), "changed_source")
        return path
    require(not key.exists() and not path.is_symlink(), "source_missing")
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        tree = Path(tmp) / "src"
        if row.get("included"):
            src = inside(included, name)
            require((src / ".revision").read_text().strip() == row["commit"], "github_revision_changed")
            shutil.copytree(src, tree, ignore=shutil.ignore_patterns(".revision"))
        else:
            if row.get("requires_login") and not (github_access.configuration() or scope.exists()):
                raise Refusal("github_app_required")
            sha = github.fetch(repo, tree, revision=row["commit"], actor=actor, scope=scope)
            require(sha == row["commit"] and git_tree(tree) == row["tree"], "github_revision_changed")
        record = dict(pin, digest=snapshot(tree))
        tree.rename(path)
        save(key, record)
    return path


def copy_input(cache, root, row):
    name = github.canonical(row["repository"]).split("/")[-1]
    target = root / name
    if target.exists() or not (cache / name).is_dir():
        return
    original = source_path(cache, row, None, None)
    record = loads((cache / ("." + name + ".json")).read_bytes())
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        checked = Path(tmp) / "input"
        shutil.copytree(original, checked)
        require(snapshot(checked) == record["digest"], "changed_source")
        checked.rename(target)
        save(root / ("." + name + ".json"), record)


def load_sources(root, rows, scope, included, *, actor="console"):
    root.mkdir(exist_ok=True, mode=0o700)
    require(root.resolve() == root, "invalid_path")
    paths, missing, repos = {}, {}, {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        for row in rows:
            app = label(row["id"])
            repo = github.canonical(row["repository"])
            name = repo.split("/")[-1]
            if name in repos:
                pin, job = repos[name]
                require(pin == (repo, row["commit"], row["tree"]), "source_binding_conflict")
            else:
                job = pool.submit(source_path, root, row, scope, included, actor)
                repos[name] = ((repo, row["commit"], row["tree"]), job)
            require(app not in paths, "duplicate_project")
            paths[app] = job
        for app, job in list(paths.items()):
            try:
                paths[app] = job.result()
            except (Refusal, OSError, ValueError) as error:
                missing[app] = getattr(error, "code", "source_unavailable")
                del paths[app]
    return paths, missing


def installed_inputs(root, site_id, rows):
    """An image refresh is not an implicit update of already managed apps.

    Keep the exact included source used to create the registered deployment.
    load_sources still verifies the full cached tree against the local receipt.
    """
    marker = root / "registered.json"
    if not marker.exists():
        return rows
    site = loads((root / "site.json").read_bytes())
    registered = loads(marker.read_bytes())
    require(registered["site_id"] == str(site_id), "binding_changed")
    if registered["site"] != digest(site):
        # A crash between writing the two profile files is recoverable only
        # from the exact migration receipt. Final checks run in migrate_site.
        receipt = root / "registry-upgrade.json"
        require(receipt.is_file(), "binding_changed")
        transition = loads(receipt.read_bytes())
        require(transition["target"] == digest(site) and
                registered["site"] == digest(transition["before"]), "binding_changed")
    effective = []
    for row in rows:
        source = site["sources"].get("standard-" + row["id"])
        if row.get("included") and source:
            current = source["revisions"][source["current"]]
            origin = current.get("origin", {})
            if origin.get("commit") and origin["commit"] != row["commit"]:
                repo = github.canonical(row["repository"])
                folder = root.parent / "sources" / repo.rsplit("/", 1)[1]
                marker = folder.with_name("." + folder.name + ".json")
                require(origin.get("repository") == row["repository"] and origin.get("verified")
                        and current["path"] == str(folder) and marker.is_file()
                        and not marker.is_symlink(), "source_binding_conflict")
                cached = loads(marker.read_bytes())
                require(cached["repository"] == repo and cached["commit"] == origin["commit"]
                        and cached["digest"] == current["digest"], "changed_source")
                row = dict(row, commit=cached["commit"], tree=cached["tree"])
        effective.append(row)
    return effective


class Recipes:
    def __init__(self, root, cfg, realm):
        self.root, self.cfg, self.realm = root, cfg, realm
        self.drivers = {}
        self.profiles = {}
        self.inputs = {}
        self.missing = {}
        self.packages = {}
        self.journal = root / "units"
        self.journal.mkdir(exist_ok=True, mode=0o700)

    def configure(self, db, entrypoint, reserved):
        filename = self.cfg.get("recipes")
        if not filename:
            return
        rows = loads(Path(filename).read_bytes())
        require(isinstance(rows, list) and len(rows) <= 128, "invalid_recipe")
        rows = installed_inputs(self.root, db.site_id, rows)
        scope = self.root / ("github-app-" + db.site_id.hex)
        paths, missing = load_sources(self.root.parent / "sources", rows, scope, Path("/opt/seed"))
        self.register(rows, paths, missing, entrypoint, reserved)

    def register(self, rows, paths, missing, entrypoint, reserved):
        for row in rows:
            if not row.get("driver"):
                continue
            app = label(row["id"])
            require(app not in reserved and row["driver"] in ("apps", "stack", "process"), "invalid_recipe")
            if app in self.cfg.get("packages", {}):
                continue
            try:
                for source in [app, *row.get("sources", [])]:
                    require(source in paths, missing.get(source, "source_missing"))
                folder = paths[app]
                doc = read_document(inside(folder, row["manifest"]))
                require(doc.get("version") == 2 and doc.get("project") == app, "wrong_manifest")
                require(set(doc.get("inputs", [])) == set(row.get("inputs", [])), "deployment_inputs_required")
                if row["driver"] == "process":
                    from host.seed_process import validate
                    validate(row, doc, folder)
                argv = [sys.executable, "-I", "-B", str(entrypoint), "adapter", str(self.root), app]
                self.packages[app] = dict(path=str(folder), manifest=row["manifest"], argv=argv,
                                          inputs=row.get("inputs", []), recipe=True,
                                          origin=dict(repository=row["repository"], commit=row["commit"],
                                                      verified=True))
                self.profiles[app] = row
            except (Refusal, OSError, ValueError) as error:
                self.missing[app] = getattr(error, "code", "invalid_recipe")
        for app, code in self.missing.items():
            print("Local source unavailable:", app, code, flush=True)

    def driver(self, app):
        key = self.profiles[app]["driver"]
        if key not in self.drivers:
            if key == "apps":
                from host.seed_apps import Apps as Driver
            elif key == "stack":
                from host.seed_stack import Stack as Driver
            else:
                from host.seed_process import Processes as Driver
            kwargs = {"profiles": self.profiles} if key in ("process", "stack") else {}
            self.drivers[key] = Driver(self.root, self.cfg, self.realm, **kwargs)
        if key == "process":
            self.drivers[key].profiles[app] = self.profiles[app]
        return self.drivers[key]

    def execute(self, app, request, expected):
        action = request["action"]
        build = action == "build"
        unit = label(request["artifact"] if build else request["unit"])
        folder = Path(self.packages[app]["path"])
        row = self.profiles[app]
        spec = read_document(inside(folder, row["manifest"]))
        require(unit in spec["units"], "unknown_unit")
        slot = self.journal / digest([app, unit])
        artifact = slot.with_suffix(".artifact")
        current = slot.with_suffix(".active")
        driver = self.driver(app)
        if build:
            require(expected == request["source_digest"] == snapshot(folder), "changed_source")
            for part in self.inputs.get(app, {}).values():
                require(snapshot(Path(part["path"])) == part["digest"], "changed_source")
            result = driver.build(app, folder, unit)
            require(isinstance(result, str) and re.fullmatch("[0-9a-f]{64}", result), "build_unverified")
            receipt = dict(revision=expected, recipe=digest(row), digest=result)
            save(artifact, receipt)
            return dict(ok=True, digest=result)
        require(request["deployment"] == deployment_ref("local", app)
                and request.get("replicas", 1) == 1, "unexpected_deployment")
        require(action in ("apply", "start", "probe", "stop", "undeploy"), "unsupported_action")
        require(artifact.is_file() and loads(artifact.read_bytes()) ==
                dict(revision=expected, recipe=digest(row), digest=request["artifact"]), "unexpected_artifact")
        for filename in request.get("binding_files", {}).values():
            path = Path(filename)
            require(path.is_file() and path.resolve() == path and path.is_relative_to(self.root / "allocations"),
                    "allocation_missing")
        driver.execute(app, folder, request)
        if action in ("apply", "start"):
            save(current, dict(app=app, request=request))
        if action in ("stop", "undeploy"):
            current.unlink(missing_ok=True)
        return dict(ok=True)

    def resume(self, db, sources, issues):
        active = sorted(self.journal.glob("*.active"), key=lambda path: path.stat().st_mtime_ns)
        for path in active:
            row = loads(path.read_bytes())
            app, req = row["app"], row["request"]
            try:
                dep = db.get("deployment", deployment_ref("local", app), must=False)
                if not dep or dep["state"] != "running":
                    continue
                release = db.get("release", dep["release_id"])
                require(release["source"] == "standard-" + app and app in self.packages
                        and release["digest"] == sources[app]
                        and release["artifacts"][req["unit"]] == req["artifact"], "release_changed")
                self.execute(app, dict(req, action="start"), sources[app])
            except Exception as exc:
                issues[app] = getattr(exc, "code", "resume_failed")

    def close(self):
        for driver in reversed(list(self.drivers.values())):
            driver.close()
