"""Verify released package bytes and derive Bundles without executing any workers.

The caller selects an authorized Registry and audience before passing its catalog.
Release coordinates and ZIPs follow catalog.build. Artifacts are immutable files
named <sha256>.zip. Building a candidate has no publication or device side effects.
"""
from contextlib import contextmanager
import hashlib
from pathlib import PurePosixPath
import re
import stat
import zipfile

import yaml

if __package__:
    from . import build
else:  # Standalone site publisher directory.
    import build


_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_SHA = re.compile(r"[0-9a-f]{64}")
_LIMIT = 1 << 30


def _version(value):
    if not isinstance(value, str) or not build.RELEASE.fullmatch(value):
        raise ValueError("invalid release version")
    return tuple(map(int, value.split(".")))


def _identity(record):
    if (not isinstance(record, dict) or not isinstance(record.get("name"), str)
            or not _ID.fullmatch(record["name"]) or not isinstance(record.get("publisher"), str)
            or not build.TAG.fullmatch(record["publisher"])):
        raise ValueError("invalid release identity")
    _version(record.get("version"))
    return record["publisher"], record["name"]


def _manifest(entry, kind):
    m = entry["manifest"]
    _identity(m)
    if (entry["kind"] != kind or m["platform"] not in build.PLATFORMS
            or m["arch"] != "amd64" or not _SHA.fullmatch(entry["sha256"])):
        raise ValueError("invalid package coordinates")
    return m


def dependencies(bundle):
    """Return the exact pins indexed by publisher and name, never by version alone."""
    manifest = _manifest(bundle, "bundle")
    packages = manifest.get("packages")
    if not isinstance(packages, list) or not packages:
        raise ValueError("missing bundle packages")
    found, names = {}, set()
    for pin in packages:
        key = _identity(pin)
        if any(k in pin and pin[k]!=manifest[k] for k in ("platform","arch")):
            raise ValueError("bundle member platform mismatch")
        if key[1] in names or not _SHA.fullmatch(pin.get("sha256", "")):
            raise ValueError("duplicate or invalid bundle package")
        names.add(key[1])
        found[key] = pin
    return found


def affected(entry, bundles):
    """Use the latest template per Bundle *before* resolving reverse dependencies."""
    app = _manifest(entry, "app")
    latest, records = {}, {}
    for bundle in bundles:
        m = _manifest(bundle, "bundle")
        if any(m[k] != app[k] for k in ("publisher", "platform", "arch")):
            continue
        key = (m["name"], m["version"])
        if records.setdefault(key, bundle) != bundle:
            raise ValueError("conflicting immutable bundle")
        old = latest.get(m["name"])
        if not old or _version(old["manifest"]["version"]) < _version(m["version"]):
            latest[m["name"]] = bundle
    result = []
    for _, bundle in sorted(latest.items()):
        pin = dependencies(bundle).get(_identity(app))
        if pin is None:
            continue
        if pin["version"] == app["version"] and pin["sha256"] == entry["sha256"]:
            continue
        if _version(pin["version"]) >= _version(app["version"]):
            raise ValueError("package downgrade or immutable version conflict")
        result.append(bundle)
    return result


def _safe(path):
    name = PurePosixPath(path)
    return (bool(name.parts) and str(name) == path and not name.is_absolute()
            and ".." not in name.parts and not re.search(r"[\\:\x00]", path)
            and not any(part.endswith((".", " ")) for part in name.parts))


@contextmanager
def _archive(path, sha, size=None):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= _LIMIT
            or size is not None and info.st_size != size):
        raise ValueError("invalid archive length or type")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != sha:
            raise ValueError("archive digest mismatch")
        with zipfile.ZipFile(stream) as z:
            if len(z.infolist()) > 50000 or sum(i.file_size for i in z.infolist()) > _LIMIT:
                raise ValueError("archive exceeds limits")
            seen = set()
            for i in z.infolist():
                name = i.filename
                if (not _safe(name) or i.orig_filename != name or name.casefold() in seen
                        or stat.S_IFMT(i.external_attr >> 16) not in (0, stat.S_IFREG)
                        or i.flag_bits & 1 or i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                    raise ValueError("unsafe package member")
                seen.add(name.casefold())
            if any(str(p) in seen for name in seen for p in PurePosixPath(name).parents):
                raise ValueError("overlapping package paths")
            yield z


class _Loader(build.ManifestLoader):
    # Reject duplicate keys, rather than signing an ambiguous child identity.
    def construct_mapping(self, node, deep=False):
        obj = super().construct_mapping(node, deep)
        if len(obj) != len(node.value):
            raise ValueError("duplicate descriptor fields")
        return obj


def _read(z, name):
    if z.getinfo(name).file_size > 4 << 20:
        raise ValueError("descriptor too large")
    doc = yaml.load(z.read(name), Loader=_Loader)
    if not isinstance(doc, dict):
        raise ValueError("invalid descriptor")
    return doc


def _descriptor(z, kind, m):
    name = kind + ".yaml"
    if {"app.yaml", "bundle.yaml"}.intersection(z.namelist()) != {name}:
        raise ValueError("invalid package descriptor")
    doc = _read(z, name)
    spec = doc.get(kind)
    if (not isinstance(spec, dict) or spec.get("code") != m["name"]
            or spec.get("version") != m["version"] or "service" in doc
            or any(spec.get(k, m[k]) != m[k] for k in ("platform", "arch", "publisher"))):
        raise ValueError("descriptor disagrees with release manifest")
    return doc


def _member(z, info):
    return z.read(info), (info.external_attr >> 16) & 0o777


def _matches(z, name, child, info):
    """Bound memory even for large native workers."""
    item = z.getinfo(name)
    if (item.file_size != info.file_size or item.CRC != info.CRC
            or (item.external_attr >> 16) & 0o777 != (info.external_attr >> 16) & 0o777):
        return False
    with z.open(item) as embedded, child.open(info) as source:
        while chunk := source.read(1024 * 1024):
            if embedded.read(len(chunk)) != chunk:
                return False
        return not embedded.read(1)


def _bundle(z, entry, artifacts, replacement=None):
    """Require embedded files to match each standalone archive including executable modes."""
    m, pins = entry["manifest"], dependencies(entry)
    doc = _descriptor(z, "bundle", m)
    paths = doc.get("packages")
    if (doc.get("version") != 1 or not isinstance(paths, list) or len(paths) != len(pins)
            or set(doc) - {"version", "bundle", "inputs", "packages", "instances"}):
        raise ValueError("invalid bundle composition")
    by_name = {name: pin for (_, name), pin in pins.items()}
    if any(i["package"] not in by_name for i in doc.get("instances", [])):
        raise ValueError("unknown instance package")
    folders, members = {}, set(z.namelist()) - {"bundle.yaml"}
    for row in paths:
        if not isinstance(row, dict) or set(row) != {"path"} or not isinstance(row["path"], str):
            raise ValueError("invalid package declaration")
        path = row["path"].removeprefix("./")
        if not _safe(path) or not path.endswith("/app.yaml") or path not in members:
            raise ValueError("invalid package path")
        folder = path.removesuffix("app.yaml")
        if any(folder.casefold().startswith(p.casefold()) or p.casefold().startswith(folder.casefold())
               for p in folders.values()):
            raise ValueError("overlapping package directories")
        name = _read(z, path)["app"]["code"]
        pin = by_name.pop(name, None)
        if not pin:
            raise ValueError("undeclared or duplicate member")
        folders[name] = folder
        sha = pin["sha256"]
        archive = replacement[1] if replacement and replacement[0] == sha else artifacts / (sha + ".zip")
        with _archive(archive, sha) as child:
            _descriptor(child, "app", dict(pin, platform=m["platform"], arch=m["arch"]))
            for info in child.infolist():
                embedded = folder + info.filename
                if embedded not in members or not _matches(z, embedded, child, info):
                    raise ValueError("embedded app does not match pinned artifact")
                members.remove(embedded)
    if members:
        raise ValueError("unexpected bundle content")
    return doc, folders


def verify(entry, archive, artifacts):
    """Check a standalone candidate, or a complete first publication with staged pins."""
    kind = entry["kind"]
    if kind not in ("app", "bundle"):
        raise ValueError("unsupported release kind")
    m = _manifest(entry, kind)
    with _archive(archive, entry["sha256"], entry["size_bytes"]) as z:
        if kind == "bundle":
            _bundle(z, entry, artifacts)
        else:
            _descriptor(z, kind, m)
            if z.testzip():
                raise ValueError("corrupt package content")


def assemble(out, entry, archive, bundles, artifacts, version):
    """Build only affected Bundles. Return (entry, ZIP path) pairs ready for publication."""
    app = _manifest(entry, "app")
    result = []
    out.mkdir(parents=True, exist_ok=True)
    with _archive(archive, entry["sha256"], entry["size_bytes"]) as new:
        _descriptor(new, "app", app)
        targets = affected(entry, bundles)
        if not targets and new.testzip():
            raise ValueError("corrupt package content")
        for old in targets:
            previous = old["manifest"]
            if _version(version) <= _version(previous["version"]):
                raise ValueError("bundle version must advance")
            with _archive(artifacts / (old["sha256"] + ".zip"), old["sha256"], old["size_bytes"]) as template:
                doc, folders = _bundle(template, old, artifacts)
                prefix = folders[app["name"]]
                doc["bundle"]["version"] = version
                retained = [i for i in template.infolist() if i.filename != "bundle.yaml"
                            and not i.filename.startswith(prefix)]
                descriptor = build.yaml_bytes(doc)
                combined = retained + new.infolist()
                if len(combined) >= 50000 or sum(i.file_size for i in combined) + len(descriptor) > _LIMIT:
                    raise ValueError("rebuilt bundle exceeds limits")
                files = {i.filename: _member(template, i) for i in retained}
                files["bundle.yaml"] = descriptor, 0o644
                files.update({prefix + i.filename: _member(new, i) for i in new.infolist()})
            pins = [dict(p, version=app["version"], sha256=entry["sha256"])
                    if p["name"] == app["name"] else p for p in previous["packages"]]
            manifest = dict(previous, version=version, packages=pins)
            release = build.save_zip(out, "bundle", manifest, files)
            del files
            commit = entry["commit"] if old["repo"] == entry["repo"] else old["commit"]
            release.update(repo=old["repo"], commit=commit, derived_from=old["sha256"],
                           trigger_sha256=entry["sha256"])
            path = out / release["path"]
            with _archive(path, release["sha256"], release["size_bytes"]) as made:
                _bundle(made, release, artifacts, (entry["sha256"], archive))
            result.append((release, path))
    return result
