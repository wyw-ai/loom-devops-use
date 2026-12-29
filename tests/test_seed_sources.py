"""The Executor registers only verified sources and retains the manifest's bindings."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from host import seed_sources as ss, standard
from sdk.contract import Refusal
from sdk.applications import application_spec
from start import save


class SourceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "devops"
        self.root.mkdir()
        self.origin = self.base / "origin"
        self.origin.mkdir()
        save(self.origin / "main.py", "print('ready')")
        self.doc = dict(version=2, project="notes", units=dict(
            web=dict(native=dict(file="main.py"), bindings=dict(storage="records"))),
            dependencies=dict(records=dict(kind="resource", capabilities=["postgres"], allocate=True,
                                           share="notes/store")),
            endpoints=dict(http=dict(protocol="http", unit="web", port=18000, health="/ready")))
        save(self.origin / "deployment.yaml", self.doc)
        self.row = dict(id="notes", driver="process", manifest="deployment.yaml",
                        repository="https://github.com/example/notes", commit="a"*40,
                        process=dict(web=dict(script="main.py", bindings=dict(storage="RECORDS_URL_FILE"))),
                        tree=ss.git_tree(self.origin))
        self.profile = self.base / "profiles.json"
        self.cfg = dict(recipes=str(self.profile))
        self.db = SimpleNamespace(site_id=SimpleNamespace(hex="site"))
        self.ids = {name:dict(app=name) for name in standard.UNITS}

    def fetch(self, url, tree, **opts):
        self.assertEqual(opts["revision"], self.row["commit"])
        ss.shutil.copytree(self.origin, tree)
        return self.row["commit"]

    def configure(self):
        save(self.profile, [self.row])
        recipes = ss.Recipes(self.root, self.cfg, "realm")
        recipes.configure(self.db, standard.HERE, standard.UNITS)
        site = standard.configure(self.root, self.cfg, "realm", self.ids, recipes)
        return recipes, site

    def test_repeatable_missing_input_and_immutable_cache(self):
        with patch.object(ss.github, "fetch", side_effect=self.fetch) as fetch:
            recipes, site = self.configure()
            self.assertFalse(recipes.missing)
            src = site["sources"]["standard-notes"]
            spec = application_spec(Path(recipes.packages["notes"]["path"]), src["manifest"],
                                    "notes", src["delivery"])
            self.assertIn("records", spec["document"]["dependencies"])
            self.assertEqual(self.configure()[1], site)
            save(Path(recipes.packages["notes"]["path"]) / "main.py", "changed")
            self.assertEqual(self.configure()[0].missing["notes"], "changed_source")
            self.assertEqual(fetch.call_count, 1)

    def test_private_missing_authorization_keeps_base_available(self):
        self.row["requires_login"] = True
        with patch.object(ss.github_access, "configuration", return_value={}), patch.object(ss.github, "fetch") as fetch:
            recipes, site = self.configure()
            fetch.assert_not_called()
            self.assertEqual(recipes.missing, {"notes":"github_app_required"})
            self.assertNotIn("standard-notes", site["sources"])
            self.assertEqual(set(site["environments"]["local"]["slots"]), set(standard.UNITS))

    def test_archive_rejected_before_publication(self):
        with patch.object(ss.github, "fetch", side_effect=self.fetch):
            self.row["tree"] = "b" * 40
            recipes, _ = self.configure()
            self.assertEqual(recipes.missing["notes"], "github_revision_changed")
            self.assertFalse((self.base / "sources/notes").exists())

    def test_missing_inputs_do_not_authorize_script(self):
        self.doc["inputs"] = ["operator_secret"]
        save(self.origin / "deployment.yaml", self.doc)
        self.row["tree"] = ss.git_tree(self.origin)
        with patch.object(ss.github, "fetch", side_effect=self.fetch):
            recipes, _ = self.configure()
            self.assertEqual(recipes.missing["notes"], "deployment_inputs_required")
            self.assertNotIn("notes", recipes.packages)
