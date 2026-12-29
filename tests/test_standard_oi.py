"""Offline checks for the release supplied with the standard OI composition."""
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from host import standard
from providers.runtime import command
from sdk.applications import application_spec
from sdk.contract import Refusal


class TestStandardOI(unittest.TestCase):
    def setUp(self):
        private = tempfile.TemporaryDirectory()
        self.addCleanup(private.cleanup)
        self.home = Path(private.name)
        self.identities = {key: {"app": key, "realm": "trial"} for key in standard.UNITS}

    def test_reusable_sources_and_dependencies(self):
        def derive():
            return standard.configure(self.home, {}, "trial", self.identities)
        site = derive()
        self.assertEqual(site, derive())
        env = site["environments"]["local"]
        self.assertEqual(set(site["sources"]), set(env["store_bindings"].values()))
        self.assertNotEqual(site["grants"]["agent"]["token_env"], site["grants"]["console"]["token_env"])
        self.assertNotIn("token", json.dumps(site["sources"]))
        for app in standard.UNITS:
            src = site["sources"][env["store_bindings"]["loom/" + app]]
            root = Path(src["revisions"][src["current"]]["path"])
            self.assertEqual(standard.snapshot(root), src["revisions"][src["current"]]["digest"])
            application_spec(root, src["manifest"], app, src["delivery"])
        doc = standard.declaration("ra")
        self.assertEqual(doc["dependencies"]["oi"]["share"], "loom.oi/server")
        self.assertTrue(doc["dependencies"]["db"]["allocate"])
        self.assertEqual(doc["dependencies"]["bus"]["share"], "loom.events/bus")

    def test_seed_recipes_only_prepare_public_sources(self):
        from manager.store_sources import default
        recipes = json.loads((standard.DEV / "catalog/seed.json").read_bytes())
        apps = {row["id"]: row for row in default()["items"]}
        declared = {r["id"] for r in recipes if r.get("driver")}
        self.assertEqual(declared | set(standard.UNITS), set(apps["loom-full"]["members"]))
        for recipe in recipes:
            self.assertFalse(recipe.get("requires_login"))
            if recipe.get("driver"):
                source = apps[recipe["id"]]["source"]
                self.assertEqual(recipe["repository"], source["repository"])
                self.assertEqual(recipe["manifest"], source["manifest"])
            else:
                self.assertTrue(recipe.get("included"))

    def test_never_adopt_a_foreign_directory(self):
        original = self.home / "site.json"
        original.write_text("{}", encoding="utf8")
        with self.assertRaisesRegex(Refusal, "reserved_for_existing_site"):
            standard.serve(self.home, {"version": 1}, threading.Event())
        self.assertEqual(original.read_text(), "{}")
        self.assertFalse((self.home / "site.id").exists())

    def test_pin_and_missing_grant_do_not_self_repair(self):
        file = self.home / "connection.json"
        standard.pin(file, "original")
        with self.assertRaisesRegex(Refusal, "binding_changed"):
            standard.pin(file, "different")
        self.assertEqual(standard.read(file), "original")
        with self.assertRaisesRegex(Refusal, "credential_missing"):
            standard.credential(self.home / "missing.token", required=True)

    def test_operator_packages_cannot_shadow_base(self):
        with self.assertRaisesRegex(Refusal, "reserved_package"):
            standard.configure(self.home, {"packages": {"ra": {}}}, "trial", self.identities)

    def test_skips_confirmed_install_and_never_confirms_blocked(self):
        for state in ("no_change", "blocked"):
            with patch.object(standard, "call", side_effect=[{"items":[{"ref":"one"}]}, {"state":state}]) as call:
                if state == "no_change":
                    self.assertEqual(standard.install(1, "ra"), "reused")
                else:
                    with self.assertRaisesRegex(Refusal, "installation_blocked"):
                        standard.install(1, "ra")
                self.assertEqual([c.args[1] for c in call.call_args_list], ["options", "preview"])

    def test_control_credentials_are_not_build_inputs(self):
        private = ["DEEPSEEK_API_KEY", "LOOM_REDIS_URL", "LOOM_SEED_PG_ADMIN_URL", "LOOM_DEVOPS_DATABASE_URL",
                   "LOOM_DEVOPS_LOCAL_AGENT", "LOOM_DEVOPS_LOCAL_CONSOLE"]
        with patch.dict(os.environ, dict.fromkeys(private, "must-not-leak")):
            result = command([sys.executable, "-I", "-B", "-c",
                              f"import os;print(any(key in os.environ for key in {private!r}))"])
            self.assertEqual(result.strip(), "False")

    def test_completion_breakdown_is_limited_to_verified_full_installs(self):
        from manager.store import _receipt
        partial = dict(operation_id="op-test", intent="install", status="succeeded", partial=True, steps=[
            dict(id="app", kind="app", state="reuse"), dict(id="agent", kind="app", state="succeeded")])
        self.assertNotIn("completion", _receipt(partial))
        self.assertNotIn("completion", _receipt(dict(partial, status="running", partial=False)))
        result = _receipt(dict(partial, partial=False, updated_at=13))["completion"]
        self.assertEqual(result["reused"], ["app"])
        self.assertEqual(result["installed"], ["agent"])
        self.assertEqual(result["checked_at"], 13)

    def test_custom_entry_is_not_a_shell_command_or_a_path(self):
        self.assertEqual(standard.catalog_item("ra"), "loom/ra")
        self.assertEqual(standard.catalog_item("team/wiki"), "team/wiki")
        for target in ("", "team/", "../wiki", "/tmp/tool", "team/a/b", "a b", "a;stop"):
            with self.assertRaises(Refusal):
                standard.catalog_item(target)

    def test_missing_app_keeps_the_management_plane_available(self):
        runtime = object.__new__(standard.Runtime)
        runtime.reused, runtime.issues = set(), {}
        runtime.root, runtime.cfg = self.home, dict(port=8850)
        def apply(port, app):
            if app not in standard.BASE:
                raise Refusal("store_binding_required")
            return "reused"
        with patch.object(runtime, "probe", return_value=True), patch.object(standard, "install", apply):
            runtime.bootstrap("team/wiki")
        status = json.loads(standard.read(self.home / "status.json"))
        self.assertEqual(status["state"], "needs_attention")
        self.assertEqual(status["code"], "store_binding_required")
        self.assertEqual(list(sorted(status["components"])), sorted(standard.BASE))

    def test_reboot_never_needs_the_store_for_running_base_components(self):
        from unittest.mock import Mock
        runtime = object.__new__(standard.Runtime)
        runtime.root, runtime.cfg = self.home, dict(port=8850)
        runtime.issues, runtime.reused = {}, set()
        runtime.ids = self.identities
        runtime.sources = {app: "pinned" for app in self.identities}
        deps, releases = {}, {}
        for app in standard.UNITS:
            deps[standard.deployment_ref("local", app)] = dict(project=app, state="running",
                release_id=app, bindings={"db":dict(allocation="missing")})
            releases[app] = dict(source="standard-" + app, digest="pinned",
                artifacts={standard.UNITS[app]:standard.digest(runtime.ids[app])})
        records = {"deployment":deps, "release":releases}
        db = Mock()
        db.get.side_effect = lambda table, name, **kw: records[table][name]
        runtime.ra = None
        with patch.object(runtime, "probe", return_value=True), patch.object(standard, "install") as install:
            runtime.resume(db)
            runtime.bootstrap("ra")
            install.assert_not_called()
        status = json.loads(standard.read(self.home / "status.json"))
        self.assertEqual(status["issues"], {"ra":"allocation_missing"})
        self.assertEqual(set(status["components"]), set(standard.BASE))
        self.assertEqual(set(status["components"].values()), {"reused"})
        releases["ra"]["artifacts"]["web"] = "changed"
        runtime.issues.clear()
        with patch.object(runtime, "probe", return_value=True):
            runtime.resume(db)
        self.assertEqual(runtime.issues, {"ra":"release_changed"})
