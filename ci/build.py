"""Build an immutable Linux server package in a fresh directory. No deployment credentials."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "https://github.com/wyw-ai/loom-devops-use"
TEMPLATES = {
    "entry": ("image/Dockerfile", "image/default.conf"),
    "probe": ("site/Dockerfile", "site/default.conf", "site/index.html"),
}


def clean_commit(path):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=path, text=True).strip()

    if Path(git("rev-parse", "--show-toplevel")).resolve() != path or git("status", "--porcelain"):
        raise SystemExit(f"Expected a clean checkout in {path}")
    return git("rev-parse", "HEAD")


def build(staging, target):
    if target == "manager":
        subprocess.run([sys.executable, "-B", "release.py", staging / "bundle"], check=True, cwd=ROOT)
        return staging / "bundle" / "manager.zip"
    # Only the Docker build context belongs to CI. Deployment policy, host
    # mounts, domains and routes are part of the site's approved template.
    files = TEMPLATES[target]
    binary = staging / f"{target}-server.zip"
    with ZipFile(binary, "x") as archive:
        for name in files:
            source = ROOT / "services" / target / name
            if source.resolve() != source or not source.is_file():
                raise ValueError(f"Invalid template input {name}")
            info = ZipInfo(name)
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, source.read_text(encoding="utf-8").encode("utf-8"))
    return binary


def main(out, target="manager"):
    commit = clean_commit(ROOT)
    if os.environ.get("GITHUB_SHA", commit) != commit:
        raise SystemExit("Source commit differs from the triggering revision")
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent) as temporary:
        binary = build(Path(temporary), target)
        if clean_commit(ROOT) != commit:
            raise SystemExit("Source changed during the build")
        data = binary.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        source = dict(schema=1, repository=REPOSITORY, commit=commit, artifact=binary.name,
                      sha256=digest, size=len(data), platform="linux/amd64",
                      dependencies={})
        out.mkdir()
        binary.replace(out / binary.name)
        (out / "SHA256SUMS").write_bytes(f"{digest}  {binary.name}\n".encode("ascii"))
        (out / "source.json").write_bytes((json.dumps(source, sort_keys=True) + "\n").encode())
        print(json.dumps(source))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--target", choices=("manager", *TEMPLATES), default="manager")
    args = parser.parse_args()
    main(args.out.resolve(), args.target)
