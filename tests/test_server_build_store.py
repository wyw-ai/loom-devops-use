"""Exercise store subscriptions from the shipped Manager, outside the checkout."""
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from release import build


class StorePackage(unittest.TestCase):
    def test_cluster_subscribes_and_syncs_catalog_with_local_recipes(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            build(root / "dist")
            with ZipFile(root / "dist/manager.zip") as package:
                # Catch lazy imports omitted from the release manifest even when
                # the corresponding action is not exercised during startup.
                checkout = Path(__file__).resolve().parents[1]
                for directory in ("manager", "executor", "providers", "sdk"):
                    for module in (checkout / directory).glob("*.py"):
                        if module.name != "__init__.py":
                            self.assertIn(module.relative_to(checkout).as_posix(), package.namelist())
                package.extractall(root / "manager")
            subprocess.run([sys.executable, "-I", "-B", "-c", SUBSCRIBE],
                           cwd=root / "manager", check=True)


SUBSCRIBE = """
from importlib.util import find_spec
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path.cwd()))
# The packaging CI runs before runtime dependencies are installed. No DB is opened here.
if find_spec("psycopg") is None:
    for name in ("psycopg", "psycopg.pq", "psycopg.conninfo"):
        sys.modules[name] = Mock()

from manager import store_sources

def checkout(url, dest, *, provenance, **kwargs):
    dest.mkdir()
    item = dict(id="sample", name="Sample", kind="app", category="demo", platforms=["linux"],
                description="Test", version="1", source=dict(repository="https://github.com/example/sample",
                                                             manifest="deployment.yaml"))
    data = dict(version=1, id="extras", name="Extras", recipes="recipes.json", items=[item])
    (dest / "catalog.json").write_text(json.dumps(data), encoding="utf-8")
    provenance["private"] = True
    return next(commits)

db = SimpleNamespace(path=Path.cwd(), base_site=lambda: {})
changes = dict(url="https://github.com/example/catalog")
commits = iter(["a" * 40, "b" * 40])
with patch.object(store_sources.github, "fetch", side_effect=checkout):
    source = store_sources.modify(db, "operator", "store_add", None, changes, {})
    synced = store_sources.modify(db, "operator", "store_sync", source, {}, {"extras": source})
from manager import store_native
assert Path(store_native.__file__).resolve() == Path.cwd() / "manager/store_native.py"
assert source["commit"] == "a" * 40 and synced["commit"] == "b" * 40
for entry in (source, synced):
    assert entry["id"] == "extras" and entry["private"] and entry["count"] == 1
    assert "local_recipes" not in entry and "_profiles" not in entry
"""
