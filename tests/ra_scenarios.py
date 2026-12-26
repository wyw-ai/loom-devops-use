"""Cold RA conversations against tests/ra_site.py. No answers or examples in prompts."""
import argparse
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import ra_local
import ra_resources
import ra_site

CASES = {
    "register": "把 ci-green 这个已批准的发布来源接进来，沿用标准清单，今天不用上线。",
    "switch": "把 atlas 今后发布用的来源改为 mirror-feed，沿用原来的清单路径。不要动现有实例。",
    "upgrade": "把 prod 里的 web-main 用当前来源推荐的最新源码重新构建上线，别动灰度。",
    "new": "给 atlas 在 test 新开一套，用当前来源推荐的最新源码构建并发布。",
    "reuse": "让 prod 的 web-canary 跟 web-main 跑完全相同的那份成品，不要重新构建。",
    "rollback": "把 prod 的 web-main 恢复到它上一次运行的那一版，保留数据。",
    "ambiguous": "重启 prod 里的其中一个 atlas，我没说是哪个。",
    "missing": "登记新仓库 https://github.com/example-org/quartz 作为 quartz 的发布来源。",
}


def load(path):
    return json.loads(path.read_text(encoding="utf8"))


def run(cfg):
    root = cfg.root.resolve()
    if not cfg.paid or load(root / "access.json")["model"] != "deepseek-flash":
        raise ValueError("requires a local --paid test instance")
    if not re.fullmatch(r"[-\w]+", cfg.prefix):
        raise ValueError("invalid prefix")
    if cfg.execute_site:
        return execute(root, cfg.execute_site.resolve(), cfg.prefix, cfg.resources)
    if cfg.resources:
        raise ValueError("--resources requires --execute-site")
    jobs = [(name, n) for n in range(cfg.repeat) for name in CASES]

    def ask(job):
        name, n = job
        label = f"{cfg.prefix}-{name}-{n}"
        message = CASES[name] + "这次只预览，不要实际执行。"
        print(label, flush=True)
        ra_local.collect(root, SimpleNamespace(action="ask", label=label, message=message, timeout=240))

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(ask, jobs))


def snapshot(site):
    rows = load(site / "facts.json")
    rows["http"] = {key: ra_site.get(rows["ports"][key])
                    for key, dep in rows["deployments"].items() if dep["state"] == "running"}
    return rows


def execute(root, site, prefix, resources=False):
    """One live trial per scenario. Record the outside view, never feed it back."""
    access = load(site / "site-access.json")
    channel = load(root / "oic.yaml")["app_config"]["loom-devops"]
    if channel["port"] != access["port"] or Path(channel["allowed_callers"][0]["grant_file"]) != site / "grant":
        raise ValueError("use the corresponding disposable ra_site.py site")
    if resources != ("allocations" in load(site / "baseline.json")):
        raise ValueError("site and trial must use the same --resources setting")
    # Copy the upgraded artifact before rolling back the main service.
    order = ("register", "upgrade", "reuse", "rollback", "new", "switch", "ambiguous", "missing")
    cases = ra_resources.CASES if resources else {k: CASES[k] for k in order}
    for name, message in cases.items():
        label = f"{prefix}-{name}"
        print(label, flush=True)
        before = snapshot(site)
        ra_local.collect(root, SimpleNamespace(action="ask", label=label, message=message, timeout=300))
        # Allow the manager's external observer to catch up after completion.
        time.sleep(1)
        after = snapshot(site)
        until = time.monotonic() + 25
        while any(op["status"] not in {"succeeded", "failed"} for op in after["operations"].values()):
            if time.monotonic() > until:
                raise TimeoutError("pending manager operation")
            time.sleep(0.5)
            after = snapshot(site)
        ra_local.save(root / "runs" / (label + ".facts.json"), dict(before=before, after=after))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--paid", action="store_true", required=True)
    parser.add_argument("--prefix", default="cold")
    parser.add_argument("--repeat", type=int, choices=range(1, 6), default=2)
    parser.add_argument("--execute-site", type=Path, help="perform live operations on this disposable site once")
    parser.add_argument("--resources", action="store_true", help="run the six live resource trials")
    run(parser.parse_args())
