"""Isolated OIS and OIC test with task-scoped grants against a real manager."""

import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from contextlib import ExitStack
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from executor.jobs import drain
from manager.state import Store
from providers.oic import instance_ref
from sdk.contract import ACTION_GROUP, compact
from sdk.generate import TOOLS

GROUPS = {"observe": "options inspect history diagnose get_operation docs",
          "plan": "preview", "execute": "healthcheck apply"}
ACCESS = {action: name for name, row in GROUPS.items() for action in row.split()}
assert set(ACCESS) == set(TOOLS)
from sdk.manifest import snapshot
from web.server import server_at


def test():
    suffix = ".exe" if os.name == "nt" else ""
    bins = Path(
        os.environ.get("LOOM_OI_BIN", ROOT.parent / "loom-one/target/one-workbench")
    )
    with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
        root = Path(tmp)
        db = Store(root / "control")
        stack.callback(db.close)
        grant = secrets.token_hex(32)
        os.environ["LAB_MANAGER"] = grant
        stack.callback(os.environ.pop, "LAB_MANAGER")
        (root / "grant").write_text(grant)
        sample = root / "source"
        sample.mkdir()
        (sample / "demo.json").write_text(
            compact(
                dict(
                    version=1,
                    project="trial",
                    artifacts=dict(
                        base=dict(
                            kind="image",
                            source="offline",
                            image="nginx",
                            version="1.28-alpine",
                        )
                    ),
                    units=dict(nginx=dict(provider="docker", artifact="base")),
                )
            )
        )
        revision = dict(path=str(sample), digest=snapshot(sample))
        source = dict(project="trial", current="one", revisions=dict(one=revision))
        actor = dict(
            token_env="LAB_MANAGER",
            actions=list(ACTION_GROUP),
            projects=["trial"],
            approvals=["save_project"],
            sources=["trial"],
            environments=["team"],
        )
        (db.path / "site.json").write_text(
            compact(
                dict(
                    version=1,
                    sources=dict(trial=source),
                    grants=dict(agent=actor),
                    environments=dict(team={}, unrelated={}),
                )
            )
        )
        api = server_at(db, 0)
        stack.callback(api.server_close)
        threading.Thread(target=api.serve_forever, daemon=True).start()
        stack.callback(api.shutdown)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            addr = "127.0.0.1:" + str(s.getsockname()[1])
        origin = "http://" + addr
        env = {
            key: value
            for key, value in os.environ.items()
            if key.upper()
            in {
                "PATH",
                "WINDIR",
                "HOME",
                "USERPROFILE",
                "TEMP",
                "TMP",
                "SYSTEMROOT",
                "APPDATA",
                "LOCALAPPDATA",
                "TMPDIR",
            }
        }
        keys = {k: secrets.token_hex(32) for k in ("ADMIN", "CHANNEL")}
        ref = instance_ref("lab", "lab", "loom-devops", "")
        grants = {}
        allowed = []
        for n, (group, names) in enumerate(GROUPS.items()):
            var = "LAB_GRANT_" + str(n)
            keys[var] = secrets.token_hex(32)
            grants[group] = dict(channel="lab", app="loom-devops", actions=names.split(),
                                 access=dict(credential_env=var))
            allowed.append(dict(
                instance_ref=ref, identity=f"consumer:{ref}:{var}", actions=names.split(),
                grant_file=str(root / "grant"),
            ))
        server = dict(
            version=1,
            state_dir=".ois",
            server=dict(listen=addr, public_url=origin, data_file="state.json"),
            admin=dict(token_env="ADMIN"),
            channels=dict(lab=dict(expected_host_id="lab", credential_env="CHANNEL")),
            instance_grants=list(grants.values()),
        )
        (root / "key").write_text(keys["CHANNEL"])
        client = dict(
            version=1,
            state_dir=".oic",
            host=dict(id="lab", name="lab"),
            channel=dict(id="lab"),
            ois=dict(url=origin, credential_file="key"),
            app_config={
                "loom-devops": dict(port=api.server_port, allowed_callers=allowed)
            },
        )
        for role, doc in [("ois", server), ("oic", client)]:
            cfg = root / (role + ".yaml")
            cfg.write_text(compact(doc))
            options = dict(
                cwd=root,
                env=dict(env, **keys) if role == "ois" else env,
                capture_output=True,
                timeout=20,
            )
            cmd = [str(bins / (role + suffix)), "--config", str(cfg)]

            def command(*args, cmd=cmd, options=options):
                result = subprocess.run([*cmd, *args], **options)
                if result.returncode:
                    raise RuntimeError(result.stderr.decode(errors="replace")[:350])

            command("start")
            stack.callback(command, "stop")
        app = root / "app"
        shutil.copytree(ROOT / "app", app)
        cfg = app / "app.yaml"
        spec = json.loads(cfg.read_text(encoding="utf8"))
        spec["runtime"]["command"][0] = sys.executable
        cfg.write_text(compact(spec), encoding="utf8")
        command("load", str(cfg))

        def call(action, args):
            svc = ACCESS[action]
            req = urllib.request.Request(
                origin + "/api/v1/exec",
                compact(dict(instance_ref=ref, action=action, arguments=args,
                             expected_source=dict(channel="lab", app="loom-devops", action=action))).encode(),
                headers={
                    "Authorization": "Bearer "
                    + keys[grants[svc]["access"]["credential_env"]],
                    "Content-Type": "application/json",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=10) as r:
                    return json.load(r)["result"]
            except urllib.error.HTTPError as e:
                raise ValueError(e.read().decode()[:350]) from None

        for attempt in range(40):
            try:
                items = call("options", {"intent": "register"})["items"]
                break
            except ValueError:
                if attempt == 39:
                    raise
                time.sleep(0.1)
        assert len(items) == 1 and items[0]["application"] == "trial", items
        index = call("docs", {})
        assert index["mode"] == "index" and index["items"]
        assert "bindings:" in index["guide"]
        deployment = next(item for item in index["items"] if item["doc"] == "deployment")
        chapter = next(name for name in deployment["sections"] if "Compose" in name)
        section = call("docs", {"doc": "deployment", "section": chapter})
        assert chapter in section["text"] and "cursor" not in section
        nearby = call("docs", {"query": "Compose nosuchmarker", "doc": "deployment", "limit": 1})
        assert not nearby["items"] and len(nearby["related"]) == 1
        query = {"query": "loom.events/store", "before": 16, "after": 24, "limit": 1}
        hit, = call("docs", query)["items"]
        assert hit["text"][hit["offset"] - hit["start"]:].startswith(query["query"])
        read = {"doc": hit["doc"], "offset": hit["offset"], "length": 4}
        chunk = call("docs", read)
        assert chunk["text"] == "loom"
        assert call("docs", dict(read, cursor=chunk["cursor"]))["text"] == ".eve"
        choice = items[0]["ref"]
        assert call("preview", {"ref": choice})["code"] == "invalid_path"
        pre = call("preview", {"ref": choice, "manifest": "demo.json"})
        args = dict(plan_ref=pre["plan_ref"], confirm=True)
        op = call("apply", args)
        drain(db)
        done = call("get_operation", dict(plan_ref=pre["plan_ref"]))
        assert done["status"] == "succeeded" and op["operation_id"] == done["operation_id"]
        assert call("apply", args)["operation_id"] == done["operation_id"]
        assert call("inspect", dict(application="trial"))["revision"] == 1
        assert call("preview", {"ref": choice})["code"] == "stale_option"
        print("PASS OIS / OIC / loom-devops / manager: task grants, docs, registration, replay, stale choice")


if __name__ == "__main__":
    test()
