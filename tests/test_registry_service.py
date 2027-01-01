"""The subscription is descriptive. Start only the local lane that the seed owns."""
from pathlib import Path
import json
import os
import socket
import tempfile
import unittest
from copy import deepcopy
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

    def test_private_profile_pins_repository_and_needs_a_live_subscription(self):
        from catalog import build, worker_profiles
        profiles = {"reader": build.App("runtime", "workers/read", owner="example", platforms=("linux",))}
        self.enterContext(patch.dict(build.APPS, profiles))
        self.enterContext(patch.dict(worker_profiles.PROFILES, profiles, clear=True))
        site = dict(standard_oi={"version": 1}, grants={"console": {}, "agent": {}, "custom": {}})
        service.configure(site, self.lane)
        cfg = site["distributions"]["local"]
        policy = service.policy_for(self.lane)
        repo = "https://github.com/example/runtime"
        rule = policy["repositories"]["runtime"]
        self.assertEqual(cfg["github_app_sources"], {"app/reader": repo})
        self.assertEqual(rule, dict(repository="example/runtime", visibility="private", github_app=True,
                                   managed=["app/reader"], channels=["server"], app=["reader"], bundle=[],
                                   platforms={"reader":["linux"]}, required_platforms={"app/reader":["linux"]}))
        self.assertIn("runtime", policy["source_build"]["repositories"])
        self.assertEqual(site["grants"]["custom"], {})
        for role in ("agent", "console"):
            self.assertIn("app/reader", site["grants"][role]["packages"])
        before = deepcopy((policy, site))
        service.assemble_profiles(policy, cfg, ["server"])
        self.assertEqual((policy, site), before)
        source = dict(enabled=True, url="https://github.com/example/catalog",
                      _registry={repo:["app/reader"], "https://github.com/other/runtime":["app/reader"]})
        registry_recipes.materialize(site, {"local-alias":source})
        self.assertEqual(cfg["build_sources"], {"app/reader":[repo]})
        source["enabled"] = False
        registry_recipes.materialize(site, {"local-alias":source})
        self.assertEqual(cfg["build_sources"], {})

    def test_projection_rejects_conflicts_without_modifying_custom_policy(self):
        policy = service.policy_for(self.lane)
        cfg = self.site["distributions"]["local"]
        key = next(iter(cfg["github_app_sources"]))
        slug = cfg["github_app_sources"][key].rsplit("/", 1)[1]
        for channels in ([], ["*"], ["other"]):
            with self.assertRaises(Refusal):
                service.assemble_profiles(policy, cfg, channels)
        for target, name, value in (
                (policy["repositories"][slug], "repository", "other/" + slug),
                (policy["repositories"][slug], "managed", []),
                (cfg["github_app_sources"], key, "https://github.com/other/" + slug)):
            with patch.dict(target, {name:value}):
                before = deepcopy((policy, cfg))
                with self.assertRaisesRegex(Refusal, "registry_binding_changed"):
                    service.assemble_profiles(policy, cfg, ["server"])
                self.assertEqual((policy, cfg), before)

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
