"""Check new-site network opt-in, authenticated callbacks and original permissions."""
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch
import urllib.request

from host import catalog
from providers.edge_runtime import Invalid, state_lock
from sdk.contract import Refusal
from start import edge_profile, exchange, read, save, call


def available():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def exercise(home, tmp):
    """Check the same eight agent actions, plus separately authorized enrollment."""
    run = read(home / "running.json")
    def action(verb, **args):
        return call(home, run, verb, args)

    def change(kind, **changes):
        row, = action("options", intent=kind)["items"]
        plan = action("preview", ref=row["ref"], changes=changes)
        assert plan["state"] == "ready", plan.get("code")
        assert plan["approval"] == "approved"
        result = action("apply", plan_ref=plan["plan_ref"], confirm=True)
        assert result["status"] == "succeeded", result["status"]

    port = run["edge_control"]["ports"][0]
    change("edge_add", edge="east", address="127.0.0.1", control_port=available(), environment="local", transport="frp_tcp")
    change("route_set", edge="east", endpoint="web", protocol="http", port=port)
    assert not action("inspect", view="network")["can_issue_installer"]
    payload = dict(action="edge_installer", input=dict(edge="east"))
    def installer(name):
        return exchange(run["port"], "/v1/call", payload, (home / name).read_text("ascii"))
    try:
        installer("oi.token")
    except Refusal as exc:
        assert exc.code == "denied"
    else:
        raise AssertionError("agent was able to issue an invitation")
    invite = installer("console.token")
    with urllib.request.urlopen(invite["script_url"], timeout=3) as response:
        script = response.read()
    assert sha256(script).hexdigest() == invite["sha256"]
    directory = re.search(r"\.loom-edge-east-[0-9]+", invite["install_script"])
    assert directory
    state = tmp / directory[0]
    # Exercise the actual enrollment script without carrying a code in test reports.
    installer = subprocess.run([sys.executable, "-I", "-B", "-"], cwd=tmp, capture_output=True,
                               input=invite["install_script"].encode(), timeout=25)
    assert installer.returncode == 0 and json.loads(installer.stdout)["status"] == "started"
    try:
        until = time.monotonic() + 45
        while time.monotonic() < until:
            net = action("inspect", view="network")
            if net["routes"][0]["status"] == "ready":
                with closing(HTTPConnection("127.0.0.1", port, timeout=4)) as conn:
                    conn.request("GET", "/health")
                    response = conn.getresponse()
                    assert response.status == 200
                    proof = json.load(response)
                    assert proof["application"] == "hello" and proof["version"] == "v1"
                    return
            time.sleep(.25)
        raise AssertionError(net["routes"][0]["status"])
    finally:
        marker = state / "stop"
        marker.touch()
        until = time.monotonic() + 20
        while time.monotonic() < until:
            time.sleep(.2)
            if not marker.exists():
                try:
                    state_lock(state).close()
                except Invalid:
                    continue
                time.sleep(.2)
                break
        else:
            raise AssertionError("installed edge did not release its state")


class NetworkBootstrap(unittest.TestCase):
    def test_opt_in_explicit_https_and_reserved_ports(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(edge_profile())
        for url in ("http://host", "https://user@edge.test", "https://edge.test/p", "https://x:0",
                    "https://x?foo", "https://x:65536"):
            with self.subTest(url), patch.dict(os.environ, {"LOOM_DEVOPS_MANAGER_URL": url}, clear=True):
                with self.assertRaisesRegex(Refusal, "edge_manager_url_required"):
                    edge_profile()
        for port in ("0", "22", "7000", "65533", "65536", "8850", "3306", "5432", "bad"):
            with self.subTest(port), patch.dict(os.environ, {"LOOM_DEVOPS_MANAGER_URL": "https://mgr.test",
                              "LOOM_DEVOPS_RESERVED_PORTS": "3306", "LOOM_DEVOPS_EDGE_PORTS": port}, clear=True):
                with self.assertRaisesRegex(Refusal, "edge_port_denied"):
                    edge_profile(compose=True)

    def test_compose_new_only_and_never_regrant(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            home = Path(tmp).resolve()
            digest = sha256(b"test").hexdigest()
            env = dict(LOOM_DEVOPS_MANAGER_URL="https://mgr.test:443/", LOOM_DEVOPS_EDGE_PORTS="8080,8443")
            for new in (True, False):
                site = home / str(new)
                (site / "packages").mkdir(parents=True)
                (site / "packages" / (digest + ".zip")).write_bytes(b"test")
                path = site / "site/site.json"
                with patch.dict(os.environ, env if new else {}):
                    catalog.install(site, "v1", digest)
                config = read(path)
                if not new:
                    with patch.dict(os.environ, env), self.assertRaisesRegex(Refusal, "configuration_changed"):
                        catalog.install(site, "v2", digest)
                    self.assertEqual(config, read(path))
                    continue
                edge = config["edge_control"]
                self.assertEqual(edge["manager_url"], "https://mgr.test:443")
                self.assertEqual(edge["ports"], [8080, 8443])
                self.assertIn(65533, edge["reserved_ports"])
                self.assertFalse(edge["allow_loopback"])
                agent = config["grants"]["agent"]
                op = config["grants"]["operator"]
                for category in ("actions", "approvals"):
                    self.assertIn("edge_installer", op[category])
                    self.assertNotIn("edge_installer", agent[category])
                    self.assertIn("manage_network", agent[category])
                    self.assertIn("set_ingress", agent[category])
                    op[category].remove("edge_installer")
                agent["zones"] = ["app.test"]
                save(path, config)
                with patch.dict(os.environ, env):
                    catalog.install(site, "v2", digest)
                self.assertEqual(read(path)["grants"], config["grants"])

    @unittest.skipUnless(all(os.getenv(v) for v in ("LOOM_PG_BIN", "LOOM_DEVOPS_WHEELS", "LOOM_EDGE_FRP_DIR")),
                         "set isolated local PG binaries, offline wheels and FRP directory")
    def test_real_loopback_demo_restart_and_tunnel(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            home = root / "site"
            env = dict(os.environ, LOOM_DEVOPS_HOME=str(home), LOOM_DEVOPS_EDGE_PORTS=str(available()))
            env.pop("LOOM_DEVOPS_MANAGER_URL", None)
            cli = Path(__file__).resolve().parents[1] / "start.py"
            def command(*args):
                return json.loads(subprocess.check_output(
                    [sys.executable, "-I", "-B", cli, *args], cwd=root, env=env, timeout=300))
            try:
                ready = command("demo", "--edge-local", "--offline", "--port", "0")
                self.assertTrue(ready["edge_control"]["loopback_only"])
                self.assertEqual(ready["edge_control"]["manager_url"] + "/", ready["url"])
                command("down")
                restarted = command("up", "--offline", "--port", "0")
                self.assertEqual(ready["url"], restarted["url"])
                self.assertEqual(ready["example"]["url"], restarted["example"]["url"])
                exercise(home, root)
            finally:
                command("down")
