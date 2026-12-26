"""Import approved build contexts and OIC packages without accepting site policy from CI."""
from io import BytesIO
from pathlib import Path
import re
import shutil
import stat
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED, ZIP_STORED

from sdk.contract import Refusal, compact, label, require
from sdk.manifest import inside, read_document, snapshot

MAX_BYTES = 256 << 20


def unpack(data, target, cfg):
    """Only regular files with canonical, unambiguous relative paths are admissible."""
    try:
        with ZipFile(BytesIO(data)) as archive:
            rows = archive.infolist()
            require(0 < len(rows) <= 4096 and sum(i.file_size for i in rows) <= MAX_BYTES,
                    "invalid_archive")
            seen = set()
            for row in rows:
                name = row.orig_filename
                parts = name.split("/")
                kind = stat.S_IFMT(row.external_attr >> 16)
                require(name == row.filename and len(name) <= 512 and
                        all(re.fullmatch(r"[\w.+@-]+", p, re.ASCII) and not p.endswith(".")
                            for p in parts) and name.casefold() not in seen and
                        kind in (0, stat.S_IFREG) and row.compress_type in (ZIP_DEFLATED, ZIP_STORED)
                        and not row.flag_bits & 1, "invalid_archive")
                seen.add(name.casefold())
                if cfg["layout"] == "tree":
                    require(parts[0] == cfg["context"] and len(parts) > 1, "unexpected_context")
                    parts = parts[1:]
                path = target.joinpath(*parts)
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(row) as src, path.open("xb") as out:
                    shutil.copyfileobj(src, out, length=1 << 20)
                require(path.stat().st_size == row.file_size, "invalid_archive")
                path.chmod(0o755 if row.external_attr >> 16 & 0o111 else 0o644)
    except (BadZipFile, FileExistsError, NotADirectoryError, IsADirectoryError):
        raise Refusal("invalid_archive") from None


def prepare(root, cfg, src, data):
    """Create a content-addressed snapshot. Keep the approved deployment manifest."""
    template = src["revisions"][cfg["template"]]
    base = Path(template["path"])
    require(base.is_absolute() and base.resolve() == base and snapshot(base) == template["digest"],
            "template_changed")
    app = cfg["layout"] == "oiapp"
    if app:
        # The local OIC user must be able to read the package, but not the private cluster state.
        root = Path(cfg["store"])
        require(root.is_absolute() and root.resolve() == root and root.is_dir() and
                not root.is_relative_to(base), "invalid_store")
    with TemporaryDirectory(dir=root) as temp:
        tree = Path(temp) / "source"
        shutil.copytree(base, tree, symlinks=True)
        require(snapshot(tree) == template["digest"] == snapshot(base), "template_changed")
        path = inside(tree, "deploy/deployment.yaml")
        spec = read_document(path)
        require(spec["project"] == src["project"], "wrong_manifest")
        if app:
            unit = label(cfg["unit"])
            item = spec["artifacts"][unit]
            require(spec["units"][unit] == {"provider": "oic", "artifact": unit} and
                    item["kind"] == "oiapp" and item["source"] == "offline" and
                    item["package"] == cfg["package"], "wrong_package")
            package = tree / "package"
            if package.exists():
                shutil.rmtree(package)
            package.mkdir()
            unpack(data, package, cfg)
            doc = read_document(inside(package, "app.yaml"))
            require(doc["app"]["code"] == item["package"], "wrong_package")
            if "exports" in cfg:
                require(sorted(doc["exports"]["actions"]) == sorted(cfg["exports"]),
                        "wrong_exports")
            item["version"] = snapshot(package)
            path.write_text(compact(spec) + "\n", encoding="utf-8")
            for directory in [tree, package, *package.rglob("*")]:
                if directory.is_dir():
                    directory.chmod(0o755)
        else:
            context = label(cfg["context"])
            require(any(v.get("kind") == "image" and v.get("source") == "project"
                        and v.get("build") == context for v in spec["artifacts"].values()),
                    "unexpected_context")
            folder = inside(path.parent, context)
            shutil.rmtree(folder)
            folder.mkdir()
            unpack(data, folder, cfg)
            require((folder / "Dockerfile").is_file(), "missing_dockerfile")
        fingerprint = snapshot(tree)
        dst = root / fingerprint
        if not dst.exists():
            tree.rename(dst)
        require(dst.resolve() == dst and snapshot(dst) == fingerprint, "source_changed")
        return dict(path=str(dst), digest=fingerprint)


def bind(site, key, cfg, record):
    """Commit the release allowlist in the same site revision as the candidate."""
    if cfg.get("layout") != "oiapp":
        return False
    root = Path(record["path"])
    unit = cfg["unit"]
    item = read_document(root / "deploy/deployment.yaml")["artifacts"][unit]
    pin = item["version"]
    require(snapshot(root / "package") == pin, "source_changed")
    found = changed = False
    for env in site["environments"].values():
        for slot in env.get("slots", {}).values():
            if slot.get("source") != key or slot.get("project") != site["sources"][key]["project"]:
                continue
            conf = slot["units"][unit]
            require(conf.get("local") and conf["provider"] == "oic" and
                    conf["package"] == item["package"] == cfg["package"], "wrong_package")
            found = True
            releases = conf["releases"]
            if pin in releases:
                # Never change an existing OIC source path, even for identical bytes.
                old = Path(releases[pin])
                require(old.name == "app.yaml" and old.is_absolute() and old.resolve() == old
                        and snapshot(old.parent) == pin, "release_conflict")
            else:
                releases[pin] = str(root / "package/app.yaml")
                changed = True
    require(found, "missing_slot")
    return changed
