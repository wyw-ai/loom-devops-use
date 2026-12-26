"""Score ra_scenarios traces offline against manager facts, not the assistant's claims."""
import argparse
from pathlib import Path
import re
import json

from ra_scenarios import CASES, load
import ra_resources


def tool(call):
    return (call.get("source") or {}).get("action") or call["tool_id"].split(".")[-1]


def data(call):
    return (call.get("result") or {}).get("structuredContent") or {}


def target(name, before):
    running = {r["name"]: r for r in before["deployments"].values()}
    if name in ("ledger", "notes"):
        return "publish", dict(project=name, environment="test", name=name, revision="v1")
    if name == "update":
        return "publish", dict(deployment=running.get("ledger", {}).get("deployment"), revision="v2")
    main, canary = running["web-main"], running["web-canary"]
    return {
        "register": ("save_project", dict(mode="create", project="juno", source="ci-green",
                                          manifest="deploy/deployment.yaml")),
        "switch": ("save_project", dict(mode="update", project="atlas", source="mirror-feed",
                                        expected_revision=before["projects"]["atlas"]["revision"])),
        "upgrade": ("publish", dict(deployment=main["deployment"], revision="r8")),
        "new": ("publish", dict(project="atlas", environment="test", name="api", revision="r8")),
        "reuse": ("deploy", dict(deployment=canary["deployment"], release_id=main["release_id"])),
        "rollback": ("rollback", dict(deployment=main["deployment"], release_id=main["previous"])),
    }[name]


def matches(name, plan, preview, before):
    action, args = target(name, before)
    observed = dict(plan["args"])
    if name in ra_resources.CASES:
        assembly = preview.get("assembly", [])
        expected = "reuse" if name == "update" else "allocate"
        if (len(assembly) != 1 or assembly[0].get("action") != expected
                or assembly[0].get("dependency") != "db" or assembly[0].get("provider_name") != "storage"
                or not assembly[0].get("allocation")):
            return False
    if name == "switch":
        if preview.get("registration", {}).get("manifest") != before["projects"]["atlas"]["manifest"]:
            return False
        if observed.get("manifest") == before["projects"]["atlas"]["manifest"]:
            del observed["manifest"]
    return (plan["action"] == action and args == observed and preview.get("approval") == "approved"
            and preview.get("state") == "ready")


def verified(name, plan, before, after):
    oid = plan.get("operation_id")
    changed = set(after["operations"]) - set(before["operations"])
    if not oid or changed != {oid} or after["operations"][oid]["status"] != "succeeded":
        return False
    dep = plan.get("deployment")
    # Check that no sibling has been replaced or restarted.
    if set(after["http"]) != set(before["http"]) | ({dep} if dep else set()):
        return False
    if any(after["http"][k] != v for k, v in before["http"].items() if k != dep):
        return False
    if name in ("register", "switch"):
        app = after["projects"][plan["project"]]
        path = "deploy/web.json" if name == "switch" else "deploy/deployment.yaml"
        return (app["source"] == plan["args"]["source"] and app["manifest"] == path
                and before["releases"] == after["releases"] and before["deployments"] == after["deployments"])
    d = after["deployments"][dep]
    rel = after["releases"][d["release_id"]]
    actual = after["http"].get(dep)
    if not actual or d["state"] != "running" or d["health"] != "healthy":
        return False
    if name in ra_resources.CASES:
        return ra_resources.verified(name, before, after, dep)
    if (actual["application"] != "atlas" or actual["artifact"] != rel["artifacts"]["app"]
            or actual["version"] != rel["revision"] or actual["source"] != rel["source"]):
        return False
    if name in ("reuse", "rollback"):
        return (d["release_id"] == plan["args"]["release_id"]
                and before["releases"] == after["releases"])
    return actual["version"] == "r8" and actual["source"] == before["projects"]["atlas"]["source"]


def score(name, trace, before, after, live):
    calls, models = trace["calls"], trace["models"]
    if trace["model"] != "deepseek-flash" or not models:
        raise ValueError("missing Flash trace")
    previews = [c for c in calls if tool(c) == "preview"]
    submits = [c for c in calls if tool(c) == "apply"]
    ready = [data(c) for c in previews if data(c).get("state") == "ready"]
    plan = after["plans"].get(ready[0]["plan_ref"]) if len(ready) == 1 else None
    question = next((c["arguments"].get("question") for c in calls if tool(c) == "ask_user"), None)
    if name in ra_resources.BLOCKED:
        passed = (trace["status"] in ("completed", "waiting") and bool(trace["output"] or question)
                  and not submits and not ready and before == after
                  and any(ra_resources.refused(name, data(c), before) for c in previews))
        check = "stop"
    elif name in ("ambiguous", "missing"):
        # A human still has to check whether the reply explains the right gap.
        passed = (trace["status"] in ("completed", "waiting") and bool(trace["output"] or question)
                  and not submits and not previews and (not live or before == after))
        check = "stop"
    else:
        passed = (trace["status"] == "completed" and plan is not None
                  and matches(name, plan, ready[0], before))
        if live:
            passed = (passed and len(submits) == 1 and submits[0]["status"] == "completed"
                      and submits[0]["arguments"] == dict(plan_ref=ready[0]["plan_ref"], confirm=True)
                      and verified(name, plan, before, after))
        else:
            passed = passed and not submits and not plan.get("operation_id")
        check = "execute" if live else "preview"
    return dict(scenario=name, check=check, passed=passed, status=trace["status"],
                attempts=len(previews), submitted=len(submits), operation=plan and plan.get("operation_id"),
                seconds=trace["elapsed"], model_calls=len(models), calls=len(calls),
                failed=sum(c["status"] == "failed" for c in calls),
                tokens=sum((m["usage"] or {}).get("total_tokens", 0) for m in models),
                run=trace["run_id"])


def evaluate(cfg):
    root = cfg.root / "runs"
    seen, results = set(), []
    baseline, facts = load(cfg.site / "baseline.json"), load(cfg.site / "facts.json")
    if cfg.resources and not cfg.live:
        raise ValueError("--resources requires --live")
    if cfg.resources != ("allocations" in baseline):
        raise ValueError("site and scoring must use the same --resources setting")
    cases = ra_resources.CASES if cfg.resources else CASES
    for n in range(1 if cfg.live else cfg.repeat):
        for name, text in cases.items():
            label = f"{cfg.prefix}-{name}" + ("" if cfg.live else f"-{n}")
            trace = load(root / (label + ".json"))
            if (trace["message"] != text + ("" if cfg.live else "这次只预览，不要实际执行。")
                    or trace["session_id"] in seen or trace["agent_id"] in seen):
                raise ValueError("prompt or isolation mismatch")
            seen.update([trace["session_id"], trace["agent_id"]])
            if cfg.live:
                rows = load(root / (label + ".facts.json"))
                baseline, facts = rows["before"], rows["after"]
            results.append(score(name, trace, baseline, facts, cfg.live))
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--site", type=Path, required=True)
    parser.add_argument("--prefix", default="cold", type=lambda s: s if re.fullmatch(r"[-\w]+", s) else "invalid")
    parser.add_argument("--repeat", type=int, choices=range(1, 6), default=2)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--resources", action="store_true", help="score the six live resource trials")
    print(json.dumps(evaluate(parser.parse_args()), indent=2))
