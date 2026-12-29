"""Exercise OI receipts and dynamic, non-public binding files for local services."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from host import seed_apps
from sdk.contract import Refusal
from sdk.manifest import snapshot
from start import save


class TestSeedApps(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.dev = self.root / "devops"
        self.folder = self.root / "repo"
        self.folder.mkdir()
        cfg = dict(oic_binary=str(self.root / "oic"), oic_config=str(self.root / "oic.yaml"))
        self.runtime = seed_apps.Apps(self.dev, cfg, "isolated")
        self.addCleanup(self.runtime.close)

    def test_consumer_actions_are_separate_from_installation(self):
        profile = seed_apps.oi_profile(self.dev, "isolated")
        self.assertFalse(self.dev.exists())
        self.assertFalse((self.root / "services").exists())
        grants = {g["app"]: g["actions"] for g in profile["grants"]}
        self.assertIn("search_packages", grants["registry"])
        self.assertNotIn("publish_package", grants["registry"])
        self.assertIn("search_memory", grants["memory-use"])
        self.assertNotIn("apply_limits", grants["memory-use"])

    def test_memory_release_is_immutable_and_bound_to_its_instance(self):
        (self.folder / "memorylib").mkdir()
        save(self.folder / "memory_use.py", "pass")
        save(self.folder / "app.yaml", dict(version=1, app=dict(code="memory-use"),
             runtime=dict(command=["python", "-B", "memory_use.py"])))
        save(self.folder / "unrelated", "not in the package")
        original = snapshot(self.folder)
        release = self.runtime.build("memory", self.folder, "memory")
        self.assertEqual(original, snapshot(self.folder))
        home = self.root / "services" / "memory"
        self.assertFalse((home / release / "unrelated").exists())
        self.assertEqual(release, self.runtime.build("memory", self.folder, "memory"))
        payload = dict(action="apply", unit="memory", artifact=release)
        with patch.object(seed_apps.local_oic, "reconcile") as reconcile:
            self.runtime.execute("memory", self.folder, payload)
            cfg, intent, code, digest = reconcile.call_args.args
            self.assertEqual((intent, code, digest), ("apply", "memory-use", release))
            ref, identity = seed_apps._identity(code)
            policy = cfg["config"]["grants"][0]
            self.assertEqual((policy["instance_ref"], policy["access_identity"]), (ref, identity))
            self.assertEqual(Path(cfg["config"]["db"]).parent, home)
            save(home / release / "memory_use.py", "changed")
            with self.assertRaisesRegex(Refusal, "artifact_changed"):
                self.runtime.execute("memory", self.folder, payload)
            reconcile.assert_called_once()

    def test_chat_uses_allocated_store_and_shared_bus(self):
        home = self.root / "services" / "chat"
        home.mkdir(parents=True)
        aid = "alloc-" + "d" * 24
        storage = self.dev / "allocations" / (aid + ".url")
        storage.parent.mkdir(parents=True)
        save(storage, "postgresql://local/allocated")
        payload = dict(action="apply", bindings=dict(journal=dict(allocation=aid)),
                       binding_files=dict(storage=str(storage)))
        with patch.dict(os.environ, {"LOOM_REDIS_URL": "redis://local/shared"}):
            config = self.runtime._config(home, "chat", payload)
            self.assertEqual(Path(config["database_url_file"]).read_text(), storage.read_text())
            self.assertEqual(Path(config["redis_url_file"]).read_text(), "redis://local/shared")
            self.assertEqual(config["redis_stream"], "loom:isolated:events")
            self.assertNotIn("postgresql://", json.dumps(config))
            self.assertNotIn("redis://", json.dumps(config))
            token = Path(config["token_file"])
            value = token.read_bytes()
            self.runtime._config(home, "chat", payload)
            self.assertEqual(token.read_bytes(), value)
            with self.assertRaisesRegex(Refusal, "allocation_missing"):
                self.runtime._config(home, "chat", dict(payload, binding_files=dict(storage=str(token))))
            save(storage, "postgresql://local/other")
            with self.assertRaisesRegex(Refusal, "binding_changed"):
                self.runtime._config(home, "chat", payload)

    def test_no_execution_for_unknown_profile_or_unit(self):
        with self.assertRaisesRegex(Refusal, "unknown_recipe"):
            self.runtime.build("custom", self.folder, "memory")
        with self.assertRaisesRegex(Refusal, "unexpected_unit"):
            self.runtime.build("memory", self.folder, "extra")
