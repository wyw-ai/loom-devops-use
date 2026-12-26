"""Exercise server CI admissions and receipts with no network, real tokens or registry."""
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "catalog"))
try:
    import ingest
    import server_receipts
finally:
    sys.path.pop(0)


class ServerReceiptTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.spool = Path(tmp.name) / "incoming"
        self.registry = Path(tmp.name) / "packages"
        self.registry.mkdir()
        self.branch = "refs/heads/codex/test"
        self.repo = "example/server"
        self.commit = "a" * 40
        self.rule = dict(id=120, visibility="private", artifacts=["manager.zip", "entry-server.zip"],
                         refs={self.branch: self.commit, "refs/heads/main": "follow"})
        self.policy = dict(spool=str(self.spool), directory=str(self.registry),
                           audience="https://control.example.test/registry/v1/upload",
                           servers={self.repo: self.rule}, repositories={})
        self.claims = dict(repository=self.repo, repository_id="120", repository_visibility="private",
                           event_name="push", ref=self.branch, sha=self.commit,
                           workflow_ref=self.flow(self.branch), runner_environment="github-hosted",
                           run_id="321", run_number="7", run_attempt="1")
        self.data = b"fixture server\npayload"
        self.size = len(self.data)
        self.sha = hashlib.sha256(self.data).hexdigest()
        self.entry = dict(kind="server", schema=1, repository="https://github.com/" + self.repo,
                          commit=self.commit, artifact="manager.zip", path="manager.zip",
                          sha256=self.sha, size=self.size, size_bytes=self.size, platform="linux/amd64",
                          dependencies={"loom-core": "b" * 40})
        self.root = self.spool / "servers" / "321"

    def flow(self, ref):
        return self.repo + "/.github/workflows/server-build.yml@" + ref

    def authorize(self, **claims):
        return server_receipts.authorize(self.policy, self.entry, {**self.claims, **claims})

    def send(self, op, offset=0, data=b"", **claims):
        msg = dict(entry=self.authorize(**claims), operation=op, offset=offset)
        return server_receipts.receive(self.policy, msg, data)

    def test_pinned_branch_and_explicit_main_follow(self):
        self.assertEqual(self.authorize(), dict(self.entry, ref=self.branch, run_id=321, sequence=[7, 1]))
        self.entry["commit"] = "c" * 40
        with self.assertRaises(PermissionError):
            self.authorize(sha=self.entry["commit"])
        self.rule["refs"][self.branch] = "follow"
        with self.assertRaises(PermissionError):
            self.authorize(sha=self.entry["commit"])
        main = "refs/heads/main"
        result = self.authorize(sha=self.entry["commit"], ref=main, event_name="workflow_dispatch",
                                workflow_ref=self.flow(main), job_workflow_ref=self.flow(main))
        self.assertEqual(result["ref"], main)

    def test_repository_branch_runner_and_workflow_must_match(self):
        wrong = "refs/heads/other"
        for changed in (
                dict(repository_id="121"), dict(repository_visibility="public"),
                dict(sha="d" * 40), dict(event_name="pull_request"), dict(runner_environment="self-hosted"),
                dict(ref=wrong, workflow_ref=self.flow(wrong)), dict(workflow_ref=self.flow("refs/heads/main")),
                dict(job_workflow_ref=self.flow(wrong)), dict(workflow_ref=self.repo + "/deploy.yml@" + self.branch)):
            with self.subTest(changed=changed), self.assertRaises(PermissionError):
                self.authorize(**changed)
        self.assertFalse(self.spool.exists())

    def test_reject_out_of_scope_artifacts_before_writing(self):
        for changed in (
                dict(repository="https://github.com/example/another"), dict(path="../manager.zip"),
                dict(artifact="other", path="other"), dict(platform="linux/arm64"), dict(kind="app"),
                dict(dependencies={"lib": "main"}), dict(dependencies={str(i): "a" * 40 for i in range(21)}),
                dict(schema=2), dict(sha256="Z" * 64), dict(size=0, size_bytes=0),
                dict(size=134217729, size_bytes=134217729), dict(size_bytes=self.size + 1),
                dict(run_id=1), dict(ref="refs/heads/main"), dict(sequence=[99, 3])):
            with self.subTest(changed=changed), self.assertRaises((PermissionError, ValueError)):
                server_receipts.authorize(self.policy, {**self.entry, **changed}, self.claims)
        for key in ("run_id", "run_number", "run_attempt"):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.authorize(**{key: "../321"})
        self.assertFalse(self.spool.exists())

    def test_resume_duplicate_and_repeated_publication(self):
        self.assertEqual(self.send("begin"), 0)
        for _ in range(2):
            self.assertEqual(self.send("append", 0, self.data[:8]), 8)
        self.assertEqual(self.send("begin"), 8)
        for offset, body in ((0, b"different"), (2, b"bad"), (9, b"gap"), (False, b"x"), (8, b"")):
            with self.subTest(offset=offset, body=body), self.assertRaises(ValueError):
                self.send("append", offset, body)
        self.assertEqual(self.send("append", 8, self.data[8:]), self.size)
        for _ in range(2):
            self.assertEqual(self.send("publish", self.size), self.size)
            self.assertEqual(self.send("begin"), self.size)
        self.assertEqual((self.root / self.sha).read_bytes(), self.data)
        receipt = self.root / "receipt-1-manager.zip.json"
        self.assertEqual(json.loads(receipt.read_bytes()), self.authorize())
        with self.assertRaises(ValueError):
            self.send("publish", self.size, run_number="8")
        self.assertEqual(json.loads(receipt.read_bytes()), self.authorize())
        self.send("publish", self.size, run_attempt="2")
        self.assertEqual(json.loads((self.root / "receipt-2-manager.zip.json").read_bytes())["sequence"], [7, 2])
        self.assertEqual({p.name for p in self.root.iterdir()}, {self.sha, "receipt-1-manager.zip.json", "receipt-2-manager.zip.json"})

    def test_independent_artifacts_in_one_attempt(self):
        for name in self.rule["artifacts"]:
            self.entry.update(path=name, artifact=name)
            self.assertEqual(self.send("begin"), 0)
            self.send("append", 0, self.data)
            self.send("publish", self.size)
            receipt = self.root / f"receipt-1-{name}.json"
            self.assertEqual(json.loads(receipt.read_bytes()), self.authorize())
            self.data += b"/second"
            self.size = len(self.data)
            self.sha = hashlib.sha256(self.data).hexdigest()
            self.entry.update(size=self.size, size_bytes=self.size, sha256=self.sha)
        self.assertEqual(len(list(self.root.glob("receipt-*.json"))), 2)
        self.rule["artifacts"] = "entry-server.zip"
        with self.assertRaises(ValueError):
            self.authorize()

    def test_digest_mismatch_restarts_without_a_receipt(self):
        self.send("append", 0, b"x" * self.size)
        with self.assertRaises(ValueError):
            self.send("publish", self.size)
        self.assertEqual(self.send("begin"), 0)
        self.assertEqual(list(self.root.iterdir()), [])
        self.send("append", 0, self.data[:5])
        with self.assertRaises(ValueError):
            self.send("publish", 5)
        self.assertFalse((self.root / "receipt-1-manager.zip.json").exists())
        self.assertEqual(self.send("begin"), 5)

    def test_runs_and_public_package_storage_are_disjoint(self):
        self.spool.mkdir()
        sentinel = self.spool / (self.sha + ".part")
        sentinel.write_bytes(b"other package")
        self.send("append", 0, self.data[:4])
        self.assertEqual(self.send("begin", run_id="322"), 0)
        self.send("append", 0, self.data, run_id="322")
        self.send("publish", self.size, run_id="322")
        self.assertEqual(self.send("begin"), 4)
        self.assertFalse((self.root / "receipt-1-manager.zip.json").exists())
        self.assertEqual(sentinel.read_bytes(), b"other package")
        self.assertEqual(list(self.registry.iterdir()), [])

    def test_expired_partial_restarts_at_zero(self):
        self.send("append", 0, self.data[:5])
        self.send("append", 0, self.data[:2], run_id="322")
        stale = self.root / (self.sha + ".part")
        os.utime(stale, (1, 1))
        self.assertEqual(self.send("begin"), 0)
        self.assertFalse(stale.exists())
        self.assertEqual(self.send("begin", run_id="322"), 2)
        self.send("append", 0, self.data)
        self.assertEqual(self.send("publish", self.size), self.size)

    def post(self, op="begin", offset=0, data=b"", **claims):
        # Supply the result of GitHub identity verification. Exercise the actual
        # request framing, policy checks and branch into the server receiver.
        jwt = SimpleNamespace(decode=Mock(return_value={**self.claims, **claims}), PyJWTError=ValueError)
        handler = object.__new__(ingest.Handler)
        handler.server = SimpleNamespace(policy=self.policy, keys=Mock())
        handler.connection = Mock()
        handler.path = "/registry/v1/upload"
        request = json.dumps(dict(entry=self.entry, operation=op, offset=offset)).encode() + b"\n" + data
        handler.rfile = io.BytesIO(request)
        handler.headers = {"Content-Length": str(len(request)), "Authorization": "Bearer " + "x" * 40}
        handler.respond = Mock()
        with patch.dict(sys.modules, jwt=jwt, server_receipts=server_receipts), \
                patch.object(ingest, "receive") as package_receiver, redirect_stdout(io.StringIO()):
            handler.do_POST()
        package_receiver.assert_not_called()
        kwargs = jwt.decode.call_args.kwargs
        self.assertEqual(kwargs["issuer"], "https://token.actions.githubusercontent.com")
        self.assertEqual(kwargs["audience"], self.policy["audience"])
        self.assertEqual(kwargs["algorithms"], ["RS256"])
        return handler.respond.call_args.args

    def test_ingress_dispatch_and_statuses(self):
        self.assertEqual(self.post(repository="unlisted/service"), (403,))
        self.assertEqual(self.post(ref="refs/heads/main"), (403,))
        self.assertFalse(self.spool.exists())
        self.assertEqual(self.post(), (200, 0))
        self.assertEqual(self.post("publish", self.size), (422,))
        self.assertEqual(self.post("append", 2, b"gap"), (422,))
        self.assertEqual(self.post("append", 0, self.data), (200, self.size))
        self.assertEqual(self.post("publish", self.size), (200, self.size))
        self.assertEqual(json.loads((self.root / "receipt-1-manager.zip.json").read_bytes()), self.authorize())
