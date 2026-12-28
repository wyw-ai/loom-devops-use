"""Exercise the public store flow on a blank Linux Docker site with pre-cached images.

Use only an isolated test journal and test directory. No business registry import,
pre-registered project, slot, port mapping, or existing service is required.
"""
from pathlib import Path
import sys
import time

from executor.jobs import drain
from manager import interaction, store, store_sources
from manager.state import Store
from sdk.contract import compact


def test(root, namespace, images):
    root = Path(root).resolve()
    assert not root.exists() and namespace.startswith("storelab")
    db = Store(root)
    actor = "operator"
    site = dict(version=1, network=dict(namespace=namespace), sources={},
                environments={"empty": dict(slots={}, store_runtime="docker")},
                grants={actor: {k: ["*"] for k in (
                    "actions", "approvals", "projects", "sources", "deployments", "environments", "intents")}})
    (root / "site.json").write_text(compact(site))
    url = "https://github.com/example/clean-room"
    entries = [dict(id="unit-" + str(i), kind="app", name=image.split("@")[0],
                    version="1", category="Services", description="Isolated image", platforms=["linux"],
                    source=dict(image=image)) for i, image in enumerate(images)]
    entries.append(dict(id="stack", name="Sandbox", description="Install internal apps", version="1",
                        platforms=["linux"], category="Test", kind="suite", members=[i["id"] for i in entries]))
    source = dict(version=1, id="lab", name="Clean room", items=entries)
    db.put("store_source", "lab", store_sources.snapshot(store_sources.validate(source, url), url, "a"*40))

    def call(action, **args):
        return interaction.interact(db, actor, action, args)

    def check():
        options = call("options", intent="install", item="lab/stack", environment="empty")
        result = call("preview", ref=options["items"][0]["ref"])
        print("preview", result["state"], [(s["id"], s["state"], s.get("code")) for s in result["steps"]], flush=True)
        return result

    try:
        assert call("inspect", view="store")["recommended_environment"] == "empty"
        plan = check()
        assert plan["state"] == "ready" and not db.all("project") and not db.all("store_placement")
        assert not db.all("deployment") and not (root/"store").exists()
        submit = dict(plan_ref=plan["plan_ref"], confirm=True)
        op = call("apply", **submit)["operation_id"]
        assert call("apply", **submit)["operation_id"] == op
        for i in range(50):
            store.tick(db)
            drain(db)
            result = call("get_operation", operation_id=op)
            print("status", result["status"], [(s["state"], s.get("code")) for s in result["steps"]], flush=True)
            if result["status"] not in ("running", "queued"):
                break
            time.sleep(.2)
        assert result["status"] == "succeeded"
        for record in db.all("deployment").values():
            print("verified", record["project"], record["health"], record["state"])
            assert record["health"] == "healthy" and record["state"] == "running"
        after = check()
        assert after["state"] == "no_change" and all(i["state"] == "reuse" for i in after["steps"])
        assert len(db.all("deployment")) == len(images) == len(db.all("store_placement"))
        assert len(db.all("store_installation")) == len(images) + 1
    finally:
        db.close()


if __name__ == "__main__":
    test(sys.argv[1], sys.argv[2], sys.argv[3:])
