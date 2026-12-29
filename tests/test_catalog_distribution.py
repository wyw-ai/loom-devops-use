"""Build, inspect and try to tamper with real ZIPs. No credentials or site needed."""
import copy
import hashlib
from pathlib import Path
import shutil
import stat
import tempfile
import unittest
import zipfile

import yaml

from catalog import build, distribution


class Distribution(unittest.TestCase):
    def test_member_cannot_override_the_bundle_platform(self):
        bundle = copy.deepcopy(self.first)
        bundle["manifest"]["packages"][0]["platform"]="windows"
        with self.assertRaisesRegex(ValueError,"platform mismatch"):
            distribution.dependencies(bundle)

    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        root = Path(root.name)
        self.source, self.cache, self.out = root / "source", root / "cache", root / "out"
        self.source.mkdir()
        self.cache.mkdir()
        self.v1, self.v2 = "2026.1226.9", "2026.1226.10"
        self.metadata = dict(publisher="example", platform="linux", arch="amd64")
        self.apps = {}
        for name in ("host", "files", "viewer"):
            data, row = self.app(name, self.v1)
            self.apps[name] = (data, row)
            self.stage(row)
        self.first = self.bundle("kit-a", ["host", "files"])
        self.stage(self.first)
        _, self.change = self.app("files", self.v2)
        self.new = self.source / self.change["path"]

    def save(self, kind, name, version, files, **meta):
        manifest = dict(self.metadata, name=name, version=version, **meta)
        row = build.save_zip(self.source, kind, manifest, files)
        return dict(row, repo="demo", commit=("1" if version == self.v1 else "2") * 40)

    def app(self, name, version):
        spec = dict(version=2, app=dict(code=name, version=version, **self.metadata),
                    runtime=dict(command=["./bin/worker"]))
        files = {"app.yaml": (build.yaml_bytes(spec), 0o644), "bin/worker": (version.encode(), 0o755)}
        if version == self.v1:
            files["removed"] = (b"old", 0o644)
        return files, self.save("app", name, version, files)

    def stage(self, row):
        return shutil.copyfile(self.source / row["path"], self.cache / (row["sha256"] + ".zip"))

    def bundle(self, name, members, version=None, overrides=None):
        version = version or self.v1
        spec = dict(version=1, bundle=dict(code=name, version=version), packages=[],
                    inputs=dict(root=dict(type="directory", required=True)),
                    instances=[dict(id="manager", package=members[0], config=dict(path="${inputs.root}"))])
        files, pins = {}, []
        for child in members:
            path = f"lib/component-{child}/"
            spec["packages"].append(dict(path="./" + path + "app.yaml"))
            data, release = self.apps[child]
            files.update({path + key: value for key, value in data.items()})
            pins.append(dict(name=child, version=self.v1, publisher="example", sha256=release["sha256"]))
        files["bundle.yaml"] = (build.yaml_bytes(spec), 0o644)
        files.update(overrides or {})
        return self.save("bundle", name, version, files, packages=pins)

    def assemble(self, *bundles, version=None):
        return distribution.assemble(self.out, self.change, self.new, bundles, self.cache, version or self.v2)

    def test_multi_bundle_routing_reuse_and_repeat(self):
        second = self.bundle("kit-b", ["viewer", "files"])
        self.stage(second)
        unrelated = self.bundle("detached", ["viewer"])
        windows = dict(self.first, manifest=dict(self.first["manifest"], platform="windows"))
        other = dict(self.first, manifest=dict(self.first["manifest"], publisher="other"))
        before = copy.deepcopy(self.first)
        made = self.assemble(second, unrelated, windows, other, self.first)
        self.assertEqual([r["manifest"]["name"] for r, _ in made], ["kit-a", "kit-b"])
        self.assertEqual(self.first, before)
        self.assertEqual(made, self.assemble(self.first, second))
        self.assertFalse((self.cache / (self.change["sha256"] + ".zip")).exists())
        self.stage(self.change)
        for old, (row, path) in zip([self.first, second], made):
            self.assertEqual(row["commit"], self.change["commit"])
            self.assertEqual(row["derived_from"], old["sha256"])
            self.assertEqual(row["trigger_sha256"], self.change["sha256"])
            self.assertEqual(row["manifest"]["packages"][0], old["manifest"]["packages"][0])
            self.assertEqual(row["manifest"]["packages"][1]["sha256"], self.change["sha256"])
            distribution.verify(row, path, self.cache)
            with zipfile.ZipFile(path) as z, zipfile.ZipFile(self.source / old["path"]) as baseline:
                expected = yaml.safe_load(baseline.read("bundle.yaml"))
                expected["bundle"]["version"] = self.v2
                self.assertEqual(yaml.safe_load(z.read("bundle.yaml")), expected)
                self.assertNotIn("lib/component-files/removed", z.namelist())
                self.assertEqual(z.read("lib/component-files/bin/worker"), self.v2.encode())
                self.assertTrue(z.getinfo("lib/component-files/bin/worker").external_attr >> 16 & 0o100)
            self.assertEqual(self.assemble(old, row), [])

    def test_latest_template_can_remove_a_dependency(self):
        newer = self.bundle("kit-a", ["host", "viewer"], self.v2)
        self.assertEqual(self.assemble(newer, self.first), [])
        self.assertEqual(self.assemble(self.first, newer), [])

    def test_first_publication_and_digest_check(self):
        distribution.verify(self.change, self.new, self.cache)
        distribution.verify(self.first, self.source / self.first["path"], self.cache)
        self.assertEqual(self.assemble(), [])
        self.new.write_bytes(b"X" * self.change["size_bytes"])
        with self.assertRaisesRegex(ValueError, "digest"):
            self.assemble()

    def test_missing_and_modified_dependency(self):
        pin = self.first["manifest"]["packages"][0]
        path = self.cache / (pin["sha256"] + ".zip")
        path.unlink()
        with self.assertRaises(FileNotFoundError):
            self.assemble(self.first)
        path.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "digest"):
            self.assemble(self.first)

    def test_bundle_bytes_must_match_child_and_have_no_hidden_files(self):
        for index, extra in enumerate([
            {"lib/component-host/bin/worker": (self.v1.encode(), 0o644)},
            {"lib/component-files/bin/worker": (b"unregistered", 0o755)},
            {"rogue": (b"x", 0o644)},
        ]):
            with self.subTest(index=index):
                bad = self.bundle(f"kit-{index}", ["host", "files"], overrides=extra)
                self.stage(bad)
                with self.assertRaises(ValueError):
                    self.assemble(bad)

    def test_duplicate_member_or_wrong_child_identity(self):
        for key, value in (("name", "host"), ("version", "3.0.1"), ("sha256", "../bad")):
            row = copy.deepcopy(self.first)
            row["manifest"]["packages"][1][key] = value
            with self.assertRaises(ValueError):
                distribution.verify(row, self.source / row["path"], self.cache)
        bad = dict(self.change, manifest=dict(self.change["manifest"], platform="windows"))
        with self.assertRaises(ValueError):
            distribution.verify(bad, self.new, self.cache)

    def test_ambiguous_descriptor_and_nonlocal_child(self):
        with zipfile.ZipFile(self.new) as z:
            duplicate = b"app: {code: different}\n" + z.read("app.yaml")
        with zipfile.ZipFile(self.new, "w") as z:
            z.writestr("app.yaml", duplicate)
        self.change.update(sha256=hashlib.sha256(self.new.read_bytes()).hexdigest(),
                           size_bytes=self.new.stat().st_size)
        with self.assertRaisesRegex(ValueError, "duplicate descriptor"):
            self.assemble(self.first)
        with zipfile.ZipFile(self.source / self.first["path"]) as z:
            doc = yaml.safe_load(z.read("bundle.yaml"))
        doc["bundle"]["code"] = "invalid"
        doc["packages"][1]["path"] = "../files/app.yaml"
        bad = self.bundle("invalid", ["host", "files"], overrides={"bundle.yaml": (build.yaml_bytes(doc), 0o644)})
        with self.assertRaisesRegex(ValueError, "package path"):
            distribution.verify(bad, self.source / bad["path"], self.cache)

    def test_reject_reuse_downgrade_and_coordinate_conflict(self):
        for version in (self.v1, "2026.1226.8", "../bad"):
            with self.assertRaises(ValueError):
                self.assemble(self.first, version=version)
        duplicate = dict(self.first, sha256="1" * 64)
        with self.assertRaises(ValueError):
            self.assemble(self.first, duplicate)
        self.change["manifest"]["version"] = self.v1
        with self.assertRaises(ValueError):
            distribution.affected(self.change, [self.first])

    def test_reject_unsafe_archives_even_with_valid_hash(self):
        with zipfile.ZipFile(self.new) as z:
            descriptor = z.read("app.yaml")
        for path, mode in (("../file", stat.S_IFREG), ("link", stat.S_IFLNK),
                           ("named", stat.S_IFIFO), ("APP.yaml", stat.S_IFREG),
                           ("bin", stat.S_IFREG), ("a//b", stat.S_IFREG)):
            with self.subTest(path=path):
                with zipfile.ZipFile(self.new, "w") as z:
                    z.writestr("app.yaml", descriptor)
                    z.writestr("bin/worker", b"worker")
                    i = zipfile.ZipInfo(path)
                    i.external_attr = (mode | 0o644) << 16
                    z.writestr(i, b"bad")
                self.change.update(sha256=hashlib.sha256(self.new.read_bytes()).hexdigest(),
                                   size_bytes=self.new.stat().st_size)
                with self.assertRaises(ValueError):
                    self.assemble(self.first)
