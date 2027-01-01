"""Registry assembly must preserve the existing OI identity and delivery journal."""
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from host import standard, registry_service, seed_registry, seed_sources
from manager.plan import deployment_ref
from providers.runtime import resolve
from sdk.contract import Refusal, digest, loads
from sdk.manifest import snapshot
from start import save


class TestRegistrySeed(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name).resolve()
        self.root = self.state / "devops"
        self.lane = self.state / "services/registry-lane"
        self.lane.mkdir(parents=True)
        config = dict(publisher="local", origin="http://127.0.0.1:18851", channel="server",
                      instance_ref=seed_registry.oic.instance_ref("server", "server", "registry", "registry"),
                      directory=str(self.lane / "artifacts"), spool=str(self.lane / "incoming"),
                      ois="https://127.0.0.1:25221")
        save(self.lane / "connection.json", config)
        save(self.lane / "issued.json", dict(version=1, realm="local"))
        for name in ("publish.key", "server.pem"):
            save(self.lane / name, "test-only")

    def test_private_binding_is_idempotent_and_not_an_oi_consumer_grant(self):
        self.assertEqual(seed_registry.lane_for(self.state, "local"), self.lane)
        profile = seed_registry.registry_settings(self.lane.parent / "registry", "local")
        self.assertEqual(profile["state_dir"], str(self.lane.parent / "registry/index"))
        self.assertEqual(profile["artifact_origins"], ["http://127.0.0.1:18851"])
        self.assertEqual(list(profile["publishers"].values()), ["local"])
        self.assertTrue(next(iter(profile["publishers"])).endswith(":LOOM_REGISTRY_PUBLISH"))
        with self.assertRaisesRegex(Refusal, "registry_identity_changed"):
            seed_registry.lane_for(self.state, "other")
        (self.lane / "publish.key").unlink()
        with self.assertRaisesRegex(Refusal, "registry_incomplete"):
            seed_registry.lane_for(self.state, "local")

    def test_standard_boot_installs_before_target_then_reuses(self):
        runtime = object.__new__(standard.Runtime)
        runtime.reused, runtime.issues = set(standard.BASE), {}
        runtime.root, runtime.cfg, runtime.registry = self.state, dict(port=8850), self.lane
        with patch.object(runtime, "probe", return_value=True), patch.object(
                standard, "install", return_value="installed") as install:
            runtime.bootstrap("ra")
            self.assertEqual([c.args[1] for c in install.call_args_list], ["registry", "loom/ra"])
            runtime.reused.update(["registry", "ra"])
            install.reset_mock()
            runtime.bootstrap("ra")
            install.assert_not_called()

    def test_existing_registry_uses_its_verified_original_source(self):
        self.root.mkdir()
        row = loads((standard.DEV / "catalog/seed.json").read_bytes())[0]
        self.assertEqual(row["id"], "registry")
        folder = self.state / "sources/loom-oi"
        folder.mkdir(parents=True)
        save(folder / "manifest", "pinned")
        sha = snapshot(folder)
        version = dict(origin=dict(repository=row["repository"], commit=row["commit"], verified=True),
                       path=str(folder), digest=sha)
        source = dict(current="old", revisions={"old": version})
        site = dict(sources={"standard-registry": source})
        save(self.root / "site.json", site)
        save(self.root / "registered.json", dict(site_id="test", site=digest(site)))
        marker = folder.parent / ".loom-oi.json"
        save(marker, dict(repository=seed_sources.github.canonical(row["repository"]),
                          commit=row["commit"], tree=row["tree"], digest=sha))
        new = dict(row, commit="7" * 40, tree="8" * 40)
        self.assertEqual(seed_sources.installed_inputs(self.root, "test", [new]), [row])
        self.assertEqual(seed_sources.source_path(folder.parent, row, None, None), folder)
        save(folder / "manifest", "edited")
        with self.assertRaisesRegex(Refusal, "changed_source"):
            seed_sources.source_path(folder.parent, row, None, None)

    def profiles(self):
        ids = {key: {"app": key, "realm": "local"} for key in standard.UNITS}
        ids["devops"]["sha256"] = "a" * 64
        old = standard.configure(self.root, {}, "local", ids)
        current = dict(ids, devops=dict(ids["devops"], sha256="b" * 64))
        site = standard.configure(self.root, {}, "local", current)
        registry_service.configure(site, self.lane)
        runtime = SimpleNamespace(root=self.root, cfg={}, realm="local", ids=current,
                                  recipes=SimpleNamespace(missing={}, packages={}))
        return ids, old, runtime, site

    def test_no_automatic_takeover_for_edited_grants_or_modified_artifacts(self):
        ids, old, runtime, _ = self.profiles()
        old["grants"]["agent"]["actions"].append("manage_store")
        with self.assertRaisesRegex(Refusal, "standard_site_changed"):
            seed_registry.before_upgrade(self.root, old, runtime, standard.configure)
        save(self.root / "packages/devops" / digest(ids["devops"]) / "artifact.json", {})
        with self.assertRaisesRegex(Refusal, "seed_source_changed"):
            seed_registry.before_upgrade(self.root, old, runtime, standard.configure)

    def test_existing_registry_extends_only_the_original_projection(self):
        ids, old, runtime, site = self.profiles()
        runtime.registry = self.lane
        registry_service.configure(old, self.lane, profiles=False)
        self.assertNotIn("github_app_sources", old["distributions"]["local"])
        self.assertTrue(site["distributions"]["local"]["github_app_sources"])
        self.assertEqual(seed_registry.before_upgrade(self.root, old, runtime, standard.configure), ids)
        db = Mock(site_id="local")
        db.pending.return_value = db.store_pending.return_value = {}
        db.atomic.side_effect = nullcontext
        db.get.return_value = None
        def registration(profile):
            return dict(site_id=db.site_id, site=digest(profile), console="same")
        for field, value in (("grants", dict(old["grants"], custom={})),
                             ("standard_oi", dict(old["standard_oi"], custom=True)),
                             ("distributions", dict(old["distributions"], custom={}))):
            edited = dict(old, **{field:value})
            save(self.root / "registered.json", registration(edited))
            with self.assertRaisesRegex(Refusal, "standard_site_changed"):
                seed_registry.migrate_site(db, runtime, site, edited, standard.configure, registration)
            self.assertFalse((self.root / "registry-upgrade.json").exists())
        db.put.assert_not_called()
        save(self.root / "before-registry.json", {"original": True})
        save(self.root / "registered.json", registration(old))
        save(self.root / "site.json", old)
        seed_registry.migrate_site(db, runtime, site, old, standard.configure, registration)
        self.assertEqual(loads((self.root / "registered.json").read_bytes()), registration(site))
        self.assertEqual(loads((self.root / "before-registry.json").read_bytes()), {"original":True})
        self.assertEqual(loads((self.root / "before-registry-profiles.json").read_bytes())["before"], old)

    def test_interrupted_registration_continues_without_replacing_original_release(self):
        ids, old, runtime, site = self.profiles()
        source = "standard-devops"
        key = deployment_ref("local", "devops")
        model = dict(project="devops", source=source, manifest="deployment.yaml")
        prior = resolve(old, model, old["sources"][source]["current"])
        prior.update(release_id="old", artifacts={"manager":digest(ids["devops"])})
        dep = dict(deployment=key, project="devops", state="running", revision=7,
                   release_id="old", versions={"old":{}}, bindings={})
        records = {("project","devops"):model, ("deployment",key):dep, ("release","old"):prior}
        db = Mock(site_id="local")
        db.pending.return_value = db.store_pending.return_value = {}
        db.atomic.side_effect = nullcontext
        db.get.side_effect = lambda kind,k,must=True: records[kind,k] if must else records.get((kind,k))
        db.put.side_effect = lambda kind,k,row: records.update({(kind,k):row})
        def registration(profile):
            return dict(site_id=db.site_id, site=digest(profile), console="same")
        save(self.root / "site.json", old)
        save(self.root / "registered.json", registration(old))
        def interrupt(path, data):
            if path.name == "registered.json":
                raise OSError("simulated interruption")
            save(path, data)
        with patch.object(seed_registry, "save", interrupt), self.assertRaisesRegex(OSError, "interruption"):
            seed_registry.migrate_site(db, runtime, site, old, standard.configure, registration)
        saved = loads((self.root / "site.json").read_bytes())
        self.assertEqual(saved, site)
        seed_registry.migrate_site(db, runtime, site, saved, standard.configure, registration)
        self.assertEqual(loads((self.root / "registered.json").read_bytes()), registration(site))
        self.assertEqual(loads((self.root / "before-registry.json").read_bytes())["before"], old)
        updated = records["deployment",key]
        self.assertEqual(updated["previous"], "old")
        self.assertEqual(updated["revision"], 8)
        self.assertEqual(records["release","old"], prior)
        self.assertEqual(records["release",updated["release_id"]]["artifacts"]["manager"],
                         digest(runtime.ids["devops"]))
