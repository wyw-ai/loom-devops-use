"""Build change choices from the same authorized facts for the console and OI.

References are selectors, never capabilities. Re-derive them under the site lock
for preview. Only a preview can create a durable, actor-bound submission plan.
"""
from collections import defaultdict

from manager import ingress, intake, placement, resources
from manager.plan import deployment_ref
from manager.api import deployment_choices
from manager.catalog import SERVICES
from sdk.contract import digest, fields, label, require
from sdk.generate import AREAS, INTENTS

RUNTIME = ("start", "stop", "restart", "scale")
ADVANCED = {
    "ingress": ("set_ingress", ["domain|add|update|remove"]),
    "policy": ("set_policy", ["changes"]),
    "backup": ("backup", ["data"]),
    "restore": ("restore", ["data", "backup_id", "destination"]),
    "prune": ("prune", []),
    "undeploy": ("undeploy", []),
}
DEFAULT = {"register", "switch_source", "launch", "update", "rollback"}


def scoped(args, row):
    return all(args[k] == row.get(k) for k in ("application", "environment", "deployment") if k in args)


class Catalog:
    def __init__(self, db, site, grant):
        for action in ("discover", "status", "preflight"):
            grant.check(action, {})
        self.db, self.site, self.grant = db, site, grant
        self.apps = {k: v for k, v in db.all("project").items()
                     if not v.get("removed") and grant.has("projects", k)}
        all_deps = db.all("deployment")
        self.deps = {k: d for k, d in all_deps.items()
                     if d["state"] != "removed" and grant.sees(d)}
        self.choices = deployment_choices(site, grant, self.apps, all_deps)
        self.sources = {s["source"]: s for s in self.choices["sources"]}
        self.by_app = defaultdict(list)
        for src in self.sources.values():
            if src["registered"] or src["project"] not in self.apps:
                self.by_app[src["project"]].append(src)
        self.releases = defaultdict(dict)
        self.consumers = defaultdict(list)
        for dep in self.deps.values():
            if dep.get("release_id"):
                self.consumers[dep["release_id"]].append(dict(
                    name=dep["name"], environment=dep["environment"], deployment=dep["deployment"]))
        self._indexed = False
        self.site_hash = digest([str(getattr(db, "site_id", "")), grant.actor, site])

    def index_releases(self):
        if self._indexed or not self.grant.has("actions", "history"):
            return
        self._indexed = True
        for rid, rel in self.db.release_index(self.apps).items():
            src = self.site["sources"].get(rel.get("source"))
            if (rel.get("pruned") or rel.get("package") or not src or not self.grant.sees(rel)
                    or not self.grant.has("sources", rel["source"])
                    or src.get("project") != rel["project"]
                    or src["revisions"].get(rel["revision"], {}).get("digest") != rel["digest"]
                    or rel["revision"] not in src["revisions"]
                    or rel["revision"] in src.get("retired", [])
                    or rel.get("actor") not in (None, self.grant.actor)
                    and not self.grant.has("audit", "others")):
                continue
            self.releases[rel["project"]][rid] = rel

    def choice(self, kind, action, args, row, *, register=None, required=None):
        title = INTENTS[kind]
        info = dict(row, title="修改当前来源的清单" if row.get("same_source") else title, intent=kind)
        if register:
            info.update(registration=True, title="登记并首次上线")
        if required:
            info["required"] = required
        if kind == "scale":
            from manager.rollout import profile
            dep = self.deps[info["deployment"]]
            slot = self.site["environments"][dep["environment"]]["slots"][dep["name"]]
            info["hint"] = "用 preview(ref, replicas=目标副本总数)，参数与 ref 同级，不传 changes。"
            units = list(slot.get("units", {}).values())
            initial = len(units[0]["members"]) if units and units[0].get("provider") == "docker" and units[0].get("members") else 1
            info.update(max_replicas=slot.get("max_replicas"), replicas=dep.get("replicas", initial))
            if config := profile(slot):
                info.update(config, optional=["rolling"], rolling=dep.get("rolling", config["defaults"]))
                info["hint"] += " 可选 rolling，省略沿用。先查副本，再检查预览的滚动预算。"
        if kind in ("register", "switch_source"):
            info.update(optional=["manifest"], hint="用 preview(ref) 登记。仅修改清单路径时补传 manifest，应用名由引用确定。")
        if kind == "switch_source":
            from manager.adoption import probe_only
            for current in self.deps.values():
                if current["project"] != info["application"]:
                    continue
                slot = self.site["environments"].get(current["environment"], {}).get(
                    "slots", {}).get(current["name"], {})
                if (any("observation" in u for u in slot.get("units", {}).values())
                        or probe_only(self.db, self.site, current)):
                    info.update(readonly=True, hint="应用存在仅可观测或探测的部署，请先核实运行配方和回退方案。")
                    break
        if kind in ("launch", "reuse", "update", "rollback"):
            info["hint"] = ("用 preview(ref) 先预览，选填项与 ref 同级，不传 changes。"
                            "新部署默认内部访问。已有入口沿用，配置节点路由用 route_set。")
            info["optional"] = dict(launch=["domain", "bindings", "state_mounts", "revision"],
                                    update=["domain", "bindings", "state_mounts", "revision"],
                                    reuse=["domain", "bindings", "state_mounts"], rollback=[])[kind]
            if kind != "rollback":
                info["hint"] += " 依赖和数据、身份默认自动选择。需改动时按 dependency_choices 和 state_choices 重新预览。"
        if kind in ("update","launch","switch_source","register","build") and info.get("source"):
            from manager.sources import describe
            source=self.site["sources"][info["source"]]
            info["update_source"]=describe(source)
            if kind=="update" and source.get("upstream"):
                info["hint"]="先 inspect(deployment=部署标识,updates=true) 核对来源和最新版本。已核对时用本次 ref 与 revision 预览。"
        needed = [action, "get_operation"]
        if action == "publish":
            needed.extend(["build", "deploy"])
        if register:
            needed.append("save_project")
        if (not all(self.grant.has("actions", a) for a in needed)
                or kind in RUNTIME and not self.grant.has("intents", kind)):
            info["readonly"] = True
        dep = self.deps.get(info.get("deployment"), {})
        if dep and kind in ("update", "rollback", "reuse", "restart", "stop", "start", "undeploy"):
            slot = self.site["environments"].get(dep["environment"], {}).get("slots", {}).get(dep["name"], {})
            if any("managed_compose" in u for u in slot.get("units", {}).values()):
                info.update(runtime="compose", strategy="in_place")
                info["hint"] = (info.get("hint", "") + " Compose 单实例仅操作当前服务，保留原挂载。"
                                "重启或换版时会短暂断开。").strip()
        if dep and kind in ("update", "rollback", "reuse", "restart", "scale", "stop", "start", "restore", "undeploy"):
            from manager.adoption import describe
            view = describe(self.db, self.site, self.grant, dep, summary=True)
            if view:
                info["consistency"] = view
                if kind == "stop":
                    info.update(readonly=True, hint="接管核对依赖运行中的实例，暂不支持单独停机。")
                if view["blockers"] and (kind in ("update", "reuse")
                                         or set(view["blockers"]) - {"source_unbound", "source_conflict"}):
                    info.update(readonly=True, hint=view["hint"])
            if not self.grant.local and "updates_only" in self.grant.data:
                if dep["deployment"] not in self.grant.data["updates_only"]:
                    info.update(readonly=True, hint="此部署未获得本次发布授权。")
        state = [dep.get(k) for k in ("revision", "ingress_revision", "policy_revision", "state")]
        app = self.apps.get(info["application"])
        # First segment narrows preview to one application/placement before joining releases.
        key = self.key(info)
        stamp = digest([self.site_hash, app, state, action, args, info, register])
        info["ref"] = f"{kind}-{key}-{stamp[:20]}"
        return info, action, args, register

    @staticmethod
    def key(row):
        return digest([row.get(k) for k in ("application", "environment", "name")])[:12]

    def registrations(self, wanted, args, key):
        if args.get("deployment") or args.get("environment"):
            return
        for sid, src in self.sources.items():
            app = src["project"]
            record = self.apps.get(app)
            item = dict(application=app, source=sid)
            if not scoped(args, item) or key and self.key(item) != key:
                continue
            if src.get("official"):
                item["official"] = src["official"]
            conf = self.site["sources"][sid]
            if src["registered"]:
                if "build" in wanted and "current" in src and not record.get("build_only"):
                    yield self.choice("build", "build", dict(project=app, revision=src["current"]),
                                      dict(item, revision=src["current"], revisions=src["revisions"]))
                if "remove" in wanted:
                    yield self.choice("remove", "remove_project",
                                      dict(project=app, expected_revision=record["revision"]), item)
            kind = "switch_source" if record else "register"
            if kind not in wanted or conf.get("github") or "current" not in src:
                continue
            if record and (self.site["sources"].get(record["source"], {}).get("github")
                           or not self.grant.has("sources", record["source"])):
                continue
            if src["registered"] and "intent" not in args and key is None:
                continue
            data = dict(project=app, source=sid, mode="update" if record else "create")
            item["manifest"] = record["manifest"] if record else conf.get("manifest", "deploy/deployment.yaml")
            if conf.get("format") == "compose":
                item["manifest"] = "rollout.json"
            if src["registered"]:
                item["same_source"] = True
            if record:
                data["expected_revision"] = record["revision"]
                item["previous_source"] = record["source"]
            else:
                data["manifest"] = item["manifest"]
            yield self.choice(kind, "save_project", data, item)

    def places(self, wanted):
        if wanted & {"launch", "reuse"}:
            for slot in self.choices["slots"]:
                if self.apps.get(slot["project"], {}).get("build_only"):
                    continue
                yield dict(application=slot["project"], environment=slot["environment"],
                           name=slot["name"]), None
        if wanted - {"launch", "register", "switch_source", "build", "remove"}:
            for ref, dep in self.deps.items():
                item = dict(application=dep["project"], environment=dep["environment"],
                            name=dep["name"], deployment=ref, state=dep["state"],
                            current_release=dep.get("release_id"), current_version=dep.get("version"))
                domains = [r["domain"] for r in dep.get("ingress", []) if not r.get("deny")]
                if domains:
                    item["domains"] = domains
                yield item, dep

    def github_locations(self, wanted, args, key):
        from manager.sources import origin
        if not self.site.get("github") or not wanted.intersection({"launch", "reuse"}):
            return
        catalog = intake.choices(self.db, self.site, self.grant) or {}
        for source in catalog.get("projects", []):
            app = source["project"]
            if self.apps.get(app, {}).get("build_only"):
                continue
            for env in catalog["environments"]:
                if (env["host"] not in source["hosts"] or env["offline"] or env["paused"] or
                        env["remaining"] <= 0 or env["used"] >= env["capacity"]):
                    continue
                loc = env["environment"]
                if any(d["environment"] == loc and d["project"] == app for d in self.deps.values()):
                    continue
                row = dict(application=app, environment=loc, source=self.apps[app]["source"],
                           name="git-" + app, repository=source["repository"])
                if not scoped(args, row) or key and self.key(row) != key:
                    continue
                target = dict(project=app, environment=loc)
                versions = [(None, source["revision"])] if "launch" in wanted else []
                if "reuse" in wanted:
                    self.index_releases()
                    versions.extend((rid, rel["revision"]) for rid, rel in self.releases[app].items()
                                    if rel["source"] == row["source"])
                for rid, version in versions:
                    kind = "reuse" if rid else "launch"
                    data = dict(row, revision=version, intent=kind, title=INTENTS[kind], optional=["domain","bindings"])
                    config = self.site["sources"][row["source"]]
                    proof = origin(config, version, config["revisions"][version]["digest"])
                    data.update(intake.settings(proof or {}), candidate_origin=proof)
                    if rid:
                        data.update(release_id=rid, used_by=self.consumers[rid])
                    stamp = digest([self.site_hash, env, data, self.apps[app]])[:20]
                    data["ref"] = f"{kind}-{self.key(data)}-git{stamp}"
                    yield data, "publish_github", dict(target, **({"release_id": rid} if rid else {})), None

    def proposals(self, args, key=None):
        intent = args.get("intent")
        wanted = {intent} if intent else DEFAULT
        if intent == "connect":
            fields(args, "", "query environment intent limit cursor area")
            choices = intake.choices(self.db, self.site, self.grant) or {}
            for env in choices.get("environments", []):
                if not scoped(args, env) or key and self.key(env) != key:
                    continue
                ref = "connect-{}-{}".format(self.key(env), digest([self.site_hash, env])[:20])
                row = dict(env, intent=intent, ref=ref, title=INTENTS[intent],
                           required=["repository"], optional=["domain", "application", "port", "bindings", *intake.BUILD_FIELDS],
                           build_providers=["devops", "github_actions"],
                           hint="用 preview(ref, repository=仓库地址) 登记并首发。" + intake.BUILD_HINT)
                yield row, "publish_github", dict(environment=env["environment"]), None
            return
        if wanted & {"register", "switch_source", "remove", "build"}:
            yield from self.registrations(wanted, args, key)
        yield from self.github_locations(wanted, args, key)
        for row, dep in self.places(wanted):
            if not scoped(args, row) or key and self.key(row) != key:
                continue
            app, env = row["application"], row["environment"]
            base = (dict(deployment=dep["deployment"]) if dep else
                    dict(project=app, environment=env, name=row["name"]))
            if dep and intent in ADVANCED:
                if ingress.infrastructure(self.site, dep) and intent != "ingress":
                    continue
                action, required = ADVANCED[intent]
                if intent == "ingress":
                    base.update(expected_revision=dep.get("ingress_revision", 0))
                if intent == "policy":
                    base.update(expected_revision=dep.get("policy_revision", 0))
                if intent in ("backup", "restore"):
                    slot = (self.site["environments"].get(env, {}).get("slots", {})
                            .get(dep["name"], {}))
                    row["data_keys"] = [k for k in slot.get("data", {}) if self.grant.has("data", k)]
                    if not row["data_keys"]:
                        continue
                yield self.choice(intent, action, base, row, required=required)
                continue
            if dep and ingress.infrastructure(self.site, dep):
                continue
            if dep and intent in RUNTIME:
                if intent == "scale":
                    slot = self.site["environments"][env].get("slots", {}).get(dep["name"], {})
                    if dep["deployment"] == self.site.get("self_deployment_ref") or not slot.get("max_replicas"):
                        continue
                yield self.choice(intent, "change_runtime", dict(base, intent=intent), row,
                                  required=["replicas"] if intent == "scale" else [])
                continue
            if dep and "rollback" in wanted:
                self.index_releases()
                prior = dep.get("previous")
                for rid, rel in self.releases[app].items():
                    if (rid not in dep.get("versions", {}) or rid == dep["release_id"]
                            or not intent and rid != prior):
                        continue
                    yield self.choice("rollback", "rollback", dict(base, release_id=rid),
                                      dict(row, release_id=rid, source=rel["source"],
                                           revision=rel["revision"], previous=rid == prior))
            for src in self.by_app[app]:
                sid = src["source"]
                item = dict(row, source=sid)
                if src.get("official"):
                    item["official"] = src["official"]
                if intent == "reuse" and src["registered"]:
                    self.index_releases()
                    for rid, rel in self.releases[app].items():
                        if rel["source"] != sid or rid == row.get("current_release"):
                            continue
                        yield self.choice(intent, "deploy", dict(base, release_id=rid),
                                          dict(item, release_id=rid, revision=rel["revision"],
                                               used_by=self.consumers[rid]))
                kind = "update" if dep else "launch"
                if kind not in wanted or "current" not in src:
                    continue
                conf = self.site["sources"][sid]
                create = None
                if not src["registered"]:
                    if dep or conf.get("github") or conf.get("format") == "compose":
                        continue
                    create = dict(mode="create", project=app, source=sid,
                                  manifest=conf.get("manifest", "deploy/deployment.yaml"))
                    item["manifest"] = create["manifest"]
                if conf.get("approve_digest"):
                    item["requires_digest_approval"] = True
                yield self.choice(kind, "publish", dict(base, revision=src["current"]),
                                  dict(item, revision=src["current"], revisions=src["revisions"]),
                                  register=create)

    def supply_options(self, environment, avoid, need, *, independent=False):
        """Separate consent is required for a new infrastructure deployment."""
        env = self.site["environments"][environment]
        mode = "shared" if need.get("allocate") or need["kind"] == "deployment" else "external"
        if not self.grant.has("modes", mode) or mode not in env.get("modes", []):
            return []
        missing = set(need.get("capabilities", []))
        if not missing and not need.get("project"):
            return []
        alternatives = []
        for item, action, *_ in self.proposals(dict(intent="launch", environment=environment)):
            if (action != "publish" or item.get("readonly") or item["name"] == avoid
                    or need.get("project", item["application"]) != item["application"]):
                continue
            dep = deployment_ref(environment, item["name"])
            slot = env["slots"][item["name"]]
            if dep in self.deps or slot.get("adopt_only"):
                continue
            if independent and not placement.isolated(self.db, env, environment, item["name"]):
                continue
            if need["kind"] == "deployment":
                if missing <= set(slot.get("capabilities", [])):
                    alternatives.append(dict(item, capabilities=slot.get("capabilities", []),
                                             binding=dict(strategy="reuse", mode=mode, ref=dep)))
            elif need.get("allocate"):
                for name, conf in slot.get("provides", {}).items():
                    ref = resources.resource_ref(self.db, environment, dep, name)
                    if (self.grant.has("allocations", ref) and self.grant.has("resources", ref)
                            and missing <= set(conf["capabilities"]) and conf["capacity"] > 0):
                        alternatives.append(dict(item, capabilities=conf["capabilities"], capacity=conf["capacity"],
                                                 binding=dict(strategy="reuse", mode=mode, ref=ref)))
            else:
                for ref, resource in env.get("resources", {}).items():
                    if (resource.get("deployment") == dep and resource.get("mode") == mode
                            and self.grant.has("resources", ref) and missing <= set(resource["capabilities"])):
                        alternatives.append(dict(item, capabilities=resource["capabilities"],
                                                 binding=dict(strategy="reuse", mode=mode, ref=ref)))
        return alternatives

    def options(self, args):
        fields(args, "", "query application environment deployment intent limit cursor area release_id")
        if "release_id" in args:
            require(args.get("intent") in ("reuse", "rollback"), "invalid_intent")
            label(args["release_id"])
        for k in ("application", "environment", "deployment", "cursor"):
            if k in args:
                label(args[k])
        if "intent" in args:
            require(isinstance(args["intent"], str) and args["intent"] in INTENTS)
        if "area" in args:
            area = args["area"]
            require(isinstance(area, str) and area in AREAS, "unknown_area")
            if "intent" not in args:
                return dict(area=area, intents={k: INTENTS[k] for k in AREAS[area]},
                            next="options", hint="按目标选择 intent，再查当前可用候选。")
            require(args["intent"] in AREAS[area], "invalid_intent")
        q = args.get("query", "")
        require(isinstance(q, str) and len(q) <= 255)
        q = q.strip().casefold()
        size = args.get("limit", 10)
        require(type(size) is int and 1 <= size <= 50)
        from manager import surface
        if args.get("intent") in surface.FORM:
            return surface.options(self.db, self.site, self.grant, args)
        def matches(row):
            terms = [row.get(k) for k in ("application", "name", "source", "deployment",
                                          "environment", "release_id", "official")]
            terms.extend(row.get("domains", []))
            terms.append(SERVICES.get(row.get("official"), {}).get("title"))
            return any(q in v.casefold() for v in terms if v)
        # Page a lazy join. Reuse can otherwise construct every release ×
        # position pair, even if the first ten results answer the query.
        offset = 0
        def cursor(n):
            if args.get("intent") in (None, "rollback", "reuse"):
                self.index_releases()
            scope = [self.site_hash, {k: v for k, v in args.items() if k != "cursor"},
                     self.apps, list(self.deps), self.deps, self.choices,
                     [(k, list(v)) for k, v in self.releases.items() if v]]
            return f"{n}." + digest([n, scope])
        if "cursor" in args:
            n = args["cursor"].partition(".")[0]
            require(n.isdecimal() and args["cursor"] == cursor(int(n)), "stale_cursor")
            offset = int(n)
        start = offset
        rows = []
        result = dict(items=rows)
        for row, *_ in self.proposals(args):
            if "release_id" in args and args["release_id"] != row.get("release_id"):
                continue
            if q and not matches(row):
                continue
            if offset:
                offset -= 1
                continue
            if len(rows) == size:
                result["cursor"] = cursor(start + size)
                break
            rows.append(row)
        if "cursor" not in args and "cursor" not in result:
            result["total"] = len(rows)
        if not rows:
            result.update(state="no_match", hint="未找到匹配的获准对象。请核对应用、来源或环境名。")
            if (args.get("intent") in (None, "register") and "deployment" not in args
                    and next(surface.candidates(self.db, self.site, self.grant, "github_register"), None) is not None):
                result.update(next="options", hint=(
                    "这里查询的是已登记来源。手上有 GitHub 仓库地址时，用 options(intent='github_register') "
                    "取得独立登记候选，再用 preview(ref, changes={repository: 仓库地址})，无需选环境。"
                    "登记不会上线。若要直接首发才选 connect。"))
            elif args.get("intent") == "connect":
                result.update(next="stop", hint="没有匹配的 GitHub 首发环境。请核对环境筛选和站点授权。仓库地址仅在 preview 中填写。")
            elif args.get("intent") == "register":
                result.update(next="stop", hint="没有可登记的获准来源。请管理员先核对或批准来源。"
                              "仅登记不需要上线，不能改走 GitHub 发布。")
        elif len(rows) > 1 or "cursor" in result or "cursor" in args:
            result["hint"] = "根据意图、环境、名称和版本选择。有下一页时继续核对，目标仍不唯一时请用户确认。"
        return result

    def select(self, ref):
        parts = label(ref).split("-")
        require(len(parts) == 3 and parts[0] in INTENTS, "stale_option")
        for item in self.proposals({"intent": parts[0]}, parts[1]):
            if item[0]["ref"] == ref:
                return item
        require(False, "stale_option")
