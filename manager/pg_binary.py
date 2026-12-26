"""Find PostgreSQL or install a pinned local-only distribution. Standard library only."""
import hashlib
import http.client
import io
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import urllib.request
import zipfile


VERSION = "17.12.0"
# io.zonky.test.postgres on Maven Central. Each pin covers the published JAR
# and, separately, the complete unpacked file tree (including library aliases).
PINS = {
    "windows-amd64": ("bebadbe868ed53adb1c12033a381e41005915205ea9fedaa2349f5467fa7016b",
                      "c714534d98c3c4b6c8f18b37e6c673662228872961e960c20ac21def4ca21b1f"),
    "linux-amd64": ("7a8951dc117490f2d4161600836c8b1055306aff86e0a472aad55457651e5cbd",
                    "e4936b11ace3b3d28922edc6a388641ba0649fe88f2e0cf48c385598814a3908"),
    "linux-arm64v8": ("b1b880df7027b711852b6fb64d8ceb4d149e1d02bc5fc7665b6af881c64d0fdc",
                      "b425449068518bf771e534093cd9513e1b5fc829b3773fabbaf5a71063ffc317"),
    "darwin-amd64": ("aa639f96ffc1358a6191364835d93a8739289cee01d95ff1eab54ffe365625a8",
                     "0c65262b5b8ef99fb25b7076d8444479c853474615bc1e76ec776a5af2d27a14"),
    "darwin-arm64v8": ("31fcf0b329fa909e050c1bc615bdb0fd6180add1043c2612f5acd5a086449c0b",
                       "0c65262b5b8ef99fb25b7076d8444479c853474615bc1e76ec776a5af2d27a14"),
}
CACHE = "pg-binaries"
MAX_JAR = 80 << 20
MAX_FILES = 4000
MAX_BYTES = 400 << 20


def _platform():
    os_name = platform.system().lower()
    arch = platform.machine().lower()
    if os_name == "linux" and (platform.libc_ver()[0] == "musl" or Path("/etc/alpine-release").exists()):
        raise RuntimeError("pg_binary_unsupported_platform")
    cpu = {"amd64": "amd64", "x86_64": "amd64", "arm64": "arm64v8", "aarch64": "arm64v8"}
    key = os_name + "-" + cpu.get(arch, "")
    if key not in PINS:
        raise RuntimeError("pg_binary_unsupported_platform")
    return key


def _run(command, flag):
    env = {k: v for k, v in os.environ.items()
           if k.upper() in ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR")}
    try:
        result = subprocess.run([command, flag], env=dict(env, LC_ALL="C"), timeout=6,
                                capture_output=True, check=True, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError("pg_binary_unusable") from None
    return os.fsdecode(result.stdout).strip()


def _plain(path):
    st = path.lstat()
    return not (stat.S_ISLNK(st.st_mode) or
                getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))


def _check_tree(root, key):
    """Never trust a marker inside the cache or run a partial extraction."""
    invalid = "pg_binary_cache_corrupt"
    if not _plain(root.parent) or not _plain(root) or root.name != VERSION + "-" + key:
        raise RuntimeError(invalid)
    files = {}
    todo = [root]
    size = count = 0
    while todo:
        for path in todo.pop().iterdir():
            count += 1
            if count > MAX_FILES or not _plain(path):
                raise RuntimeError(invalid)
            if path.is_dir():
                todo.append(path)
                continue
            if not path.is_file() or path.stat().st_nlink != 1:
                raise RuntimeError(invalid)
            size += path.stat().st_size
            if size > MAX_BYTES:
                raise RuntimeError(invalid)
            digest = hashlib.sha256()
            with path.open("rb") as stream:
                for part in iter(lambda: stream.read(1 << 20), b""):
                    digest.update(part)
            files[path.relative_to(root).as_posix()] = digest.digest()
    blob = b"".join(name.encode() + b"\0" + data for name, data in sorted(files.items()))
    if hashlib.sha256(blob).hexdigest() != PINS[key][1]:
        raise RuntimeError(invalid)


def validate(bin_dir: Path) -> Path:
    """Recheck persisted paths before each use, including offline restarts."""
    directory = Path(bin_dir).expanduser().absolute()
    managed = directory.parent.parent.name == CACHE
    try:
        if managed:
            if directory.name != "bin":
                raise RuntimeError("pg_binary_cache_corrupt")
            _check_tree(directory.parent, _platform())
        suffix = ".exe" if os.name == "nt" else ""
        versions = set()
        for name in ("pg_ctl", "initdb", "postgres"):
            program = directory / (name + suffix)
            if not program.is_file():
                raise RuntimeError("pg_binary_missing_program")
            match = re.search(r"\(PostgreSQL\)\s+(\d+)\.(\d+)", _run(program, "--version"))
            if not match or int(match[1]) < 14:
                raise RuntimeError("pg_binary_incompatible")
            versions.add(match.groups())
        if len(versions) != 1:
            raise RuntimeError("pg_binary_version_mismatch")
        return directory.resolve()
    except (ValueError, OSError):
        raise RuntimeError("pg_binary_cache_corrupt" if managed else "pg_binary_unusable") from None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


def _download(target, key):
    name = "embedded-postgres-binaries-" + key
    url = f"https://repo.maven.apache.org/maven2/io/zonky/test/postgres/{name}/{VERSION}/{name}-{VERSION}.jar"
    size = 0
    try:
        opener = urllib.request.build_opener(_NoRedirect())
        with opener.open(url, timeout=40) as response, target.open("xb") as stream:
            for chunk in iter(lambda: response.read(1 << 20), b""):
                size += len(chunk)
                if size > MAX_JAR:
                    raise RuntimeError("pg_binary_download_too_large")
                stream.write(chunk)
    except (OSError, ValueError, http.client.HTTPException):
        raise RuntimeError("pg_binary_download_failed") from None


def _extract(archive, root, key):
    # Only parse trusted bytes. Don't use extractall or create filesystem links.
    with archive.open("rb") as stream:
        data = stream.read(MAX_JAR + 1)
    if len(data) > MAX_JAR or hashlib.sha256(data).hexdigest() != PINS[key][0]:
        raise RuntimeError("pg_binary_digest_mismatch")
    with zipfile.ZipFile(io.BytesIO(data)) as jar:
        entries = [e for e in jar.infolist() if e.filename.endswith(".txz")]
        if len(entries) != 1 or entries[0].file_size > MAX_JAR:
            raise RuntimeError("pg_binary_invalid_archive")
        with jar.open(entries[0]) as stream, tarfile.open(fileobj=stream, mode="r|xz") as tar:
            _unpack(tar, root)


def _unpack(tar, root):
    invalid = "pg_binary_invalid_archive"
    seen, aliases = set(), []
    size = 0
    for member in tar:
        name = member.name
        parts = name.split("/")
        size += member.size
        if (len(seen) >= MAX_FILES or size > MAX_BYTES or member.size < 0
                or name.casefold() in seen or parts[0] not in ("bin", "lib", "share")
                or any(not re.fullmatch(r"[a-zA-Z0-9_+@.-]+", p) or p.endswith(".") for p in parts)):
            raise RuntimeError(invalid)
        seen.add(name.casefold())
        path = root.joinpath(*parts)
        if member.isdir():
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
        elif member.isfile():
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tar.extractfile(member) as src, path.open("xb") as dest:
                shutil.copyfileobj(src, dest)
            if parts[0] == "bin" and os.name != "nt":
                path.chmod(0o700)
        elif (member.issym() and parts[0] == "lib" and len(parts) == 2
              and re.fullmatch(r"lib[a-zA-Z0-9_.-]+", member.linkname)):
            # The Linux builds contain SONAME aliases to regular files in lib/.
            aliases.append((path, path.with_name(member.linkname)))
        else:
            raise RuntimeError(invalid)
    for dest, src in aliases:
        if not src.is_file():
            raise RuntimeError(invalid)
        size += src.stat().st_size
        if size > MAX_BYTES:
            raise RuntimeError(invalid)
        with src.open("rb") as source, dest.open("xb") as target:
            shutil.copyfileobj(source, target)


def _path_program(name):
    # Older Windows Python versions implicitly search the checkout before PATH.
    found = shutil.which(name + (".exe" if os.name == "nt" else ""))
    if found and Path(found).is_absolute() and Path(found).parent != Path.cwd():
        return found


def _installed():
    found = _path_program("pg_ctl")
    if found:
        yield Path(found).parent
    config = _path_program("pg_config")
    if config:
        try:
            path = Path(_run(config, "--bindir"))
            if path.is_absolute():
                yield path
        except RuntimeError:
            pass


def select(home: Path, *, offline: bool = False) -> Path:
    explicit = os.environ.get("LOOM_PG_BIN")
    if explicit:
        return validate(Path(explicit))
    for candidate in _installed():
        try:
            return validate(candidate)
        except RuntimeError:
            continue
    key = _platform()
    base = Path(home).resolve() / CACHE
    root = base / (VERSION + "-" + key)
    if root.exists() or root.is_symlink():
        return validate(root / "bin")
    if offline:
        raise RuntimeError("pg_binary_offline_missing")
    try:
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not _plain(base):
            raise RuntimeError("pg_binary_cache_corrupt")
        with tempfile.TemporaryDirectory(dir=base) as tmp:
            archive = Path(tmp) / "postgres.jar"
            stage = Path(tmp) / root.name
            _download(archive, key)
            _extract(archive, stage, key)
            _check_tree(stage, key)
            stage.rename(root)
    except (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile):
        raise RuntimeError("pg_binary_install_failed") from None
    return validate(root / "bin")
