"""Exercise native subscription and acceptance on a non-bundled app."""
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from host import seed_sources, seed_tools, standard
from manager import interaction, store_native
from manager.state import Store
from sdk.contract import Refusal, compact
from sdk.manifest import sha
from start import save


class NativeSource(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.top = Path(temp.name).resolve()
        self.db = Store(self.top / "state")
        self.addCleanup(self.db.close)
        site = standard.configure(self.db.path, {}, "sample", {a:dict(app=a) for a in standard.UNITS})
        save(self.db.path / "site.json", site)
        self.folder = self.top / "other"
        self.folder.mkdir()
        save(self.folder / "demo.py", "print('must never run during preview')")
        save(self.folder / "deployment.yaml", dict(version=2, project="notepad",
             units=dict(web=dict(native=dict(file="demo.py"))),
             endpoints=dict(http=dict(unit="web", protocol="http", port=12921, health="/ready"))))
        desc = dict(repository="https://github.com/other/demo", manifest="deployment.yaml")
        self.spec = dict(**desc, id="notepad", commit="1"*40, tree=seed_sources.git_tree(self.folder),
                         driver="process", process={"web":{"script":"demo.py"}})
        self.doc = dict(id="extras", name="extra", version=1, recipes="recipes.json",
                        items=[dict(kind="app", name="Other", id="notepad", category="demo",
                                    description="test", platforms=["linux"], version="2", source=desc)])
        self.calls = []
        def checkout(url, out, **kw):
            self.calls.append(url)
            if url == desc["repository"]:
                self.assertEqual(kw["revision"], self.spec["commit"])
                self.assertEqual(kw["actor"], "console")
                shutil.copytree(self.folder, out)
                return self.spec["commit"]
            out.mkdir()
            save(out/"catalog.json", self.doc)
            save(out/"recipes.json", [self.spec])
            kw["provenance"]["private"]=True
            return "2"*40
        mock = patch.object(seed_sources.github, "fetch", side_effect=checkout)
        mock.start()
        self.addCleanup(mock.stop)

    def preview(self, intent):
        args = dict(intent=intent)
        changes = {}
        actor = "console"
        if intent == "install":
            args.update(item="extras/notepad", environment="local")
            actor = "agent"
        elif intent == "store_add":
            changes["url"] = "https://github.com/other/examples"
        else:
            args.update(source_id="extras")
        choice, = interaction.interact(self.db, actor, "options", args)["items"]
        return interaction.interact(self.db, actor, "preview", dict(ref=choice["ref"], changes=changes))

    def submit(self, plan, actor="console"):
        self.assertEqual(plan["state"], "ready", plan)
        return interaction.interact(self.db, actor, "apply", dict(plan_ref=plan["plan_ref"], confirm=True))

    def test_subscription_preview_durable_admission_and_removal(self):
        original = (self.db.path / "site.json").read_bytes()
        plan = self.preview("store_add")
        self.assertNotIn("demo.py", compact(plan))
        self.assertEqual(plan["source"]["local_recipes"][0]["id"], "notepad")
        self.submit(plan)
        self.assertEqual(len(self.calls), 1)
        p = self.preview("install")
        self.assertEqual(p["state"], "ready", p)
        self.assertNotIn(str(self.top), compact(p))
        self.assertFalse(self.db.all("store_native"))
        self.assertNotIn("standard-notepad", self.db.site()["sources"])
        op = self.submit(p, "agent")
        self.assertEqual(op, self.submit(p, "agent"))
        rec = self.db.get("store_native", "notepad")
        self.assertEqual(self.db.site()["environments"]["local"]["store_bindings"]["extras/notepad"],
                         "standard-notepad")
        self.submit(self.preview("store_remove"))
        self.assertIn("standard-notepad", self.db.site()["sources"])
        self.assertEqual(original, (self.db.path / "site.json").read_bytes())
        rt = SimpleNamespace(recipes=seed_sources.Recipes(self.db.path, {}, "sample"), sources={})
        store_native.attach(rt, "notepad", rec)
        self.assertEqual(rt.recipes.profiles["notepad"], self.spec)
        self.assertEqual(rt.recipes.execute("notepad", dict(action="build", artifact="web",
                         source_digest=rt.sources["notepad"]), rt.sources["notepad"])["ok"], True)

    def test_tampered_tree_and_stale_subscription(self):
        self.submit(self.preview("store_add"))
        save(self.folder / "demo.py", "changed")
        self.assertEqual(self.preview("install")["code"], "github_revision_changed")
        self.assertNotIn("standard-notepad", self.db.site()["sources"])

    def test_subscription_cannot_change_repository_or_supply_commands(self):
        self.spec["manifest"]="other.yaml"
        self.assertEqual(self.preview("store_add")["code"], "recipe_source_mismatch")
        self.spec["manifest"]="deployment.yaml"
        self.spec["argv"]=["invalid"]
        self.assertEqual(self.preview("store_add")["state"], "blocked")

    def test_disabled_after_preview(self):
        self.submit(self.preview("store_add"))
        plan = self.preview("install")
        self.submit(self.preview("store_disable"))
        with self.assertRaisesRegex(Refusal, "stale_option"):
            self.submit(plan, "agent")
        self.assertFalse(self.db.all("store_native"))

    def test_ranges_must_match_and_reassemble_before_verification(self):
        import io
        data = b'four-chunks'
        def get(request, timeout):
            a, b = (int(i) for i in request.get_header("Range")[6:].split("-"))
            result = io.BytesIO(data[a:b+1])
            result.status = 206
            result.headers = {"Content-Range": f"bytes {a}-{b}/{len(data)}"}
            return result
        with patch.object(seed_tools, "CHUNK", 3), patch.object(seed_tools,"build_opener") as opener:
            opener.return_value.open.side_effect = get
            seed_tools.download("https://github.com/owner/repo", self.top/"test")
            self.assertEqual((self.top/"test").read_bytes(), data)
            self.assertEqual(opener.return_value.open.call_count, 4)

    def test_targeted_runtime_checksum_and_cache(self):
        import io
        target = dict(repository="https://github.com/example/tool", tag="1.0",
                      assets={"linux-amd64":dict(name="tool", sha256=sha(self.folder/"demo.py"))})
        with patch.object(seed_tools.platform,"machine",return_value="x86_64"), \
                patch.object(seed_tools.platform,"system",return_value="Linux"), \
                patch.object(seed_tools,"build_opener") as opener:
            opener.return_value.open.return_value=io.BytesIO((self.folder/"demo.py").read_bytes())
            f=seed_tools.resolve(self.top, target)
            self.assertEqual(seed_tools.resolve(self.top, target), f)
            opener.return_value.open.assert_called_once()
            f.chmod(0o700)
            f.write_bytes(b"invalid")
            with self.assertRaisesRegex(Refusal, "runtime_digest_mismatch"):
                seed_tools.resolve(self.top, target)
