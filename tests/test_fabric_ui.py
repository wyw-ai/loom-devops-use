"""Browser regression against the isolated real manager, DNS, executor and FRP fixture.

Requires LOOM_PG_BIN, LOOM_TEST_FRP, Chrome and Playwright. No RA or model needed.
"""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import time
import unittest


class FabricUI(unittest.TestCase):
    @unittest.skipUnless(os.getenv("LOOM_TEST_FRP") and os.getenv("LOOM_PG_BIN"),
                         "requires unpacked FRP and PostgreSQL")
    def test_network_and_application(self):
        import ra_fabric as workflow
        import ra_fabric_site as site
        node = shutil.which("node")
        script = Path(__file__).with_suffix(".cjs")
        module = os.getenv("LOOM_PLAYWRIGHT_MODULE", "playwright")
        if not node or subprocess.run(
            [node, "-e", "require.resolve(process.argv[1])", module],
            cwd=script.parent, stderr=subprocess.DEVNULL,
        ).returncode:
            self.skipTest("requires installed Playwright or LOOM_PLAYWRIGHT_MODULE")
        with TemporaryDirectory() as temp, ExitStack() as stack:
            root = Path(temp) / "site"
            frp = Path(os.environ["LOOM_TEST_FRP"]).resolve()
            db, ports, _, operator = site.start(stack, root, frp)
            origin = f"http://127.0.0.1:{ports[0]}"
            cfg = dict(origin=origin, operator=operator, control=ports[2], business=ports[1])
            env = {k: v for k, v in os.environ.items() if k.upper() in (
                "PATH", "WINDIR", "SYSTEMROOT", "TEMP", "TMP", "USERPROFILE", "HOME", "NODE_PATH",
                "LOOM_PLAYWRIGHT_MODULE", "LOOM_BROWSER_EXECUTABLE")}
            proc = subprocess.Popen(
                [node, str(script.resolve())], cwd=root, env=env, stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, encoding="utf8")
            try:
                proc.stdin.write(json.dumps(cfg))
                proc.stdin.close()
                # Only launch the reviewed loopback runtime. Never execute a downloaded
                # command in the test runner or grant the browser service-manager access.
                deadline = time.monotonic() + 40
                while not (root / "ready").exists() and proc.poll() is None and time.monotonic() < deadline:
                    time.sleep(.12)
                if (root / "ready").exists():
                    edge = workflow.install(root, stack, origin, operator, frp)
                    workflow.verify_edge(origin, operator, edge)
                    (root / "connected").touch()
                proc.wait(timeout=95)
                if proc.returncode:
                    states = [(o["action"], o["status"], o.get("code")) for o in db.all("operation").values()]
                    self.fail(proc.stderr.read() + str(states))
                from manager.edge_control import desired
                for key in ("routes", "lines", "edges", "zones"):
                    self.assertFalse(desired(db)[key], key)
                self.assertEqual(len(db.all("deployment")), 1)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=8)
                proc.stderr.close()
