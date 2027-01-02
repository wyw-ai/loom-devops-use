"""Real HTTP callbacks and site sessions against a disposable OIS exchange endpoint."""

from base64 import urlsafe_b64encode
from contextlib import closing, nullcontext
from hashlib import sha256
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import secrets
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from host.edge import Edge
from host.supervisor import _Gateway
from sdk.contract import compact, loads
from tests import test_management
from web import loom_login, sessions
from web.server import server_at


class Exchange(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        body = loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append((self.path, body))
        self.send_response(self.server.status)
        self.send_header("Content-Type", "application/json")
        if self.server.status == 307:
            self.send_header("Location", "/redirect")
        self.end_headers()
        self.wfile.write(compact(self.server.identity).encode())


class LoomLogin(unittest.TestCase):
    def listen(self, server):
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def setUp(self):
        trial = self.trial = test_management.Trial()
        self.addCleanup(trial.doCleanups)
        trial.setUp()
        trial.site["grants"]["readonly"]["token_env"] = "TEST_READER"
        trial.site["grants"]["operator"]["token_env"] = "TEST_CONSOLE"
        trial.site["grants"]["agent"] = dict(trial.site["grants"]["operator"],
                                              token_env="LOOM_DEVOPS_LOCAL_AGENT")
        trial.write()
        self.agent = secrets.token_hex(32)
        self.console = secrets.token_hex(32)
        env = patch.dict(os.environ, TEST_READER=secrets.token_hex(32), TEST_CONSOLE=self.console,
                         LOOM_DEVOPS_LOCAL_AGENT=self.agent, LOOM_LOGIN_JSON="")
        env.start()
        self.addCleanup(env.stop)
        self.ois = ThreadingHTTPServer(("127.0.0.1", 0), Exchange)
        self.ois.requests, self.ois.status = [], 200
        self.issuer = self.listen(self.ois)
        self.ois.identity = dict(actor=dict(issuer=self.issuer, subject="alice"), name="Alice")
        self.web = server_at(trial.db, 0)
        self.origin = self.listen(self.web)
        self.cfg = dict(issuer=self.issuer, client_id="devops", client_secret=secrets.token_hex(32),
                        origin=self.origin, users={"alice": "readonly"})
        os.environ["LOOM_LOGIN_JSON"] = compact(self.cfg)
        self.web.loom_login = loom_login.configuration()
        self.assertNotIn("LOOM_LOGIN_JSON", os.environ)

    def request(self, path, headers=None, data=None):
        with closing(HTTPConnection(urlsplit(self.origin).netloc, timeout=5)) as conn:
            conn.request("POST" if data else "GET", path,
                         compact(data).encode() if data else None, headers or {})
            with conn.getresponse() as r:
                return r.status, r.headers, r.read()

    def call(self, action, cookie="", ref="1", token="", api=False, **args):
        headers = {"Content-Type": "application/json", "Cookie": cookie}
        if not api:
            headers.update({"Origin": self.origin, "X-Loom-Console": ref})
        if token:
            headers["Authorization"] = "Bearer " + token
        status, h, body = self.request("/v1/call", headers, dict(action=action, input=args))
        return status, h, loads(body)

    def start(self):
        status, headers, _ = self.request(loom_login.START)
        self.assertEqual(status, 303)
        url = urlsplit(headers["Location"])
        self.assertEqual(self.issuer + "/loom-login/authorize", headers["Location"].split("?")[0])
        q = parse_qs(url.query)
        self.assertEqual(q["redirect_uri"], [self.origin + loom_login.CALLBACK])
        self.assertEqual(q["client_id"], ["devops"])
        self.assertEqual(q["code_challenge_method"], ["S256"])
        self.assertRegex(q["state"][0], "^[0-9a-f]{64}$")
        self.assertNotIn(self.cfg["client_secret"], str(headers))
        self.assertIn("Secure; HttpOnly; SameSite=Lax; Max-Age=300", headers["Set-Cookie"])
        self.challenge = q["code_challenge"][0]
        return loom_login.CALLBACK + "?code=once&state=" + q["state"][0], headers["Set-Cookie"].split(";")[0]

    def finish(self, path, cookie, success=False):
        status, headers, _ = self.request(path, {"Cookie": cookie})
        self.assertEqual(status, 303)
        self.assertEqual(headers["Location"], "/" if success else "/?loom_login=failed")
        cookies = headers.get_all("Set-Cookie")
        self.assertIn(loom_login.cookie(), cookies)
        if not success:
            self.assertEqual(len(cookies), 1)
            return
        session, = [v for v in cookies if v.startswith(sessions.COOKIE + "=")]
        self.assertIn("Secure; HttpOnly; SameSite=Strict", session)
        self.assertNotIn("Max-Age", session)
        return session.split(";")[0]

    def test_native_cluster_login_through_fixed_gateways(self):
        self.web.worker = threading.current_thread()
        slot = SimpleNamespace(port=self.web.server_port)
        gateway = _Gateway(("127.0.0.1", 0), SimpleNamespace(lease=lambda: nullcontext(slot)))
        self.listen(gateway)
        front = Edge(("127.0.0.1", 0), f"127.0.0.1:{gateway.server_port}", interval=.05)
        self.origin = self.listen(front)
        self.web.loom_login["origin"] = self.origin
        until = time.monotonic() + 5
        while not front.candidates() and time.monotonic() < until:
            time.sleep(.02)
        path, cookie = self.start()
        session = self.finish(path, cookie, True)
        self.assertEqual(self.call("browser_resume", session)[2]["identity"], self.ois.identity)
        self.finish(path, cookie)
        self.assertEqual(self.request("/?loom_login=failed")[0], 200)
        for invalid in (loom_login.START + "?next=elsewhere", loom_login.CALLBACK + "/other"):
            self.assertEqual(self.request(invalid)[0], 404)

    def test_mapped_session_pkce_and_grant_boundary(self):
        trial = self.trial
        trial.start()
        params = trial.plan("undeploy", **trial.target)
        path, cookie = self.start()
        session = self.finish(path, cookie, True)
        self.finish(path, cookie)
        (target, payload), = self.ois.requests
        self.assertEqual(target, "/loom-login/exchange")
        verifier = payload.pop("code_verifier")
        self.assertRegex(verifier, "^[0-9a-f]{64}$")
        self.assertEqual(self.challenge, urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("="))
        self.assertEqual(payload, dict(client_id="devops", client_secret=self.cfg["client_secret"],
                                       redirect_uri=self.origin + loom_login.CALLBACK, code="once"))
        self.assertFalse(trial.db.all(loom_login.KIND))
        status, _, auth = self.call("browser_resume", session)
        self.assertEqual(status, 200)
        self.assertEqual(auth["identity"], self.ois.identity)
        self.assertEqual(auth["actor"], "readonly")
        self.assertTrue(auth["loom_login"])
        for secret in (self.agent, self.console, self.cfg["client_secret"], verifier):
            self.assertNotIn(secret, compact([auth, trial.db.all(sessions.KIND)]))
        ref = auth["ref"]
        self.assertEqual(self.call("discover", session, ref)[0], 200)
        self.assertEqual(self.call("undeploy", session, ref, **params)[0], 403)
        self.assertEqual(self.call("undeploy", token=self.agent, api=True, **params)[0], 403)
        self.assertEqual(self.call("discover", token=self.agent, api=True)[0], 200)
        self.web.loom_login["users"]["alice"] = "operator"
        self.assertEqual(self.call("discover", session, ref)[0], 401)
        self.assertFalse(trial.db.all(sessions.KIND))

    def test_untrusted_or_incomplete_return_cannot_create_session(self):
        path, cookie = self.start()
        self.finish(path, cookie[:-1] + ("1" if cookie.endswith("0") else "0"))
        self.finish(path + "&code=two", cookie)
        self.finish(path, "")
        with patch("web.loom_login.now", return_value=10**15):
            self.finish(path, cookie)
        self.assertEqual(self.ois.requests, [])
        self.ois.status = 307
        self.finish(*self.start())
        self.assertEqual(len(self.ois.requests), 1)
        self.ois.status = 200
        for issuer, subject in (("https://other.example", "alice"), (self.issuer, "alice2")):
            self.ois.identity["actor"] = dict(issuer=issuer, subject=subject)
            self.finish(*self.start())
        self.ois.identity["actor"] = dict(issuer=self.issuer, subject="alice")
        for grant in ("missing", "agent", "@local"):
            self.web.loom_login["users"]["alice"] = grant
            self.finish(*self.start())
        self.assertFalse(self.trial.db.all(sessions.KIND))

    def test_logout_and_local_login_when_disabled(self):
        session = self.finish(*self.start(), success=True)
        auth = self.call("browser_resume", session)[2]
        self.assertFalse(self.call("browser_logout", session, auth["ref"])[2]["authenticated"])
        self.assertFalse(self.call("browser_resume", session)[2]["authenticated"])
        self.assertEqual(self.request(loom_login.START, {"Host": "other.example"})[0], 404)
        self.web.loom_login = None
        self.assertEqual(self.request(loom_login.START)[0], 404)
        self.assertFalse(self.call("browser_resume")[2]["loom_login"])
        auth = self.call("browser_login", token=self.console, remember=True)[2]
        self.assertEqual(auth["actor"], "operator")
        self.assertIsNone(auth["identity"])

    def test_invalid_configuration_never_enables_login(self):
        for change in (dict(issuer="http://remote.example"), dict(origin="http://localhost:1/unsafe"),
                       dict(issuer="https://name@example.org"), dict(client_secret=""),
                       dict(users={"alice": "@local"}), dict(users={"alice": "reader", "bob": "reader"})):
            with self.subTest(change=change):
                os.environ["LOOM_LOGIN_JSON"] = compact(dict(self.cfg, **change))
                self.assertIsNone(loom_login.configuration())

    def test_identical_permissions_allow_distinct_plan_owners(self):
        trial = self.trial
        trial.site["grants"]["peer"] = dict(trial.site["grants"]["operator"], token_env="TEST_PEER")
        trial.write()
        trial.start()
        params = trial.plan("undeploy", **trial.target)
        cfg = dict(self.cfg, users={"alice": "operator", "bob": "peer"})
        with patch.dict(os.environ, TEST_PEER=secrets.token_hex(32), LOOM_LOGIN_JSON=compact(cfg)):
            self.web.loom_login = loom_login.configuration()
            self.ois.identity["actor"]["subject"] = "bob"
            session = self.finish(*self.start(), success=True)
            auth = self.call("browser_resume", session)[2]
            self.assertEqual(auth["actor"], "peer")
            self.assertEqual(self.call("undeploy", session, auth["ref"], **params)[0], 403)
