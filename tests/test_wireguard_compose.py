"""Compose configuration checks without a daemon or live site."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest
from unittest.mock import patch

from providers import edge_runtime as rt


ROOT = Path(__file__).resolve().parents[1]


class WireGuardCompose(unittest.TestCase):
    def config(self, cluster=False, overlay=False, url="https://gateway.test"):
        cmd = [shutil.which("docker-compose")] if shutil.which("docker-compose") else ["docker", "compose"]
        if not shutil.which(cmd[0]):
            self.skipTest("requires Docker Compose CLI")
        name = "compose.cluster" if cluster else "compose"
        cmd.extend(["-f", name + ".yaml"])
        if overlay:
            cmd.extend(["-f", name + ".wireguard.yaml"])
        env = dict(os.environ, LOOM_DEVOPS_MANAGER_URL=url, COMPOSE_DISABLE_ENV_FILE="1")
        output = subprocess.run([*cmd, "config", "--format", "json"], capture_output=True, timeout=20,
                                cwd=ROOT, env=env, check=True)
        return json.loads(output.stdout)["services"]

    def test_overlays_opt_in_manager_only(self):
        for cluster in (False, True):
            before = self.config(cluster)
            after = self.config(cluster, True)
            managers = ("devops-a", "devops-b") if cluster else ("devops",)
            self.assertEqual(before.keys(), after.keys())
            for name, service in after.items():
                with self.subTest(cluster=cluster, service=name):
                    self.assertNotIn("NET_ADMIN", before[name].get("cap_add", []))
                    self.assertNotIn("LOOM_MANAGER_WIREGUARD", before[name].get("environment", {}))
                    if "build" in service:
                        self.assertEqual(service["build"]["args"]["DEVOPS_BUNDLE_WIREGUARD"], "1")
                        self.assertEqual(service["build"]["args"]["DEVOPS_BUNDLE_FRPC"], "1")
                    if name not in managers:
                        self.assertNotIn("NET_ADMIN", service.get("cap_add", []))
                        self.assertNotIn("LOOM_MANAGER_WIREGUARD", service.get("environment", {}))
                        if name != "seed":
                            self.assertEqual(service, before[name])
                        continue
                    self.assertEqual(set(service["cap_add"]), {"SETUID", "SETGID", "SETPCAP", "NET_ADMIN"})
                    self.assertEqual(service["cap_drop"], ["ALL"])
                    self.assertEqual(service["command"], ["serve"])
                    self.assertTrue(service["read_only"])
                    self.assertFalse(service.get("privileged"))
                    self.assertNotEqual(service.get("network_mode"), "host")
                    self.assertEqual(service["networks"], before[name]["networks"])
                    self.assertEqual(service["volumes"], before[name]["volumes"])
                    self.assertIn("no-new-privileges:true", service["security_opt"])
                    self.assertEqual(service["environment"]["LOOM_MANAGER_WIREGUARD"], "1")
                    check = service["healthcheck"]["test"][1:]
                    for cmd in (service["entrypoint"], check):
                        self.assertEqual(cmd[0], "/usr/bin/setpriv")
                        self.assertIn("--reuid=10001", cmd)
                        self.assertIn("--regid=10001", cmd)
                        self.assertIn("--clear-groups", cmd)
                    for option in ("--bounding-set", "--inh-caps", "--ambient-caps"):
                        self.assertIn(option + "=-all,+net_admin", service["entrypoint"])
                        self.assertIn(option + "=-all", check)
            with self.assertRaises(subprocess.CalledProcessError):
                self.config(cluster, True, "")

    @patch.dict(os.environ, LOOM_MANAGER_WIREGUARD="1")
    @patch.object(rt, "manager_caps")
    @patch.object(rt.subprocess, "run")
    def test_gateway_releases_capability_on_success_and_failure(self, run, caps):
        run.return_value = subprocess.CompletedProcess([], 0, stdout=b"result")
        self.assertEqual(rt.wg_command("ip", "-j", "link", "show"), b"result")
        self.assertEqual([c.args for c in caps.call_args_list], [(True,), (False,)])
        caps.reset_mock()
        run.side_effect = subprocess.TimeoutExpired("wg", 5)
        with self.assertRaisesRegex(rt.Invalid, "wireguard_config_failed"):
            rt.wg_command("wg", "pubkey")
        self.assertEqual([c.args for c in caps.call_args_list], [(True,), (False,)])
        with self.assertRaisesRegex(rt.Invalid, "wireguard_permission"):
            rt.wg_command("unrelated")
        self.assertEqual(run.call_count, 2)


if __name__ == "__main__":
    unittest.main()
