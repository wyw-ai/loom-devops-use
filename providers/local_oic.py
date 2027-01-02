"""Control one preassigned package on an existing local OIC through its CLI."""

import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from sdk.contract import Refusal, compact, digest as fingerprint, loads, require
from sdk.manifest import snapshot


def _hex(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)


def _absolute(value):
    return (
        isinstance(value, str) and "\0" not in value
        and Path(value).is_absolute() and ".." not in Path(value).parts
    )


def validate(conf, package, digest):
    require(isinstance(conf, dict), "package_not_approved")
    local = conf.get("local")
    releases = conf.get("releases")
    require(
        conf.get("provider") == "oic" and not conf.get("url") and not conf.get("argv")
        and isinstance(local, dict)
        and all(_absolute(local.get(k)) for k in ("binary", "config"))
        and ("state_dir" not in local or _absolute(local["state_dir"]))
        and ("user" not in local or isinstance(local["user"], str)
             and re.fullmatch("[a-zA-Z_][a-zA-Z0-9_.-]{0,127}", local["user"]))
        and isinstance(conf.get("config", {}), dict)
        and package == conf.get("package")
        and isinstance(releases, dict) and _hex(digest)
        and _absolute(releases.get(digest)) and Path(releases[digest]).name == "app.yaml",
        "package_not_approved",
    )
    for key in (package, conf.get("instance"), local.get("host"), local.get("channel")):
        require(isinstance(key, str) and re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", key),
                "bad_reference")
    for key in (package, conf["instance"]):
        require(len(key) <= 64 and key not in ("oic", "workspace") and not key.startswith("wi_"),
                "bad_reference")
    adoption = conf.get("adoption")
    require(adoption is None or (
        isinstance(adoption, dict)
        and set(adoption) == {"sha256", "revision"}
        and _hex(adoption["sha256"])
        and _hex(adoption["revision"])
    ), "invalid_adoption")


def _check_status(status, local):
    require(status.get("running") is True and status.get("instance_ref") == "oic",
            "provider_offline")
    host = status.get("status")
    require(isinstance(host, dict) and host.get("host_id") == local["host"]
            and host.get("channel_id") == local["channel"], "unexpected_host")


def _installed_version(conf, package, source):
    """Resolve a reported path to one pre-approved release. Never open the reported path."""
    matches = [version for version, path in conf["releases"].items()
               if isinstance(path, str)
               and source in (str(Path(path)), str(Path(path).parent))]
    require(len(matches) == 1, "unexpected_package")
    validate(conf, package, matches[0])
    return matches[0]


def _execution(local):
    allowed = {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "TMPDIR", "USERPROFILE", "HOME"}
    options = dict(cwd=Path(local["config"]).parent,
                   env={k: v for k, v in os.environ.items() if k.upper() in allowed})
    if "user" in local:
        require(os.name == "posix", "invalid_oic_user")
        import pwd

        try:
            account = pwd.getpwnam(local["user"])
        except KeyError:
            raise Refusal("invalid_oic_user") from None
        require(account.pw_uid != 0 and os.geteuid() in (0, account.pw_uid), "invalid_oic_user")
        options.update(env={"PATH": "/usr/bin:/bin", "HOME": account.pw_dir}, umask=0o077)
        if os.geteuid() == 0:
            options.update(user=account.pw_uid, group=account.pw_gid, extra_groups=[])
    return options


def _cli(local, *args, settings=None):
    argv = [local["binary"], "--config", local["config"], "--json", "--non-interactive", *args]
    payload = b""
    if settings is not None:
        payload = compact(settings).encode()
        require(len(payload) < 1 << 20, "invalid_input")
        argv.extend(["--input", "-"])
    timeout = 35
    if args[:2] == ("app", "rollout") and "--dry-run" not in args:
        # Each replica has its own readiness and drain budget. A 35-second
        # deadline for the entire transition can kill a healthy CLI mid-roll.
        timeout += settings["replicas"] * (
            35 + settings["min_ready_seconds"] + settings["drain_timeout"]
        )
    try:
        result = subprocess.run(
            argv, input=payload, capture_output=True, timeout=timeout, **_execution(local),
        )
    except subprocess.TimeoutExpired:
        raise Refusal("outcome_unknown") from None
    except OSError:
        raise Refusal("provider_offline") from None
    if result.returncode:
        if args[0] == "inspect" and _not_installed(result.stderr, args[1]):
            return None
        # The CLI wraps loopback errors in one generic code. Only this exact
        # negative lookup proves an instance name is free, including stopped apps.
        if args[:2] == ("app", "inspect") and loads(result.stderr).get("error") == {
            "code": "OIC_CLI_ERROR", "message": 'local control: {"error":"instance not found"}',
        }:
            return None
        raise Refusal("provider_failed")
    result = loads(result.stdout)
    require(isinstance(result, dict), "invalid_provider_response")
    return result


def _not_installed(raw, package):
    """Accept only the CLI's exact negative package/bundle lookup."""
    kind = "bundle" if package.startswith("bundle:") else "package"
    expected = {
        "code": "OIC_CLI_ERROR",
        "message": f'local control: {{"error":"NOT_FOUND: {kind} not installed"}}',
    }
    try:
        return loads(raw).get("error") == expected
    except (ValueError, TypeError, Refusal):
        return False


def _save(path, record):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(compact(record).encode())
    try:
        os.replace(f.name, path)
    finally:
        Path(f.name).unlink(missing_ok=True)


def _remember_package(record, package):
    """Keep every package that can still identify this owned instance.

    A failed switch may leave OIC on the previous package after the new package
    has already been installed. Dropping the previous mapping at that point makes
    the still-running old release impossible to adopt or roll back. The release
    set is small and approved; retain its unique package receipts.
    """
    packages = record.setdefault("packages", [])
    if package not in packages:
        packages.append(package)


def _transition_revision(row, settings, previous):
    """Only for ambiguous CLI failures. Reproduce OIC's deviceInstance JSON
    (instances.go) and hashValue (management.go). Any mismatch fails closed.
    """
    state = {}
    if policy := row.get("rollout"):
        # Struct field order is significant in Go's hashValue.
        state["rollout"] = {k: policy[k] for k in (
            "replicas", "max_unavailable", "max_surge", "min_ready_seconds",
            "drain_timeout", "http_port", "restart_id",
        ) if k in policy}
    state.update(name=row["instance_id"], package=row["package"], owner="local", autostart=False)
    if settings:
        state["config"] = loads(compact(settings))  # Go sorts map keys, not struct fields.
    if exports := row.get("exports"):
        state["exports"] = {}
        if exports.get("instance_ref"):
            state["exports"]["instance_ref"] = exports["instance_ref"]
        if "actions" in exports:
            state["exports"]["actions"] = exports["actions"]

    def revision(running, prior):
        state.update(autostart=running, revision=prior)
        raw = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
        for char in "<>&\u2028\u2029":
            raw = raw.replace(char, "\\u%04x" % ord(char))
        return hashlib.sha256(raw.encode()).hexdigest()

    if not previous:
        previous = revision(False, "")
        if not row["autostart"]:
            return previous
    return revision(row["autostart"], previous)


def rollout_policy(slot, dep, intent, key):
    from manager.rollout import profile, policy

    if intent in ("stop", "undeploy"):
        return None
    count = dep.get("replicas", 1)
    if profile(slot).get("runtime") != "oic":
        require(intent != "scale" and count == 1 and not dep.get("rolling"), "scale_unsupported")
        return None
    require(type(count) is int and 0 < count <= slot["max_replicas"], "scale_unsupported")
    result = dict(replicas=count, **policy(slot, dep, {"replicas": count}))
    if intent == "restart":
        require(isinstance(key, str) and key, "missing_operation")
        result["restart_id"] = fingerprint(["restart", key])
    if slot.get("local_service") == "chat":
        result["http_port"] = slot["units"]["chat"]["config"]["port"]
    return result


def reconcile(conf, intent, package, digest, *, rollout=None):
    validate(conf, package, digest)
    require(intent in ("apply", "probe", "start", "stop", "restart", "undeploy")
            or intent == "scale" and rollout,
            "unsupported_intent")
    try:
        _reconcile(conf, intent, package, digest, rollout)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        # Neither CLI diagnostics nor filesystem paths belong in operation history.
        raise Refusal("invalid_provider_response") from None


def _reconcile(conf, intent, package, digest, rollout):
    local, instance = conf["local"], conf["instance"]
    releases, settings = conf["releases"], conf.get("config", {})
    source = Path(releases[digest])
    directory = Path(local.get("state_dir", Path(local["config"]).parent / ".loom-devops-oic"))
    slot = fingerprint([local["config"], local["host"], local["channel"], package])
    path = directory / (slot + ".json")
    require(directory.resolve() == directory and not path.is_symlink(), "invalid_path")
    binding = fingerprint([local.get("user"), instance, settings])
    try:
        record = loads(path.read_bytes())
    except FileNotFoundError:
        record = {}
    else:
        require(record and record["binding"] == binding, "unexpected_instance")

    def call(*args, **kwargs):
        return _cli(local, *args, **kwargs)

    _check_status(call("status"), local)

    def installed():
        return call("inspect", package) is not None

    def check_instance(row):
        require(row["instance_id"] == instance and row["package"] == package
                and row["owner"] == "local" and _hex(row["revision"]), "unexpected_instance")

    def inspect(*, transition=False):
        view = call("inspect", package)
        require(view and view["name"] == package and not view.get("registry"), "unexpected_package")
        rows = view["instances"]
        require(len(rows) <= 1 and view["references"] == ([instance] if rows else []),
                "unexpected_instance")
        row = rows[0] if rows else None
        if rows:
            check_instance(row)

        def matches(item):
            return (view["sha256"] == item["sha256"] and item["digest"] in releases
                    and view["source"] in (
                        str(Path(releases[item["digest"]])),
                        str(Path(releases[item["digest"]]).parent),
                    ))

        # A lost response must not let us adopt an arbitrary revision. Only
        # promote the exact package + instance transition precomputed by OIC.
        pending = record.get("pending_rollout")
        if pending and row and pending["revision"] == row["revision"]:
            require(matches(pending["package"]) and row["autostart"]
                    and pending["exports"] == row.get("exports")
                    and pending["rollout"] == row.get("rollout"), "unexpected_instance")
            record["revision"] = row["revision"]
            _remember_package(record, pending["package"])
            record.pop("pending_rollout")
            _save(path, record)
        match = next((item for item in record.get("packages", []) if matches(item)), None)
        require(match, "unexpected_package")
        if not transition:
            require(record.get("revision") == (row["revision"] if row else None), "unexpected_instance")
        return match["digest"], row

    def deploy_pool(current, policy):
        require(source.resolve() == source and source.is_file()
                and not directory.resolve().is_relative_to(source.parent), "invalid_path")
        require(snapshot(source.parent) == digest, "source_changed")
        args = ("app", "rollout", instance, str(source), "--revision", current["revision"])
        plan = call(*args, "--dry-run", settings=policy)
        sha, revision = plan["sha256"], plan["revision"]

        def verify_plan(reply, preview):
            require(reply.get("exports_compatible") is True
                    and reply.get("instance_exports") == current.get("exports"), "incompatible_exports")
            require(reply["host"] == local["host"] and reply["channel"] == local["channel"]
                    and reply["instance_id"] == instance and reply["package"] == reply["name"] == package
                    and not reply.get("registry") and reply["source"] == str(source)
                    and reply["previous_revision"] == current["revision"]
                    and _hex(revision) and reply["revision"] == revision
                    and _hex(sha) and reply["sha256"] == sha and reply["dry_run"] is preview
                    and reply["replicas"] == policy["replicas"] and reply["rollout"] == policy,
                    "unexpected_plan")

        verify_plan(plan, True)
        require(snapshot(source.parent) == digest, "source_changed")
        record["pending_rollout"] = dict(
            revision=revision, package=dict(digest=digest, sha256=sha),
            exports=current.get("exports"), rollout=policy,
        )
        _save(path, record)
        result = call(*args, "--sha256", sha, settings=policy)
        verify_plan(result, False)
        observed, after = inspect()
        require(result.get("installed") is True and observed == digest and after
                and after["revision"] == revision and "pending_rollout" not in record,
                "install_unverified")
        return after

    def remove_instance():
        _, target = inspect()
        require(target and not target["autostart"] and not target["ready"], "stop_unverified")
        try:
            call("app", "remove", instance)
        finally:
            _, remaining = inspect(transition=True)
            if not remaining:
                record.pop("revision")
                _save(path, record)
        require(not remaining, "remove_unverified")

    def change(*args, running, **kwargs):
        # OIC persists autostart and its new revision before launching the
        # worker. A failed launch can therefore leave a recoverable instance.
        try:
            row = call(*args, **kwargs)
        except Refusal:
            _, after = inspect(transition=True)
            previous = record.get("revision")
            if after and after["revision"] != previous:
                require((not previous or after["autostart"] is running)
                        and after["revision"] == _transition_revision(after, settings, previous),
                        "unexpected_instance")
                record["revision"] = after["revision"]
                _save(path, record)
                if not previous and not after["ready"]:
                    if after["autostart"]:
                        change("app", "stop", instance, running=False)
                    remove_instance()
            raise
        check_instance(row)
        require(row["autostart"] is running, "unexpected_instance")
        record["revision"] = row["revision"]
        _save(path, record)
        return row

    old, row = None, None
    if installed():
        if not record:
            adoption = conf.get("adoption")
            require(adoption and intent == "apply", "explicit_adoption_required")
            view = call("inspect", package)
            rows = view.get("instances")
            # A first publication may already target the next version. Establish
            # ownership of the exact *old* package before the normal upgrade path.
            baseline = _installed_version(conf, package, view.get("source"))
            previous = Path(releases[baseline])
            require(view.get("name") == package and not view.get("registry")
                    and view.get("sha256") == adoption["sha256"]
                    and isinstance(rows, list) and len(rows) == 1
                    and view.get("references") == [instance]
                    and previous.resolve() == previous and previous.is_file()
                    and not directory.is_relative_to(previous.parent)
                    and snapshot(previous.parent) == baseline,
                    "unexpected_package")
            check_instance(rows[0])
            require(rows[0]["revision"] == adoption["revision"], "unexpected_instance")
            if baseline != digest:
                active = rows[0]
                count = active.get("replicas", 1)
                require(active.get("ready") is True and active.get("registered") is True
                        and active.get("autostart") is True
                        and type(count) is int and count > 0 and active.get("ready_replicas", 1) == count,
                        "service_not_registered")
                proof = call("validate", str(previous))
                require(proof.get("valid") is True and proof.get("app") == package
                        and snapshot(previous.parent) == baseline, "rollback_unverified")
                require(call("inspect", package) == view, "unexpected_instance")
            record.update(binding=binding,
                          packages=[dict(digest=baseline, sha256=adoption["sha256"])],
                          revision=adoption["revision"])
            _save(path, record)
        old, row = inspect()
    elif intent == "undeploy":
        path.unlink(missing_ok=True)
        return
    else:
        # A disappearing adoption target never authorizes a replacement install.
        require(record or not conf.get("adoption"), "not_installed")
        require(intent == "apply" and not record.get("revision"), "not_installed")

    if row and intent not in ("stop", "undeploy", "probe"):
        require(not row.get("rollout") or rollout, "replica_policy_required")
        if rollout and rollout.get("http_port") and not row.get("rollout"):
            # A legacy Chat worker holds the listener itself. The operator
            # must explicitly release it before OIC can own the stable port.
            require(not row["ready"] and not row["autostart"], "chat_listener_migration_required")
    require(old == digest or intent == "apply", "package_changed")
    if old != digest and not (row and rollout):
        if not row:
            require(call("app", "inspect", instance) is None, "unexpected_instance")
        require(source.resolve() == source and source.is_file()
                and not directory.resolve().is_relative_to(source.parent), "invalid_path")
        require(snapshot(source.parent) == digest, "source_changed")
        args = ["upgrade", package, str(source)] if old else ["install", str(source)]
        plan = call(*args, "--dry-run")
        sha = plan["sha256"]
        if old:
            require(plan.get("exports_compatible") is True, "incompatible_exports")
        for item in plan["instances"]:
            check_instance(item)
        require(_hex(sha) and plan["host"] == local["host"] and plan["channel"] == local["channel"]
                and not plan["bundle"] and len(plan["packages"]) == 1
                and plan["packages"][0]["name"] == package and plan["packages"][0]["sha256"] == sha
                and plan["packages"][0]["source"] == str(source)
                and (not plan["instances"] or [i["revision"] for i in plan["instances"]]
                     == ([row["revision"]] if row else [])),
                "unexpected_plan")
        require(snapshot(source.parent) == digest, "source_changed")
        prior_exports = row.get("exports") if row else None
        if row and row["autostart"]:
            change("app", "stop", instance, running=False)
        record["binding"] = binding
        if not old:
            record["packages"] = []
        _remember_package(record, dict(digest=digest, sha256=sha))
        _save(path, record)
        result = call(*args, "--sha256", sha)
        require(result["installed"] and result["sha256"] == sha, "install_unverified")
        old, row = inspect(transition=True)
        require(old == digest, "install_unverified")
        if row:
            require(not row["autostart"] and not (row["ready"] or row["registered"]),
                    "stop_unverified")
            record["revision"] = row["revision"]
            _save(path, record)
            # The installed package may expose more than the existing instance.
            # Recreating it with package defaults could broaden its authority.
            require(row.get("exports") == prior_exports, "unexpected_instance")
        _save(path, record)

    if intent in ("stop", "undeploy") or (intent == "restart" and not rollout):
        if row and row["autostart"]:
            change("app", "stop", instance, running=False)
            _, row = inspect()
        require(not row or not (row["ready"] or row["autostart"]), "stop_unverified")
        if intent == "undeploy":
            if row:
                remove_instance()
            call("uninstall", package)
            require(not installed(), "remove_unverified")
            path.unlink()
            return
        if intent == "stop":
            return

    if not row:
        require(intent == "apply", "not_installed")
        require(call("app", "inspect", instance) is None, "unexpected_instance")
        if rollout:
            row = change("app", "create", package, "--name", instance, settings=settings, running=False)
        else:
            row = change("run", package, "--name", instance, settings=settings, running=True)
    if rollout and intent != "probe":
        policy = rollout.copy()
        previous = row.get("rollout", {})
        if "restart_id" in previous:
            policy.setdefault("restart_id", previous["restart_id"])
        if previous != policy or old != digest or not row["ready"] or not row["autostart"]:
            row = deploy_pool(row, policy)
    elif not rollout and intent != "probe" and not row["ready"]:
        change("app", "start", instance, running=True)
    count = rollout["replicas"] if rollout else 1
    deadline = time.monotonic() + 10
    while True:
        observed, row = inspect()
        require(observed == digest, "package_changed")
        if row.get("rollout"):
            require(row["replicas"] == count, "unexpected_replicas")
            ready = row["ready_replicas"] == count
        else:
            require(count == 1, "unexpected_replicas")
            ready = True
        if row["ready"] and row["registered"] and ready:
            return
        require(row["autostart"] and time.monotonic() < deadline, "service_not_registered")
        time.sleep(0.2)
