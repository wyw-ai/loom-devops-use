"""Verify real RA tool results against disposable OIS, OIC, DevOps and PostgreSQL.

Requires psycopg, LOOM_PG_BIN, LOOM_TEST_BIN, LOOM_OI_BIN,
LOOM_CODE_MODE_APP and LOOM_MINIREDIS (see tests/ra_local.py).
Use an OIC build with pinned OIS context and 'app publication --consumer-env'.
Run python -B tests/ra_binding_e2e.py to install the app and use host.oi_binding.
Use --explicit to test a directly loaded manifest and explicit policy path.
"""

import argparse
from contextlib import ExitStack, closing
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from manager.local_pg import local_database
from manager.state import Store
from sdk.contract import compact
from start import private_home, save
from tests import ra_local as ra
from web.server import server_at


class Inspect(ra.Probe):
    code = "return tools.call('loom_devops_inspect', {query='fixture'})"
    requests = []

    def message(self, req):
        self.requests.append(req)
        return super().message(req)


def query(root, access, label, *, project=None, error=None):
    """A run can complete even on worker denial. Check what the model received."""
    before = len(Inspect.requests)
    cfg = SimpleNamespace(action="ask", label=label, message="Inspect fixture", timeout=45)
    trial = ra.collect(root, cfg, access)
    assert trial["status"] == "completed" and trial["model"] == "offline"
    assert len(Inspect.requests) == before + 3
    (call,) = [c for c in trial["calls"] if c["source"]]
    assert call["source"] == dict(action="inspect", app="loom-devops", channel="lab")
    assert call["arguments"] == dict(query="fixture")
    assert call["parent_id"] == next(c["id"] for c in trial["calls"] if c["tool_id"] == "code_exec")
    result = json.loads(Inspect.requests[-1]["messages"][-1]["content"])
    if error is not None:
        assert call["status"] == "failed" and call["error"]["code"] == error
        assert result["error"]["code"] == error
    else:
        assert call["status"] == "completed"
        assert result["structuredContent"]["items"] == [dict(kind="application", application=project)]
    print(label, error or "verified", flush=True)


def cli(*args):
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper() in {"PATH", "WINDIR", "HOME", "USERPROFILE", "TEMP", "TMP", "SYSTEMROOT", "PYTHONUTF8"}
    }
    identity = [] if "--grant-id" in args else ["--consumer-env", "TEST_USER"]
    cmd = [sys.executable, "-B", "-m", "host.oi_binding", *args, *identity]
    proc = subprocess.run(cmd, env=env, cwd=ra.REPO, timeout=35, capture_output=True)
    receipt = json.loads(proc.stdout)
    if proc.returncode:
        raise RuntimeError(receipt["code"])
    return receipt


def manager(stack, root):
    url = stack.enter_context(local_database(root, Path(os.environ["LOOM_PG_BIN"])))
    db = stack.enter_context(closing(Store(root / "control", _url=url)))
    grants = {}
    for key in ("RA_LAB_FIRST", "RA_LAB_SECOND"):
        os.environ[key] = secrets.token_hex(32)
        save(root / key, os.environ[key])
        # Random names from PostgreSQL prove the effective grant changed.
        project = "fixture-" + secrets.token_hex(8)
        db.put("project", project, dict(revision=1))
        grants[key] = dict(token_env=key, actions=["discover"], projects=[project])
    save(db.path / "site.json", dict(version=1, grants=grants, environments={}, sources={}))
    api = stack.enter_context(server_at(db, 0))
    threading.Thread(target=api.serve_forever, daemon=True).start()
    stack.callback(api.shutdown)
    return api.server_port, grants


def paired_consumer(root, port, grants, origin, admin, ref):
    """Exercise OIS pairing and local approval independently of RA's fixed Core consumer."""

    def issue():
        p = ra.request(origin, "/api/v1/consumer/pairings", data={})
        assert p["verification_path"] == "/pair/" + p["id"]
        approved = ra.request(
            origin, p["verification_path"] + "/approve", admin, dict(user_code=p["user_code"], instances=[ref])
        )
        result = ra.request(
            origin, "/api/v1/consumer/pairings/" + p["id"] + "/token", data=dict(device_code=p["device_code"])
        )
        return approved["grant_id"], result["access_token"]

    def call(token):
        directory = ra.request(origin, "/api/v1/consumer/instances", token)
        (item,) = [r for r in directory["instances"] if r["id"] == ref]
        (action,) = [a for a in item["actions"] if a["name"] == "inspect"]
        try:
            result = ra.request(
                origin,
                "/api/v1/exec",
                token,
                dict(
                    instance_ref=ref,
                    action="inspect",
                    arguments={"query": "fixture"},
                    expected_source=action["source"],
                    expected_revision=item.get("revision", ""),
                ),
            )
        except ra.HTTPError as exc:
            with exc:
                if exc.code not in (403, 422):
                    raise
                return json.load(exc)
        return result["result"]

    first, token = issue()
    _, other = issue()
    assert call(token)["error"]["code"] == "BINDING_REQUIRED"
    key = next(iter(grants))
    oic = Path(os.environ["LOOM_OI_BIN"]) / ("oic.exe" if os.name == "nt" else "oic")
    receipt = cli(
        "bind",
        "--oic",
        oic,
        "--oic-config",
        root / "oic.yaml",
        "--grant-id",
        first,
        "--port",
        str(port),
        "--grant-file",
        root / key,
    )
    assert receipt["manager"] == "verified"
    assert call(token)["items"] == [dict(kind="application", application=grants[key]["projects"][0])]
    assert call(other)["error"]["code"] == "ACCESS_DENIED"
    assert cli("revoke", "--oic", oic, "--oic-config", root / "oic.yaml", "--grant-id", first)["removed"] == 1
    assert call(token)["error"]["code"] == "ACCESS_DENIED"
    print("PASS scoped pairing and independent revocation", flush=True)


def test(explicit=False):
    with tempfile.TemporaryDirectory(prefix="ra-binding-") as tmp, ExitStack() as stack:
        stack.callback(Inspect.requests.clear)
        root = Path(tmp).resolve()
        private_home(root)
        stack.enter_context(
            patch.dict(
                os.environ, HOME=str(root), USERPROFILE=str(root), APPDATA=str(root), LOCALAPPDATA=str(root)
            )
        )
        port, grants = manager(stack, root)
        file = root / "policy.json"
        config = dict(port=port, binding_file=str(file)) if explicit else None

        def on_publish(origin, admin, ref):
            paired_consumer(root, port, grants, origin, admin, ref)

        _, access = ra.bootstrap(
            stack,
            root,
            SimpleNamespace(paid=False),
            actions=["inspect"],
            devops_config=config,
            install=not explicit,
            probe_handler=Inspect,
            after_publish=None if explicit else on_publish,
        )
        ref, issuer = access["instance_ref"], access["ois_instance_id"]
        policy = dict(version=1, instance_ref=ref, ois_instance_id=issuer, grants=[])
        if not explicit:
            file = root / ".loom-devops-oi" / f"{issuer}.{ref}.json"
            oic = Path(os.environ["LOOM_OI_BIN"]) / ("oic.exe" if os.name == "nt" else "oic")
        query(root, access, "unbound", error="BINDING_REQUIRED" if explicit else "ACCESS_DENIED")
        for n, key in enumerate(grants):
            if explicit:
                row = dict(consumer_env="TEST_USER", actions=["inspect"], grant_file=str(root / key))
                save(file, dict(policy, grants=[row]))
            else:
                receipt = cli(
                    "bind",
                    "--oic",
                    oic,
                    "--oic-config",
                    root / "oic.yaml",
                    "--port",
                    str(port),
                    "--grant-file",
                    root / key,
                    *(["--replace"] if n else []),
                )
                assert receipt["state"] == "bound" and receipt["changed"]
                assert receipt["actions"] == ["inspect"] and receipt["instance_ref"] == ref
                assert receipt["ois_instance_id"] == issuer and receipt["visible_items"] == 1
            query(root, access, "rotated" if n else "bound", project=grants[key]["projects"][0])

        original = json.loads(file.read_bytes())
        save(file, dict(original, ois_instance_id="ois_" + secrets.token_hex(16)))
        query(root, access, "wrong-issuer", error="BINDING_MISMATCH")
        save(file, original)
        with patch.dict(os.environ, RA_LAB_SECOND=secrets.token_hex(32)):
            query(root, access, "manager-denied", error="MANAGER_GRANT_DENIED")
        if explicit:
            save(file, policy)
        else:
            receipt = cli("revoke", "--file", file)
            assert receipt == dict(state="revoked", removed=1)
        query(root, access, "revoked", error="ACCESS_DENIED")
        trials = [json.loads(f.read_bytes()) for f in (root / "runs").glob("*.json")]
        evidence = compact([Inspect.requests, trials])
        assert all(os.environ[key] not in evidence and key not in evidence for key in grants)
    print("PASS RA inspect, rotation, issuer mismatch, manager denial and revocation")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--explicit", action="store_true")
    test(parser.parse_args().explicit)
