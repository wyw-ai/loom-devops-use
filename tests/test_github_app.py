"""GitHub App routing and optional Chrome + two Managers + github-use integration."""

from contextlib import ExitStack
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch
import zipfile

from providers import github, github_app, github_managed
from sdk.contract import Refusal

ORIGIN = "https://console.example.com"
REPO = dict(id=37, full_name="Acme/Private", private=True, default_branch="trunk")
COMMIT = "c" * 40


class Routing(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for key in ("control", "read"):
            (self.root / key).write_text(secrets.token_hex(32))
        self.config = dict(base_url="http://127.0.0.1:8765",
                           web_app=dict(admins=["operator"], readers=["reader"], origin=ORIGIN,
                                        control_key_file=str(self.root / "control"), service="site"),
                           services=dict(site=dict(key_file=str(self.root / "read"))))
        self.enterContext(patch("providers.github_access.configuration", return_value=self.config))
        self.rpc = self.enterContext(patch("providers.github_access.metadata"))

    def control(self, actor="operator", action="status", args=None, origin=ORIGIN):
        return github_app.call(actor, origin, "b" * 64, "github_app." + action, args or {})

    def test_restrict_management_and_reject_injected_fields(self):
        for actor, action, args in [("stranger", "status", {}), ("reader", "start", {}),
                                    ("reader", "disconnect", {}), ("operator", "start", {"url": ORIGIN}),
                                    ("operator", "finish", {"state": "x" * 43, "session": "spoofed"}),
                                    ("operator", "finish", {"state": "x" * 43, "installation_id": True})]:
            with self.assertRaises(Refusal):
                self.control(actor, action, args)
        with self.assertRaises(Refusal):
            self.control(origin="https://wrong.example")
        self.rpc.assert_not_called()
        self.rpc.return_value = dict(connected=True, slug="test", owner="Acme", installation_id=42,
                                     repositories=[REPO], access_token="not-for-clients")
        catalog = self.control("reader")
        self.assertFalse(catalog["can_manage"])
        self.assertNotIn("access_token", catalog)
        self.assertNotIn("repositories", catalog)
        self.assertEqual(catalog["authorizations"][0]["owner"], "Acme")
        self.assertTrue(self.control()["can_manage"])
        self.rpc.return_value = {"url": "https://github.com.example.org/login/oauth/authorize"}
        with self.assertRaises(Refusal):
            self.control(action="start")

    def test_fail_closed_for_approved_repo_without_personal_fallback(self):
        self.assertIsNone(github_app.reader("stranger", REPO["full_name"]))
        self.rpc.assert_not_called()
        self.rpc.return_value = {"allowed": False}
        self.assertIsNone(github_app.reader("reader", "Acme/Public"))
        self.rpc.side_effect = [{"allowed": True}, Refusal("github_access_denied")]
        with patch.object(github, "_download") as anonymous, self.assertRaisesRegex(Refusal, "github_access_denied"):
            github.fetch("https://github.com/Acme/Private", self.root / "target", actor="reader")
        anonymous.assert_not_called()
        self.assertEqual(self.rpc.call_args.args[0][1], (self.root / "read").read_text())

    def test_no_integration_required_for_public_sources(self):
        self.config.clear()
        self.assertFalse(self.control()["configured"])
        self.assertIsNone(github_app.reader("operator", REPO["full_name"]))
        with patch.object(github_app, "HTTPSConnection") as connect:
            response = connect.return_value.getresponse.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b'{"full_name":"Acme/Open","private":false}'
            data = dict(repository="https://github.com/acme/open")
            state = self.control("operator", "check", data)
            self.assertEqual((state["state"], state["can_manage"]), ("public", False))
            connect.return_value.request.assert_called_once_with(
                "GET", "/repos/acme/open", headers={"User-Agent": "Loom-DevOps"})
            response.status = 404
            self.assertEqual(self.control("operator", "check", data)["state"], "unmatched")
            response.status = 429
            with self.assertRaisesRegex(Refusal, "github_unavailable"):
                self.control("operator", "check", data)
        self.rpc.assert_not_called()

    def test_check_uses_only_the_read_identity_and_returns_a_commit(self):
        resolved = dict(repository="acme/private", private=True, commit=COMMIT, access_token="never")
        self.rpc.side_effect = [dict(allowed=True), resolved]
        data = dict(repository="https://github.com/Acme/Private.git")
        self.assertEqual(self.control("reader", "check", data),
                         dict(repository="Acme/Private", owner="Acme", can_manage=False,
                              state="authorized", private=True, commit=COMMIT))
        self.assertEqual(self.rpc.call_args.args[0][1], (self.root / "read").read_text())
        self.assertEqual(self.rpc.call_args.args[1:], ("resolve", dict(repository="Acme/Private", ref="HEAD")))
        for extra in (dict(ref="main"), dict(repository="bad/path/evil")):
            with self.assertRaises(Refusal):
                self.control("reader", "check", {**data, **extra})
        self.rpc.side_effect = [dict(allowed=True), dict(resolved, repository="somebody/else")]
        with self.assertRaises(Refusal):
            self.control("reader", "check", data)
        with self.assertRaises(Refusal):
            self.control("stranger", "check", data)

    def test_external_acl_is_authoritative_even_for_local_admin(self):
        with patch("providers.github_managed.configuration") as managed:
            with self.assertRaises(Refusal):
                github_app.call("stranger", ORIGIN, "b" * 64, "github_app.start", {}, scope=self.root)
            managed.assert_not_called()

    def test_check_reports_scope_and_public_fallback_without_switching_accounts(self):
        source = dict(repository="https://github.com/Acme/Private")
        for reason, error in (("scope", "github_app_scope"), ("disconnected", "github_app_disconnected"),
                              ("unmatched", "github_app_required")):
            self.rpc.return_value = dict(allowed=False, reason=reason)
            with patch.object(github_app, "public", return_value=False):
                self.assertEqual(self.control("operator", "check", source)["state"], reason)
                with patch.object(github, "_download", side_effect=Refusal("github_not_found")):
                    with self.assertRaisesRegex(Refusal, error):
                        github.fetch(source["repository"], self.root / "snapshot", actor="operator")
            with patch.object(github_app, "public", return_value=True):
                self.assertEqual(self.control("operator", "check", source)["state"], "public")
        self.rpc.side_effect = Refusal("github_unavailable")
        with self.assertRaisesRegex(Refusal, "github_unavailable"):
            self.control("operator", "check", source)

    def test_selected_disconnect_and_owner_specific_links(self):
        self.config["_managed"] = True
        rows = [dict(id="a", slug="first", owner="alice", kind="personal", installation_id=13, connected=True),
                dict(id="b", slug="second", owner="team", kind="organization", installation_id=16, connected=True)]
        self.rpc.return_value = dict(authorizations=rows)
        status = self.control()["authorizations"]
        self.assertEqual(status[0]["settings_url"], "https://github.com/settings/installations/13")
        self.assertEqual(status[1]["settings_url"], "https://github.com/organizations/team/settings/installations/16")
        for args in ({}, {"id": "../a"}, {"id": "b", "owner": "team"}):
            with self.assertRaises(Refusal):
                self.control("operator", "disconnect", args)
        self.control("operator", "disconnect", {"id": "b"})
        self.assertEqual(self.rpc.call_args.args[1:], ("app_disconnect", {"id": "b"}))


class Managed(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.db = SimpleNamespace(path=Path(tmp).resolve(), site_id=uuid.uuid4())
        self.addCleanup(github_managed.close)
        self.enterContext(patch.dict(os.environ, LOOM_GITHUB_BINDINGS_FILE=""))
        self.site = dict(grants={
            "admin": dict(actions=["*"], approvals=["*"]),
            "agent": dict(actions=["*"], approvals=["save_project"]),
            "operator": dict(actions=["discover","save_project"], approvals=["save_project"],
                             token_env="LOOM_DEVOPS_LOCAL_CONSOLE")})
        self.root = github_managed.scope(self.db, self.site, "admin")

    def test_fresh_and_upgraded_operator_only(self):
        self.assertEqual(github_managed.scope(self.db, self.site, "operator"), self.root)
        self.assertIsNone(github_managed.scope(self.db, self.site, "unknown"))
        self.assertIsNone(github_managed.scope(self.db, self.site, "agent"))
        self.site["grants"]["operator"]["approvals"].clear()
        self.assertIsNone(github_managed.scope(self.db, self.site, "operator"))
        self.assertIsNone(github_app.reader("admin", "Acme/Public", scope=self.root))
        self.assertFalse(self.root.exists())
        for origin in ("http://console.example.com", "https://a@b", "https://example.com/anything"):
            with self.assertRaisesRegex(Refusal, "github_https_required"):
                github_managed.configuration(self.root, "admin", origin)

    def test_packaged_broker_start_and_restart(self):
        def control(action, args=None, session="c" * 64):
            return github_app.call("admin", ORIGIN, session, "github_app." + action, args or {},
                                   scope=self.root)
        expected = dict(configured=True, can_manage=True, external=False, authorizations=[])
        self.assertEqual(control("status"), expected)
        with self.assertRaisesRegex(Refusal, "denied"):
            github_app.call("viewer", ORIGIN, "d" * 64, "github_app.start", {}, scope=self.root,
                            read_only=True)
        response = control("start", dict(organization="Acme"))
        self.assertEqual(response["manifest"]["redirect_url"], ORIGIN + "/github/callback")
        self.assertEqual(urlsplit(response["url"]).path, "/organizations/Acme/settings/apps/new")
        state = parse_qs(urlsplit(response["url"]).query)["state"][0]
        files = list((self.root / "manager").glob("*.key"))
        self.assertEqual(len(files), 2)
        before = [p.read_bytes() for p in files]
        github_managed.close()
        self.assertEqual(control("status"), expected)
        self.assertEqual(before, [p.read_bytes() for p in files])
        with self.assertRaisesRegex(Refusal, "github_login_expired"):
            control("finish", dict(state=state, code="e" * 32), session="d" * 64)
        self.assertIsNone(github_app.reader("admin", "Acme/Public", scope=self.root))
        with patch.object(github_app, "public", return_value=False):
            check = control("check", dict(repository="https://github.com/Acme/Private"))
            self.assertEqual(check["state"], "unmatched")


@unittest.skipUnless(os.getenv("LOOM_TEST_GITHUB_USE"), "set LOOM_TEST_GITHUB_USE to trusted github-use source")
class BrowserIntegration(unittest.TestCase):
    """Only github.com is simulated. Exercise actual callbacks, session, broker and intake."""

    def upstream(self, host, path, *, token="", post=None, download=False):
        owner = dict(id=10, login="Acme", type="Organization")
        permissions = dict(contents="read", metadata="read")
        installation = dict(id=99, app_id=42, app_slug="test-reader", suspended_at=None,
                            account=owner, permissions=permissions, repository_selection="selected")
        if path == "/app-manifests/" + "f" * 32 + "/conversions":
            return dict(id=42, slug="test-reader", owner=owner, permissions=permissions, public=False,
                        client_id="fixture", client_secret="t" * 40, pem="-----BEGIN PRIVATE KEY-----\nfixture")
        if path == "/login/oauth/access_token":
            self.assertEqual(post["code"], "oauth-fixture")
            return dict(access_token="user", token_type="bearer")
        if path.startswith("/user/installations?"):
            return dict(installations=[installation], total_count=1)
        if path in ("/app/installations/99", "/repos/acme/private/installation"):
            return installation
        if path.startswith(("/user/installations/99/repositories?", "/installation/repositories?")):
            return dict(repositories=[REPO], total_count=1)
        if path == "/app/installations/99/access_tokens":
            if "repository_ids" in post:
                self.assertEqual(post["repository_ids"], [37])
            return dict(token="installation", permissions=post["permissions"])
        self.assertEqual(token, "installation")
        if path == "/repos/acme/private":
            return REPO
        if path == "/repos/acme/private/commits/HEAD":
            return dict(sha=COMMIT)
        if path == "/repos/acme/private/zipball/" + COMMIT:
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w") as archive:
                archive.writestr("Acme-Private/index.html", "private snapshot")
                archive.comment = COMMIT.encode()
            self.downloaded = True
            return out.getvalue()
        self.fail("Unexpected request")

    def test_bind_preview_disconnect(self):
        from host.edge import Edge
        from tests import test_management
        from web.server import server_at
        self.downloaded = False
        with ExitStack() as stack:
            stack.enter_context(patch.object(sys, "path", [os.environ["LOOM_TEST_GITHUB_USE"], *sys.path]))
            import broker
            import managed
            stack.enter_context(patch("github_read.https", side_effect=self.upstream))
            stack.enter_context(patch("web_manifest.https", side_effect=self.upstream))
            stack.enter_context(patch("github_read.app_jwt", return_value="fixture"))
            t = test_management.Trial()
            stack.callback(t.doCleanups)
            t.setUp()
            t.site["grants"]["operator"].update(token_env="TEST_CONSOLE", github_hosts=["team"], actions=["*"])
            t.site["github"] = dict(team=dict(domains=[], static_image="nginx:1.28-alpine",
                                              slots=[dict(network="test")]))
            t.write()
            def listen(server):
                stack.enter_context(server)
                thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
                thread.start()
                stack.callback(thread.join, 3)
                stack.callback(server.shutdown)
                return server

            names = []
            for instance in ("first", "second"):
                manager = server_at(t.db, 0)
                manager.instance, manager.worker = instance, threading.current_thread()
                names.append(f"127.0.0.1:{listen(manager).server_port}")
            edge = listen(Edge(("127.0.0.1", 0), ",".join(names), interval=.05))
            origin = f"http://127.0.0.1:{edge.server_port}"
            root = github_managed.scope(t.db, t.site, "operator")
            worker = managed.ManagedBroker(root, origin)
            service = listen(broker.Server(worker, 0))
            info = dict(worker.keys, base_url=f"http://127.0.0.1:{service.server_port}")
            stack.enter_context(patch.object(github_managed, "_endpoint", return_value=info))
            credential = secrets.token_hex(32)
            stack.enter_context(patch.dict(os.environ, TEST_CONSOLE=credential,
                                           LOOM_GITHUB_BINDINGS_FILE=""))
            deadline = time.monotonic() + 3
            while len(edge.candidates()) < 2 and time.monotonic() < deadline:
                time.sleep(.05)
            self.assertEqual(len(edge.candidates()), 2)
            result = subprocess.run(["node", str(Path(__file__).with_suffix(".cjs"))],
                                    env={k: v for k, v in os.environ.items()
                                         if k not in ("LOOM_DEVOPS_DATABASE_URL", "TEST_CONSOLE",
                                                      "LOOM_GITHUB_BINDINGS_FILE")},
                                    input=json.dumps(dict(credential=credential, origin=origin)),
                                    capture_output=True, timeout=55, encoding="utf-8")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(self.downloaded)
            self.assertIsNone(github_app.reader("operator", "Acme/Private", scope=root))
