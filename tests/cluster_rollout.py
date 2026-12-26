"""Destructive HA exercise. Run only on a private, disposable Compose project.

LOOM_DISPOSABLE_TEST=1 python3 tests/cluster_rollout.py ./dc
The executable ./dc wraps compose with a fixed project name containing trial
or devcheck and the HA Compose file. No Docker socket or credentials in the test
client. The controller can stop only the first observed owner, at most once.
"""
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import UUID


def exercise(wrapper):
    if not __debug__ or os.environ.get("LOOM_DISPOSABLE_TEST") != "1":
        raise RuntimeError("requires a fresh disposable HA project and LOOM_DISPOSABLE_TEST=1")
    dc = str(Path(wrapper).resolve(strict=True))

    def run(*args, data=b""):
        return subprocess.run([dc, *args], input=data, stdout=subprocess.PIPE,
                              check=True, timeout=45).stdout

    cfg = json.loads(run("config", "--format", "json"))
    project = cfg["name"]
    managers = {"devops-a", "devops-b"}
    expected = managers | {"edge", "executor-a", "executor-b", "redis"}
    assert "trial" in project or "devcheck" in project, "refusing non-test project"
    assert expected <= cfg["services"].keys()
    for volume in cfg["volumes"].values():
        assert not volume.get("external") and volume["name"].startswith(project + "_")
    for service in cfg["services"].values():
        assert all(volume["type"] != "bind" for volume in service.get("volumes", []))

    def states():
        rows = run("ps", "-a", "--format", "{{.Service}} {{.State}}").decode().splitlines()
        values = dict(row.split() for row in rows)
        assert len(values) == len(rows), "one container required per HA service"
        return values

    initial = states()
    assert all(initial.get(s) == "running" for s in expected)
    source = Path(__file__).with_name("cluster_client.py").read_bytes()
    command = ["exec", "-T", "-e", "LOOM_DISPOSABLE_TEST=1"]
    python = ["python", "-I", "-B"]
    stage = json.loads(run(*command, "devops-a", *python, "-", "stage", data=source))
    assert stage["state"] == "registered"
    print(json.dumps(dict(project=project, staged=stage["artifact"])), flush=True)

    def verify_streams(expected):
        # Match the exact bytes received via Core to Redis, allowing for
        # at-least-once delivery. Never echo stream contents or MACs.
        redis = ("exec", "-T", "redis", "redis-cli", "--raw")
        routes = {"manager:observer", "manager:executor-a", "manager:executor-b",
                  "executor-a:manager", "executor-b:manager"}
        assert expected.keys() == routes
        lengths = {}
        for route in sorted(routes):
            stream = "loom:devops-" + str(UUID(stage["site"])) + ":" + route + ":v1"
            lengths[route] = int(run(*redis, "XLEN", stream))
            assert lengths[route] >= len(expected[route]) > 0
            data = run(*redis, "XRANGE", stream, "-", "+").splitlines()
            found = {sha256(body).hexdigest() for name, body in zip(data, data[1:]) if name == b"envelope"}
            assert set(expected[route]) <= found, ("missing original Core envelope", route)
        print(json.dumps(dict(redis_lengths=lengths)), flush=True)

    # One bidirectional pipe keeps all probe threads alive during real container
    # teardown. Acknowledgements delimit the verified offline interval.
    entry = f"import sys; exec(compile(sys.stdin.buffer.read({len(source)}), 'cluster_client.py', 'exec'))"
    stopped = None
    completed = False
    injected = False
    with subprocess.Popen([dc, *command, "edge", *python, "-u", "-c", entry, "probe", stage["artifact"]],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        try:
            child.stdin.write(source)
            child.stdin.flush()
            for line in child.stdout:
                record = json.loads(line)
                if "streams" in record:
                    verify_streams(record["streams"])
                    completed = True
                    continue
                print(line.decode().strip(), flush=True)
                if "control" not in record:
                    continue
                service = "devops-" + record["node"]
                assert service in managers
                if record["control"] == "stop":
                    assert not injected and stopped is None
                    injected = True
                    stopped = service
                    run("stop", "--timeout", "0", service)
                    snapshot = states()
                    assert snapshot[service] == "exited"
                    assert all(snapshot[s] == "running" for s in expected - {service})
                else:
                    assert record["control"] == "start" and service == stopped
                    assert states()[service] == "exited"
                    run("start", service)
                    stopped = None
                child.stdin.write(b"ok\n")
                child.stdin.flush()
                if stopped is None:
                    child.stdin.close()
            assert child.wait(timeout=10) == 0 and completed and injected and stopped is None
        finally:
            if child.poll() is None:
                child.terminate()
            if stopped is not None:
                run("start", stopped)
    print(json.dumps(dict(result="passed", project=project)), flush=True)


if __name__ == "__main__":
    exercise(sys.argv[1])
