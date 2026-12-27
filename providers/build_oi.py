"""Discover authorized build-use instances. Only the site supplies OIS credentials."""
from concurrent.futures import ThreadPoolExecutor
import re

from providers import edge_oi
from sdk.contract import Refusal, label, require

ACTIONS = {"capabilities", "build", "status", "logs", "read_artifact", "cancel"}


def request(conf, path, payload=None):
    try:
        return edge_oi._request(conf, path, payload)
    except Refusal as error:
        code = {"edge_oi_denied": "build_denied", "edge_oi_changed": "build_node_changed",
                "invalid_edge_oi_grant": "build_denied"}.get(error.code, "build_oi_unavailable")
        raise Refusal(code) from None


def invoke(conf, node, action, **arguments):
    require(action in ACTIONS, "invalid_build_action")
    body = dict(instance_ref=node["id"], action=action, arguments=arguments,
                expected_source=dict(channel=node["host"], app="build-use", action=action))
    if node.get("revision"):
        body["expected_revision"] = node["revision"]
    reply = request(conf, "/api/v1/exec", body)
    require(reply.get("call_id") and reply.get("result_format", "json") == "json"
            and isinstance(reply.get("result"), dict), "invalid_build_receipt")
    return reply["result"]


def _probe(conf, node):
    try:
        data = invoke(conf, node, "capabilities")
        require(type(data["busy"]) is int and type(data["capacity"]) is int
                and data["busy"] >= 0 and data["capacity"] > 0
                and re.fullmatch("[a-z0-9_-]+/[a-z0-9_-]+", data["platform"]), "invalid_capabilities")
        for k in ("recipes", "tools"):
            require(type(data[k]) is list and len(data[k]) <= 256)
            for value in data[k]:
                label(value)
        return dict(node, enabled=data["enabled"] is True, **{
            k: data[k] for k in ("recipes", "tools", "platform", "busy", "capacity")})
    except (KeyError, TypeError, Refusal):
        return dict(node, enabled=False, code="build_node_unavailable", platform="",
                    recipes=[], tools=[], capacity=0, busy=0)


def discover(conf):
    if not conf:
        return []
    catalog = request(conf, "/api/v1/consumer/instances")
    require(catalog.get("instance_id") == conf["instance_id"] and not catalog.get("next_cursor")
            and type(catalog.get("instances")) is list, "build_catalog_changed")
    nodes = {}
    for row in catalog["instances"]:
        if row.get("package") != "build-use" or row.get("app") != "build-use" or not row.get("ready"):
            continue
        host = label(row.get("channel"))
        ref = label(row.get("id"))
        names = {a["name"] for a in row.get("actions", []) if a.get("source") ==
                 dict(channel=host, app="build-use", action=a.get("name")) and a.get("name") in ACTIONS}
        if row.get("host") != host or not ACTIONS.issubset(names):
            continue
        require(ref not in nodes, "build_catalog_changed")
        nodes[ref] = dict(id=ref, host=host, revision=row.get("revision"))
    with ThreadPoolExecutor(max_workers=6) as pool:
        return list(pool.map(lambda n: _probe(conf, n), nodes.values()))


def matches(nodes, target):
    return sorted([n for n in nodes if n["enabled"] and n["platform"] == target["platform"]
                   and set(target.get("requires", [])) <= set(n["tools"])
                   and target["recipe"] in n["recipes"]],
                  key=lambda n: (n["busy"] / n["capacity"], n["id"]))
