import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from host import catalog, native
from manager import cluster
from manager.state import Store
from release import build
from sdk.contract import Refusal
from start import save


class ExistingSite(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        home = Path(folder.name).resolve()
        self.db = Store(home / "state")
        self.addCleanup(self.db.close)
        self.home = home
        save(home / "bus.token", "f" * 64)
        self.agent = dict(actions=["*"], projects=["devops"], sources=["proxy"], environments=["server"])
        save(self.db.path / "site.json", dict(version=1, environments=dict(server=dict(slots={})),
             sources=dict(proxy=dict(project="devops", revisions={})),
             grants=dict(agent=self.agent, operator=dict(**self.agent, approvals=["*"], deployments=["*"]))))
        self.db.put("project", "devops", dict(project="devops", source="proxy",
                                             revision=1, manifest="deploy/deployment.yaml"))
        env = patch.dict(os.environ, LOOM_CLUSTER_NODES="a,b", LOOM_NATIVE_SITE=str(self.db.path),
                         LOOM_NATIVE_HOME=str(home))
        env.start()
        self.addCleanup(env.stop)

    def test_adopt_preserves_proxy_and_access(self):
        build(self.home / "build")
        data = (self.home / "build/manager.zip").read_bytes()
        original = self.db.site_id
        mask = os.umask(0o077)
        self.addCleanup(os.umask, mask)
        with patch("sys.stdin") as stream:
            stream.buffer = io.BytesIO(data)
            staged = native.run(["adopt", "operator", "v1", "server=a"])
        self.assertEqual(staged["site"], str(original))
        self.assertFalse((self.home / "enabled").exists())
        self.assertEqual(self.db.base_site()["grants"]["agent"], self.agent)
        self.assertEqual(self.db.get("project", "devops")["source"], "proxy")
        self.assertEqual(self.db.site()["environments"]["server"]["executor"], "a")
        oid = native.run(["activate"])["operation_id"]
        self.assertEqual(native.run(["activate"])["operation_id"], oid)
        cluster.tick(self.db, "a", "check", staged["artifact"])
        op = self.db.get("operation", oid)
        self.assertEqual(op["deployment"], catalog.DEPLOYMENT)
        self.assertEqual(op["rollout"]["remaining"], ["b", "a"])
        self.assertEqual(op["rollout"]["artifact"], staged["artifact"])
        with patch("sys.stdin") as stream:
            stream.buffer = io.BytesIO(data)
            native.run(["stage", "v2"])
        self.assertEqual(self.db.site()["sources"]["devops"]["current"], "v2")

    def test_requires_existing_site_and_exact_authorization(self):
        for actor, bindings in [("operator", {}), ("operator", {"server": "x"}),
                                ("other", {"server": "b"})]:
            with self.assertRaises(Refusal):
                native.prepare(self.db, self.home, actor, bindings)
        site = self.db.base_site()
        site["grants"]["agent"]["projects"] = ["*"]
        save(self.db.path / "site.json", site)
        with self.assertRaises(Refusal):
            native.prepare(self.db, self.home, "operator", {"server": "a"})
        self.assertNotIn("local", self.db.site()["environments"])

    def test_three_equivalent_executors_require_explicit_pool(self):
        with patch.dict(os.environ, LOOM_CLUSTER_NODES="a,b,c"):
            site = native.prepare(self.db, self.home, "operator", {"server":"a,c,b"})
            self.assertEqual(site["environments"]["server"]["executors"], ["a","c","b"])
            for invalid in ("a,b,a", "b,d", "", "a,,b"):
                with self.assertRaisesRegex(Refusal, "executor_binding_required"):
                    native.prepare(self.db, self.home, "operator", {"server":invalid})
