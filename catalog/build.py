"""Build immutable, local OIApp and Bundle archives from committed Git trees.

python catalog/build.py --root .. --out dist --publisher polaris-b --repo loom-oi
python catalog/build.py --root .. --out prev --publisher polaris-b \
    --ref loom-oi=f5ea5b0 --only workspace-bundle,code-mode --version 2026.1215.1

Requires Python 3.11+, PyYAML 6.0.3, Git, Go 1.26 and Rust (including the
selected targets and C toolchains). Runs without Registry credentials.
"""
import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

import yaml

if __package__:
    from . import worker_profiles
else:
    import worker_profiles

App = worker_profiles.App


class ManifestLoader(yaml.SafeLoader):
    # Go YAML and JSON schemas treat 'on'/'off' as strings. PyYAML defaults
    # to YAML 1.1, which would turn magpie's 'on' argument into a boolean key.
    yaml_implicit_resolvers = {
        key: [(tag, pattern) for tag, pattern in rules if tag != "tag:yaml.org,2002:bool"]
        for key, rules in yaml.SafeLoader.yaml_implicit_resolvers.items()
    }


ManifestLoader.add_implicit_resolver("tag:yaml.org,2002:bool", re.compile(r"^(?:true|false)$", re.I),
                                     list("tTfF"))


PLATFORMS = ("linux", "windows")
TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,126}")
RELEASE = re.compile(r"(?:0|[1-9][0-9]{0,14})(?:\.(?:0|[1-9][0-9]{0,14})){2}")
CHILDREN = ("workspace", "filesystem", "shell", "skills")
KIT = "loom-oi-server-kit"
KIT_CHILDREN = ("computer-use-linux", "diagram-composer", "docker-use", "dockerctl", "file-kit", "file-manager")
EVAL = "loom-one-evals"
EVAL_FILES = (
    *(f"one_evals/{name}.py" for name in (
        "__init__", "catalog", "continuous", "continuous_run", "engine", "feedback", "habits", "journey_report",
        "journey_run", "journeys", "quick", "recall", "registry", "report", "runtime", "service")),
    *(f"cases/{name}.json" for name in (
        "choice", "diary", "executable", "focus", "incident", "life", "platform", "replay", "spontaneous", "world")),
    *(f"scenarios/{name}.json" for name in ("people", "self", "work", "world")),
)
LINUX = ("linux",)
SDK = "shared/protocol/python/oiapp.py"
MEMORY_LIB = ("__init__", "actors", "coverage", "experience", "maintenance", "match", "opportunities",
              "policy", "query", "recall", "retention", "routes", "semantic", "spontaneous", "store", "types")


# Explicit recipes only. A new app.yaml or a newly tracked config/fixture must
# never silently become a release. Folder paths are relative to Git root.
APPS = {name: App("loom-oi", "apps/" + name) for name in (
    *CHILDREN, "registry", "file-store", "loom-oi",
)}
APPS.update({
    "code-mode": App("loom-oi", "apps/code-mode", "rust"),
    "browser": App("loom-oi", "apps/browser", "browser"),
    "browser-plus": App("loom-browser-plus", ".", "browser", platforms=("linux",)),
    "computer-use": App("loom-oi", "apps/computer-use", platforms=("windows",)),
    "obsidian": App("loom-oi", "apps/obsidian", "python", ("worker.py",)),
    "sql-use": App("loom-oi", "apps/sql-use", "python", ("worker.py",)),
    "rule-engine": App("loom-oi", "apps/rule-engine", "python", ("worker.py", "rule_engine.py", "state.sql")),
    "one-attention": App("loom-oi", "apps/rule-engine/attention", "python", ("worker.py",)),
    "workspace-bundle": App("loom-oi", "scripts/workspace", "bundle"),
    "scene-use": App("3d-scene-use", "oiapp", "python", ("worker.py",)),
    "loom-chat": App("loom-chat", "oiapp", "python", ("worker.py",), shared=("requirements.txt",)),
    "loom-chat-gateway": App("loom-chat", "oiapp/gateway", "python", ("worker.py",), shared=("requirements.txt",)),
    "loom-devops": App("loom-devops-use", "app", "python", ("worker.py",)),
    "build-use": App("loom-oi-apps", "apps/build-use", "python", ("worker.py", "builds.py")),
    "github-use": App("loom-oi-apps", "apps/github-use", "python",
                      ("worker.py", "github_read.py", "broker.py", "register.py", "web_app.py",
                       "web_manifest.py", "requirements.txt")),
    EVAL: App(EVAL, "app", "python", ("worker.py",)),
    "memory-use": App("loom-memory", ".", "python", (
        "memory_use.py", "memorylib/schema.sql", *(f"memorylib/{name}.py" for name in MEMORY_LIB))),
    "edge-use": App("loom-oi-apps", "apps/edge-use", "python",
                    ("worker.py", "gateway.py", "adapters.py"), LINUX),
    "media-use": App("loom-oi-apps", "apps/media-use", "python",
                     ("worker.py", "processors.py", "signals.py", "speakers.py", "store.py", "requirements.txt")),
    "model-use": App("loom-oi-apps", "apps/model-use", "python", ("worker.py", "requirements.txt"),
                     shared=("apps/media-use/signals.py", "apps/media-use/store.py")),
    "diagram-use": App("loom-diagram-use", ".", "python",
                       ("worker.py", "oiapp.py", "tools/render.mjs", "tools/export-image.mjs",
                        "LICENSE", "THIRD_PARTY_NOTICES.md", "core/CORE.json"), LINUX),
    "magpie-use": App("loom-magpie-use", "apps/magpie-use", "python",
                      ("worker.py", "oiapp.py", "desired.py", "magpie.py", "miniyaml.py",
                       "planner.py", "VERSION", "COMPAT.json"), LINUX),
    "computer-use-linux": App(KIT, "apps/computer-use", platforms=LINUX),
    KIT: App(KIT, "scripts/registry", "bundle", platforms=LINUX),
    "file-manager": App(KIT, "apps/file-manager", platforms=LINUX),
    "diagram-composer": App(KIT, "apps/diagram-composer", "python", ("worker.py", "oiapp.py"), LINUX),
    **{name: App(KIT, f"apps/{name}", "python", ("worker.py",), LINUX, (SDK,))
       for name in ("file-kit", "dockerctl", "docker-use")},
})
if APPS.keys() & worker_profiles.PROFILES.keys():
    raise ValueError("Ambiguous OIApp recipe")
APPS.update(worker_profiles.PROFILES)
EXCLUDED = {
    "loom-oi/docs": "Reference manifests only.",
    "loom-oi-apps-internal": "Internal repository, no distributable app manifest.",
    KIT + "/apps/_template": "Scaffolding template.",
    KIT + "/apps/file-manager/src": "Embedded upstream source, not a second release.",
    KIT + "/apps/workspace": "Conflicts with the canonical loom-oi workspace manager.",
    KIT + "/apps/loom-devops": "Legacy site-specific worker, superseded by loom-devops-use.",
    KIT + "/apps/ra-event-bridge": "Site-specific private messaging bridge.",
    KIT + "/apps/sandbox-admin": "Includes host-specific paths and private messaging deployment policy.",
    KIT + "/apps/wechat-link": "Private messaging integration.",
    KIT + "/apps/wechat-use": "Private messaging integration.",
}


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), "-c", "core.autocrlf=false", *args],
                                   text=True, encoding="utf-8").strip()


def bound_source(repo, recipe):
    """Local CLI and detached OI builds have no publisher to attest the owner."""
    if not recipe.repository:
        return None
    try:
        origin = git(repo, "config", "--get", "remote.origin.url")
    except subprocess.CalledProcessError:
        raise ValueError("Missing repository origin") from None
    if origin.rstrip("/").removesuffix(".git").lower() not in {
        prefix + recipe.repository.lower()
        for prefix in ("https://github.com/", "git@github.com:", "ssh://git@github.com/")
    }:
        raise ValueError("Unexpected repository origin")
    return recipe.repository


def snapshot(repo, ref, dest, paths):
    commit = git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
    # Use the pinned tree for both levels of the allowlist, even if an
    # uncommitted manifest or index exists in the checkout.
    def read(name):
        return subprocess.check_output(["git", "-C", str(repo), "cat-file", "blob", f"{commit}:{name}"])

    paths = with_documentation(paths, read)
    archive = dest.with_suffix(".zip")
    git(repo, "--literal-pathspecs", "archive", "--format=zip", "--output", str(archive), commit, "--", *sorted(paths))
    with zipfile.ZipFile(archive) as z:
        for entry in z.infolist():
            if stat.S_ISLNK(entry.external_attr >> 16):
                raise ValueError(f"Unexpected symlink in source: {entry.filename}")
        z.extractall(dest)
    return commit


def native(src, language, platform, output):
    output.parent.mkdir(exist_ok=True, parents=True)
    if language == "go":
        target = "./cmd/worker" if (src / "cmd/worker").is_dir() else "./cmd/" + output.name
        subprocess.run(["go", "build", "-mod=readonly", "-trimpath", "-buildvcs=false",
                        "-ldflags=-s -w -buildid=", "-o", output, target],
                       env=dict(os.environ, GOOS=platform, GOARCH="amd64", GOWORK="off", CGO_ENABLED="0"),
                       cwd=src, check=True)
        return output.read_bytes()

    if platform == "windows" and sys.platform != "win32":
        raise ValueError("Windows Code Mode requires a native Windows MSVC runner")
    targets = {
        "windows": "x86_64-pc-windows-msvc",
        "linux": "x86_64-unknown-linux-musl" if sys.platform == "win32" else "x86_64-unknown-linux-gnu",
    }
    target = targets[platform]
    target_dir = Path(os.environ.get("CARGO_TARGET_DIR", src / "target")).resolve()
    env = dict(os.environ)
    flags = "CARGO_TARGET_" + target.upper().replace("-", "_") + "_RUSTFLAGS"
    # Keep temporary source paths and the PE link timestamp out of releases.
    rustflags = [f"--remap-path-prefix={src}=code-mode", "-C", "strip=symbols"]
    if target.endswith("msvc"):
        rustflags.extend(("-C", "link-arg=/Brepro"))
    existing = env.get("CARGO_ENCODED_RUSTFLAGS")
    inherited = existing.split("\x1f") if existing else env.get("RUSTFLAGS", env.get(flags, "")).split()
    env["CARGO_ENCODED_RUSTFLAGS"] = "\x1f".join([*inherited, *rustflags])
    subprocess.run(["cargo", "build", "--release", "--locked", "--target", target,
                    "--target-dir", target_dir], env=env, cwd=src, check=True)
    return (target_dir / target / "release" / output.name).read_bytes()


def yaml_bytes(data):
    return yaml.safe_dump(data, allow_unicode=True, sort_keys=False).encode("utf-8")


def app_document(raw):
    doc = yaml.load(raw, Loader=ManifestLoader)
    if "service" in doc:
        raise ValueError("Legacy service declarations are not publishable. Declare exports.actions.")
    return doc


def _document_path(name, extensions):
    if (not isinstance(name, str) or not name or re.search(r"[\\:\x00?#]", name)
            or any(part in ("", ".", "..") or part.endswith(".") or part.strip() != part
                   for part in name.split("/")) or PurePosixPath(name).suffix not in extensions):
        raise ValueError("Invalid documentation path")
    return PurePosixPath(name)


def _document_paths(doc, read):
    docs = doc.get("docs", {})
    if not isinstance(docs, dict):
        raise ValueError("Invalid docs declaration")
    if "index" not in docs:
        return ()
    index = _document_path(docs["index"], (".yaml", ".yml"))
    if index.parts[0] != "docs":
        raise ValueError("Documentation index must be under docs/")
    raw = read(index.as_posix())
    if len(raw) > 64 * 1024 or any(isinstance(t, yaml.tokens.AliasToken) for t in yaml.scan(raw)):
        raise ValueError("Invalid documentation index")
    data = yaml.load(raw.decode("utf-8"), Loader=ManifestLoader)
    entries = data.get("documents") if isinstance(data, dict) else None
    if not isinstance(entries, list) or not 1 <= len(entries) <= 64:
        raise ValueError("Expected 1 to 64 documents")
    paths = [index.as_posix()]
    for entry in entries:
        name = _document_path(entry.get("file") if isinstance(entry, dict) else None, (".md", ".txt"))
        paths.append((index.parent / name).as_posix())
    return paths


def with_documentation(paths, read):
    """Expand explicitly enumerated App manifests, never an entire docs tree."""
    expanded = set(paths)
    for name in paths:
        if PurePosixPath(name).name == "app.yaml":
            root = PurePosixPath(name).parent
            extra = _document_paths(app_document(read(name)), lambda file: read((root / file).as_posix()))
            expanded.update((root / file).as_posix() for file in extra)
    return expanded


def documentation_files(src, doc):
    """Read regular package files only, with the OI loader's text limits."""
    def read(name):
        path = src
        for part in PurePosixPath(name).parts:
            path = path / part
            if path.is_symlink() or getattr(path, "is_junction", lambda: False)():
                raise ValueError("Unexpected link in documentation")
        if not path.is_file() or not path.resolve().is_relative_to(src.resolve()):
            raise ValueError(f"Missing documentation file: {name}")
        with path.open("rb") as stream:
            body = stream.read(64 * 1024 + 1)
        if len(body) > 64 * 1024 or not body.decode("utf-8").strip():
            raise ValueError(f"Invalid documentation file: {name}")
        return body

    files = {}
    def remember(name):
        files[name] = read(name)
        return files[name]

    total = 0
    for name in _document_paths(doc, remember)[1:]:
        total += len(remember(name))
        if total > 256 * 1024:
            raise ValueError("Documentation exceeds the OI package limit")
    return files


def browser_archive_name(name, platform):
    return f"{name}-{platform}-x64"


def browser_files(src, platform, commit, name="browser"):
    """Run the upstream native package task including sandbox and license checks."""
    env = dict(os.environ, OI_SOURCE_COMMIT=commit)
    npm = "npm.cmd" if platform == "windows" else "npm"
    for cmd in (["ci", "--ignore-scripts", "--no-fund", "--no-audit"],
                ["run", "install-browser"], ["run", "package"]):
        subprocess.run([npm, *cmd], check=True, cwd=src, env=env)
    package_name = browser_archive_name(name, platform)
    files = {}
    if platform == "windows":
        with zipfile.ZipFile(src / "dist" / (package_name + ".zip")) as z:
            for info in z.infolist():
                if not info.is_dir():
                    path = info.filename.removeprefix(package_name + "/")
                    files[path] = z.read(info), 0o755 if path.endswith(".exe") else 0o644
    else:
        with tarfile.open(src / "dist" / (package_name + ".tar.gz")) as tar:
            for info in tar:
                if info.isdir():
                    continue
                if not info.isfile():
                    raise ValueError(f"Not a regular file in browser archive: {info.name}")
                path = info.name.removeprefix(package_name + "/")
                files[path] = tar.extractfile(info).read(), 0o755 if info.mode & 0o111 else 0o644
    if json.loads(files["release-lock.json"][0])["source_commit"] != commit:
        raise ValueError("Browser package provenance mismatch")
    return files


def package(src, name, recipe, platform, version, commit):
    suffix = ".exe" if platform == "windows" else ""
    manifest = "app.yaml.tmpl" if name == "shell" else "app.yaml"
    raw = (src / manifest).read_text(encoding="utf-8")
    if name == "shell":
        raw = raw.replace("{{.Binary}}", "oiapp-shell" + suffix)
        raw = raw.replace("{{.Interpreter}}", "PowerShell 7" if suffix else "Bash")
    doc = app_document(raw)
    app = doc["app"]
    if app["code"] != name or app.get("arch", "amd64") != "amd64" or app.get("platform", platform) != platform:
        raise ValueError(f"App identity mismatch for {name}/{platform}")
    app.update(version=version, platform=platform, arch="amd64")
    files = {}
    command = doc["runtime"]["command"]
    if recipe.repository:
        if recipe.worker == "go":
            valid = command in ([f"./runtime/oiapp-{name}{suffix}"], [f"runtime/oiapp-{name}{suffix}"])
        else:
            valid = (recipe.worker == "python" and command[0] in ("python", "python3")
                     and command[1:] in ([recipe.files[0]], ["-B", recipe.files[0]]))
        if not valid:
            raise ValueError(f"Unexpected worker command for {name}")
    if recipe.worker in ("go", "rust"):
        worker = command[0].removeprefix("./").removesuffix(".exe") + suffix
        if worker not in ("runtime/oiapp-" + name + suffix, "loom-code-mode" + suffix):
            raise ValueError(f"Unexpected runtime: {worker}")
        command[0] = "./" + worker
        module = src / "src" if name == "file-manager" else src
        files[worker] = native(module, recipe.worker, platform, src / "dist" / platform / worker), 0o755
    elif recipe.worker == "browser":
        files = browser_files(src, platform, commit, name)
        command[0] = "./runtime/node" + suffix
        for arg in command:
            if arg.removeprefix("./") not in files:
                raise ValueError(f"Missing browser runtime: {arg}")
    else:
        root = src
        for _ in PurePosixPath(recipe.folder).parts:
            root = root.parent
        items = {item: src / item for item in recipe.files}
        items.update({PurePosixPath(item).name: root / item for item in recipe.shared})
        for source, dest in recipe.mapped:
            if dest in items or dest == "app.yaml":
                raise ValueError(f"Conflicting shared file: {dest}")
            items[dest] = root / source
        if name == "diagram-use":
            # This upstream renderer includes templates referenced by the example action.
            for asset in (src / "core/archify").rglob("*"):
                if asset.is_file() and (asset.suffix in (".mjs", ".js", ".json", ".html", ".txt", ".css", ".svg", ".md") or
                                        asset.name in ("LICENSE", "LICENSE-MIT", "NOTICE")):
                    items[asset.relative_to(src).as_posix()] = asset
        if "-B" not in command:
            command.insert(1, "-B")  # No __pycache__ writes into the verified package.
        if command[0] in {"python", "python3"}:
            command[0] = "python" if platform == "windows" else "python3"
        if name == EVAL:
            # The isolated evaluator imports its library from the worker's
            # parent, and reads its own action declarations beside worker.py.
            items["app/worker.py"] = items.pop("worker.py")
            items.update({path: src.parent / path for path in EVAL_FILES})
            command[-1] = "app/worker.py"
        for item, source in items.items():
            content = source.read_bytes()
            if item.endswith(".py"):
                compile(content, item, "exec")
            files[item] = content, 0o644
        if not any(arg.removeprefix("./") in files for arg in command):
            raise ValueError(f"Missing packaged script for {name}")
    # Some workers load their own action declarations with json.loads().
    encoded = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode() if raw.lstrip().startswith("{") else yaml_bytes(doc)
    files["app.yaml"] = encoded, 0o644
    for path, data in documentation_files(src, doc).items():
        files[path] = data, 0o644
    if name == EVAL:
        files["app/app.yaml"] = files["app.yaml"]
    if recipe.worker == "browser":
        files.pop("checksums.txt")
        checksums = "".join(f"{hashlib.sha256(data).hexdigest()}  {path}\n"
                            for path, (data, _) in sorted(files.items()))
        files["checksums.txt"] = checksums.encode(), 0o644
    return files, doc.get("metadata", {}).get("capabilities", [])


def bundle(src, version, packages, key):
    if key == KIT:
        # The kit's build_packages.py --only format. Keep it install-only:
        # a site owner must configure each instance and grant separately.
        members, prefix = KIT_CHILDREN, "pkg"
        paths = [{"path": f"pkg/{packages[m][1]['manifest']['name']}/app.yaml"} for m in members]
        doc = dict(version=1, bundle=dict(code=KIT, name="Loom OI Server Kit"), packages=paths)
    else:
        members, prefix = CHILDREN, "apps"
        doc = yaml.safe_load((src / "bundle.yaml").read_bytes())
        expected = [{"path": f"./apps/{name}/app.yaml"} for name in members]
        if doc["bundle"]["code"] != "workspace" or doc["packages"] != expected:
            raise ValueError("Unexpected workspace bundle composition")
    doc["bundle"]["version"] = version
    files = {"bundle.yaml": (yaml_bytes(doc), 0o644)}
    pins = []
    for child in members:
        data, release = packages[child]
        name = release["manifest"]["name"]
        files.update({f"{prefix}/{name}/{path}": item for path, item in data.items()})
        pin = {key: release["manifest"][key] for key in ("name", "version", "publisher")}
        pins.append(dict(pin, sha256=release["sha256"]))
    return files, pins


def smoke_windows_code_mode(archive):
    """Verify the packaged command and Lua runtime before exposing an immutable ZIP."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with zipfile.ZipFile(archive) as z:
            command = app_document(z.read("app.yaml"))["runtime"]["command"]
            if command != ["./loom-code-mode.exe"]:
                raise ValueError(f"Unexpected Windows Code Mode command: {command}")
            z.extractall(root / "app")
        binary = root / "app" / command[0]
        # The worker dispatches asynchronously. Keep stdin open until it replies.
        with ThreadPoolExecutor(max_workers=1) as reader, subprocess.Popen(
            [binary], cwd=binary.parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            text=True, encoding="utf-8",
        ) as worker:
            def exchange(frame):
                print(json.dumps(frame), file=worker.stdin, flush=True)
                line = reader.submit(worker.stdout.readline).result(timeout=20)
                if not line:
                    raise RuntimeError(f"Code Mode exited during {frame['type']}: {worker.wait(timeout=5):#x}")
                return json.loads(line)

            try:
                ready = exchange(dict(type="start", protocol=1, config=dict(state_dir=str(root / "state"))))
                if ready.get("type") != "ready" or ready.get("protocol") != 1 or "execute" not in ready.get("handlers", []):
                    raise RuntimeError(f"Code Mode failed to start: {ready}")
                reply = exchange(dict(type="invoke", call_id="smoke", handler="execute",
                                      input=dict(code="return 6*7"), context=dict(instance_ref="inst-ci", access_identity="smoke")))
                if reply != dict(type="result", call_id="smoke", result=42):
                    raise RuntimeError(f"Code Mode failed to execute: {reply}")
                worker.stdin.close()
                if worker.wait(timeout=5):
                    raise RuntimeError(f"Code Mode exited with {worker.returncode:#x}")
            finally:
                # Even a rejected response can be followed by a clean EOF.
                # Let Windows release the worker's working directory before
                # removing the extracted ZIP. Kill only a worker that hangs.
                if worker.poll() is None:
                    worker.stdin.close()
                    try:
                        worker.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        worker.kill()
                        worker.wait(timeout=5)
        print("Windows Code Mode ZIP: ready, execute('return 6*7') = 42", flush=True)


def save_zip(out, kind, manifest, files):
    # Stage on the output volume. Only expose complete archives, and never
    # overwrite a different release even if builders race on the same key.
    with tempfile.TemporaryDirectory(dir=out) as stage:
        archive = Path(stage) / "release.zip"
        with zipfile.ZipFile(archive, "w") as z:
            for path, (data, mode) in sorted(files.items()):
                if (str(PurePosixPath(path)) != path or path.startswith("/") or
                        ".." in path.split("/") or re.search(r"[\\:]", path)):
                    raise ValueError(f"Unsafe archive path: {path}")
                entry = zipfile.ZipInfo(path)  # Fixed 1980 timestamp independent of checkout.
                entry.create_system = 3
                entry.external_attr = (stat.S_IFREG | mode) << 16
                z.writestr(entry, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
        if kind == "app" and manifest["name"] == "code-mode" and manifest["platform"] == "windows":
            smoke_windows_code_mode(archive)
        size = archive.stat().st_size
        with archive.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
        path = "{publisher}/{kind}/{name}/{version}/{platform}-{arch}.zip".format(kind=kind, **manifest)
        dest = out / path
        dest.parent.mkdir(exist_ok=True, parents=True)
        try:
            os.link(archive, dest)
        except FileExistsError:
            with dest.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != digest:
                    raise ValueError(f"Immutable release changed. Choose a new --version for {path}") from None
    return dict(kind=kind, path=path, manifest=manifest, size_bytes=size, sha256=digest)


def select_recipes(args, platforms, native_platform, exclusions):
    requested = {key.strip() for key in args.only.split(",")} if args.only else set()
    available = {key for key, app in APPS.items() if not app.owner or app.repo in (args.repo or ())}
    selected = set(requested or available)
    if selected - available:
        raise ValueError(f"Unknown apps: {sorted(selected - available)}")
    if "workspace-bundle" in selected:
        selected.update(CHILDREN)
    if KIT in selected:
        selected.update(KIT_CHILDREN)
    if "computer-use" in selected:
        selected.add("computer-use-linux")
    browser_apps = {key for key, app in APPS.items() if app.worker == "browser"}
    if not args.browser and not (args.only and selected & browser_apps):
        selected.difference_update(browser_apps)
        for key in sorted(browser_apps):
            app = APPS[key]
            exclusions[f"{app.repo}/{app.folder}"] = "Native Chromium build requires --browser and Node 24.13.0."
    recipes = {name: app for name, app in APPS.items()
               if name in selected and (not args.repo or app.repo in args.repo)
               and any(p in app.platforms for p in platforms)}
    if any(app.worker == "browser" for app in recipes.values()) and native_platform not in platforms:
        raise ValueError("Browser must build on its native Windows or Linux runner")
    if "code-mode" in requested and native_platform != "windows" and "linux" not in platforms:
        raise ValueError("Windows Code Mode requires a native Windows MSVC runner")
    if "computer-use-linux" in recipes:
        requested.discard("computer-use")
    if not recipes or requested - recipes.keys():
        raise ValueError("No matching recipe for requested repository, platform and app selection")
    return recipes


def source_paths(repo, recipes):
    """Use the same reviewed inputs for Git trees and commit ZIPs."""
    paths = set()
    for name, app in recipes.items():
        if app.repo != repo:
            continue
        paths.update(app.inputs)
        if app.worker == "python":
            paths.update((PurePosixPath(app.folder) / f).as_posix() for f in ("app.yaml", *app.files))
            paths.update(app.shared)
            paths.update(src for src, _ in app.mapped)
        else:
            paths.add(app.folder)
        if name == "diagram-use":
            paths.add("core/archify")
        if name == "computer-use-linux":
            paths.add("shared")
        if name == EVAL:
            paths.update(EVAL_FILES)
    if repo == "loom-oi" and recipes.keys() & {"workspace", "registry"}:
        paths.update(("go.mod", "go.sum", "internal/protocol"))
    return paths


def snapshot_sources(args, work, recipes):
    refs = dict(ref.split("=", 1) for ref in args.ref)
    if refs.keys() - {app.repo for app in APPS.values()}:
        raise ValueError("Unknown source repository in --ref")
    sources = {}
    for repo in sorted({app.repo for app in recipes.values()}):
        for app in recipes.values():
            if app.repo == repo and app.repository:
                bound_source(args.root / repo, app)
        commit = snapshot(args.root / repo, refs.get(repo, "HEAD"), work / repo, source_paths(repo, recipes))
        timestamp = int(git(args.root / repo, "show", "-s", "--format=%ct", commit))
        date = datetime.fromtimestamp(timestamp, tz=timezone.utc)
        sources[repo] = commit, args.version or f"{date.year}.{date.month * 100 + date.day}.{timestamp}"
    return sources


def build(args, work):
    platforms = args.platform or PLATFORMS
    native_platform = {"win32": "windows", "linux": "linux"}.get(sys.platform)
    exclusions = dict(EXCLUDED)
    recipes = select_recipes(args, platforms, native_platform, exclusions)
    sources = snapshot_sources(args, work, recipes)
    return build_from_sources(args, work, recipes, sources, exclusions)


def build_from_sources(args, work, recipes, sources, exclusions):
    platforms = args.platform or PLATFORMS
    native_platform = {"win32": "windows", "linux": "linux"}.get(sys.platform)
    releases = []
    for platform in dict.fromkeys(platforms):
        packages = {}
        for key, app in sorted(recipes.items(), key=lambda pair: pair[1].worker == "bundle"):
            if platform not in app.platforms:
                continue
            if app.worker == "browser" and platform != native_platform:
                exclusions[f"{app.repo}/{app.folder}/{platform}"] = "Build with --browser on a native runner."
                continue
            if key == "code-mode" and platform == "windows" and native_platform != "windows":
                exclusions["loom-oi/apps/code-mode/windows"] = "Build on a native Windows MSVC runner."
                continue
            commit, version = sources[app.repo]
            src = work / app.repo / app.folder
            print(f"{app.repo}@{commit[:10]} {key} {version} {platform}/amd64", flush=True)
            manifest = dict(version=version, platform=platform, arch="amd64", publisher=args.publisher)
            if app.worker == "bundle":
                kind = "bundle"
                manifest["name"] = KIT if key == KIT else "workspace"
                files, manifest["packages"] = bundle(src, version, packages, key)
            else:
                kind = "app"
                manifest["name"] = "computer-use" if key == "computer-use-linux" else key
                files, manifest["capabilities"] = package(src, manifest["name"], app, platform, version, commit)
            release = save_zip(args.out, kind, manifest, files)
            release.update(repo=app.repo, commit=commit)
            releases.append(release)
            if key in CHILDREN or key in KIT_CHILDREN:
                packages[key] = files, release
    releases.sort(key=lambda item: item["kind"])
    return dict(schema=1, releases=releases,
                excluded=[dict(source=k, reason=v) for k, v in exclusions.items()])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--publisher", required=True)
    parser.add_argument("--platform", choices=PLATFORMS, action="append")
    parser.add_argument("--only", help="Comma-separated keys: " + ", ".join(sorted(APPS)))
    parser.add_argument("--browser", action="store_true", help="Also build the native Chromium package (Node 24.13.0)")
    parser.add_argument("--repo", choices=sorted({app.repo for app in APPS.values()}), action="append")
    parser.add_argument("--ref", default=[], action="append", metavar="REPO=GIT_REF")
    parser.add_argument("--version", help="Override the default UTC year.monthday.commit_timestamp")
    args = parser.parse_args(argv)
    if not TAG.fullmatch(args.publisher):
        parser.error("Invalid publisher")
    if args.version is not None and not RELEASE.fullmatch(args.version):
        parser.error("Use a numeric x.y.z version with no leading zeroes")
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.out) as work:
        result = build(args, Path(work))
        manifest = Path(work) / "manifest.json"
        manifest.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        manifest.replace(args.out / "manifest.json")
    print(f"{len(result['releases'])} releases in {args.out / 'manifest.json'}")


if __name__ == "__main__":
    main()
