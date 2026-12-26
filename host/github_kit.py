"""Fetch and check the official bootstrap kit without forwarding a GitHub account."""
import argparse
import io
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

from host.github_source import DEVOPS, _checksum
from providers import github, github_access
from sdk.contract import Refusal, label, loads, require

HOST = "devops-host-linux-amd64.zip"
BUNDLE = "loom-devops-base.zip"
LIMITS = {"bootstrap.json": 16384, BUNDLE: 8 << 20, HOST: 64 << 20}


def _verify(files, commit):
    try:
        sums = files["bootstrap-SHA256SUMS"].decode("ascii").splitlines()
        require(len(sums) == len(LIMITS) and
                set(sums) == {f"{_checksum(files[key])}  {key}" for key in LIMITS}, "bad_delivery")
        catalog = loads(files["bootstrap.json"])
        bundle, = catalog["packages"]
        url = f"https://github.com/{DEVOPS}/releases/download/loom-ci-{commit}/{BUNDLE}"
        require(catalog["version"] == 1 and catalog["publisher"] == "wyw-ai"
                and bundle["kind"] == "bundle" and bundle["name"] == "loom-devops-base"
                and bundle["url"] == url and bundle["sha256"] == _checksum(files[BUNDLE])
                and bundle["size_bytes"] == len(files[BUNDLE])
                and bundle["platform"] == "linux" and bundle["arch"] == "amd64", "wrong_release")
        with ZipFile(io.BytesIO(files[HOST])) as z:
            require(len(z.namelist()) == len(set(z.namelist())) <= 512
                    and sum(e.file_size for e in z.infolist()) <= 320 << 20
                    and z.getinfo("host-release.json").file_size <= 8192
                    and z.getinfo("dist/source.json").file_size <= 8192, "invalid_host_archive")
            for name in z.namelist():
                require(re.fullmatch("[A-Za-z0-9_./-]+", name) and
                        all(p not in ("", ".", "..") for p in name.split("/")), "invalid_host_archive")
            host = loads(z.read("host-release.json"))
            proof = loads(z.read("dist/source.json"))
            require(host["commit"] == proof["commit"] == commit and host["version"] == bundle["version"]
                    and host["bundle_sha256"] == bundle["sha256"]
                    and proof["repository"] == "https://github.com/" + DEVOPS
                    and proof["schema"] == 1 and proof["artifact"] == "manager.zip"
                    and proof["platform"] == "linux/amd64" and proof["size"] == z.getinfo("dist/manager.zip").file_size
                    and proof["sha256"] == host["manager_sha256"] == _checksum(z.read("dist/manager.zip"))
                    and host["bus_sha256"] == _checksum(z.read("bridge/offline/loom-devops-bus")),
                    "wrong_release")
            return label(host["version"])
    except (KeyError, TypeError, ValueError, BadZipFile, NotImplementedError, RuntimeError, RecursionError):
        raise Refusal("bad_delivery") from None


def stage(directory, *, actor=None, service=None, pin=None):
    require(bool(actor) != bool(service), "invalid_identity")
    bound = github_access.binding(label(actor or service), service=bool(service))
    status = github_access.metadata(bound, "status", {}) if bound else {}
    if service:
        require(status.get("mode") == "installation", "github_service_authorization_required")
    else:
        require(status.get("authenticated") and status.get("mode") != "installation", "github_login_required")
    destination = Path(directory).absolute()
    require(destination.parent.resolve() == destination.parent and destination.parent.is_dir()
            and not destination.exists() and not destination.is_symlink(), "github_destination_not_empty")
    info = github_access.metadata(bound, "resolve", dict(repository=DEVOPS, ref="main"))
    commit = github._commit(info.get("commit"))
    require(pin is None or pin == commit, "github_revision_changed")
    files = {}
    for key, cap in {"bootstrap-SHA256SUMS": 4096, **LIMITS}.items():
        files[key] = github_access.invoke(bound, "release_asset",
                                          dict(repository=DEVOPS, commit=commit, artifact=key), limit=cap)[0]
    version = _verify(files, commit)
    with TemporaryDirectory(dir=destination.parent) as temp:
        root = Path(temp) / "kit"
        root.mkdir(mode=0o700)
        for key, data in files.items():
            (root / key).write_bytes(data)
        require(not destination.exists() and not destination.is_symlink(), "github_destination_not_empty")
        root.rename(destination)
    return dict(repository=DEVOPS, commit=commit, version=version, host_sha256=_checksum(files[HOST]),
                bundle_sha256=_checksum(files[BUNDLE]), installed=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    who = parser.add_mutually_exclusive_group(required=True)
    who.add_argument("--actor")
    who.add_argument("--service")
    parser.add_argument("--commit")
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(stage(args.out, actor=args.actor, service=args.service, pin=args.commit)))
    except Refusal as exc:
        parser.error(exc.code)
