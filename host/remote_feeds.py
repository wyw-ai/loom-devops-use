"""Read only site-approved public Releases and pinned image revisions."""
from contextlib import closing
import hashlib
from http.client import HTTPException, HTTPSConnection
from pathlib import Path
import re
from time import monotonic
from urllib.parse import quote, urlsplit

from providers.github import canonical
from providers.server_recipes import release_manifest
from sdk.contract import Refusal, digest, fields, label, loads, require
from sdk.manifest import manifest, snapshot


API = "api.github.com"
CDN = "release-assets.githubusercontent.com"
MAX_ASSET = 128 << 20


def _request(path, limit, deadline, *, asset_repo=None):
    """Construct API requests locally. Never pass credentials or ambient proxies."""
    host = API
    accept = "application/octet-stream" if asset_repo else "application/vnd.github+json"
    for _ in range(2):
        remaining = deadline - monotonic()
        require(remaining > 0, "github_timeout")
        with closing(HTTPSConnection(host, timeout=min(remaining, 7))) as conn:
            conn.request("GET", path, headers={"User-Agent": "Loom-DevOps", "Accept": accept})
            with conn.getresponse() as response:
                if response.status in (302, 307) and host == API and asset_repo:
                    # GitHub asset links carry a temporary query string. Keep it
                    # on the owning repository's CDN path and out of all receipts.
                    location = response.getheader("Location", "")
                    require(location.isascii() and all(32 < ord(c) < 127 for c in location),
                            "wrong_artifact")
                    dest = urlsplit(location)
                    require(dest.scheme == "https" and dest.netloc == CDN and not dest.fragment
                            and re.fullmatch(r"/github-production-release-asset/" + str(asset_repo)
                                             + r"/[0-9a-fA-F-]{36}", dest.path),
                            "wrong_artifact")
                    host = CDN
                    path = dest.path + ("?" + dest.query if dest.query else "")
                    continue
                require(response.status == 200, "github_unavailable")
                declared = response.length
                require(declared is None or 0 <= declared <= limit, "invalid_artifact")
                buf = bytearray()
                while block := response.read1(min(65536, limit + 1 - len(buf))):
                    require(monotonic() < deadline, "github_timeout")
                    buf.extend(block)
                    require(len(buf) <= limit, "invalid_artifact")
                require(declared is None or len(buf) == declared, "invalid_artifact")
                return bytes(buf)
    raise Refusal("github_unavailable")


def _release(cfg):
    repo = canonical(cfg["repository"])
    branch = cfg["ref"]
    name = label(cfg["artifact"])
    require(repo == cfg["repository"] and name not in ("source.json", "SHA256SUMS")
            and isinstance(branch, str) and 0 < len(branch) <= 255
            and all(re.fullmatch("[a-zA-Z0-9_][a-zA-Z0-9._-]*", s)
                    and not s.endswith((".", ".lock")) and ".." not in s for s in branch.split("/")),
            "wrong_artifact")
    slug = repo.removeprefix("https://github.com/")
    base = "/repos/" + slug
    deadline = monotonic() + 13

    def api(suffix):
        return loads(_request(base + suffix, 2 << 20, deadline))

    info = api("")
    rid = info["id"]
    require(type(rid) is int and rid > 0 and info["private"] is False and info["full_name"] == slug,
            "wrong_artifact")
    branch_info = api("/branches/" + quote(branch, safe=""))
    commit = branch_info["commit"]["sha"]
    require(branch_info["name"] == branch and re.fullmatch("[a-f0-9]{40}", commit)
            and cfg.get("pin", commit) == commit, "github_revision_changed")
    tag = "loom-ci-" + commit
    release = api("/releases/tags/" + tag)
    require(release["draft"] is False and release["prerelease"] is False
            and release["tag_name"] == tag and release["target_commitish"] == commit,
            "wrong_artifact")

    def fetch(filename, limit, expected=None):
        matches = [row for row in release["assets"] if row["name"] == filename]
        require(len(matches) == 1, "missing_delivery")
        row = matches[0]
        asset = row["id"]
        size = row["size"]
        require(type(asset) is int and asset > 0 and type(size) is int and 0 < size <= limit
                and row["state"] == "uploaded" and row["browser_download_url"] ==
                f"{repo}/releases/download/{tag}/{filename}", "wrong_artifact")
        if expected:
            require(expected["size"] == size and row["digest"] == "sha256:" + expected["sha256"],
                    "bad_delivery")
        data = _request(f"{base}/releases/assets/{asset}", size, deadline, asset_repo=rid)
        require(len(data) == size and "sha256:" + hashlib.sha256(data).hexdigest() == row["digest"],
                "bad_delivery")
        return data

    item = loads(fetch(release_manifest(slug, name), 8192))
    fields(item, "schema repository commit artifact platform sha256 size dependencies")
    require(type(item["schema"]) is int and item["schema"] == 1 and item["commit"] == commit
            and item["repository"] == repo and item["artifact"] == name
            and item["platform"] == "linux/amd64" and type(item["size"]) is int
            and re.fullmatch("[0-9a-f]{64}", item["sha256"])
            and type(item["dependencies"]) is dict and len(item["dependencies"]) <= 20
            and all(re.fullmatch("[a-zA-Z0-9_.-]{1,64}", k) and re.fullmatch("[0-9a-f]{40}", v)
                    for k, v in item["dependencies"].items()), "bad_delivery")
    return item, fetch(name, MAX_ASSET, item)


def artifact(config):
    try:
        return _release(config)
    except (OSError, HTTPException):
        raise Refusal("github_unavailable") from None
    except (KeyError, ValueError, TypeError, AttributeError):
        raise Refusal("bad_delivery") from None


def image(config, src, pins):
    """Select an already approved snapshot. Runtime still verifies the local image ID."""
    revision = label(config["ref"])
    record = src["revisions"].get(revision)
    require(record and revision not in src.get("retired", ()), "unknown_revision")
    root = Path(record["path"])
    require(root.is_absolute() and root.resolve() == root
            and snapshot(root) == record["digest"], "source_changed")
    doc = manifest(root, config.get("manifest", "deploy/deployment.yaml"), src["project"])["document"]
    require(len(doc["artifacts"]) == 1, "wrong_artifact")
    spec = next(iter(doc["artifacts"].values()))
    name, tag = config["location"], spec.get("version")
    require(spec["kind"] == "image" and spec["source"] in ("registry", "offline")
            and spec["image"] == name and re.fullmatch(r"[a-z0-9][a-z0-9._-]*(?::[0-9]{1,5})?"
                                                      r"(?:/[a-z0-9][a-z0-9._-]*)*", name)
            and re.fullmatch("[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}", tag), "wrong_artifact")
    image_name = f"{name}:{tag}"
    pin = pins.get(image_name)
    require(isinstance(pin, str) and re.fullmatch("sha256:[a-f0-9]{64}", pin), "unpinned_image")
    reference = record.get("image_ref")
    if reference:
        require(name == src.get("official") and name in ("postgres", "redis")
                and re.fullmatch(name + r"@sha256:[a-f0-9]{64}", reference), "bad_image")
    proof = dict(kind="image", label=config.get("label", image_name), location=name, ref=revision,
                 artifact=reference or image_name, sha256=pin.removeprefix("sha256:"), verified=True)
    desc = dict(path=str(root), digest=record["digest"], origin=proof)
    if reference:
        desc["image_ref"] = reference
    version = "img-" + digest([record["digest"], proof])[:24]
    return version, desc
