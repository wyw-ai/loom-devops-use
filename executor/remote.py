"""One target's executor. Commands are selected by a trusted host binding only."""
import socket
import threading
import time
from contextlib import closing

from executor import jobs
from manager import fabric, machine
from manager.state import Grant
from sdk.manifest import verify_package
from sdk.contract import Refusal, compact, digest, loads, require


def control(root, action, artifact, **claim):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(65)
        conn.connect(str(root / "control.sock"))
        conn.sendall(compact(dict(action=action, artifact=artifact, **claim)).encode() + b"\n")
        with conn.makefile("rb") as reader:
            reply = loads(reader.readline(256).decode())
            return reply["ok"] is True and reply["artifact"] == artifact


def _ready(root):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
            conn.settimeout(1)
            conn.connect(str(root / "control.sock"))
            return True
    except OSError:
        return False


def _next(db, target):
    return db.db.execute("""
        SELECT d.request_id,d.operation_id,d.artifact,d.verb,d.owner,d.epoch,
               d.deadline<=clock_timestamp(),i.payload,x.status
        FROM loom_devops.dispatch d JOIN loom_devops.bus_inbox i USING(site_id,request_id)
        LEFT JOIN loom_devops.executions x USING(site_id,request_id)
        LEFT JOIN loom_devops.documents o ON o.site_id=d.site_id AND o.kind='operation' AND o.id=d.operation_id
        WHERE d.site_id=%s AND d.target=%s AND i.recipient=%s AND i.sender='manager'
          AND i.kind='command' AND d.settled_at IS NULL AND (x.status IS NULL OR x.status='running')
        ORDER BY x.status IS NULL DESC, COALESCE((o.data->>'poll_after')::bigint,0),
                 i.created_at LIMIT 1 FOR UPDATE OF d SKIP LOCKED""",
        (db.site_id, target, "executor-" + target)).fetchone()


def _complete(db, target, key, oid, artifact, status):
    with db.atomic():
        updated = db.db.execute("""
            UPDATE loom_devops.executions SET status=%s
            WHERE site_id=%s AND request_id=%s AND target=%s AND status='running'
            RETURNING request_id""", (status, db.site_id, key, target)).fetchone()
        if not updated and db.db.execute("""SELECT 1 FROM loom_devops.executions
                WHERE site_id=%s AND request_id=%s AND target=%s AND status='superseded'""",
                (db.site_id, key, target)).fetchone():
            return
        require(updated, "duplicate_result")
        fabric.emit(db, "receipt", "executor-" + target, "manager", key,
                    dict(operation_id=oid, target=target, artifact=artifact, status=status))


def _job(db, op, resume):
    package = op.get("rollout", {}).get("remote_build")
    if (not resume or package) and "executor_result" not in op:
        try:
            jobs.run(db, op)
            if package and "executor_result" not in op:
                return None
        except Refusal as error:
            if error.code == "build_reassigned":
                return None
            jobs.finish(db, op, "unknown" if op["status"] == "running" and not package else "failed", code=error.code)
    if "executor_result" not in op:
        # A non-repeatable provider may have accepted a command before a crash.
        jobs.finish(db, op, "unknown", code="outcome_unknown")
    state = op["executor_result"]["status"]
    return state if state in ("succeeded", "failed") else "unknown"


def _renew(db, target):
    from manager.adoption import renew_one
    try:
        with closing(db.reopen()) as reader:
            renew_one(reader, target)
    except Exception as error:
        # A failed probe must never terminate dispatch or extend the receipt.
        print("Deployment verification deferred:", type(error).__name__, flush=True)


def _idle(db, target):
    # The generation has one dispatch loop. Never wait for OIC or Docker on it.
    if time.monotonic() < getattr(db, "_next_review", 0):
        return
    db._next_review = time.monotonic() + 10
    thread = getattr(db, "_review_thread", None)
    if thread is not None and thread.is_alive():
        return
    if not db.db.execute("SELECT 1 FROM loom_devops.documents WHERE site_id=%s AND kind='adoption' LIMIT 1",
                         (db.site_id,)).fetchone():
        return
    db._review_thread = threading.Thread(target=_renew, args=(db, target), daemon=True)
    db._review_thread.start()


def tick(db, target, root, home):
    try:
        machine.register(db, target)
    except Exception as error:
        # Inventory is observational. A missing signal must not stall dispatch.
        print("Machine registration deferred:", type(error).__name__, flush=True)
    with db.atomic():
        item = _next(db, target)
        if not item:
            _idle(db, target)
            return
        key, oid, artifact, verb, owner, epoch, expired, payload, prior = item
        if not fabric.current(db, owner, epoch):
            return
        op = db.get("operation", oid)
        if op.get("rollout", {}).get("request") != key or op["status"] not in ("queued", "running"):
            return
        require(payload == dict(operation_id=oid, target=target, artifact=artifact, verb=verb),
                "wrong_command")
        if verb != "job" and not expired and not _ready(root):
            return  # Offline manager. Its local supervisor hasn't accepted anything.
        if not prior:
            db.db.execute("""
                INSERT INTO loom_devops.executions(site_id,request_id,operation_id,target,
                  artifact,owner,epoch,status) VALUES(%s,%s,%s,%s,%s,%s,%s,'running')""",
                (db.site_id, key, oid, target, artifact, owner, epoch))
        site = db.site()
        plan = db.get("plan", op["plan_ref"])
        if expired or plan["site_hash"] != digest(site):
            return _complete(db, target, key, oid, artifact, "unknown")
    if verb == "job":
        state = _job(db, op, prior)
        if state is None:
            return
    else:
        try:
            grant = Grant(site, op["actor"])
            if verb == "probe":
                grant.check("healthcheck", op)
            else:
                grant.approved(plan["action"], dict(plan, **plan["args"]))
            verify_package(home, artifact)
            # A previously started target is only observed, never blindly replayed.
            if prior or verb == "probe":
                ok = control(root, "probe", artifact)
                state = "succeeded" if ok else ("unknown" if prior else "failed")
            else:
                ok = control(root, "apply", artifact, request_id=key, epoch=epoch)
                if ok:
                    state = "succeeded" if control(root, "probe", artifact) else "unknown"
                else:
                    baseline = op["rollout"]["baseline"]
                    state = "failed" if baseline and control(root, "probe", baseline) else "unknown"
        except (Refusal, OSError, KeyError, ValueError):
            # A dropped local reply may follow a successful switch. Only a
            # positive, fresh inspection of this exact artifact resolves it.
            try:
                state = "succeeded" if control(root, "probe", artifact) else "unknown"
            except (OSError, ValueError, KeyError):
                state = "unknown"
    _complete(db, target, key, oid, artifact, state)
