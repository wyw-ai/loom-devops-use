"""The local, durable part of system management. No paths or commands from callers."""
from contextlib import closing, contextmanager
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import secrets
import sqlite3
import threading
import time

from host import inventory, bootstrap
from sdk.contract import compact, digest, fields, label, loads, new, Refusal, require
from start import lock


def private(path):
    p = Path(path)
    require(p.is_absolute() and p.resolve() == p and p.is_file(), "invalid_local_file")
    if os.name != "nt":
        require(p.stat().st_uid in (0, os.geteuid()) and not p.stat().st_mode & 0o077,
                "private_file_required")
    return p


def policy(path):
    config = loads(private(path).read_bytes())
    require(config["version"] == 1 and config["target"].get("mode") in ("adopt", "initialize"),
            "invalid_host_policy")
    keys = set()
    require(type(config["port"]) is int and 1024 <= config["port"] <= 65535
            and config["port"] != config["target"]["port"] and config["callers"], "invalid_host_policy")
    for actor, rule in config["callers"].items():
        label(actor)
        fields(rule, "token_file actions intents", "preapproved")
        for k, allowed in (("actions", {"inspect","options","preview","apply","history","get_operation"}),
                           ("intents", {"adopt_system","initialize"}),
                           ("preapproved", rule["intents"])):
            values = rule.get(k, [])
            require(type(values) is list and all(type(v) is str and v in allowed for v in values)
                    and len(values) == len(set(values)), "invalid_host_policy")
        key = private(rule["token_file"]).read_bytes().strip()
        require(len(key) >= 32 and key not in keys, "invalid_host_authority")
        keys.add(key)
    target = config["target"]
    if target["mode"] == "initialize" and target.get("agent_grant_file"):
        require(bootstrap.agent_grant(target).encode() not in keys, "separate_manager_grant_required")
    return config


def authenticate(config, auth):
    for actor, rule in config["callers"].items():
        expected = private(rule["token_file"]).read_bytes().strip()
        if hmac.compare_digest(auth.encode(), b"Bearer " + expected):
            return actor
    raise Refusal("denied")


def adapter(intent):
    if intent == "initialize":
        return bootstrap.preflight, bootstrap.initialize
    require(intent == "adopt_system", "invalid_intent")
    from host import adoption
    return adoption.preview, adoption.apply


def safe_error(error):
    return error.code if isinstance(error, Refusal) else "host_unavailable"


def candidate(config, actor):
    rule = config["callers"][actor]
    cfg = config["target"]
    view, _, snapshot = inventory.profile(cfg)
    intent = "initialize" if cfg["mode"] == "initialize" else "adopt_system"
    if view["state"] == "managed":
        return dict(state="no_change", next="inspect", deployment=view["self_deployment"],
                    hint="使用该部署和 updates=true 查更新来源及候选，按普通发布流程自更新。")
    require(intent in rule["intents"], "host_permission_required")
    require(view["state"] in ("legacy", "uninitialized"), "ownership_review_required")
    require(not view["pending"], "operations_pending")
    require(not (intent == "adopt_system" and view["runtime"]["health"] != "ok"),
            "source_health_unverified")
    check, _ = adapter(intent)
    result = check(cfg)
    if result["state"] != "ready":
        return dict(state=result["state"], code=result["code"], next="stop")
    fingerprint = result["fingerprint"]
    scope = digest([config, actor, snapshot, fingerprint,
                    private(rule["token_file"]).read_bytes().hex()])
    return dict(state="ready", ref="host-choice-" + scope, intent=intent,
                version=label(cfg["version"]), sha256=cfg["sha256"], fingerprint=fingerprint,
                approval="approved" if intent in rule.get("preapproved", []) else "required",
                impact=dict(management_pause=bool(intent == "adopt_system" and cfg.get("allow_management_pause")),
                            existing_business="preserve", nodes=len(cfg.get("nodes", ["a", "b"]))))


class Journal:
    """One protected directory per installation. Journal stays up when Manager stops."""
    def __init__(self, path):
        self.path = Path(path)
        self.root = self.path.parent
        require(self.root.resolve() == self.root, "invalid_state_root")
        if os.name != "nt":
            require(not self.root.stat().st_mode & 0o077 and self.root.stat().st_uid == os.geteuid(),
                    "private_directory_required")
        self.wakeup = threading.Event()
        policy(self.path)
        with self.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS plans(
                plan TEXT PRIMARY KEY, actor TEXT NOT NULL, choice TEXT NOT NULL,
                expires INTEGER NOT NULL, operation TEXT UNIQUE, status TEXT NOT NULL,
                phase TEXT, code TEXT, approved_at INTEGER, receipt TEXT, updated INTEGER NOT NULL)""")

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.root / "operations.sqlite", timeout=5)) as db:
            db.row_factory = sqlite3.Row
            with db:
                db.execute("BEGIN IMMEDIATE")
                yield db

    @staticmethod
    def public(row):
        choice = loads(row["choice"])
        status = row["status"]
        if not row["operation"] and row["expires"] < time.time():
            status = "expired"
        return dict(plan_ref=row["plan"], operation_id=row["operation"], status=status,
                    approval="approved" if row["approved_at"] else choice["approval"],
                    receipt=loads(row["receipt"]) if row["receipt"] else None,
                    expires_at=row["expires"], intent=choice["intent"], version=choice["version"],
                    phase=row["phase"], code=row["code"], updated=row["updated"])

    def review(self, plan, *, approve=False):
        """Local operator only. No approval verb on the network."""
        with self.db() as db:
            row = db.execute("SELECT * FROM plans WHERE plan=?", (plan,)).fetchone()
            require(row is not None, "not_found")
            require(not row["operation"] and row["expires"] >= time.time(), "plan_inactive")
            choice = loads(row["choice"])
            config = policy(self.path)
            require(candidate(config, row["actor"]) == choice, "stale_plan")
            require("apply" in config["callers"][row["actor"]]["actions"], "denied")
            if approve:
                now = int(time.time())
                require(row["expires"] >= time.time(), "plan_expired")
                db.execute("UPDATE plans SET approved_at=?,updated=? WHERE plan=?", (now, now, plan))
                row = db.execute("SELECT * FROM plans WHERE plan=?", (plan,)).fetchone()
            return dict(self.public(row), actor=row["actor"], impact=choice["impact"],
                        sha256=choice["sha256"], project=config["target"]["project"])

    def recover(self):
        # Only a process holding the exclusive worker lock may call this.
        with self.db() as db:
            db.execute("UPDATE plans SET status='unknown', code='reconcile_required' WHERE status='running'")

    def call(self, auth, name, args):
        config = policy(self.path)
        actor = authenticate(config, auth)
        rule = config["callers"][actor]
        require(name in rule["actions"], "denied")
        if name == "inspect":
            fields(args, "view", "limit cursor")
            require(args["view"] in ("system", "inventory"))
            view, rows, snapshot = inventory.profile(config["target"])
            if args["view"] == "system":
                fields(args, "view")
                if view["state"] == "managed":
                    view["next"] = "inspect"
                    view["hint"] = "用 self_deployment 和 updates=true 检查管理器更新。"
                else:
                    intent = "initialize" if config["target"]["mode"] == "initialize" else "adopt_system"
                    if view["state"] not in ("uninitialized", "legacy"):
                        view.update(next="stop", code="runtime_mismatch" if view["state"] == "unverified"
                                    else "ownership_review_required")
                    elif intent not in rule["intents"] or "options" not in rule["actions"]:
                        view.update(next="stop", code="host_permission_required",
                                    hint="仅能查看已委托范围，管理器尚未升级。安装工具只完成接入。请设备管理员授予对应意图和候选查询权限。")
                    else:
                        view.update(next="options", area="system")
                return view
            size = args.get("limit", 12)
            require(type(size) is int and 1 <= size <= 50, "invalid_limit")
            offset = 0
            if "cursor" in args:
                head, _, tail = args["cursor"].partition(".")
                require(head.isdecimal() and len(head) < 10 and tail == digest([actor, snapshot, head]),
                        "inventory_changed")
                offset = int(head)
            batch = dict(items=rows[offset:offset+size], total=len(rows), coverage=view.get("coverage"))
            if offset+size < len(rows):
                head = str(offset+size)
                batch.update(cursor=head+"."+digest([actor, snapshot, head]))
            return batch
        if name in ("options", "preview"):
            if name == "options":
                fields(args, "", "intent area")
                require(args.get("area", "system") == "system")
            else:
                fields(args, "ref")
            choice = candidate(config, actor)
            if choice["state"] != "ready":
                return dict(items=[], **choice)
            row = {k:v for k,v in choice.items() if k != "fingerprint"}
            if name == "options":
                require(args.get("intent", choice["intent"]) == choice["intent"], "intent_unavailable")
                return dict(items=[row], next="preview" if "preview" in rule["actions"] else "stop")
            require(args["ref"] == choice["ref"], "stale_option")
            if "apply" not in rule["actions"]:
                return dict(row, approval="unavailable", next="stop", code="host_permission_required")
            now, plan = int(time.time()), new("host-plan")
            with self.db() as db:
                db.execute("DELETE FROM plans WHERE operation IS NULL AND expires<?", (now,))
                db.execute("INSERT INTO plans(plan,actor,choice,expires,status,updated) VALUES(?,?,?,?,?,?)",
                           (plan, actor, compact(choice), now+600, "previewed", now))
            return dict(row, plan_ref=plan, expires_at=now+600,
                        next="apply" if row["approval"] == "approved" else "await_approval")
        if name == "history":
            fields(args, "view")
            require(args["view"] == "system")
            with self.db() as db:
                return dict(items=[self.public(r) for r in db.execute(
                    "SELECT * FROM plans WHERE actor=? AND operation IS NOT NULL ORDER BY updated DESC LIMIT 30",
                    (actor,))])
        if name == "get_operation":
            fields(args, "", "operation_id plan_ref")
            require(len(args) == 1)
            column = "operation" if "operation_id" in args else "plan"
            with self.db() as db:
                row = db.execute(f"SELECT * FROM plans WHERE {column}=? AND actor=?",
                                 (next(iter(args.values())), actor)).fetchone()
                require(row is not None, "not_found")
                return self.public(row)
        require(name == "apply", "unknown_action")
        fields(args, "plan_ref confirm")
        require(args["confirm"] is True, "approval_required")
        plan = args["plan_ref"]
        with self.db() as db:
            row = db.execute("SELECT * FROM plans WHERE plan=? AND actor=?", (plan, actor)).fetchone()
            require(row is not None, "not_found")
            if row["operation"]:
                return self.public(row)
            now = int(time.time())
            require(row["expires"] >= now, "plan_expired")
            choice = loads(row["choice"])
            require(row["approved_at"] or (choice["approval"] == "approved"
                    and choice["intent"] in rule.get("preapproved", [])),
                    "approval_required")
            require(not db.execute("SELECT 1 FROM plans WHERE status IN ('running','queued','unknown')").fetchone(),
                    "operation_in_progress")
            op = new("host-op")
            db.execute("UPDATE plans SET operation=?,status='queued',updated=? WHERE plan=?", (op,now,plan))
        self.wakeup.set()
        return dict(status="queued", operation_id=op, plan_ref=plan)

    def advance(self, op, status, code=None, phase=None, receipt=None):
        with self.db() as db:
            db.execute("""UPDATE plans SET status=?,code=?,phase=coalesce(?,phase),receipt=?,updated=?
                       WHERE operation=? AND status='running'""", (status,code,phase,compact(receipt) if receipt else None,int(time.time()),op))

    def step(self):
        with self.db() as db:
            row = db.execute("SELECT * FROM plans WHERE status='queued'").fetchone()
            if not row:
                return
            db.execute("UPDATE plans SET status='running',phase='rechecking' WHERE operation=?", (row["operation"],))
        op = row["operation"]
        started = False
        try:
            config = policy(self.path)
            choice = loads(row["choice"])
            require(row["expires"] >= time.time(), "plan_expired")
            require(candidate(config, row["actor"]) == choice, "stale_plan")
            _, apply = adapter(choice["intent"])
            started = True
            def progress(phase):
                self.advance(op, "running", phase=label(phase))
            result = apply(config["target"], choice["fingerprint"], op, progress=progress)
            require(result["state"] in ("succeeded", "failed", "blocked", "unknown"), "invalid_receipt")
            receipt = {key: label(result[key]) for key in ("release_id", "operation_id", "recovery")
                       if result.get(key)}
            if type(result.get("replicas")) is int:
                receipt["replicas"] = result["replicas"]
            receipt["sha256"] = choice["sha256"]
            self.advance(op, result["state"], label(result["code"]), receipt=receipt)
        except Exception as exc:
            self.advance(op, "unknown" if started else "blocked", safe_error(exc))

    def work(self):
        while True:
            self.wakeup.wait(timeout=2)
            self.wakeup.clear()
            self.step()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        try:
            require(self.path == "/v1/call" and not self.headers.get("Transfer-Encoding"))
            size = int(self.headers.get("Content-Length", "0"))
            require(0 < size <= 32768 and self.headers.get_content_type() == "application/json")
            body = loads(self.rfile.read(size))
            fields(body, "action input", "request_id")
            action = body["action"].removeprefix("interaction.")
            data = self.server.journal.call(self.headers.get("Authorization", ""), action, body["input"])
        except Exception as exc:
            data = dict(state="blocked", code=safe_error(exc), next="stop")
        buf = compact(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(buf)))
        self.end_headers()
        self.wfile.write(buf)


def serve(path):
    journal = Journal(path)
    with lock(journal.root / "service.lock"):
        with ThreadingHTTPServer(("127.0.0.1", policy(path)["port"]), Handler) as http:
            http.journal = journal
            journal.recover()
            threading.Thread(target=journal.work, daemon=True).start()
            http.serve_forever()


if __name__ == "__main__":
    os.umask(0o077)
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("policy", type=Path)
    parser.add_argument("action", nargs="?", choices=("serve", "review", "approve"), default="serve")
    parser.add_argument("plan", nargs="?")
    args = parser.parse_args()
    if args.action == "serve":
        serve(args.policy)
    else:
        if not args.plan:
            parser.error("plan reference required")
        print(compact(Journal(args.policy).review(args.plan, approve=args.action == "approve")))
