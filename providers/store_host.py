"""Local trusted adapter for App Center node toolkits. Standalone, standard library only.

Run with python -I -B store_host.py /absolute/path/to/node.json on the target.
Only the administrator's local profile may name probe and installer programs.
The request contains capability IDs, not command-line parameters.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


def _argv(value):
    if not (isinstance(value, list) and value and all(isinstance(x, str) and x for x in value)
            and Path(value[0]).is_absolute() and Path(value[0]).suffix.lower() not in (".bat", ".cmd")):
        raise ValueError("expected_absolute_program")
    return value


def _command(args, timeout, key=None):
    env = dict(os.environ)
    if key:
        env["LOOM_INSTALL_ID"] = key
    return subprocess.run(
        args, env=env, timeout=timeout, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ).returncode


def _builtin(name):
    # Check the container runtime, not just a Docker CLI on PATH.
    if name == "python":
        return [sys.executable, "-I", "-c", "import sys; sys.exit(sys.version_info < (3, 10))"]
    if name == "msvc" and os.name == "nt":
        if shutil.which("cl.exe"):
            return [shutil.which("cl.exe"), "/?"]
        folder = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        locator = folder / "Microsoft Visual Studio" / "Installer" / "vswhere.exe"
        if locator.is_file():
            result = subprocess.run(
                [locator, "-latest", "-products", "*", "-requires",
                 "Microsoft.VisualStudio.Component.VC.Tools.x86.x64",
                 "-find", r"VC\Tools\MSVC\**\bin\Hostx64\x64\cl.exe"],
                timeout=12, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            paths = os.fsdecode(result.stdout).splitlines()
            if result.returncode == 0 and paths and Path(paths[0]).is_file():
                return [paths[0], "/?"]
        return []
    programs = {
        "git": ["git", "--version"],
        "docker": ["docker", "info"],
        "compose": ["docker", "compose", "version"],
        "node": ["node", "--version"],
        "rust": ["rustc", "--version"],
        "dotnet": ["dotnet", "--version"],
    }
    if name in programs:
        exe, *args = programs[name]
        found = shutil.which(exe)
        return [found, *args] if found else []


def _check(cap, item):
    probe = _argv(item["check"]) if "check" in item else _builtin(cap)
    if probe is None:
        return dict(state="blocked", code="store_probe_required")
    if probe:
        rc = _command(_argv(probe), 15)
        if rc == 0:
            return dict(state="ready")
        # A failed custom probe must positively signal absence (exit 1).
        # Do not install on transient failure or an inaccessible Docker engine.
        if rc != 1 or (cap == "docker" and "check" not in item):
            return dict(state="blocked", code="store_probe_failed")
    if "install" in item:
        _argv(item["install"])
        return dict(state="missing")
    return dict(state="blocked", code="store_installer_required")


def _install(home, key, cap, item):
    # A caller that lost the receipt can always recheck, never replay an ambiguous install.
    journal = home / ".loom-store-operations"
    journal.mkdir(mode=0o700, exist_ok=True)
    path = journal / key
    try:
        with path.open("x", encoding="ascii") as fp:
            fp.write("started")
            fp.flush()
            os.fsync(fp.fileno())
    except FileExistsError:
        if path.read_text(encoding="ascii") == "failed":
            return dict(state="failed", code="store_installer_failed")
        return dict(state="unknown", code="outcome_unknown")
    try:
        rc = _command(_argv(item["install"]), min(7200, int(item.get("timeout", 540))), key)
        if rc == 0 and _check(cap, item)["state"] == "ready":
            path.write_text("verified", encoding="ascii")
            return dict(state="ready")
        path.write_text("failed", encoding="ascii")
        return dict(state="failed", code="store_installer_failed" if rc else "store_verification_failed")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return dict(state="unknown", code="outcome_unknown")


def run(path, request):
    raw = path.read_bytes()
    profile = json.loads(raw.decode("utf-8-sig"))
    platform = {"win32": "windows", "darwin": "macos"}.get(sys.platform, sys.platform)
    policy = hashlib.sha256(Path(__file__).read_bytes() + raw).hexdigest()
    if profile.get("version") != 1 or profile.get("platform") != platform:
        raise ValueError("invalid_profile")
    install = request["action"] == "install"
    caps = request["capabilities"]
    if not isinstance(caps, list) or not 1 <= len(caps) <= 128:
        raise ValueError("invalid_capabilities")
    if install:
        key = request["request_id"]
        if len(caps) != 1 or not re.fullmatch("[a-f0-9]{64}", key):
            raise ValueError("invalid_request")
        if request.get("policy") != policy:
            return dict(platform=platform, policy=policy, capabilities={})
    elif request["action"] != "inspect":
        raise ValueError("invalid_action")
    out = {}
    for cap in caps:
        item = profile["capabilities"].get(cap)
        if not isinstance(item, dict):
            out[cap] = dict(state="blocked", code="store_capability_denied")
            continue
        try:
            result = _check(cap, item)
            if install and result["state"] == "missing":
                result = _install(path.parent, key, cap, item)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            result = dict(state="blocked", code="store_probe_failed")
        out[cap] = result
    return dict(platform=platform, policy=policy, capabilities=out)


if __name__ == "__main__":
    try:
        print(json.dumps(run(Path(sys.argv[1]), json.load(sys.stdin))))
    except (IndexError, KeyError, ValueError, OSError, TypeError):
        sys.exit(2)
