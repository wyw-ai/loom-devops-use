"""Validate the offline release catalog against a reviewed loom-app-center commit."""
import argparse
import hashlib
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from manager.store_sources import BUNDLED, OFFICIAL, read
from sdk.contract import Refusal


def sync(repository, commit, write):
    def git(*args):
        return subprocess.check_output(["git", "-C", repository, *args], timeout=20)

    if not re.fullmatch("[0-9a-f]{40}", commit):
        raise ValueError("Use the complete reviewed commit ID")
    origin = git("remote", "get-url", "origin").decode().strip().removesuffix(".git")
    if origin.lower() not in (OFFICIAL.lower(), OFFICIAL.replace("https://github.com/", "git@github.com:").lower()):
        raise ValueError("Expected wyw-ai/loom-app-center")
    obj = commit + ":catalog.json"
    if int(git("cat-file", "-s", obj)) > 1024 * 1024:
        raise ValueError("Catalog exceeds 1 MiB")
    raw = git("cat-file", "blob", obj)
    with tempfile.TemporaryDirectory(dir=BUNDLED.parent) as temp:
        candidate = Path(temp) / "catalog.json"
        candidate.write_bytes(raw)
        catalog = read(candidate, OFFICIAL)
        if write:
            candidate.replace(BUNDLED)
        elif BUNDLED.read_bytes() != raw:
            raise ValueError("Catalog changed. Check the diff before updating with --write")
    print(commit, len(catalog["items"]), hashlib.sha256(raw).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    parser.add_argument("commit")
    parser.add_argument("--write", action="store_true", help="Replace the snapshot with the validated catalog")
    options = parser.parse_args()
    try:
        sync(options.repository, options.commit, options.write)
    except (ValueError, Refusal, OSError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
