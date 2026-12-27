"""Exercise the packaged console with a local, read-only adoption fixture."""

import os
from pathlib import Path
import shutil
import subprocess
import unittest

from web.page import render


class DeploymentReviewUI(unittest.TestCase):
    def test_observed_units_sources_and_release_preconditions(self):
        script = Path(__file__).with_suffix(".cjs")
        node = shutil.which("node")
        module = os.getenv("LOOM_PLAYWRIGHT_MODULE", "playwright")
        if not node or subprocess.run(
            [node, "-e", "require.resolve(process.argv[1])", module],
            cwd=script.parent, capture_output=True,
        ).returncode:
            self.skipTest("requires installed Playwright or LOOM_PLAYWRIGHT_MODULE")
        env = os.environ.copy()
        env.pop("LOOM_DEVOPS_DATABASE_URL", None)
        result = subprocess.run(
            [node, str(script)], input=render(), capture_output=True, text=True,
            cwd=script.parent, env=env, encoding="utf-8", timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
