"""Fixed native builder and runner for the private supervisor's own manager."""

from pathlib import Path
import re
import socket
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sdk.contract import Refusal, compact, fields, loads, require
from sdk.manifest import inside, sha, snapshot


def verify_package(home, artifact):
    require(isinstance(artifact, str) and re.fullmatch("[0-9a-f]{64}", artifact),
            "invalid_artifact")
    package = inside(home, f"packages/{artifact}.zip")
    require(package.is_file() and sha(package) == artifact, "package_changed")


def _control(home, action, artifact):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(60)
        client.connect(str(home / "control.sock"))
        client.sendall(compact(dict(action=action, artifact=artifact)).encode() + b"\n")
        with client.makefile("rb") as response:
            line = response.readline(256)
        require(line.endswith(b"\n"), "invalid_response")
        reply = loads(line.decode("utf8"))
        fields(reply, "ok artifact")
        require(reply["ok"] is True and reply["artifact"] == artifact, "wrong_release")


def run(home, deployment, task, *, native_site=None):
    site = loads(inside(native_site or inside(home, "site"), "site.json").read_text(encoding="utf-8-sig"))
    source = site["sources"]["devops"]
    require(source["project"] == ("devops-manager" if native_site else "devops"), "source_denied")
    revisions = source["revisions"]
    retired = source.get("retired", [])
    action = task["action"]
    if action == "build":
        fields(task, "action revision artifact source_digest")
        version = task["revision"]
        require(task["artifact"] == "manager" and version in revisions and version not in retired,
                "unknown_revision")
        revision = revisions[version]
        artifact = revision["artifact"]
        verify_package(home, artifact)
        root = inside(home, f"sources/{artifact}")
        require(revision["path"] == str(root)
                and task["source_digest"] == revision["digest"] == snapshot(root), "source_changed")
        return dict(ok=True, digest=artifact)

    require(not native_site, "cluster_control_required")
    fields(task, "action unit operation deployment bindings artifact replicas")
    require(action in ("apply", "probe") and task["unit"] == "manager"
            and task["deployment"] == deployment and task["bindings"] == {}
            and type(task["replicas"]) is int and task["replicas"] == 1, "denied")
    artifact = task["artifact"]
    require(any(row["artifact"] == artifact and version not in retired
                for version, row in revisions.items()), "package_not_approved")
    verify_package(home, artifact)
    _control(home, action, artifact)
    return dict(ok=True)


if __name__ == "__main__":
    try:
        result = run(Path(sys.argv[1]).resolve(), sys.argv[2], loads(sys.stdin.buffer.read()),
                     native_site=Path(sys.argv[3]).resolve() if len(sys.argv) == 4 else None)
    except (Refusal, OSError, ValueError, KeyError, TypeError, AttributeError):
        result = dict(ok=False)
    print(compact(result))
