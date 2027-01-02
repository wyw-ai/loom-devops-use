"""Local operator entry point. This directory is private to the site owner."""

import argparse
import json
import os
import sys
from pathlib import Path

import psycopg

from executor.jobs import drain, recover
from manager.api import call
from manager.state import Store, now
from sdk.contract import Refusal, compact, digest, loads, require
from sdk.manifest import snapshot


def main():
    if os.name != "nt":
        os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", type=Path)
    parser.add_argument(
        "command",
        choices=[
            "init",
            "init-gateway",
            "import-sqlite",
            "pin",
            "call",
            "serve",
            "drain",
            "recover",
            "approve",
            "provenance",
            "iteration",
            "supervise",
            "artifacts",
        ],
    )
    parser.add_argument("args", nargs="*")
    parser.add_argument("--port", type=int, default=8850)
    parser.add_argument("--wait", action="store_true")
    parser.add_argument("--verify-github", action="store_true",
                        help="For provenance, verify that the recorded commit exists in GitHub. "
                             "Requires a commit after merging records. Does not verify the artifact build.")
    o = parser.parse_args()
    if o.command == "pin":
        print(snapshot(Path(o.args[0]).resolve()))
        return
    state = o.state if o.state is not None else Path.home() / ".loom-devops"
    if o.command == "import-sqlite":
        from manager.import_sqlite import import_journal

        require(not o.args, "unexpected_arguments")
        print(compact(import_journal(state)))
        return
    db = Store(state)
    try:
        run(db, o)
    finally:
        db.close()


def recover_operation(db, operation_id):
    """Close or recover one uncertain mutation without widening its authority."""
    job = db.get("operation", operation_id)
    plan = db.get("plan", job["plan_ref"])
    require(
        job["status"] in ("unknown", "waiting", "running")
        and job["action"] in ("publish", "deploy", "rollback"),
        "cannot_recover",
    )
    old = db.get("deployment", job["deployment"], False)
    if not old or old["state"] == "removed":
        old = None
    for key, prior in db.pending().items():
        if key != operation_id and (
            prior.get("network_change")
            or prior.get("project") == job.get("project")
            or prior.get("environment") == job.get("environment")
        ):
            require(False, "busy")
    bound = plan["bound"]["deployed"]
    require(job["deployment"] == bound["deployment"], "cannot_recover")
    # First installs have no previous release. Restoring a stopped target also
    # needs the original site, since recovery must preserve its stopped state.
    if bound["state"] in ("new", "stopped"):
        site = db.site()
        require("touched" in job and plan["site_hash"] == digest(site), "cannot_recover")
        if bound["state"] == "new":
            require(not old, "cannot_recover")
        else:
            require(old and old["state"] == "stopped" and old["release_id"] == bound["release_id"],
                    "cannot_recover")
        recover(db, site, job, old, bound, "manual_recovery")
        return job
    require(
        old
        and old["deployment"] == bound["deployment"]
        and old["release_id"] == bound.get("release_id")
        and old["state"] == bound["state"] == "running",
        "cannot_recover",
    )
    touched = job.get("touched")
    if not touched:
        require(
            not job.get("preparing_resources")
            and not any(step.get("step") in ("switching", "recovering", "recovered")
                        for step in job.get("steps", [])),
            "cannot_recover",
        )
        job.update(
            status="failed",
            finished=now(),
            code=job.get("code", "provider_failed"),
            recovery="not_started",
            actual=old["release_id"],
            health=old.get("health", "unknown"),
        )
        job["steps"].append(dict(at=now(), step="manual_resolution", touched=0))
        db.put("operation", operation_id, job)
        return job
    # Observation refreshes and release-ledger growth change the site hash but do
    # not change this deployment's authority. The target check above is the
    # authority fence; recover still verifies and restores the prior release.
    recover(db, db.site(), job, old, bound, "manual_recovery")
    return job


def run(db, o):
    if o.command == "supervise":
        from manager.supervision import tick

        require(not o.args, "unexpected_arguments")
        observations = tick(db)
        print(compact(observations))
        if any(item["phase"] == "paused" for item in observations):
            sys.exit(1)
        return
    if o.command == "iteration":
        from manager.iteration import command

        if o.args[:1] == ["record-device"]:
            require(len(o.args) == 4 and o.args[-1] == "-", "use_measurement_stdin")
            o.args[-1] = sys.stdin.buffer.read(65537)
        print(compact(command(db, o.args)))
        return
    if o.command == "artifacts":
        from providers.distribution import artifact_server

        with artifact_server(db.path, o.port) as server:
            server.serve_forever()
        return
    if o.command == "init":
        with (db.path / "site.json").open("x", encoding="utf8") as f:
            json.dump(
                dict(version=1, sources={}, environments={}, grants={}), f, indent=2
            )
        return
    if o.command == "init-gateway":
        from providers import gateway

        require(not o.args, "unexpected_arguments")
        cfg = db.site()["network"]["gateway"]
        directory = Path(cfg["directory"])
        require(
            directory.is_absolute() and not directory.is_symlink(),
            "invalid_gateway_directory",
        )
        with db.leader(), db.atomic():
            require(
                not db.pending()
                and not db.get("gateway", "site", False)
                and not any(d.get("ingress") for d in db.all("deployment").values()),
                "gateway_already_managed",
            )
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            config = directory / "nginx.conf"
            require(
                not config.exists() and not config.is_symlink(),
                "gateway_already_exists",
            )
            content = gateway.render([], cfg).encode()
            with config.open("xb") as output:
                output.write(content)
            print(compact({"configured": True, "digest": gateway.current_hash(cfg)}))
        return
    if o.command == "serve":
        from web.server import serve

        serve(db, o.port)
        return
    if o.command == "drain":
        drain(db)
        return
    if o.command == "recover":
        with db.leader():
            job = recover_operation(db, o.args[0])
            print(compact(job))
        return
    if o.command == "approve":
        with db.atomic():
            plan = db.get("plan", o.args[0])
            require(
                not plan.get("operation_id")
                and plan["effect"]["fingerprint"] == o.args[1],
                "stale_plan",
            )
            plan["owner_approved"] = True
            db.put("plan", plan["plan_ref"], plan)
        return
    if o.command == "provenance":
        from manager.provenance import annotate

        require(len(o.args) == 2, "usage: provenance <project> <records.json|->")
        records = loads(
            sys.stdin.read()
            if o.args[1] == "-"
            else Path(o.args[1]).read_text(encoding="utf8")
        )
        with db.leader(), db.atomic():
            result = annotate(db, o.args[0], records, verify=o.verify_github)
        print(compact(result))
        return
    args = loads(
        o.args[1] if len(o.args) > 1 and o.args[1] != "-" else sys.stdin.read()
    )
    result = call(db, "@local", o.args[0], args)
    if o.wait and result.get("status") == "queued":
        drain(db)
        result = call(
            db, "@local", "get_operation", dict(operation_id=result["operation_id"])
        )
    print(compact(result))
    if result.get("state") == "blocked" or result.get("status") in (
        "unknown",
        "failed",
        "waiting",
    ):
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except psycopg.Error:
        print(compact(dict(error="database_unavailable")))
        sys.exit(1)
    except Refusal as e:
        print(compact(dict(error=e.code, **e.details)))
        sys.exit(1)
