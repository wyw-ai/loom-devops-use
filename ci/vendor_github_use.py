"""Refresh github-use from a reviewed Git commit, without reading workspace files."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess


DEST = Path(__file__).resolve().parents[1] / "vendor/github_use"
REPOSITORY = "https://github.com/wyw-ai/loom-oi-apps"
SOURCE = "apps/github-use"
FILES = ("broker.py", "github_read.py", "managed.py", "register.py", "web_app.py", "web_manifest.py")


def snapshot(repo, commit):
    def git(*args):
        return subprocess.check_output(["git", "--no-replace-objects", "-C", repo, *args])

    if not re.fullmatch("[0-9a-f]{40}", commit) or git("cat-file", "-t", commit).strip() != b"commit":
        raise ValueError("Expected a full loom-oi-apps commit ID")
    files = {}
    for name in FILES:
        body = git("cat-file", "blob", f"{commit}:{SOURCE}/{name}").replace(b"\r\n", b"\n")
        compile(body, name, "exec")
        files[name] = body
    origin = dict(repository=REPOSITORY, path=SOURCE, commit=commit, license="NOASSERTION",
                  sha256={name: hashlib.sha256(data).hexdigest() for name, data in files.items()})
    files["ORIGIN.json"] = (json.dumps(origin, indent=2, sort_keys=True) + "\n").encode()
    return files


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path, help="local clone of " + REPOSITORY)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--commit", help="export this full Git commit ID")
    mode.add_argument("--check", action="store_true", help="verify the checked-in snapshot against its pin")
    args = parser.parse_args()
    commit = json.loads((DEST / "ORIGIN.json").read_bytes())["commit"] if args.check else args.commit
    files = snapshot(args.repo, commit)
    if not args.check:
        DEST.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        path = DEST / name
        if path.resolve() != path:
            raise ValueError(f"Unexpected path: {path}")
        if args.check:
            if path.read_bytes().replace(b"\r\n", b"\n") != data:
                raise SystemExit(f"Changed snapshot file: {name}")
        else:
            path.write_bytes(data)


if __name__ == "__main__":
    main()
