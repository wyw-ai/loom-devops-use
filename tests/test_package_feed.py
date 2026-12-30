"""Signed delivery, site-owned manifests and OIC release allowlists."""
from io import BytesIO
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import patch
from zipfile import ZipFile, ZipInfo

from host import package_feed
from sdk.contract import Refusal
from sdk.manifest import snapshot


def archive(files):
    data = BytesIO()
    with ZipFile(data, "w") as f:
        for name, body in files.items():
            f.writestr(name, body)
    # zipfile on Windows converts a backslash into a slash while writing.
    return data.getvalue().replace(b"a/x", b"a\\x") if "a\\x" in files else data.getvalue()


class Packages(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.base = root / "source"
        self.store = root / "packages"
        self.store.mkdir()
        self.folder = self.base / "deploy"
        self.folder.mkdir(parents=True)
        self.spec = self.folder / "deployment.yaml"
        self.source = {"project": "demo", "revisions": {}}
        self.cfg = dict(template="old", layout="oiapp", unit="chat", package="talk",
                        store=str(self.store), exports=["say"])
        self.files = {"app.yaml": '{"app":{"code":"talk"},"exports":{"actions":["say"]}}',
                      "entry.py": "pass"}
        self.spec.write_text(json.dumps(dict(project="demo", units={"chat": dict(artifact="chat", provider="oic")},
                        artifacts={"chat": dict(kind="oiapp", source="offline", package="talk", version="old")})))
        self.unit = dict(package="talk", provider="oic", local={"user": "runner"},
                         releases={"old": "/example/old"}, config={"port": 4301})
        self.site = dict(sources={"c": self.source}, environments={"env": {"slots": {"slot":
                         dict(source="c", project="demo", units={"chat": self.unit})}}})

    def prepare(self):
        self.source["revisions"]["old"] = dict(path=str(self.base), digest=snapshot(self.base))
        return package_feed.prepare(self.store, self.cfg, self.source, archive(self.files))

    def test_oiapp_candidate_keeps_slot_and_old_release(self):
        desc = self.prepare()
        root = Path(desc["path"])
        pin = snapshot(root / "package")
        self.assertEqual(json.loads((root / "deploy/deployment.yaml").read_text())["artifacts"]["chat"]["version"], pin)
        self.assertNotIn(pin, self.unit["releases"])
        self.assertTrue(package_feed.bind(self.site, "c", self.cfg, desc))
        self.assertEqual(self.unit["releases"], {"old": "/example/old", pin: str(root / "package/app.yaml")})
        self.assertFalse(package_feed.bind(self.site, "c", self.cfg, self.prepare()))
        self.assertEqual(self.unit["config"], {"port": 4301})
        self.assertEqual(snapshot(self.base), self.source["revisions"]["old"]["digest"])

    def test_wrong_package_or_export_or_slot(self):
        for key in ("talk", "say"):
            saved = self.files["app.yaml"]
            self.files["app.yaml"] = saved.replace(key, "unknown")
            with self.assertRaises(Refusal):
                self.prepare()
            self.files["app.yaml"] = saved
        self.unit["package"] = "different"
        with self.assertRaises(Refusal):
            package_feed.bind(self.site, "c", self.cfg, self.prepare())
        self.assertEqual(len(self.unit["releases"]), 1)

    def layer(self, path="lib/helper.py", content=b"pass\n"):
        base = self.base.parent / "runtime"
        item = base / path
        item.parent.mkdir(parents=True, exist_ok=True)
        item.write_bytes(content)
        self.cfg["runtime_layer"] = dict(path=str(base), digest=snapshot(base))
        return item

    def test_layer_is_pinned_into_the_package_but_not_the_ci_receipt(self):
        from host import feeds
        from manager import sources
        from sdk.contract import label

        dep = self.layer()
        self.cfg.update(kind="github_release", repository="https://github.com/example/tool",
                        ref="main", artifact="service.zip")
        self.source["revisions"]["old"] = dict(path=str(self.base), digest=snapshot(self.base))
        body = archive(self.files)
        info = dict(schema=1, commit="a"*40, platform="linux/amd64", size=len(body),
                    sha256=hashlib.sha256(body).hexdigest(), runtime_layer={"path": "untrusted"})

        def build():
            with patch.object(feeds.remote_feeds, "artifact", return_value=(info, body)):
                return feeds.snapshot_candidate(self.base.parent, self.cfg, self.source)

        version, row = build()
        self.assertEqual((version, row), build())
        self.assertEqual(row["origin"]["sha256"], info["sha256"])
        self.assertNotIn("runtime_layer", row["origin"])
        self.assertNotIn("runtime_layer", sources.describe(dict(upstream=self.cfg)))
        self.assertEqual(label(version), version)
        package = Path(row["path"]) / "package"
        self.assertEqual((package / "lib/helper.py").read_bytes(), b"pass\n")
        for name, data in self.files.items():
            self.assertEqual((package / name).read_bytes(), data.encode())
        self.assertTrue(package_feed.bind(self.site, "c", self.cfg, row))
        self.assertEqual(self.unit["releases"][snapshot(package)], str(package / "app.yaml"))
        dep.write_bytes(b"new")
        with self.assertRaises(Refusal):
            build()
        self.cfg["runtime_layer"]["digest"] = snapshot(dep.parent.parent)
        other, updated = build()
        self.assertNotEqual(version, other)
        self.assertNotEqual(row["digest"], updated["digest"])
        self.assertEqual(row["origin"], updated["origin"])
        self.assertEqual((package / "lib/helper.py").read_bytes(), b"pass\n")

    def test_layer_cannot_shadow_official_files_or_directories(self):
        self.files["module/service.py"] = "pass"
        for name in ("APP.yaml", "entry.py", "entry.py/plugin.py", "module", "MODULE/plugin.py"):
            with self.subTest(name=name), TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"unwanted")
                self.cfg["runtime_layer"] = dict(path=str(root), digest=snapshot(root))
                with self.assertRaisesRegex(Refusal, "runtime_layer_conflict"):
                    self.prepare()
        self.assertEqual(list(self.store.iterdir()), [])

    def test_layer_checks_bounds_before_copying_and_rejects_bad_metadata(self):
        dep = self.layer()
        with patch.object(package_feed, "MAX_FILES", len(self.files)), self.assertRaises(Refusal):
            self.prepare()
        with patch.object(package_feed, "MAX_BYTES", sum(map(len, self.files.values()))), self.assertRaises(Refusal):
            self.prepare()
        cfg = self.cfg["runtime_layer"]
        for bad in (False, {}, dict(cfg, digest="g"*64), dict(cfg, path="relative"),
                    dict(cfg, path=str(self.store)), dict(cfg, other=True)):
            self.cfg["runtime_layer"] = bad
            with self.assertRaises(Refusal):
                self.prepare()
        self.cfg["runtime_layer"] = cfg
        dep.with_name("other").hardlink_to(dep)
        with self.assertRaises(Refusal):
            self.prepare()

    def test_layer_refuses_replacement_between_stat_and_read(self):
        dep = self.layer()
        op = os.open

        def changed(path, *args, **kwargs):
            if path == dep or path == dep.name:
                dep.rename(dep.with_suffix(".old"))
                dep.write_bytes(b"pass\n")
            return op(path, *args, **kwargs)

        with patch.object(os, "open", changed), self.assertRaisesRegex(Refusal, "runtime_layer_changed"):
            self.prepare()
        self.assertEqual(list(self.store.iterdir()), [])

    @skipUnless(os.name == "posix", "POSIX access modes")
    def test_layer_under_restrictive_service_umask(self):
        self.layer()
        self.files["runtime/app.py"] = "pass"
        self.folder.chmod(0o700)
        self.source["revisions"]["old"] = dict(path=str(self.base), digest=snapshot(self.base))
        script = ("import json,sys; from pathlib import Path; from host.package_feed import prepare; "
                  "cfg,src=json.loads(sys.argv[1]); "
                  "print(prepare(Path(cfg['store']),cfg,src,sys.stdin.buffer.read())['path'])")
        root = Path(subprocess.check_output(
            [sys.executable, "-B", "-c", script, json.dumps([self.cfg, self.source])],
            input=archive(self.files), umask=0o077).decode().strip())
        self.assertEqual(root.stat().st_mode & 0o777, 0o711)
        self.assertEqual((root / "deploy").stat().st_mode & 0o777, 0o700)
        package = root / "package"
        for item in [package, *package.rglob("*")]:
            self.assertEqual(item.stat().st_mode & 0o777, 0o755 if item.is_dir() else 0o644)
        (package / "lib").chmod(0o700)
        with self.assertRaisesRegex(Refusal, "package_not_readable"):
            self.prepare()

    @skipUnless(hasattr(os, "mkfifo"), "POSIX named pipe and symlink")
    def test_layer_refuses_special_files_and_symlinks(self):
        dep = self.layer()
        dep.unlink()
        dep.symlink_to(self.spec)
        with self.assertRaises(Refusal):
            self.prepare()
        dep.unlink()
        os.mkfifo(dep)
        with self.assertRaises(Refusal):
            self.prepare()

    def test_context_replaces_only_the_authorized_image(self):
        self.spec.write_text('{"project":"demo","artifacts":{"unit":{"kind":"image","source":"project","build":"site"}}}')
        (self.folder / "site").mkdir()
        (self.folder / "site" / "old").touch()
        self.cfg = dict(template="old", layout="tree", context="site")
        self.files = {"site/Dockerfile": "FROM scratch", "site/doc/index.html": "Hi"}
        out = Path(self.prepare()["path"]) / "deploy"
        self.assertEqual((out / "deployment.yaml").read_bytes(), self.spec.read_bytes())
        self.assertFalse((out / "site/old").exists())
        self.assertEqual((out / "site/doc/index.html").read_text(), "Hi")
        self.layer()
        with self.assertRaisesRegex(Refusal, "invalid_runtime_layer"):
            self.prepare()
        del self.cfg["runtime_layer"]
        self.files["deployment.yaml"] = "{}"
        with self.assertRaises(Refusal):
            self.prepare()

    def test_reject_ambiguous_paths_and_special_files(self):
        link = ZipInfo("link")
        link.external_attr = 0o120777 << 16
        for name in ("/abs", "../app.yaml", "a//x", "a/./x", "a\\x", "APP.YAML", link):
            with self.subTest(name=name), self.assertRaises(Refusal):
                package_feed.unpack(archive({"app.yaml": "safe", name: "unsafe"}), self.store / "bad", self.cfg)
            (self.store / "bad/app.yaml").unlink(missing_ok=True)
