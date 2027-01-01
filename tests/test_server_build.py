"""The manager, entry and probe build without OIDC or site configuration."""
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from ci import build


class ServerBuild(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.out = Path(directory.name) / "dist"
        self.commit = "a" * 40
        env = patch.dict(os.environ, GITHUB_SHA=self.commit)
        env.start()
        self.addCleanup(env.stop)

    def test_package_and_source_are_bound_to_the_same_manager(self):
        with patch.object(build, "clean_commit", return_value=self.commit):
            build.main(self.out)
        self.assertEqual({p.name for p in self.out.iterdir()},
                         {"manager.zip", "source.json", "SHA256SUMS"})
        binary = self.out / "manager.zip"
        digest = hashlib.sha256(binary.read_bytes()).hexdigest()
        self.assertEqual((self.out / "SHA256SUMS").read_bytes(), f"{digest}  manager.zip\n".encode())
        self.assertEqual(json.loads((self.out / "source.json").read_bytes()), {
            "schema": 1, "commit": self.commit,
            "repository": "https://github.com/wyw-ai/loom-devops-use",
            "artifact": "manager.zip", "platform": "linux/amd64", "sha256": digest,
            "size": binary.stat().st_size, "dependencies": {},
        })
        with ZipFile(binary) as archive:
            self.assertIn("manager/interaction.py", archive.namelist())
            self.assertTrue({"manager/compose_promotion.py", "manager/compose_registration.py",
                             "providers/managed_compose.py"} <= set(archive.namelist()))
            self.assertFalse(any(p.startswith("ci/") or p.endswith("site.json")
                                 for p in archive.namelist()))

    def test_another_commit_or_changed_tree_cannot_be_published(self):
        for target in ("manager", "entry", "probe"):
            for commits in (["b" * 40], [self.commit, "b" * 40]):
                with self.subTest(target=target, commits=commits), patch.object(
                        build, "clean_commit", side_effect=commits):
                    with self.assertRaises(SystemExit):
                        build.main(self.out, target)
                    self.assertFalse(self.out.exists())

    def test_templates_are_independent_reproducible_docker_contexts(self):
        expected = {
            "entry": {"image/Dockerfile", "image/default.conf"},
            "probe": {"site/Dockerfile", "site/default.conf", "site/index.html"},
        }
        for target, files in expected.items():
            with self.subTest(target=target), patch.object(build, "clean_commit", return_value=self.commit):
                out = self.out / target
                other = self.out / (target + "-repeat")
                build.main(out, target)
                build.main(other, target)
                name = target + "-server.zip"
                self.assertEqual({p.name for p in out.iterdir()}, {name, "source.json", "SHA256SUMS"})
                for p in out.iterdir():
                    self.assertEqual(p.read_bytes(), (other / p.name).read_bytes())
                data = (out / name).read_bytes()
                digest = hashlib.sha256(data).hexdigest()
                self.assertEqual((out / "SHA256SUMS").read_bytes(), f"{digest}  {name}\n".encode())
                self.assertEqual(json.loads((out / "source.json").read_bytes()), {
                    "schema": 1, "commit": self.commit, "repository": build.REPOSITORY,
                    "artifact": name, "platform": "linux/amd64", "sha256": digest,
                    "size": len(data), "dependencies": {},
                })
                with ZipFile(out / name) as archive:
                    self.assertCountEqual(archive.namelist(), files)
                    for path in files:
                        text = archive.read(path).decode("utf-8")
                        self.assertNotIn("\r", text)
                        if path.endswith("/Dockerfile"):
                            self.assertRegex(text, r"^FROM nginx@sha256:[0-9a-f]{64}\n")
                    if target == "entry":
                        conf = archive.read("image/default.conf")
                        self.assertIn(b"unix:/run/loom/manager.sock:", conf)
                        self.assertIn(b"unix:/run/loom/registry.sock:", conf)
                        self.assertIn(b"limit_except POST", conf)
                        self.assertIn(b"downloads/[^/]+|artifacts", conf)
                        self.assertIn(b"proxy_buffering off", conf)
                        join = conf.split(b"location ^~ /host-join/ {", 1)[1].split(b"\n    }", 1)[0]
                        for directive in (b"access_log off;", b"error_log /dev/null;", b"proxy_cache off;",
                                          b"proxy_buffering off;", b"proxy_request_buffering off;",
                                          b"proxy_next_upstream off;", b"add_header Cache-Control no-store always;",
                                          b"if ($loom_host_join_allowed = 0) { return 404; }",
                                          b"proxy_pass http://unix:/run/loom/manager.sock:;"):
                            self.assertIn(directive, join)
                    else:
                        self.assertIn(b"location = /health", archive.read("site/default.conf"))
                        self.assertIn(b'<!--#echo var="hostname" -->', archive.read("site/index.html"))

    def test_unrelated_site_files_are_not_included(self):
        source = self.out.parent / "services/entry/image"
        source.mkdir(parents=True)
        for name in ("Dockerfile", "default.conf", ".env", "site.json"):
            (source / name).write_bytes(b"hello\r\n")
        with patch.object(build, "ROOT", self.out.parent.resolve()):
            with ZipFile(build.build(self.out.parent, "entry")) as archive:
                self.assertCountEqual(archive.namelist(), ["image/Dockerfile", "image/default.conf"])
                self.assertEqual(archive.read("image/default.conf"), b"hello\n")

    def test_reject_untracked_inputs(self):
        with patch.object(build.subprocess, "check_output",
                          side_effect=[str(build.ROOT), "?? extra"]):
            with self.assertRaises(SystemExit):
                build.clean_commit(build.ROOT)
