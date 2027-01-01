"""Build a device bundle and a separate, pinned Linux host distribution."""
import argparse
import hashlib
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]


def encoded(data):
    return (json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_zip(target, files):
    with ZipFile(target, "x") as z:
        for name, body in sorted(files.items()):
            info = ZipInfo(name)
            info.create_system = 3
            info.external_attr = (0o100755 if name.endswith("/loom-devops-bus") else 0o100644) << 16
            info.compress_type = ZIP_DEFLATED
            z.writestr(info, body)


def bundle(out, version, location, platform="linux", publisher="wyw-ai"):
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("numeric version required")
    code = "loom-devops"
    spec = json.loads((ROOT/"app/app.yaml").read_bytes())
    spec["app"]["version"] = version
    if platform == "windows":
        spec["runtime"]["command"][0] = "python"
    path = out / "loom-devops-base.zip"
    definition = dict(version=1, bundle=dict(code="loom-devops-base", version=version),
                      packages=[dict(path="apps/loom-devops/app.yaml")],
                      instances=[dict(id=code, package=code, autostart=True, config={})])
    write_zip(path, {"bundle.yaml": encoded(definition), "apps/loom-devops/app.yaml": encoded(spec),
                     "apps/loom-devops/worker.py": (ROOT/"app/worker.py").read_bytes().replace(b"\r\n", b"\n")})
    entry = dict(kind="bundle", name="loom-devops-base", version=version, entry_app=code,
                 platform=platform, arch="amd64", url=location or str(path.resolve()), sha256=sha(path),
                 size_bytes=path.stat().st_size,
                 capabilities=["devops.lifecycle","application.deployment","发布","部署","接管","升级"])
    (out/"bootstrap.json").write_bytes(encoded(dict(version=1,publisher=publisher,packages=[entry])))
    return path


def distribution(out, version, commit, bus, manager):
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("expected full commit")
    release = json.loads((manager / "source.json").read_bytes())
    if (release.get("schema") != 1 or release.get("repository") != "https://github.com/wyw-ai/loom-devops-use"
            or release.get("size") != (manager/"manager.zip").stat().st_size
            or (manager/"SHA256SUMS").read_bytes() != (release["sha256"] + "  manager.zip\n").encode("ascii")
            or release["commit"] != commit or release["sha256"] != sha(manager/"manager.zip")
            or release["artifact"] != "manager.zip" or release["platform"] != "linux/amd64"):
        raise ValueError("mismatched manager")
    with TemporaryDirectory(dir=out) as tmp:
        import release as builder
        result = builder.build(Path(tmp)/"verify")
        if result["manager.zip"] != release["sha256"]:
            raise ValueError("manager does not correspond to this host")
    url = f"https://github.com/wyw-ai/loom-devops-use/releases/download/loom-ci-{commit}/loom-devops-base.zip"
    device = bundle(out, version, url)
    payload = {f"dist/{key}": (manager/key).read_bytes() for key in ("manager.zip", "source.json", "SHA256SUMS")}
    # Use the same allowlist as the independent release, never archive a checkout.
    with ZipFile(manager/"manager.zip") as z:
        payload.update({key:z.read(key) for key in z.namelist()})
    payload["bridge/offline/loom-devops-bus"] = bus.read_bytes()
    bridge = payload["bridge/offline/loom-devops-bus"]
    if len(bridge) < 64 or bridge[:6] != b"\x7fELF\x02\x01" or bridge[18:20] != b"\x3e\x00":
        raise ValueError("expected Linux event bridge")
    payload["host/wheels/.keep"] = b""
    files = ["Dockerfile.cluster", ".dockerignore", "compose.cluster.yaml", "release.py",
             "sdk/generate.py", "catalog/build.py", "catalog/worker_profiles.py", "docs/self-host.md",
             "docs/update-sources.md", "docs/host-management.md"]
    files.extend(p.relative_to(ROOT).as_posix() for p in (ROOT/"host").glob("*.py"))
    for key in files:
        path = ROOT / key
        if path.resolve() != path:
            raise ValueError("invalid host input")
        payload[key] = path.read_bytes().replace(b"\r\n", b"\n")
    # Local OIC enrollment and installation via the base Bundle must publish
    # the same versioned manifest and worker, even when no Registry exists.
    with ZipFile(device) as z:
        for name in ("app.yaml", "worker.py"):
            payload["app/" + name] = z.read("apps/loom-devops/" + name)
    payload["host-release.json"] = encoded(dict(commit=commit,version=version,
        bus_sha256=sha(bus),manager_sha256=release["sha256"],bundle_sha256=sha(out/"loom-devops-base.zip")))
    write_zip(out/"devops-host-linux-amd64.zip", payload)
    (out/"bootstrap-SHA256SUMS").write_bytes("".join(
        f"{sha(out / f)}  {f}\n" for f in ("bootstrap.json","loom-devops-base.zip","devops-host-linux-amd64.zip")
    ).encode("ascii"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--bus", type=Path, required=True)
    parser.add_argument("--manager", type=Path, required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    distribution(args.out, args.version, args.commit, args.bus, args.manager)
