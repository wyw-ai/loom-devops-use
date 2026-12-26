"""Signed delivery, site-owned manifests and OIC release allowlists."""
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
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
