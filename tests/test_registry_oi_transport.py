"""The optional OIS transport verifies provenance and bytes before candidate intake."""
import base64
import hashlib
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from catalog import build_oi_executor as adapter, registry_build
from providers import build_oi
from sdk.contract import Refusal
from tests import test_registry_autobuild


class OITransport(unittest.TestCase):
    def setUp(self):
        self.fixture = fixture = test_registry_autobuild.SourceBuildTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        commit = fixture.source({
            "apps/obsidian/app.yaml": "app: {code: obsidian}\nruntime: {command: [python, worker.py]}",
            "apps/obsidian/worker.py": "pass"
        })
        self.task = dict(recipe="obsidian", commit=commit, version="2026.1230.7", publisher="local",
                         source="fixture/loom-oi", platforms=["linux", "windows"])
        self.route = dict(instance_ref="inst-test", host="lab", repository=self.task["source"],
                          recipe="lab-obsidian", platforms=self.task["platforms"], platform="linux/amd64")
        self.cfg = dict(build_oi=dict(instance_id="site"), publisher="local", recipes=dict(obsidian=self.route))
        node = dict(id="inst-test", host="lab", revision="r", recipes=["lab-obsidian"],
                    enabled=True, platform="linux/amd64", tools=[], busy=0, capacity=1)
        self.enterContext(patch.object(build_oi, "discover", return_value=[node]))
        self.body = b"x" * 200000
        self.args = {}
        self.enterContext(patch.object(build_oi, "invoke", side_effect=self.invoke))

    def invoke(self, conf, node, action, **args):
        if action == "build":
            self.args = args
            meta = dict(name=adapter.FILE, sha256=hashlib.sha256(self.body).hexdigest(), size=len(self.body))
            return dict(args, state="succeeded", artifacts=[meta])
        self.assertEqual(action, "read_artifact")
        self.assertEqual(args["job_id"], self.args["job_id"])
        data = self.download[args["offset"]:args["offset"] + args["limit"]]
        return dict(data=base64.b64encode(data))

    def test_real_node_command_and_verified_candidate_archives(self):
        import os
        subprocess.run([sys.executable, "-B", str(Path(adapter.__file__).resolve()), "package",
                        "obsidian", "local", "linux", "windows"], cwd=self.fixture.repo,
                       env=dict(os.environ, LOOM_BUILD_VERSION=self.task["version"]), check=True)
        self.body = self.download = (self.fixture.repo / adapter.FILE).read_bytes()
        output = io.BytesIO()
        adapter.dispatch(self.task, self.cfg, output)
        output.seek(0)
        spec = dict(self.task, packages=["app/obsidian"], repo="loom-oi")
        with tempfile.TemporaryDirectory() as tmp:
            rows = registry_build._read_output(output, Path(tmp), spec, self.fixture.policy)
        self.assertEqual([r["manifest"]["platform"] for r in rows], ["linux", "windows"])
        self.assertEqual(self.args["commit"], self.task["commit"])
        self.assertEqual(self.args["version"], self.task["version"])

    def test_corrupt_second_chunk_and_route_changes_produce_no_output(self):
        self.download = self.body[:-1] + b"y"
        out = io.BytesIO()
        with self.assertRaisesRegex(Refusal, "artifact_corrupt"):
            adapter.dispatch(self.task, self.cfg, out)
        with self.assertRaises(Refusal):
            adapter.dispatch(dict(self.task, source="other/loom-oi"), self.cfg, out)
        self.assertEqual(out.getvalue(), b"")
