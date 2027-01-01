"""A private monorepo can supply independent workers without packaging its services."""
import io
import json
import os
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from catalog import build, registry_build


class WorkerProfiles(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, GIT_CONFIG_COUNT="0"))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.repo = self.root / "sample-tools"
        self.repo.mkdir()
        self.profiles = {
            "reader": build.App("sample-tools", "workers/go", owner="example", platforms=("linux",),
                                inputs=("go.mod", "shared/io")),
            "writer": build.App("sample-tools", "workers/python", "python", owner="example",
                                platforms=("linux",), files=("lib/main.py",),
                                mapped=(("common/helper.py", "lib/sdk.py"),)),
        }
        self.enterContext(patch.dict(build.APPS, self.profiles))
        self.source = "example/sample-tools"
        self.rule = dict(repository=self.source, visibility="private", source_path=str(self.repo),
                         app=list(self.profiles), managed=["app/reader", "app/writer"])
        self.policy = dict(publisher="fixture", repositories={"sample-tools": self.rule},
                           source_build=dict(repositories=["sample-tools"], argv=["local"]))
        self.builder = registry_build.SourceBuild(SimpleNamespace(policy=self.policy, spool=self.root))

    def checkout(self, origin):
        build.git(self.repo, "init", "-q", "-b", "main")
        build.git(self.repo, "remote", "add", "origin", origin)
        for path, content in {
            "workers/python/app.yaml": "app: {code: writer}\nruntime: {command: [python3, lib/main.py]}",
            "workers/python/lib/main.py": "import sdk",
            "workers/python/secret.json": "unlisted",
            "workers/go/app.yaml": "app: {code: reader}\nruntime: {command: [./runtime/oiapp-reader]}",
            "workers/go/cmd/oiapp-reader/main.go": "package main",
            "go.mod": "module example",
            "shared/io/reader.go": "package io",
            "common/helper.py": "pinned = True",
            "common/secret.json": "unlisted",
            "services/Dockerfile": "unlisted",
        }.items():
            target = self.repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        build.git(self.repo, "add", ".")
        build.git(self.repo, "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                  "commit", "--no-gpg-sign", "-qm", "Fixture")
        (self.repo / "common/helper.py").write_text("uncommitted = True", encoding="utf-8")
        return build.git(self.repo, "rev-parse", "HEAD")

    def test_owner_and_package_scope_at_discovery_and_execution(self):
        self.assertEqual([r["packages"] for r in self.builder.catalog()], [["app/reader"], ["app/writer"]])
        self.rule["managed"].remove("app/writer")
        self.assertEqual([r["application"] for r in self.builder.catalog()], ["reader"])
        self.rule["repository"] = "other/sample-tools"
        self.assertEqual(list(self.builder.catalog()), [])
        for owner in (None, self.rule["repository"]):
            with self.assertRaisesRegex(ValueError, "invalid_candidate"):
                registry_build.execute(dict(recipe="reader", commit="a"*40, source=owner), io.BytesIO())
        self.checkout("https://github.com/other/sample-tools.git")
        with self.assertRaisesRegex(ValueError, "repository origin"):
            build.main(["--root", str(self.root), "--out", str(self.root / "out"),
                        "--publisher", "fixture", "--repo", "sample-tools"])

    def test_git_and_executor_build_the_same_independent_packages(self):
        commit = self.checkout("git@github.com:example/sample-tools.git")
        def compile_go(src, language, platform, output):
            root = src.parents[1]
            self.assertTrue((root / "go.mod").exists())
            self.assertTrue((root / "shared/io/reader.go").exists())
            self.assertFalse((root / "services").exists())
            self.assertFalse((root / "common/secret.json").exists())
            return b"worker"

        self.enterContext(patch.object(build, "native", side_effect=compile_go))
        out = self.root / "out"
        build.main(["--root", str(self.root), "--out", str(out), "--publisher", "fixture",
                    "--repo", "sample-tools", "--version", "1.0.1"])
        releases = json.loads((out / "manifest.json").read_bytes())["releases"]
        self.assertCountEqual([r["manifest"]["name"] for r in releases], self.profiles)
        for row in releases:
            name = row["manifest"]["name"]
            stream = io.BytesIO()
            registry_build.execute(dict(recipe=name, commit=commit, platforms=["linux"], publisher="fixture",
                                        source=self.source, source_path=str(self.repo), version="1.0.1"), stream)
            stream.seek(0)
            with tarfile.open(fileobj=stream) as tar:
                data = tar.extractfile(row["sha256"] + ".zip").read()
            self.assertEqual(data, (out / row["path"]).read_bytes())
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                if name == "writer":
                    self.assertCountEqual(z.namelist(), ["app.yaml", "lib/main.py", "lib/sdk.py"])
                    self.assertEqual(z.read("lib/sdk.py"), b"pinned = True")
                else:
                    self.assertCountEqual(z.namelist(), ["app.yaml", "runtime/oiapp-reader"])

    def test_profile_does_not_accept_an_arbitrary_runtime(self):
        (self.repo / "app.yaml").write_text(
            "app: {code: writer}\nruntime: {command: [sh, lib/main.py]}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Unexpected worker command"):
            build.package(self.repo, "writer", self.profiles["writer"], "linux", "1.0.1", "a"*40)
