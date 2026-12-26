"""Real console and database with five explicitly seeded heartbeat pairs."""
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import threading
import unittest
from unittest.mock import patch

from host import catalog
from manager import fabric
from tests import test_host_catalog
from web.server import server_at


class ClusterConsole(unittest.TestCase):
    def test_control_plane_members(self):
        node = shutil.which("node")
        script = Path(__file__).with_name("cluster_ui.cjs")
        module = os.getenv("LOOM_PLAYWRIGHT_MODULE", "playwright")
        if not node or subprocess.run(
            [node, "-e", "require.resolve(process.argv[1])", module],
            cwd=script.parent, stderr=subprocess.DEVNULL,
        ).returncode:
            self.skipTest("requires installed Playwright or LOOM_PLAYWRIGHT_MODULE")
        trial = test_host_catalog.SelfHosting()
        self.addCleanup(trial.doCleanups)
        trial.setUp()
        trial.finish(catalog.claim(trial.db, "v1"))
        fabric.initialize(trial.db)
        nodes = list("abcde")
        token = secrets.token_hex(24)
        env = dict(os.environ, LOOM_DISPOSABLE_TEST="1")
        env.pop("LOOM_DEVOPS_DATABASE_URL", None)
        with patch.dict(os.environ, LOOM_CLUSTER_NODES=",".join(nodes),
                        LOOM_DEVOPS_LOCAL_CONSOLE=token), server_at(trial.db, 0) as server:
            # Keep the fixture current even on slow CI machines launching Chrome.
            def beat():
                with trial.db.atomic():
                    fabric.elected(trial.db, nodes[2], "owner")
                    for table in ("members", "executor_members"):
                        for name in nodes:
                            trial.db.db.execute(
                                f"INSERT INTO loom_devops.{table} VALUES (%s,%s,'test',%s,clock_timestamp()) "
                                "ON CONFLICT (site_id,node) DO UPDATE SET seen_at=excluded.seen_at",
                                (trial.db.site_id, name, trial.one))
            beat()
            listener = threading.Thread(target=server.serve_forever, daemon=True)
            listener.start()
            try:
                with subprocess.Popen(
                    [node, str(script), f"http://127.0.0.1:{server.server_port}", str(len(nodes))],
                    cwd=script.parent, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, text=True, encoding="utf-8",
                ) as proc:
                    try:
                        proc.stdin.write(token)
                        proc.stdin.close()
                        for _ in range(60):
                            try:
                                proc.wait(1)
                                break
                            except subprocess.TimeoutExpired:
                                beat()
                        self.assertEqual(proc.poll(), 0, proc.stderr.read() if proc.poll() is not None else "timeout")
                    finally:
                        if proc.poll() is None:
                            proc.kill()
            finally:
                server.shutdown()
                listener.join(5)
