"""Private GitHub source transport, without a checkout, account or network."""
import hashlib
import io
import json
from pathlib import Path
import socket
import socketserver
import stat
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from catalog import build_socket, candidates, ingest, publish, registry_build, registry_lane


COMMIT = "a" * 40
SLUG = "fixture/loom-oi"
OID = "reg-build-op-" + "1" * 32


def zipball(commit=COMMIT, extra=None, body="print(4)"):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        prefix = "fixture-loom-oi-" + commit[:7] + "/"
        z.comment = commit.encode()
        z.writestr(prefix + "apps/obsidian/app.yaml",
                   "app: {code: obsidian}\nruntime: {command: [python, worker.py]}")
        z.writestr(prefix + "apps/obsidian/worker.py", body)
        z.writestr(prefix + "unrelated.txt", "excluded")
        if extra is not None:
            z.writestr(extra, "untrusted")
    return buffer.getvalue()


def header(data):
    return dict(archive_size=len(data), archive_sha256=hashlib.sha256(data).hexdigest())


class PrivateRegistryArchive(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name in ("spool", "art"):
            (self.root / name).mkdir()
        self.rule = dict(repository=SLUG, visibility="private", github_app=True,
                         managed=["app/obsidian"], app=["obsidian"], channels=["local"])
        self.cfg = dict(argv=[sys.executable, "-Bu", registry_build.__file__], repositories=["loom-oi"])
        self.site = registry_lane.Publisher(dict(
            publisher="local", directory=str(self.root / "art"), spool=str(self.root / "spool"),
            repositories={"loom-oi": self.rule}, source_build=self.cfg))
        self.source = dict(source_repository=SLUG, source_commit=COMMIT)
        self.options = dict(action="build_options", application="obsidian", package_kind="app")
        self.set_offer()

    def set_offer(self):
        self.offer, = self.site.request(dict(self.options, **self.source))["items"]
        self.args = dict(operation_id=OID, key=self.offer["key"])
        self.msg = dict(self.args, action="build_submit", **self.source)

    def wait(self):
        for _ in range(400):
            result = self.site.request(dict(self.args, action="build_status"))
            if result["status"] not in ("queued", "running"):
                return result
            time.sleep(0.025)
        self.fail("executor timed out")

    def send(self, msg, data):
        # Exercise the real line reader, including bytes buffered past the newline.
        client, server = socket.socketpair()
        with client, server:
            client.settimeout(10)
            client.sendall(registry_lane.encode(msg) + b"\n" + data)
            client.shutdown(socket.SHUT_WR)
            registry_lane.Handler(server, None, SimpleNamespace(publisher=self.site))
            with client.makefile("rb") as reply:
                return json.loads(reply.readline())

    def test_private_source_requires_explicit_policy_and_manager_pin(self):
        item, = self.site.request(dict(action="build_catalog"))["items"]
        self.assertTrue(item["github_app"])
        self.assertEqual(self.offer["commit"], COMMIT)
        self.assertEqual(item["repository"], "https://github.com/" + SLUG)
        for fields in ({}, dict(self.source, source_repository="other/loom-oi"),
                       dict(self.source, source_commit="main")):
            with self.assertRaisesRegex(ValueError, "source_unavailable"):
                self.site.request(dict(self.options, **fields))
        self.rule.pop("github_app")
        self.assertEqual(self.site.request(dict(action="build_catalog"))["items"], [])
        data = zipball()
        with self.assertRaisesRegex(ValueError, "stale_option"):
            self.site.request(dict(self.msg, **header(data)), io.BytesIO(data))

    def check_build(self):
        data = zipball()
        submit = dict(self.msg, **header(data))
        self.assertEqual(self.send(submit, data), dict(ok=True, result=dict(status="queued")))
        result = self.wait()
        self.assertEqual("succeeded", result["status"], result)
        self.assertEqual({"linux", "windows"}, {r["platform"] for r in result["items"]})
        for item in result["items"]:
            with zipfile.ZipFile(self.site.inbox / (item["sha256"] + ".zip")) as z:
                self.assertEqual(set(z.namelist()), {"app.yaml", "worker.py"})
                self.assertEqual(z.read("worker.py"), b"print(4)")
        self.assertEqual(self.send(submit, data), dict(ok=True, result=result))
        changed = zipball(body="print(5)")
        self.assertEqual(self.send(dict(self.msg, **header(changed)), changed)["error"], "stale_option")
        self.assertFalse(self.site.released())
        self.assertEqual({p.name for p in self.site.builder().work.iterdir()},
                         {self.args["key"] + ".plan", OID + ".json", ".build.lock"})

    def test_systemd_stdin_executor_private_zip(self):
        self.check_build()
        # A publisher restart cannot silently download a replacement source or
        # replay private data. No archive remains after the worker exits.
        path = self.site.builder().work / (OID + ".json")
        original = json.loads(path.read_bytes())
        original.pop("items")
        registry_lane.save(path, dict(original, status="running"))
        self.site.recover()
        self.assertEqual(self.wait()["code"], "source_unavailable")

    def test_candidate_publication_uses_site_channel_without_enabling_ci(self):
        self.check_build()
        row = next(self.site.pending())
        with self.assertRaises(PermissionError):
            ingest.authorize(self.site.policy, row, dict(repository=SLUG))
        with self.assertRaises(PermissionError):
            candidates.permit(self.site.policy, row, dict(repository="someone/builder"))
        with self.assertRaises(PermissionError):
            publish.checked(row, dict(self.site.policy, repositories={
                "loom-oi": dict(self.rule, channels=["*"])}))
        choice, = self.site.request(dict(action="inventory"))["choices"]
        plan = self.site.request(dict(action="plan", key=choice["key"]))
        self.assertEqual(plan["commit"], COMMIT)
        self.assertEqual(plan["repository"], "https://github.com/" + SLUG)
        args = dict(operation_id="dist-op-" + "2" * 32, key=choice["key"], fingerprint=plan["fingerprint"])
        with patch.object(publish, "submit", return_value=dict(source="local")) as submit:
            # Wait for the final checkpoint and cleanup, including Windows file handles.
            threads, start = [], threading.Thread
            def capture(**kwargs):
                threads.append(start(**kwargs))
                return threads[-1]
            with patch.object(threading, "Thread", side_effect=capture):
                self.site.request(dict(args, action="submit", expires=int(time.time() * 1000) + 30000))
            threads[0].join(10)
            self.assertFalse(threads[0].is_alive())
            result = self.site.request(dict(args, action="status"))
            self.assertEqual(result["status"], "succeeded")
            self.assertEqual(submit.call_count, 2)
        self.assertEqual(json.loads((self.site.art / "access.json").read_bytes()),
                         {item["sha256"]: ["local"] for item in result["items"]})
        self.assertEqual({item["commit"] for item in self.site.released().values()}, {COMMIT})

    @unittest.skipUnless(hasattr(socketserver, "UnixStreamServer"), "requires Unix sockets")
    def test_seed_executor_end_to_end(self):
        path = str(self.root / "build.sock")
        self.cfg["argv"] = [sys.executable, "-Bu", build_socket.__file__, "forward", path]
        (self.site.builder().work / (self.offer["key"] + ".plan")).unlink()
        self.set_offer()
        with socketserver.UnixStreamServer(path, build_socket.Job) as server:
            worker = threading.Thread(target=server.serve_forever)
            worker.start()
            try:
                self.check_build()
            finally:
                server.shutdown()
                worker.join()

    def test_bad_uploads_never_create_jobs(self):
        link = zipfile.ZipInfo("fixture-loom-oi-aaaaaaa/link")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        good = zipball()
        for data, changes in [
            (good, dict(source_repository="another/loom-oi")),
            (good, dict(source_commit="b" * 40)),
            (good, dict(source_path="/tmp/source")),
            (good, dict(archive_size=(64 << 20) + 1)),
            (good, dict(archive_size=len(good) + 1)),
            (good, dict(archive_sha256="f" * 64)),
            (zipball("b" * 40), dict(source_commit="b" * 40)),
            (zipball(extra=link), {}),
            (zipball(extra="fixture-loom-oi-aaaaaaa/../../escape"), {}),
            (zipball(extra="fixture-loom-oi-aaaaaaa/apps/OBSIDIAN/worker.py"), {}),
            (zipball(extra="second-root/file"), {}),
        ]:
            with self.subTest(fields=changes, size=len(data)), self.assertRaises(ValueError):
                self.site.request(dict(self.msg, **header(data)) | changes, io.BytesIO(data))
        with self.assertRaisesRegex(ValueError, "source_unavailable"):
            self.site.request(dict(self.args, action="build_submit"))
        self.assertFalse(list(self.site.builder().work.glob("*.json")))
        self.assertFalse(list(self.site.pending()))

    def test_relay_bounded_binary_body(self):
        data = b"\0\n" * (1 << 20)
        line = registry_lane.encode(header(data)) + b"\n"
        src, dst = io.BytesIO(line + data + b"ignored"), io.BytesIO()
        build_socket.relay(build_socket.request(src), src, dst.write)
        self.assertEqual(dst.getvalue(), line + data)
        self.assertEqual(src.read(), b"ignored")
        for size in (-1, 0, True, 65 << 20, 32):
            with self.assertRaises(ValueError):
                build_socket.relay(registry_lane.encode(dict(header(data), archive_size=size)),
                                   io.BytesIO(b"short"), dst.write)
