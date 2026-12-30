"""Pinned Linux server recipes for administrator-approved, verified snapshots.

The caller resolves both commits and supplies clean source trees. No checkout
scripts run on the host. By default Docker needs a preloaded digest-pinned
image including the toolchain and offline dependency cache. OIS and OIC also
support an administrator-provided Go executable in a trusted local sandbox.
"""
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess

from sdk.contract import Refusal, require


CORE = "c403ff808e4cce23719bcbed5165181161cc6d65"
OI = "wyw-ai/loom-oi"
RA = "wyw-ai/loom-remote-agent"
MUSL = "x86_64-unknown-linux-musl"
MAX_BINARY = 256 << 20
# The first binary in each repository owns source.json. Additional binaries
# are published with independent sidecars under the same immutable tag.
RELEASE_MANIFESTS = {
    (OI, "ois"): "source.json",
    (OI, "oic"): "oic-source.json",
    (RA, "loom-harness"): "source.json",
}


def release_manifest(slug, artifact):
    return RELEASE_MANIFESTS.get((slug, artifact), "source.json")


def _direct(path, kind):
    mode = path.lstat()
    require(kind(mode.st_mode) and not (getattr(mode, "st_file_attributes", 0)
                                        & stat.FILE_ATTRIBUTE_REPARSE_POINT),
            "invalid_server_build_path")


def _stage(source, target):
    """Copy only regular inputs. No checkout metadata, links or device nodes."""
    target.mkdir()
    for child in source.iterdir():
        if child.name == ".git":
            continue
        dest = target / child.name
        if child.is_dir():
            _direct(child, stat.S_ISDIR)
            _stage(child, dest)
        else:
            _direct(child, stat.S_ISREG)
            require(child.stat().st_nlink == 1, "invalid_server_build_path")
            shutil.copyfile(child, dest)


def _system():
    # Do not pass through site configuration, credentials, toolchain overrides,
    # proxy variables, client configuration or host home directories.
    if os.name == "nt":
        return {"SystemRoot": os.environ["SystemRoot"]}
    return {}


def _invoke(argv, work, env, timeout=1800):
    return subprocess.run(argv, cwd=work, env=env, check=True, timeout=timeout,
                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _go(commit, output, artifact):
    return ["build", "-mod=readonly", "-buildvcs=false", "-trimpath", "-ldflags",
            f"-s -w -X main.buildCommit={commit} -X main.coreCommit={CORE}", "-o", output, "./cmd/" + artifact]


def _go_env(cache):
    return dict(GOOS="linux", GOARCH="amd64", CGO_ENABLED="0", GOWORK="off", GOENV="off",
                GOPROXY="off", GOVCS="*:off", GOTOOLCHAIN="local", GOCACHE=cache)


def _local_go(work, commit, executable, artifact):
    go = Path(executable)
    cache = Path(os.environ.get("LOOM_GO_MODULE_CACHE", ""))
    require(go.is_absolute() and go.is_file() and go.name.lower() in ("go", "go.exe")
            and cache.is_absolute() and cache.is_dir(), "server_build_go_unavailable")
    # A local replace directive must stay inside the pair of pinned trees.
    for name in ("server", "loom-core"):
        mod = (work / "src" / name / "go.mod").read_text(encoding="utf-8")
        redirects = [line.split() for line in mod.splitlines()
                     if line.strip().startswith("replace") or "=>" in line]
        require(redirects == ([["replace", "github.com/wyw-ai/loom-core", "=>", "../loom-core"]]
                              if name == "server" else []), "unexpected_server_dependency")
    tmp = work / "tmp"
    tmp.mkdir()
    env = dict(_system(), **_go_env(str(work / "cache")), PATH=str(go.parent), HOME=str(tmp),
               TMPDIR=str(tmp), TEMP=str(tmp), TMP=str(tmp), USERPROFILE=str(tmp),
               LOCALAPPDATA=str(tmp), APPDATA=str(tmp), GOMODCACHE=str(cache), GOPATH=str(work / "gopath"))
    binary = work / "out" / artifact
    _invoke([str(go), *_go(commit, str(binary), artifact)], work / "src/server", env)
    return binary


def _docker(work, slug, commit, artifact):
    key = "LOOM_OIS_BUILDER_IMAGE" if slug == OI else "LOOM_RA_BUILDER_IMAGE"
    image = os.environ.get(key, "")
    require(re.fullmatch(r"[a-z0-9][a-z0-9.:\-_/]{0,200}@sha256:[0-9a-f]{64}", image),
            "server_build_image_required")
    docker = shutil.which("docker")
    require(docker and Path(docker).is_absolute(), "server_build_docker_unavailable")
    require("," not in str(work), "invalid_server_build_path")
    out = work / "out"
    uid = os.getuid() if os.name == "posix" else 65534
    if uid == 0:
        uid = 65534
        os.chown(out, uid, -1)
        # An operator umask of 077 otherwise hides the read-only source mount
        # from the unprivileged container. Its host parent remains private.
        work.chmod(0o700)
        inputs = work / "src"
        inputs.chmod(0o755)
        for item in inputs.rglob("*"):
            item.chmod(0o755 if item.is_dir() else 0o644)
    if slug == OI:
        tool, args = "go", _go(commit, "/out/" + artifact, artifact)
        variables = _go_env("/out/cache")
        binary = out / artifact
    else:
        tool = "cargo"
        args = ["build", "--offline", "--locked", "--release", "--target", MUSL,
                "--bin", "loom-harness", "--target-dir", "/out/target"]
        variables = dict(LOOM_BUILD_COMMIT=commit, LOOM_CORE_COMMIT=CORE,
                         CARGO_PROFILE_RELEASE_STRIP="symbols", CARGO_NET_OFFLINE="true",
                         RUSTUP_TOOLCHAIN="1.96.1", CARGO_BUILD_JOBS="2")
        binary = out / "target" / MUSL / "release/loom-harness"
    config = work / "docker-cli"
    config.mkdir()
    cid = work / "container.id"
    command = [docker, "--config", str(config)]
    argv = [*command, "run", "--rm", "--cidfile", str(cid), "--pull=never",
            "--network=none", "--read-only", "--user", f"{uid}:{uid}", "--cap-drop=ALL",
            "--security-opt=no-new-privileges", "--pids-limit=512", "--memory=8g", "--cpus=4",
            "--tmpfs", "/tmp:rw,nosuid,nodev,size=1g", "--workdir", "/src/server",
            "--mount", f"type=bind,src={work / 'src'},dst=/src,readonly",
            "--mount", f"type=bind,src={out},dst=/out", "--entrypoint", tool]
    for k, v in variables.items():
        argv.extend(["--env", f"{k}={v}"])
    env = dict(_system(), HOME=str(config), USERPROFILE=str(config))
    try:
        _invoke([*argv, image, *args], work, env)
    except subprocess.TimeoutExpired:
        # A killed Docker CLI may leave its container running.
        if cid.is_file() and re.fullmatch("[a-f0-9]{64}", owner := cid.read_text("ascii").strip()):
            _invoke([*command, "rm", "--force", owner], work, env, timeout=30)
        raise
    return binary


def build(root, slug, commit, core, work, *, artifact):
    """Return a Linux/amd64 ELF with source and core commit metadata."""
    require((slug, artifact) in RELEASE_MANIFESTS and isinstance(commit, str)
            and re.fullmatch("[0-9a-f]{40}", commit),
            "unsupported_server_recipe")
    try:
        root, core, work = (Path(p).absolute() for p in (root, core, work))
        for p in (root, core, work):
            _direct(p, stat.S_ISDIR)
            require(p.resolve() == p, "invalid_server_build_path")
        require(not any(work.iterdir()) and not work.is_relative_to(root) and not work.is_relative_to(core)
                and not core.is_relative_to(root) and not root.is_relative_to(core), "invalid_server_build_path")
        (work / "src").mkdir()
        (work / "out").mkdir()
        _stage(root, work / "src/server")
        _stage(core, work / "src/loom-core")
        go = os.environ.get("LOOM_TRUSTED_OIS_GO")
        binary = (_local_go(work, commit, go, artifact) if slug == OI and go
                  else _docker(work, slug, commit, artifact))
        require(binary.resolve() == binary, "invalid_server_build_path")
        _direct(binary, stat.S_ISREG)
        require(64 <= binary.stat().st_size <= MAX_BINARY, "invalid_server_binary")
        data = binary.read_bytes()
        require(data.startswith(b"\x7fELF\x02\x01") and data[18:20] == b"\x3e\x00"
                and commit.encode() in data and CORE.encode() in data, "invalid_server_binary")
        if slug == OI:
            require(f"path\tgithub.com/wyw-ai/loom-oi/cmd/{artifact}\n".encode() in data,
                    "invalid_server_binary")
        return data
    except subprocess.TimeoutExpired:
        raise Refusal("server_build_timeout") from None
    except (subprocess.CalledProcessError, OSError, ValueError, RecursionError):
        raise Refusal("server_build_failed") from None
