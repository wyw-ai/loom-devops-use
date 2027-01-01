"""Compose Registry releases with operator-bound OIC targets in a store plan.

A catalog describes relationships. Local configuration and executable paths
always come from the environment. Neither crosses the public receipt boundary.
"""
import hashlib
import os
import re
import tempfile
from pathlib import Path
import platform
import subprocess
import sys

from manager import store_delivery, store_reuse
from providers import local_oic, oic
from sdk.contract import Refusal, digest, label, require

HINTS = {
    **store_delivery.HINTS,
    "store_cache_required": "请检查该 OIC 的独立制品目录，确保管理器可写、OIC 可读取制品。",
    "store_oic_required": "此环境尚无可安装该包的 OIC，请检查运行主机、软件源和包绑定。",
    "store_oic_select": "有多个可用 OIC，请在 changes.selections 中选择目标。",
    "store_input_required": "请按 inputs 填写所需标识后重新预览，无需提供密钥。",
    "store_binding_required": "请在运行主机补齐列出的依赖绑定，再重新预览。",
    "store_binding_unconfirmed": "此设备的安装配置未绑定所选服务实例。请核对依赖绑定，或改选与设备匹配的实例。",
    "store_dependency_failed": "请先核对上游组件的状态和缺项。",
    "store_oic_conflict": "设备已存在不同版本、配置或未就绪实例。请先在设备详情核对，不会覆盖。",
    "store_oic_offline": "目标 OIC 未连接，或无法确认主机和通道。",
    "store_package_mismatch": "目标平台缺少唯一的匹配制品，或摘要与上架记录不符。",
    "store_registration_pending": "OIC 已接收安装，请复查实例运行状态和 OIS 登记。",
    "provider_failed": "OIC 拒绝了本次操作，请核对本机运行配置和 Registry 读取能力。",
    "store_verification_failed": "上架记录或安装证据已变化，请重新检查现场。",
    "store_worker_update": "商店负责首次安装和复用。已装包请通过设备应用的更新流程处理。",
    "denied": "当前身份缺少此目标的安装或发布授权。",
}


def hint(code):
    return HINTS.get(code, "请核对运行位置、发布来源和设备状态后重新预览。")


def _block(step, code):
    step.pop("planned_action", None)
    step.update(state="blocked", code=code, hint=hint(code))


# Volatile binding. A seed's approved profile is verified before opening the
# console. No machine paths or runtime grants are imported from subscriptions.
_SEEDS = {}


def bind_seed(site_id, cfg, lane):
    if not cfg.get("oic_binary") or not cfg.get("oic_config"):
        return
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine().lower(), platform.machine().lower())
    _SEEDS[str(site_id)] = dict(
        local=dict(binary=cfg["oic_binary"], config=cfg["oic_config"], host="server", channel="server"),
        platform="windows" if sys.platform == "win32" else sys.platform, arch=arch,
        directory=str(lane / "artifacts"))


def _target(db, site, grant, environment, step, selection=None):
    grant.approved("deploy", dict(environment=environment))
    options = {}
    targets = site["environments"][environment].get("store_oic", {})
    seed = _SEEDS.get(str(db.site_id))
    if (not targets and seed and site.get("standard_oi", {}).get("environment") == environment
            and grant.actor in ("agent", "console", "@local")
            and not step.get("inputs") and not step["_bindings"] and not step["requires"]):
        # Configured services must use a host contract. Only standalone packages
        # with an existing trusted recipe can use the standard local target.
        from manager.registry_recipes import subscribed
        cfg = site.get("distributions", {}).get(step["registry"], {})
        package = "app/" + step["application"]
        if (package in cfg.get("packages", []) and subscribed(cfg, package, step["repository"])
                and seed["platform"] in step["_platforms"]):
            key = "server"
            rule = dict(repository=step["repository"], registry=step["registry"], package=step["application"])
            options["oic-" + digest([grant.actor, environment, step["_key"], seed, rule])[:28]] = (key, seed, rule)
    for key, target in targets.items():
        if not grant.has("store_nodes", key):
            continue
        rule = target.get("packages", {}).get(step["_key"])
        if not rule or rule["repository"] != step["repository"] or rule["registry"] != step["registry"]:
            continue
        if rule["package"] != step["application"] or target["platform"] not in step["_platforms"]:
            continue
        # Only the host can opt a setting into public input or dependency injection.
        if (set(rule.get("inputs", [])) != {i["key"] for i in step.get("inputs", [])}
                or rule.get("bindings", {}) != step["_bindings"]
                or sorted(rule.get("requires", [])) != sorted(step["requires"])):
            continue
        ref = "oic-" + digest([grant.actor, environment, key, step["_key"], target])[:28]
        options[ref] = (key, target, rule)
    if len(options) > 1:
        step["candidates"] = [dict(ref=k, name=v[0]) for k, v in options.items()]
    if selection:
        require(selection in options, "stale_plan")
    require(options, "store_oic_required")
    require(selection or len(options) == 1, "store_oic_select")
    step["selected"] = selection or next(iter(options))
    node, target, rule = options[step["selected"]]
    step["node"] = node
    return target, rule


def _dependencies(steps):
    return {s["id"]: s for s in steps if s["kind"] in ("app", "oiapp")}


def _settings(target, rule, step, steps):
    local = target["local"]
    instance = label(rule.get("instance", step["application"]))
    ref = oic.instance_ref(local["channel"], local["host"], instance, step["application"])
    step["_instance"] = instance
    step["_expected"] = ref
    config = dict(rule.get("config", {}))
    require(not (config.keys() & (step["_bindings"].keys() | step["_values"].keys())),
            "store_binding_required")
    config.update(step["_values"])
    deps = _dependencies(steps)
    for field, member in step["_bindings"].items():
        upstream = deps[member]
        require(upstream.get("_expected"), "store_dependency_failed")
        config[field] = upstream["_expected"]
    missing = []
    for name in step["requires"]:
        parent = deps[name]
        if (parent.get("placement", {}).get("strategy") in ("reuse", "new")
                or parent.get("selected", "").startswith("reuse-")):
            require(parent.get("deployment") and rule.get("services", {}).get(name, {}).get("deployment")
                    == parent["deployment"], "store_binding_unconfirmed")
    for name, binding in rule.get("services", {}).items():
        require(name in step["requires"], "store_binding_required")
        parent = deps[name]
        if not parent.get("deployment") or binding["deployment"] != parent["deployment"]:
            missing.append(name)
        else:
            require(not (config.keys() & binding["config"].keys()), "store_binding_required")
            config.update(binding["config"])
    # Host-owned values are never supplied by a public form or copied into a receipt.
    for name, resource in rule.get("resources", {}).items():
        values = target.get("resources", {}).get(resource, {})
        if not values:
            missing.append(name)
        else:
            require(not (config.keys() & values.keys()), "store_binding_required")
            config.update(values)
    for field, title in rule.get("sockets", {}).items():
        path = config.get(field)
        if not path or not Path(path).is_absolute() or not Path(path).is_socket():
            missing.append(title)
        elif local.get("user"):
            try:
                if subprocess.run(["/usr/bin/test", "-w", path], timeout=3, stdin=subprocess.DEVNULL,
                                  capture_output=True, **local_oic._execution(local)).returncode:
                    missing.append(title)
            except (OSError, subprocess.TimeoutExpired):
                missing.append(title)
    if missing:
        step["missing"] = list(dict.fromkeys(missing))
        raise Refusal("store_binding_required")
    return config


def _artifact(target, delivery):
    choices = [a for a in delivery["artifacts"]
               if a["platform"] in (target["platform"], "any")
               and a["arch"] in (target["arch"], "any")]
    require(len(choices) == 1 and local_oic._hex(choices[0]["sha256"]), "store_package_mismatch")
    return choices[0]["sha256"]


def _cache(target):
    # An isolated OIC user must not need access to Registry credentials.
    root = Path(target["cache_dir"])
    require(root.is_absolute() and root.resolve() == root and root.is_dir()
            and root != Path(target["directory"]).resolve()
            and os.access(root, os.W_OK | os.X_OK), "store_cache_required")
    if target["local"].get("user"):
        account = local_oic._execution(target["local"])
        mode = root.stat()
        if "user" in account:
            require(mode.st_uid == os.geteuid() and mode.st_gid == account["group"]
                    and (mode.st_mode & 0o777) in (0o710, 0o750), "store_cache_required")
        require(subprocess.run(["/usr/bin/test", "-x", str(root)], timeout=3,
                               stdin=subprocess.DEVNULL, **account).returncode == 0, "store_cache_required")
    return root


def _local_archive(target, sha):
    require(local_oic._hex(sha), "store_package_mismatch")
    source = Path(target["directory"]) / (sha + ".zip")
    require(source.is_absolute() and source.resolve() == source and source.is_file(), "store_package_mismatch")
    root = _cache(target) if "cache_dir" in target else None
    hashed = hashlib.sha256()
    # Keep the source stable across dry-run, apply and future revalidation.
    pending = None
    try:
        if root:
            pending = tempfile.NamedTemporaryFile(dir=root, delete=False)
        with source.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                hashed.update(chunk)
                if pending:
                    pending.write(chunk)
        require(hashed.hexdigest() == sha, "store_package_mismatch")
        if not pending:
            return source
        pending.close()
        path = Path(pending.name)
        if target["local"].get("user"):
            os.chown(path, -1, root.stat().st_gid)
        path.chmod(0o440 if target["local"].get("user") else 0o400)
        final = root / source.name
        os.replace(path, final)
        pending = None
        return final
    except OSError:
        raise Refusal("store_cache_required") from None
    finally:
        if pending:
            pending.close()
            Path(pending.name).unlink(missing_ok=True)


def _inventory(target, step, settings, delivery):
    local, package = target["local"], step["application"]
    status = local_oic._cli(local, "status")
    local_oic._check_status(status, local)
    require(status["status"].get("connected"), "store_oic_offline")
    item = local_oic._cli(local, "inspect", package)
    row = local_oic._cli(local, "app", "inspect", step["_instance"])
    if item is None and row is None:
        if "directory" in target and "cache_dir" in target:
            _cache(target)
        return False
    require(item and row and delivery.get("artifacts")
            and item["sha256"] == _artifact(target, delivery)
            and row.get("package") == package and row.get("owner") == "local"
            and row.get("autostart") and row.get("version") == delivery["distribution_version"],
            "store_oic_conflict")
    if not step.get("_revision"):
        # app inspect redacts instance config. Ask the installer to recompute
        # the exact revision without committing a change.
        try:
            _, preview = _prepare(target, step, delivery, settings)
        except Refusal:
            raise Refusal("store_oic_conflict") from None
        step["_revision"] = preview["instances"][0]["revision"]
    require(row["revision"] == step["_revision"], "store_oic_conflict")
    pub = local_oic._cli(local, "app", "publication", step["_instance"], "--package", package,
                         "--connection", target.get("connection", "default"))
    require(pub.get("instance_ref") == step["_expected"]
            and all(pub.get(k) is True for k in ("connected", "created", "ready", "registered")),
            "store_registration_pending")
    step.update(instance_ref=pub["instance_ref"], registered=True, release_id=delivery["release_id"],
                distribution_version=delivery["distribution_version"])
    return True


def plan(db, grant, environment, entries, steps, selections, inputs, mode):
    values = {} if inputs is None else inputs
    require(isinstance(values, dict) and values.keys() <= {e["id"] for e in entries}, "invalid_input")
    site = db.site()
    unique = set()
    for entry in entries:
        name = entry["id"]
        fields = entry.get("inputs", {})
        args = values.get(name, {})
        require(isinstance(args, dict) and args.keys() <= fields.keys() and all(
            isinstance(v, str) and re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_.-]{0,95}", v)
            for v in args.values()), "invalid_input")
        delivery = dict(id="registry/" + name, kind="registry", name=entry["name"], state="blocked")
        step = dict(id=name, name=entry["name"], kind="oiapp", state="blocked",
                    requires=entry.get("requires", []), _key=entry["key"], _values=args,
                    _bindings=entry.get("bindings", {}), _platforms=entry["platforms"])
        if fields:
            step["inputs"] = [dict(key=k, label=v, value=args.get(k, "")) for k, v in fields.items()]
        steps.extend([delivery, step])
        try:
            store_delivery.plan(db, grant.actor, entry, delivery)
            delivery["planned_action"] = delivery["delivery_action"]
        except Refusal as error:
            _block(delivery, error.code)
            _block(step, "store_dependency_failed")
            continue
        try:
            step.update({k: delivery[k] for k in ("registry", "application", "repository", "package_kind")})
            require(mode == "install", "store_worker_update")
            unavailable = [n for n in step["requires"] if _dependencies(steps)[n]["state"] == "blocked"]
            target, rule = _target(db, site, grant, environment, step, selections.get(name))
            identity = (target["local"]["host"], target["local"]["channel"], step["application"])
            require(identity not in unique, "source_binding_conflict")
            unique.add(identity)
            if unavailable:
                step["missing"] = unavailable
                missing = [name for name, key in rule.get("resources", {}).items()
                           if not target.get("resources", {}).get(key)]
                step["missing"].extend(missing)
                raise Refusal("store_dependency_failed")
            if delivery.get("artifacts"):
                _artifact(target, delivery)
            elif delivery.get("platforms"):
                require(target["platform"] in delivery["platforms"] or "any" in delivery["platforms"],
                        "store_package_mismatch")
            settings = _settings(target, rule, step, steps)
            require(args.keys() == fields.keys(), "store_input_required")
            installed = _inventory(target, step, settings, delivery)
            if installed:
                step.update(state="reuse", hint="复用已核对版本、配置和 OIS 登记的运行实例。")
            else:
                step.update(state="install", hint="从 Registry 安装到所列 OIC 并核对实例登记。消费授权和业务登录单独核实。")
        except Refusal as error:
            _block(step, error.code)
            if delivery["state"] == "install":
                # The package and device form one approval unit, also in partial mode.
                delivery.update(state="skipped", planned_action="skipped",
                                hint="已找到交付来源。补齐对应安装步骤的条件后再一起确认。")


def _prepare(target, step, delivery, settings):
    local = target["local"]
    package, instance = step["application"], step["_instance"]
    sha, version = _artifact(target, delivery), delivery["distribution_version"]
    if "directory" in target:
        source = str(_local_archive(target, sha))
    else:
        source = "/".join([label(target["reader"]), "app", label(delivery["publisher"]), package])
    args = ["install", source, "--run", "--name", instance, "--version", version, "--sha256", sha]
    preview = local_oic._cli(local, *args, "--dry-run", settings=settings)
    packages, instances = preview.get("packages", []), preview.get("instances", [])
    require(not preview.get("bundle") and preview.get("plan_id")
            and preview.get("host") == local["host"] and preview.get("channel") == local["channel"]
            and preview.get("sha256") == sha and preview.get("version") == version
            and len(packages) == 1 and packages[0].get("name") == package and packages[0].get("sha256") == sha
            and len(instances) == 1 and instances[0].get("name") == instance
            and instances[0].get("package") == package and instances[0].get("autostart")
            and instances[0].get("config", {}) == settings, "store_package_mismatch")
    return args, preview


def _install(target, step, delivery, settings):
    local = target["local"]
    args, preview = _prepare(target, step, delivery, settings)
    step["_revision"] = preview["instances"][0]["revision"]
    if "--plan-id" in str(local_oic._cli(local, "help").get("commands", [])):
        args.extend(["--plan-id", preview["plan_id"]])
    result = local_oic._cli(local, *args, settings=settings)
    require(result.get("installed") and result.get("sha256") == preview["sha256"], "store_verification_failed")


def _worker(db, grant, environment, step, steps, *, execute=False):
    target, rule = _target(db, db.site(), grant, environment, step, step["selected"])
    settings = _settings(target, rule, step, steps)
    delivery = next(s for s in steps if s["id"] == "registry/" + step["id"])
    require(delivery["state"] in ("reuse", "succeeded"), "store_dependency_failed")
    store_delivery.verify(db, grant.actor, delivery)
    if _inventory(target, step, settings, delivery):
        return
    require(execute and not step.get("_accepted"), "store_verification_failed")
    _install(target, step, delivery, settings)
    step["_accepted"] = True
    require(_inventory(target, step, settings, delivery), "store_registration_pending")


def verify(db, grant, environment, step, steps):
    if step["kind"] == "registry":
        store_delivery.verify(db, grant.actor, step)
    else:
        _worker(db, grant, environment, step, steps)


def advance(db, grant, environment, step, steps, key):
    site = db.site()
    if step["kind"] == "registry":
        worker = next(s for s in steps if s["kind"] == "oiapp" and "registry/" + s["id"] == step["id"])
        target, rule = _target(db, site, grant, environment, worker, worker["selected"])
        _settings(target, rule, worker, steps)
        store_delivery.advance(db, grant.actor, step, key)
        return
    deps = _dependencies(steps)
    for name in step["requires"]:
        dep = deps[name]
        require(dep["state"] in ("succeeded", "reuse"), "store_dependency_failed")
        if dep["kind"] == "oiapp":
            verify(db, grant, environment, dep, steps)
        elif dep.get("_reuse"):
            store_reuse.verify(db, site, grant, environment, dep)
        else:
            row = db.get("deployment", dep["deployment"])
            grant.check("status", row)
            require(row.get("release_id") == dep["release_id"] and row.get("health") == "healthy"
                    and row["state"] == "running", "store_dependency_failed")
    try:
        _worker(db, grant, environment, step, steps, execute=True)
        step.update(state="succeeded", hint="已验证版本、配置及 OIS 实例登记，业务登录和消费权限需单独核实。")
    except Refusal as error:
        if error.code != "store_registration_pending" or not step.get("_accepted"):
            raise
        step["_checks"] = step.get("_checks", 0) + 1
        require(step["_checks"] <= 30, "store_registration_pending")
        step.update(state="running", hint=hint(error.code))
