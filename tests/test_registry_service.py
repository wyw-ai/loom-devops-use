"""The subscription is descriptive. Start only the local lane that the seed owns."""
from pathlib import Path
import json
import os
import socket
import tempfile
import unittest
from unittest.mock import patch

from host import registry_service as service
from manager import distribution, registry_recipes, store_sources
from sdk.contract import Refusal


class RegistryService(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.lane = lane = Path(tmp.name).resolve()
        self.site = dict(standard_oi={"version": 1}, grants={"console": {}, "agent": {}, "other": {}})
        for key in ("ca", "credential"):
            (lane / key).write_text("test")
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        record = dict(directory=str(lane/"artifacts"), spool=str(lane/"incoming"),
                      origin="http://127.0.0.1:" + str(port), ca=str(lane/"ca"), credential=str(lane/"credential"),
                      ois="https://127.0.0.1:25221", instance_ref="test", publisher="local", channel="server")
        (lane/"connection.json").write_text(json.dumps(record))
        service.configure(self.site, lane)

    def test_reuse_and_immutable_binding(self):
        original = json.dumps(self.site)
        service.configure(self.site, self.lane)
        self.assertEqual(original, json.dumps(self.site))
        self.assertEqual(self.site["grants"]["other"], {})
        self.assertIn("bundle/workspace", self.site["grants"]["agent"]["packages"])
        self.assertNotIn("credential", original)
        self.site["distributions"]["local"]["socket"] = "another"
        with self.assertRaises(Refusal):
            service.configure(self.site, self.lane)

    def test_subscription_can_narrow_but_never_grant(self):
        row = store_sources.default()
        cfg = self.site["distributions"]["local"]
        registry_recipes.materialize(self.site, {"loom": row})
        self.assertIn("app/filesystem", cfg["build_sources"])
        row["enabled"] = False
        registry_recipes.materialize(self.site, {"loom": row})
        self.assertEqual(cfg["build_sources"], {})
        row["enabled"] = True
        path = self.lane / "registry.json"
        item = {"repository":"https://github.com/example/lib", "packages":["app/other"]}
        path.write_text(json.dumps(dict(version=1, repositories=[item])))
        registry_recipes.subscribe(row, self.lane)
        registry_recipes.materialize(self.site, {"loom": row})
        self.assertEqual(cfg["build_sources"], {})
        self.assertNotIn("_registry", store_sources.headers(row))
        item["argv"] = ["shell"]
        path.write_text(json.dumps(dict(version=1, repositories=[item])))
        with self.assertRaises(Refusal):
            registry_recipes.subscribe(row, self.lane)

    @unittest.skipIf(os.name == "nt", "the standard seed runs on Linux")
    def test_start_twice_preserves_index_and_works_without_executor(self):
        sock = self.site["distributions"]["local"]
        for i in range(2):
            with service.start(self.lane):
                recipes = distribution.remote(sock, "build_catalog")["items"]
                self.assertTrue(any(r["application"] == "filesystem" for r in recipes))
                self.assertEqual(distribution.remote(sock, "inventory")["items"], [])
                self.assertEqual((self.lane / service.SOCKET).stat().st_mode & 0o777, 0o600)
                marker = self.lane / "incoming" / "retained"
                if i:
                    self.assertEqual(marker.read_text(), "preserved")
                else:
                    marker.write_text("preserved")
            self.assertFalse(Path(sock["socket"]).exists())


if __name__ == "__main__":
    unittest.main()
