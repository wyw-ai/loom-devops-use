"""Exercise the rendered console with a local Playwright installation and no site."""

import os
from pathlib import Path
import shutil
import subprocess
import unittest

from web.page import render


class OnboardUI(unittest.TestCase):
    def run_browser(self, scenario):
        node = shutil.which("node")
        script = Path(__file__).with_suffix(".cjs")
        if scenario == "sources":
            script = script.with_name("test_source_ui.cjs")
        if scenario == "binding":
            script = script.with_name("test_github_binding_ui.cjs")
        if scenario == "builds":
            script = script.with_name("test_builds_ui.cjs")
        if scenario == "lifecycle":
            script = script.with_name("test_lifecycle_ui.cjs")
        if scenario == "hosts":
            script = script.with_name("test_hosts_ui.cjs")
        module = os.getenv("LOOM_PLAYWRIGHT_MODULE", "playwright")
        if not node or subprocess.run(
            [node, "-e", "require.resolve(process.argv[1])", module],
            cwd=script.parent,
            stderr=subprocess.DEVNULL,
        ).returncode:
            self.skipTest("requires installed Playwright or LOOM_PLAYWRIGHT_MODULE")
        env = dict(os.environ)
        env.pop("LOOM_DEVOPS_DATABASE_URL", None)
        result = subprocess.run(
            [node, str(script), scenario],
            cwd=script.parent,
            env=env,
            input=render(),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_registration_and_internal_github_publish(self):
        self.run_browser("register")

    def test_multi_application_selection_and_shared_dependencies(self):
        self.run_browser("multi")

    def test_github_publish_on_mobile(self):
        self.run_browser("github")

    def test_create_and_edit_environment(self):
        self.run_browser("environment")

    def test_update_check_and_release_origins(self):
        self.run_browser("sources")

    def test_application_offers_across_environments(self):
        self.run_browser("offers")

    def test_github_app_binding(self):
        self.run_browser("binding")

    def test_build_targets_receipts_and_downloads(self):
        self.run_browser("builds")

    def test_artifacts_releases_registry_and_download_delivery(self):
        self.run_browser("lifecycle")

    def test_hosts_enrollment_membership_and_placement(self):
        self.run_browser("hosts")
