"""Build an immutable Linux server package in a fresh directory. No deployment credentials."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "https://github.com/wyw-ai/loom-devops-use"
ARTIFACT = "manager.zip"


def clean_commit(path):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=path, text=True).strip()

    if Path(git("rev-parse", "--show-toplevel")).resolve() != path or git("status", "--porcelain"):
        raise SystemExit(f"Expected a clean checkout in {path}")
    return git("rev-parse", "HEAD")


def build(staging, commit):
    binary = staging / ARTIFACT
    subprocess.run([sys.executable, "-B", "release.py", staging / "bundle"], check=True, cwd=ROOT)
    shutil.copyfile(staging / "bundle" / ARTIFACT, binary)
    return binary


def main(out):
    commit = clean_commit(ROOT)
    if os.environ.get("GITHUB_SHA", commit) != commit:
        raise SystemExit("Source commit differs from the triggering revision")
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent) as temporary:
        binary = build(Path(temporary), commit)
        if clean_commit(ROOT) != commit:
            raise SystemExit("Source changed during the build")
        data = binary.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        source = dict(schema=1, repository=REPOSITORY, commit=commit, artifact=ARTIFACT,
                      sha256=digest, size=len(data), platform="linux/amd64",
                      dependencies={})
        out.mkdir()
        binary.replace(out / ARTIFACT)
        (out / "SHA256SUMS").write_bytes(f"{digest}  {ARTIFACT}\n".encode("ascii"))
        (out / "source.json").write_bytes((json.dumps(source, sort_keys=True) + "\n").encode())
        print(json.dumps(source))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", required=True, type=Path)
    main(parser.parse_args().out.resolve())
