"""Bind an owner-approved OIS caller to an existing Manager grant, without restarting OIC."""

import argparse
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import worker
from providers.oic import instance_ref
from sdk.contract import Refusal, compact, loads, require
from start import GRANT, exchange, lock, running, save


def checked_publication(raw, *, planned=False):
    """Verify a local receipt. Only prepare may plan a future ordinary instance."""
    require(len(raw) <= 65536, "invalid_publication")
    rec = loads(raw.decode("utf-8-sig"))
    require(
        type(rec) is dict
        and rec.get("package") == "loom-devops"
        and rec.get("connected") is True
        and rec.get("instance_id")
        and rec.get("expected_identity"),
        "publication_not_ready",
    )
    online = all(rec.get(k) is True for k in ("registered", "published", "ready"))
    require(
        online
        or (
            planned
            and rec.get("created") is False
            and rec.get("next") in ("review_install_plan", "create_instance")
        ),
        "publication_not_ready",
    )
    ref = instance_ref(rec["channel"], rec["host"], rec["app"], rec["package"])
    require(rec["instance_ref"] == ref, "publication_mismatch")
    worker.policy_path(rec["instance_id"], ref)
    principal(ref, rec["expected_identity"])
    return rec


def publication(args):
    if args.publication:
        require(not args.grant_id and not args.consumer_env, "ambiguous_principal")
        raw = worker.private_text(args.publication, 65536).encode()
    else:
        require(args.oic_config and bool(args.grant_id) != bool(args.consumer_env), "principal_required")
        args_for_oic = ["--grant-id", args.grant_id] if args.grant_id else ["--consumer-env", args.consumer_env]
        res = subprocess.run(
            [
                args.oic,
                "--config",
                str(args.oic_config),
                "--json",
                "--non-interactive",
                "app",
                "publication",
                args.app,
                "--package",
                "loom-devops",
                "--connection",
                args.connection,
                *args_for_oic,
            ],
            capture_output=True,
            timeout=12,
        )
        require(res.returncode == 0, "oic_publication_unavailable")
        raw = res.stdout
    rec = checked_publication(raw)
    if not args.publication:
        row = principal(rec["instance_ref"], rec["expected_identity"])
        require(
            rec["app"] == args.app
            and rec["connection"] == args.connection
            and row.get("grant_id") == args.grant_id
            and row.get("consumer_env") == args.consumer_env,
            "publication_mismatch",
        )
    return rec


def principal(ref, identity):
    match = re.fullmatch(
        r"(?:connection:([0-9a-f]{64}):)?(paired:(grant_[0-9a-f]{32}):"
        + re.escape(ref)
        + r"|consumer:"
        + re.escape(ref)
        + r":([A-Za-z0-9][A-Za-z0-9_.-]{0,127}))",
        identity,
    )
    require(match, "invalid_identity")
    scope, _, pair, alias = match.groups()
    row = dict(grant_id=pair) if pair else dict(consumer_env=alias)
    if scope:
        row["connection_scope"] = scope
    return row


def probe(port, path):
    require(type(port) is int and 1024 <= port <= 65535, "invalid_port")
    try:
        token = worker.private_text(path, 4096).strip()
    except (ValueError, OSError, RuntimeError):
        raise Refusal("private_manager_grant_required") from None
    require(len(token) >= 24 and token.isascii() and token.isprintable(), "private_manager_grant_required")
    try:
        info = exchange(
            port,
            "/v1/call",
            dict(action="interaction.inspect", input={}, request_id="oi-bind-" + secrets.token_hex(12)),
            token,
        )
    except Refusal as e:
        if e.code in ("denied", "login_required", "access_denied"):
            raise Refusal("manager_grant_denied") from None
        if e.code == "manager_unreachable":
            raise
        raise Refusal("manager_inspect_unavailable") from None
    require(isinstance(info.get("items"), list), "manager_inspect_unavailable")
    return len(info["items"])


def directory(path):
    require(
        path.is_absolute() and path.resolve() == path and not path.is_symlink(), "private_directory_required"
    )
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != "nt":
        st = path.parent.stat()
        require(st.st_uid == os.geteuid() and st.st_mode & 0o077 == 0, "private_directory_required")


def bind(rec, port, grant_file, actions, path=None, *, replace=False):
    ref, issuer, who = rec["instance_ref"], rec["instance_id"], rec["expected_identity"]
    default = worker.policy_path(issuer, ref)
    path = path or default
    directory(path)
    require("inspect" in actions, "inspect_required")
    rule = dict(principal(ref, who), actions=sorted(actions), grant_file=str(grant_file))
    require(worker.caller_id(ref, rule) == who, "invalid_identity")
    with lock(path.with_suffix(".lock")):
        policy = (
            worker.read_policy(path)
            if path.exists()
            else dict(version=1, ois_instance_id=issuer, instance_ref=ref, port=port, grants=[])
        )
        current = worker.validate_policy(policy)
        require(
            policy.get("ois_instance_id") == issuer
            and policy["instance_ref"] == ref
            and policy.get("port") == port,
            "binding_mismatch",
        )
        require("host_grant_file" not in current.get(who, {}), "prepared_host_binding")
        require(who not in current or current[who] == rule or replace, "binding_change_requires_replace")
        changed = current.get(who) != rule
        current[who] = rule
        policy["grants"] = list(current.values())
        worker.validate_policy(policy)
        require(len(compact(policy).encode()) <= 65536, "binding_full")
        count = probe(port, grant_file)
        if changed:
            save(path, policy)
    return dict(
        state="bound",
        changed=changed,
        manager="verified",
        visible_items=count,
        actions=rule["actions"],
        instance_ref=ref,
        ois_instance_id=issuer,
        next="verify_consumer_inspect",
    )


def revoke(path, grant_id, consumer_env, *, receipt=None):
    require(path and bool(grant_id) != bool(consumer_env), "principal_required")
    directory(path)
    with lock(path.with_suffix(".lock")):
        policy = worker.read_policy(path)
        current = worker.validate_policy(policy)
        key, value = ("grant_id", grant_id) if grant_id else ("consumer_env", consumer_env)
        if receipt:
            require(
                receipt["instance_id"] == policy["ois_instance_id"]
                and receipt["instance_ref"] == policy["instance_ref"],
                "binding_mismatch",
            )
            current.pop(receipt["expected_identity"], None)
        else:
            matches = [who for who, row in current.items() if row.get(key) == value]
            require(len(matches) <= 1, "connection_required")
            if matches:
                del current[matches[0]]
        remaining = list(current.values())
        removed = len(policy["grants"]) - len(remaining)
        if removed:
            save(path, dict(policy, grants=remaining))
    return dict(state="revoked", removed=removed)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("bind", "revoke"))
    p.add_argument(
        "--file", type=Path, help="Local Worker policy. Defaults to the pinned OIS and published instance."
    )
    source = p.add_mutually_exclusive_group()
    source.add_argument("--publication", type=Path, help="Trusted JSON receipt from local oic app publication")
    source.add_argument("--oic-config", type=Path)
    p.add_argument("--oic", default="oic")
    p.add_argument("--app", default="loom-devops")
    p.add_argument("--connection", default="default")
    peer = p.add_mutually_exclusive_group()
    peer.add_argument("--grant-id", help="OIS pairing ID, never a bearer token")
    peer.add_argument("--consumer-env", help="Name of a consumer credential in OIS configuration")
    p.add_argument("--home", type=Path, help="Existing local DevOps home")
    p.add_argument("--port", type=int)
    p.add_argument("--grant-file", type=Path)
    p.add_argument("--actions", default="inspect", help="Comma-separated explicit OI actions")
    p.add_argument("--replace", action="store_true", help="Approve changes for this principal only")
    args = p.parse_args()
    if args.action == "revoke" and not (args.oic_config or args.publication):
        return revoke(args.file, args.grant_id, args.consumer_env)
    rec = publication(args)
    if args.action == "revoke":
        path = args.file or worker.policy_path(rec["instance_id"], rec["instance_ref"])
        row = principal(rec["instance_ref"], rec["expected_identity"])
        return revoke(path, row.get("grant_id"), row.get("consumer_env"), receipt=rec)
    if args.home or (not args.port and not args.grant_file):
        require(not args.port and not args.grant_file, "ambiguous_manager")
        home = (
            args.home or Path(os.getenv("LOOM_DEVOPS_HOME") or Path.home() / ".loom-devops-local")
        ).absolute()
        require(home.is_dir(), "site_not_running")
        run = running(home)
        require(run, "site_not_running")
        args.port, args.grant_file = run["port"], home / GRANT
    require(args.grant_file and args.port, "private_manager_grant_required")
    return bind(rec, args.port, args.grant_file, args.actions.split(","), args.file, replace=args.replace)


if __name__ == "__main__":
    try:
        print(compact(main()))
    except (
        Refusal,
        worker.BindingError,
        OSError,
        RuntimeError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ) as exc:
        code = (
            exc.code
            if isinstance(exc, Refusal)
            else str(exc)
            if isinstance(exc, worker.BindingError)
            else "invalid_binding_input"
        )
        print(compact(dict(state="blocked", code=code)))
        sys.exit(2)
