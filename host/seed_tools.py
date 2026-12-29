"""Fetch public runtime executables at build time. No caller-controlled URLs or credentials."""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
import os
from pathlib import Path
import platform
import re
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request

from providers.github import canonical
from sdk.contract import fields, Refusal, require
from sdk.manifest import sha


def validate(runtime):
    fields(runtime, "repository tag assets")
    canonical(runtime["repository"])
    assets = runtime["assets"]
    require(isinstance(assets, dict) and 0 < len(assets) <= 16, "invalid_runtime")
    for target, desc in assets.items():
        fields(desc, "name sha256")
        require(re.fullmatch("[a-z0-9_-]{1,60}", target)
                and all(isinstance(val, str) and re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.+-]{0,160}", val)
                        for val in (runtime["tag"], desc["name"]))
                and isinstance(desc["sha256"], str) and re.fullmatch("[a-f0-9]{64}", desc["sha256"]),
                "invalid_runtime")


def asset(runtime):
    machine = platform.machine().lower()
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(machine, machine)
    key = f"{platform.system().lower()}-{arch}"
    require(key in runtime["assets"], "runtime_platform_unavailable")
    return runtime["assets"][key]


class ReleaseRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        url = urlsplit(newurl)
        require(url.scheme == "https" and url.netloc in {
            "github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"
        }, "runtime_download_failed")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


LIMIT = 512 * 1024 * 1024
CHUNK = 16 * 1024 * 1024


def download(url, dest):
    """Bound the whole transfer, retry transient reads, and verify each partial response."""
    deadline = time.monotonic() + 555

    def part(offset, size=None):
        last = min(offset + CHUNK, size or LIMIT) - 1
        request = Request(url, headers={"Range": f"bytes={offset}-{last}", "Accept-Encoding": "identity"})
        for attempt in range(3):
            require(time.monotonic() < deadline, "runtime_download_failed")
            try:
                with build_opener(ReleaseRedirect).open(request, timeout=40) as res:
                    partial = getattr(res, "status", 200) == 206
                    require(partial or offset == 0, "runtime_download_failed")
                    if partial:
                        total = res.headers.get("Content-Range", "").split("/")[-1]
                        require(total.isdecimal() and len(total) < 12 and 0 < int(total) <= LIMIT,
                                "runtime_download_failed")
                        length = int(total)
                        require((size is None or length == size) and
                                res.headers["Content-Range"] == f"bytes {offset}-{min(last,length-1)}/{length}",
                                "runtime_download_failed")
                    else:
                        length = None
                    with dest.open("r+b") as stream:
                        stream.seek(offset)
                        while block := res.read(256 * 1024):
                            require(stream.tell() + len(block) <= (last + 1 if partial else LIMIT)
                                    and time.monotonic() < deadline, "runtime_download_failed")
                            stream.write(block)
                        if partial and stream.tell() != min(last + 1, length):
                            raise OSError("incomplete range")
                    return length
            except (HTTPException, OSError):
                if attempt == 2:
                    raise Refusal("runtime_download_failed") from None
                time.sleep(1 + attempt)

    dest.touch(mode=0o600)
    total = part(0)
    if total and total > CHUNK:
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda offset: part(offset, total), range(CHUNK, total, CHUNK)))


def resolve(root, runtime):
    validate(runtime)
    desc = asset(runtime)
    cache = Path(root) / "tools"
    cache.mkdir(mode=0o700, exist_ok=True)
    path = cache / desc["sha256"]
    require(path.resolve() == path, "invalid_path")
    if not path.exists():
        url = f"{canonical(runtime['repository'])}/releases/download/{runtime['tag']}/{desc['name']}"
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            dest = Path(tmp) / "tool"
            download(url, dest)
            require(sha(dest) == desc["sha256"], "runtime_digest_mismatch")
            dest.chmod(0o500)
            dest.replace(path)
    require(path.is_file() and os.access(path, os.X_OK) and sha(path) == desc["sha256"],
            "runtime_digest_mismatch")
    return path
