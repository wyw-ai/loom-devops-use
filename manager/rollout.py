"""Rollout capabilities belong to a site-approved runtime, not to a model."""
from sdk.contract import require


def profile(slot):
    units = list(slot.get("units", {}).values())
    if not units or not slot.get("max_replicas"):
        return {}
    if all(c.get("provider") == "oic" and c.get("local")
           and not c.get("package", "").startswith("bundle:") for c in units):
        if slot.get("local_service") == "registry" and not units[0].get("config", {}).get("postgres_dsn_file"):
            return {}
        if slot.get("local_service") == "chat" and "db" in units[0].get("config", {}):
            return {}
        return dict(runtime="oic", defaults=dict(max_unavailable=0, max_surge=1,
                    min_ready_seconds=1, drain_timeout=30))
    if all(c.get("provider") == "docker" and c.get("graceful_stop_seconds") for c in units):
        return dict(runtime="docker", defaults=dict(max_unavailable=1, max_surge=0,
                    min_ready_seconds=0, drain_timeout=min(c["graceful_stop_seconds"] for c in units)))
    return {}


def policy(slot, dep, args):
    supported = profile(slot)
    count = args["replicas"]
    if not supported:
        require("rolling" not in args and not dep.get("rolling"), "rolling_unsupported")
        return None
    defaults = supported["defaults"]
    changes = args.get("rolling", {})
    require(type(changes) is dict and changes.keys() <= defaults.keys(), "invalid_rolling")
    chosen = defaults | dep.get("rolling", {}) | changes
    require(chosen.keys() == defaults.keys() and all(type(v) is int for v in chosen.values()),
            "invalid_rolling")
    unavailable, surge = chosen["max_unavailable"], chosen["max_surge"]
    require(0 <= unavailable < count and 0 <= surge <= slot["max_replicas"]
            and unavailable + surge > 0 and 0 <= chosen["min_ready_seconds"] <= 300
            and 1 <= chosen["drain_timeout"] <= 300, "invalid_rolling")
    if supported["runtime"] == "docker":
        require(surge == 0 and chosen["drain_timeout"] <= defaults["drain_timeout"],
                "rolling_unsupported")
    return chosen
