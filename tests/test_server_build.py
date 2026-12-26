"""The manager build is safe to run without OIDC or site configuration."""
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
            self.assertFalse(any(p.startswith("ci/") or p.endswith("site.json")
                                 for p in archive.namelist()))

    def test_another_commit_or_changed_tree_cannot_be_published(self):
        for commits in (["b" * 40], [self.commit, "b" * 40]):
            with self.subTest(commits=commits), patch.object(build, "clean_commit", side_effect=commits):
                with self.assertRaises(SystemExit):
                    build.main(self.out)
                self.assertFalse(self.out.exists())

    def test_reject_untracked_inputs(self):
        with patch.object(build.subprocess, "check_output",
                          side_effect=[str(build.ROOT), "?? extra"]):
            with self.assertRaises(SystemExit):
                build.clean_commit(build.ROOT)
