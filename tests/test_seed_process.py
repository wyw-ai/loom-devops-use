"""A non-catalog Python app exercises the local build and deployment contract."""
import copy
import os
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from host import seed_process
from sdk.contract import Refusal
from sdk.manifest import snapshot
from start import save


SERVER = """
import os,sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

assert "DEEPSEEK_API_KEY" not in os.environ
assert "LOOM_DEVOPS_DATABASE_URL" not in os.environ
assert Path(os.environ["DATABASE_URL_FILE"]).read_text() == "allocated"
assert sys.argv[1] == os.environ["PORT"]
assert Path(sys.argv[2]) == Path(os.environ["LOOM_DATA_DIR"]) == Path.cwd()
assert not Path("server.py").exists()
with open("starts", "a") as f: f.write("1")

class Status(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(204 if self.path == "/ready" else 404)
        self.end_headers()
HTTPServer((os.environ["HOST"], int(sys.argv[1])), Status).serve_forever()
"""


class TestProcessRecipe(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.root = base / "manager"
        self.folder = base / "repo"
        self.folder.mkdir()
        self.config = dict(script="server.py", args=["{port}", "{data}"],
                           bindings=dict(storage="DATABASE_URL_FILE"))
        self.row = dict(id="notes", driver="process", manifest="deployment.yaml",
                        process=dict(web=self.config))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.doc = dict(version=2, project="notes",
                        units=dict(web=dict(native=dict(file="server.py"), bindings=dict(storage="journal"))),
                        dependencies=dict(journal=dict(kind="resource", capabilities=["postgres"], allocate=True)),
                        endpoints=dict(http=dict(protocol="http", unit="web", port=self.port, health="/ready")))
        save(self.folder / "server.py", SERVER)
        save(self.folder / "deployment.yaml", self.doc)
        self.driver = seed_process.Processes(self.root, {}, "local", profiles=dict(notes=self.row))
        self.addCleanup(self.driver.close)

    def _payload(self):
        allocation = "alloc-" + "a" * 24
        source = self.root / "allocations" / (allocation + ".url")
        source.parent.mkdir(parents=True)
        save(source, "allocated")
        artifact = self.driver.build("notes", self.folder, "web")
        self.assertEqual(artifact, snapshot(self.folder))
        return dict(artifact=artifact, unit="web", binding_files=dict(storage=str(source)),
                    bindings=dict(journal=dict(allocation=allocation)))

    def execute(self, verb, data):
        self.driver.execute("notes", self.folder, dict(action=verb, **data))

    def test_release_keeps_state_and_resolved_dependency_across_restarts(self):
        data = self._payload()
        with patch.dict(os.environ, dict(DEEPSEEK_API_KEY="not-passed", LOOM_DEVOPS_DATABASE_URL="not-passed")):
            for verb in ("apply", "probe", "apply", "stop", "start", "restart", "probe", "undeploy"):
                self.execute(verb, data)
        directory = self.root.parent / "services" / "notes" / "web"
        self.assertEqual((directory / "data" / "starts").read_text(), "111")
        self.assertEqual(snapshot(directory / data["artifact"]), data["artifact"])
        self.assertFalse(self.driver.pool.running)
        with self.assertRaisesRegex(Refusal, "service_not_running"):
            self.execute("probe", data)

    def test_wrong_allocation_or_edited_release_fails_closed(self):
        data = self._payload()
        with self.assertRaisesRegex(Refusal, "allocation_missing"):
            self.execute("apply", dict(data, binding_files=dict(storage=str(self.folder / "server.py"))))
        folder = self.root.parent / "services" / "notes" / "web" / data["artifact"]
        save(folder / "server.py", "changed")
        with self.assertRaisesRegex(Refusal, "artifact_changed"):
            self.execute("apply", data)
        self.assertFalse(self.driver.pool.running)

    def test_require_approved_profile_and_local_http_health(self):
        with self.assertRaisesRegex(Refusal, "unknown_recipe"):
            self.driver.build("missing", self.folder, "web")
        for changes in ({"script": "other.py"}, {"args": "command"}, {"bindings": {"storage": "PATH"}},
                        {"bindings": {}}, {"command": ["anything"]}):
            with self.subTest(changes=changes), self.assertRaises(Refusal):
                row = copy.deepcopy(self.row)
                row["process"]["web"].update(changes)
                seed_process.validate(row, self.doc, self.folder)
        self.doc["endpoints"]["http"]["health"] = "//foreign"
        with self.assertRaisesRegex(Refusal, "invalid_ingress_path"):
            seed_process.validate(self.row, self.doc, self.folder)

    def test_a_healthy_foreign_listener_cannot_be_adopted(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", self.port))
            sock.listen()
            with self.assertRaisesRegex(Refusal, "process_port_in_use"):
                self.execute("apply", self._payload())
        self.assertFalse(self.driver.pool.running)
