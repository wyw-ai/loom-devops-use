"""Optional OIS login. Only the configured issuer can identify a browser user."""

from base64 import urlsafe_b64encode
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection, HTTPSConnection
import os
import re
import secrets
from urllib.parse import parse_qs, urlencode, urlsplit

from manager.state import now
from sdk.contract import Refusal, compact, digest, fields, loads, require

START = "/api/loom-login/start"
CALLBACK = "/api/loom-login/callback"
COOKIE = "__Host-loom_devops_login"
KIND = "loom_login_flow"
TTL = 300


def _text(value):
    return isinstance(value, str) and 0 < len(value) <= 1024 and value.isprintable() and value == value.strip()


def _origin(value):
    require(_text(value) and value.isascii())
    url = urlsplit(value)
    require(url.hostname and url.username is None and url.password is None and
            not any(c in value for c in " \\?#") and value == f"{url.scheme}://{url.netloc}")
    require(url.scheme == "https" or
            (url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")))
    require(url.port is None or url.port > 0)
    return value


def configuration():
    # Do not let build commands or spawned applications inherit this secret.
    raw = os.environ.pop("LOOM_LOGIN_JSON", "")
    if not raw:
        return None
    try:
        cfg = loads(raw)
        fields(cfg, "issuer client_id client_secret origin users")
        _origin(cfg["issuer"])
        _origin(cfg["origin"])
        require(_text(cfg["client_id"]) and _text(cfg["client_secret"]))
        require(isinstance(cfg["users"], dict) and all(
            _text(subject) and _text(grant) and grant != "@local"
            for subject, grant in cfg["users"].items()))
        # A grant is also the owner of plans, approvals and operation history.
        require(len(set(cfg["users"].values())) == len(cfg["users"]))
        return cfg
    except (Refusal, ValueError, RecursionError):
        print("Loom Login disabled: invalid LOOM_LOGIN_JSON", flush=True)
        return None


def mapped(cfg, origin, identity):
    if cfg and cfg["origin"] == origin and identity["actor"]["issuer"] == cfg["issuer"]:
        return cfg["users"].get(identity["actor"]["subject"])


def cookie(value=""):
    return (f"{COOKIE}={value}; Path=/; Secure; HttpOnly; SameSite=Lax; "
            f"Max-Age={TTL if value else 0}")


def _key(cfg, state, browser):
    return digest([cfg["issuer"], cfg["client_id"], cfg["origin"], state, browser])


def begin(db, cfg):
    state, browser, verifier = (secrets.token_hex(32) for _ in range(3))
    challenge = urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("=")
    with db.atomic():
        db.db.execute(
            "DELETE FROM loom_devops.documents WHERE site_id=%s AND kind=%s "
            "AND (data->>'expires_at')::bigint <= %s", (db.site_id, KIND, now()))
        db.put(KIND, _key(cfg, state, browser), dict(verifier=verifier, expires_at=now() + TTL * 1000))
    query = urlencode(dict(client_id=cfg["client_id"], redirect_uri=cfg["origin"] + CALLBACK,
                           state=state, code_challenge=challenge, code_challenge_method="S256"))
    return cfg["issuer"] + "/loom-login/authorize?" + query, cookie(browser)


def consume(db, cfg, headers, query):
    params = parse_qs(query, strict_parsing=True, keep_blank_values=True, max_num_fields=2)
    fields(params, "code state")
    state, code = params["state"][0], params["code"][0]
    cookies = [part.strip().partition("=")[2] for part in headers.get("Cookie", "").split(";")
               if part.strip().partition("=")[0] == COOKIE]
    require(len(cookies) == 1 and re.fullmatch("[0-9a-f]{64}", cookies[0]) and
            re.fullmatch("[0-9a-f]{64}", state) and _text(code))
    # Autocommit the single-use claim before contacting OIS, even across replicas.
    row = db.db.execute(
        "DELETE FROM loom_devops.documents WHERE site_id=%s AND kind=%s AND id=%s RETURNING data::text",
        (db.site_id, KIND, _key(cfg, state, cookies[0]))).fetchone()
    require(row)
    flow = loads(row[0])
    require(flow["expires_at"] > now())
    return code, flow["verifier"]


def exchange(cfg, code, verifier):
    issuer = urlsplit(cfg["issuer"])
    connect = HTTPSConnection if issuer.scheme == "https" else HTTPConnection
    payload = dict(client_id=cfg["client_id"], client_secret=cfg["client_secret"],
                   redirect_uri=cfg["origin"] + CALLBACK, code=code, code_verifier=verifier)
    # A single direct request. Never follow redirects carrying the client secret.
    with closing(connect(issuer.hostname, issuer.port, timeout=5)) as conn:
        conn.request("POST", "/loom-login/exchange", compact(payload).encode(),
                     {"Content-Type": "application/json"})
        with conn.getresponse() as response:
            require(response.status == 200 and response.headers.get_content_type() == "application/json")
            raw = response.read(16385)
            require(len(raw) <= 16384)
    identity = loads(raw)
    fields(identity, "actor name")
    fields(identity["actor"], "issuer subject")
    require(_text(identity["name"]) and _text(identity["actor"]["subject"]))
    actor = mapped(cfg, cfg["origin"], identity)
    require(actor and actor != "@local")
    return actor, identity
