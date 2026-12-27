"""Read-only source check for the official suite. Run from a trusted DevOps checkout.

    python -B catalog/check_family.py --root /path/to/sibling-repositories
    python -B catalog/check_family.py --root ../worktrees --devops .

No Docker, runtime credentials or network access required. The checkout containing
this script supplies the validator. Other checkouts are treated strictly as data.
"""
import argparse
import ast
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sdk.contract import Refusal
from sdk.discovery import discover
from sdk.discovery_compose import entry, read
from sdk.manifest import read_document


# Checked-in release boundaries. Runtime discovery itself is product-independent.
DEVOPS = "loom-devops-use"
EXPECTED = {
    DEVOPS: "devops entry-server probe-server postgres",
    "loom-remote-agent": "ra ois oic postgres redis",
    "loom-oi": "ois oic redis registry code-mode file-store filesystem shell skills workspace",
    "loom-chat": "chat chat-gateway",
    "loom-one": "one",
    "loom-memory": "memory",
    "3d-scene-use": "scene scene-use",
    "loom-magpie-use": "magpie magpie-console magpie-entry magpie-use",
    "loom-diagram-use": "diagram",
    "loom-oi-apps": "edge-use github-broker github-use",
    "loom-oi-server-kit": "computer-use file-kit",
}
# Independent server receipts. Registry package delivery has its own contract.
ARTIFACTS = {
    DEVOPS: {"devops": "manager.zip", "entry-server": "entry-server.zip",
             "probe-server": "probe-server.zip"},
    "loom-remote-agent": {"ra": "loom-harness"},
    "loom-oi": {"ois": "ois", "registry": "registry-server.zip"},
    "loom-chat": {"chat": "chat-server.zip"},
}
IDENTITY = {
    "loom.events/store": ("resource", "postgres", {"cluster_id"}),
    "loom.events/bus": ("resource", "redis", {"service_id", "logical_db", "notification_stream"}),
    "loom.oi/server": ("deployment", "ois", {"deployment_id"}),
}


def check(ok, message):
    if not ok:
        raise ValueError(message)


def constant(tree, name):
    for node in tree.body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and getattr(node.targets[0], "id", None) == name):
            return ast.literal_eval(node.value)
    raise ValueError(f"missing {name}")


def check_receipts(root, repo, targets):
    flow = read(entry(root, ".github/workflows/server-build.yml"))
    for project, artifact in ARTIFACTS.get(repo, {}).items():
        check(project in targets, f"{project}: missing CI target")
        script = "ci/build_registry.py" if project == "registry" else "ci/build.py"
        check(script in flow or script[:-3].replace("/", ".") in flow, f"{project}: CI builder")
        source = read(entry(root, script))
        tree = ast.parse(source)
        if repo == DEVOPS:
            target = "manager" if project == "devops" else project.removesuffix("-server")
            check(re.search(rf"for target in [^;\n]*\b{target}\b", flow), f"{project}: CI loop")
            if target == "manager":
                check(f'"{artifact}"' in source, "manager artifact")
            else:
                check(target in constant(tree, "TEMPLATES") and '{target}-server.zip' in source,
                      f"{project}: CI archive")
        else:
            check(constant(tree, "ARTIFACT") == artifact, f"{project}: CI artifact")


def check_bindings(doc, contracts, signatures):
    project = doc["project"]
    deps = doc.get("dependencies", {})
    bindings = {name for unit in doc["units"].values() for name in unit.get("bindings", {}).values()}
    check(bindings == set(deps), f"{project}: unbound dependency")
    roles = set()
    for name, dep in deps.items():
        if "share" not in dep:
            continue
        share = dep["share"]
        contract, role = share.split("/")
        rule = contracts.get(contract, {}).get("roles", {}).get(role)
        check(rule and rule["capability"] in dep["capabilities"]
              and rule.get("allocate", False) == dep.get("allocate", False),
              f"{project}: incompatible shared dependency {name}")
        signature = dep["kind"], rule["capability"], set(rule["same"])
        if share in IDENTITY:
            check(signature == IDENTITY[share], f"{project}: unexpected identity fields for {share}")
        check(signatures.setdefault(share, signature) == signature,
              f"{project}: shared role {share} has conflicting kinds")
        roles.add(share)
    if project in {"ra", "chat", "ois", "one"}:
        required = {"loom.events/" + key for key in contracts["loom.events"]["required"]}
        check(required <= roles, f"{project}: incomplete event binding")
    if project in {"ra", "oic", "one"} or any("oiapp" in unit for unit in doc["units"].values()):
        check("loom.oi/server" in roles, f"{project}: missing OIS binding")


def verify(root, devops):
    suite = read_document(entry(devops, "catalog/loom.yaml"))
    contracts = suite["contracts"]
    for family, contract in contracts.items():
        check(set(contract["required"]) <= contract["roles"].keys(), f"{family}: missing role")
        for name, rule in contract["roles"].items():
            check(rule["same"] and len(set(rule["same"])) == len(rule["same"]),
                  f"{family}/{name}: invalid output identity")
    required = {f"{family}/{role}" for family, spec in contracts.items() for role in spec["required"]}
    check(IDENTITY.keys() <= required and contracts["loom.events"]["roles"]["store"].get("allocate") is True,
          "missing shared role or dedicated database allocation")
    menu = json.loads(read(entry(devops, "catalog/official.json")))["items"]
    products = [r["id"] for r in menu if r.get("group") == "loom"]
    infra = [r["id"] for r in menu if r.get("group") == "infra"]
    check(next(r for r in menu if r["id"] == "loom-full")["members"] == suite["suites"]["loom"]["applications"],
          "official suite must match shared role checks")
    check(len(set(products + infra)) == len(products) + len(infra), "duplicate catalog entry")
    check({"postgres", "redis", "alist", "nginx", "caddy", "frps", "frpc"} <= set(infra),
          "missing infrastructure catalog entry")
    names = suite["suites"]["loom"]["applications"]
    check(len(names) == len(set(names)) and set(names) == set(products) | {"postgres", "redis"},
          "catalog/loom.yaml: suite and catalog disagree")

    signatures, sources, summary, offered, needs = {}, {}, {}, {}, []
    for repo, expected in EXPECTED.items():
        try:
            folder = devops if repo == DEVOPS else entry(root, repo, directory=True)
            rows = discover(folder)
            projects = {r["project"] for r in rows}
            check(projects == set(expected.split()), "review changed application inventory: "
                  + ", ".join(sorted(projects ^ set(expected.split()))))
            # Discovery already verifies ownership of each Compose service and
            # resolves source paths against the repository, rejecting escapes.
            for row in rows:
                doc = row["manifest"]
                check(not row["inferred"] and doc["version"] == 2, f"{row['path']}: explicit v2 required")
                check_bindings(doc, contracts, signatures)
                sources.setdefault(row["project"], []).append(repo)
                exports = {c for v in doc.get("provides", {}).values() for c in v["capabilities"]}
                check(offered.setdefault(row["project"], exports) == exports,
                      f"{row['project']}: alternative sources expose different capabilities")
                needs.extend((row["project"], dep) for dep in doc.get("dependencies", {}).values())
            if repo in ARTIFACTS:
                check_receipts(folder, repo, projects)
            summary[repo] = sorted(projects)
        except (Refusal, ValueError) as exc:
            raise ValueError(f"{repo}: {exc}") from None

    check(set(names) <= sources.keys(), "suite application without source")
    check(IDENTITY.keys() <= signatures.keys(), "missing consumer of a shared role")
    for consumer, dep in needs:
        candidates = {dep["project"]} if "project" in dep else set(offered)
        check(any(p in offered and p != consumer and set(dep["capabilities"]) <= offered[p]
                  for p in candidates), f"{consumer}: no source provides {dep['capabilities']}")
    return {"status": "checked", "applications": summary, "manifests": sum(map(len, summary.values())),
            "projects": len(sources), "suite": names, "catalog_count": len(products) + len(infra),
            "alternative_sources": {k: v for k, v in sources.items() if len(v) > 1},
            "ci": ARTIFACTS, "shared_roles": sorted(signatures)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="Parent of all repository checkouts")
    parser.add_argument("--devops", type=Path, help="Use another DevOps checkout for manifests and catalog")
    args = parser.parse_args()
    try:
        root = args.root.resolve(strict=True)
        devops = args.devops.resolve(strict=True) if args.devops else entry(root, DEVOPS, directory=True)
        result = verify(root, devops)
    except (Refusal, ValueError, KeyError, TypeError, OSError, SyntaxError) as exc:
        parser.exit(1, f"Application check failed: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
