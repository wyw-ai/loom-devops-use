"""Run the self-contained store in an isolated browser, never a live DevOps instance."""
import os
from pathlib import Path
import shutil
import subprocess
import unittest

from web.page import render


class StoreUI(unittest.TestCase):
    def test_catalog_subscriptions_install_and_followup(self):
        node = shutil.which("node")
        script = Path(__file__).with_suffix(".cjs")
        module = os.getenv("LOOM_PLAYWRIGHT_MODULE", "playwright")
        if not node or subprocess.run(
            [node, "-e", "require.resolve(process.argv[1])", module],
            cwd=script.parent, stderr=subprocess.DEVNULL,
        ).returncode:
            self.skipTest("requires Playwright or LOOM_PLAYWRIGHT_MODULE")
        env = dict(os.environ)
        env.pop("LOOM_DEVOPS_DATABASE_URL", None)
        result = subprocess.run(
            [node, str(script)], cwd=script.parent, env=env, input=render(), text=True,
            timeout=75, capture_output=True, encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
