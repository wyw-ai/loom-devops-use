"""Import approved build contexts and OIC packages without accepting site policy from CI."""
from contextlib import ExitStack
from io import BytesIO
import os
from pathlib import Path
import re
import shutil
import stat
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile, ZIP_DEFLATED, ZIP_STORED

from sdk.contract import Refusal, compact, label, require
from sdk.manifest import inside, read_document, snapshot

MAX_BYTES = 256 << 20
MAX_FILES = 4096


def _component(name):
    return re.fullmatch(r"[\w.+@-]+", name, re.ASCII) and not name.endswith(".")


def unpack(data, target, cfg):
    """Only regular files with canonical, unambiguous relative paths are admissible."""
    try:
        with ZipFile(BytesIO(data)) as archive:
            rows = archive.infolist()
            size = sum(i.file_size for i in rows)
            require(0 < len(rows) <= MAX_FILES and size <= MAX_BYTES, "invalid_archive")
            seen = set()
            for row in rows:
                name = row.orig_filename
                parts = name.split("/")
                kind = stat.S_IFMT(row.external_attr >> 16)
                require(name == row.filename and len(name) <= 512 and
                        all(_component(p) for p in parts) and name.casefold() not in seen and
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
            return len(rows), size
    except (BadZipFile, FileExistsError, NotADirectoryError, IsADirectoryError):
        raise Refusal("invalid_archive") from None


def _layer(layer, store, package, files, size):
    """Pin the bytes we actually copied. Never publish links into a mutable source."""
    require(type(layer) is dict and set(layer) == {"path", "digest"}
            and isinstance(layer["path"], str) and isinstance(layer["digest"], str)
            and re.fullmatch("[a-f0-9]{64}", layer["digest"]), "invalid_runtime_layer")
    base = Path(layer["path"])
    require(base.is_absolute() and not store.is_relative_to(base)
            and not base.is_relative_to(store), "invalid_runtime_layer")
    # Private sibling of the candidate tree, under prepare's TemporaryDirectory.
    stage = package.parent.parent / "runtime"
    stage.mkdir()
    taken = {p.name.casefold() for p in package.iterdir()}
    entries = 0

    def unchanged(old, new):
        require(os.path.samestat(old, new) and old.st_size == new.st_size
                and old.st_mtime_ns == new.st_mtime_ns and old.st_mode == new.st_mode
                and old.st_nlink == new.st_nlink, "runtime_layer_changed")

    def visit(directory, target, parent_fd=None):
        nonlocal files, size, entries
        before = directory.lstat()
        require(stat.S_ISDIR(before.st_mode) and directory.resolve(strict=True) == directory,
                "invalid_runtime_layer")
        seen = set()
        with ExitStack() as stack:
            fd = None
            if os.name == "posix":
                # Hold every ancestor open while descending. A rename cannot
                # redirect a subsequent open through a replacement directory.
                fd = os.open(directory if parent_fd is None else directory.name,
                             os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
                stack.callback(os.close, fd)
                unchanged(before, os.fstat(fd))
            children = stack.enter_context(os.scandir(directory if fd is None else fd))
            for child in children:
                entries += 1
                name = child.name
                src, dst = directory / name, target / name
                require(entries <= MAX_FILES * 2 and _component(name)
                        and len(src.relative_to(base).as_posix()) <= 512, "invalid_runtime_layer")
                key = name.casefold()
                require(key not in seen and (directory != base or key not in taken),
                        "runtime_layer_conflict")
                seen.add(key)
                info = src.lstat() if fd is None else child.stat(follow_symlinks=False)
                require(not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                        "invalid_runtime_layer")
                if stat.S_ISDIR(info.st_mode):
                    visit(src, dst, fd)
                    unchanged(info, src.lstat())
                    continue
                require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "invalid_runtime_layer")
                files += 1
                size += info.st_size
                require(files <= MAX_FILES and size <= MAX_BYTES, "runtime_layer_too_large")
                flags = (os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                         | getattr(os, "O_BINARY", 0))
                handle = os.open(src, flags) if fd is None else os.open(name, flags, dir_fd=fd)
                with os.fdopen(handle, "rb") as stream:
                    unchanged(info, os.fstat(stream.fileno()))
                    require(src.resolve(strict=True) == src, "invalid_runtime_layer")
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    with dst.open("xb") as out:
                        remaining = info.st_size
                        while remaining:
                            block = stream.read(min(remaining, 1 << 20))
                            require(block, "runtime_layer_changed")
                            out.write(block)
                            remaining -= len(block)
                    unchanged(info, os.fstat(stream.fileno()))
                unchanged(info, src.lstat())
                dst.chmod(0o644 | (info.st_mode & 0o111))
        unchanged(before, directory.lstat())

    try:
        visit(base, stage)
        require(any(stage.iterdir()) and snapshot(stage) == layer["digest"], "runtime_layer_changed")
        for item in list(stage.iterdir()):
            item.rename(package / item.name)
    except (OSError, RuntimeError, ValueError):
        raise Refusal("invalid_runtime_layer") from None


def prepare(root, cfg, src, data):
    """Create a content-addressed snapshot. Keep the approved deployment manifest."""
    template = src["revisions"][cfg["template"]]
    base = Path(template["path"])
    require(base.is_absolute() and base.resolve() == base and snapshot(base) == template["digest"],
            "template_changed")
    app = cfg["layout"] == "oiapp"
    require(app or "runtime_layer" not in cfg, "invalid_runtime_layer")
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
            counts = unpack(data, package, cfg)
            doc = read_document(inside(package, "app.yaml"))
            require(doc["app"]["code"] == item["package"], "wrong_package")
            if "exports" in cfg:
                require(sorted(doc["exports"]["actions"]) == sorted(cfg["exports"]),
                        "wrong_exports")
            if "runtime_layer" in cfg:
                _layer(cfg["runtime_layer"], root, package, *counts)
            item["version"] = snapshot(package)
            path.write_text(compact(spec) + "\n", encoding="utf-8")
            # The OIC runs under a different uid. Permit traversal only at the
            # snapshot root and leave private template directories untouched.
            tree.chmod(0o711)
            for directory in [package, *package.rglob("*")]:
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
        if app and os.name == "posix":
            # Directory permissions are not included in snapshot(). Never
            # register an unreadable cached release or mutate it in place.
            published = dst / "package"
            require(dst.stat().st_mode & 1 and all(
                (p.stat().st_mode & 0o005) == 0o005 if p.is_dir() else p.stat().st_mode & 0o004
                for p in [published, *published.rglob("*")]), "package_not_readable")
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
