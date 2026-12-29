"""OI renderer transport for a fixed, offline sandbox. No host container API."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import sys


def sandbox(version, args, timeout, work=None, output=None):
    input_file = work / "input.json" if work is not None else None
    req = dict(version=version, argv=args, input=None)
    if input_file and input_file.is_file():
        req["input"] = input_file.read_text("utf8")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(timeout)
        client.connect("/bus/render.sock")
        client.sendall(json.dumps(req, ensure_ascii=False).encode("utf8"))
        client.shutdown(socket.SHUT_WR)
        with client.makefile("rb") as incoming:
            body = json.loads(incoming.read(40 * 1024 * 1024))
    stdout = body["stdout"].encode("utf8")
    if body["files"]:
        if output is None or body["status"] != 0:
            raise ValueError("unexpected renderer output")
        receipts = {item["path"]: item for item in json.loads(stdout)["files"].values()}
        if receipts.keys() != body["files"].keys():
            raise ValueError("missing receipt")
        output.mkdir(parents=True, exist_ok=True)
        if output.resolve() != output:
            raise ValueError("unexpected exchange path")
        for leaf, encoded in body["files"].items():
            data = base64.b64decode(encoded, validate=True)
            if (not re.fullmatch(r"[a-zA-Z0-9_.-]+\.(html|svg|png)", leaf)
                    or hashlib.sha256(data).hexdigest() != receipts[leaf]["sha256"]):
                raise ValueError("invalid receipt")
            dest = output / leaf
            with dest.open("xb") as stream:
                stream.write(data)
    return body["status"], stdout, body["stderr"].encode("utf8")


def main():
    sys.path.insert(0, str(Path(__file__).parent))
    import worker

    class Render(worker.DiagramUse):
        def _run(self, context, args, timeout, work, publish):
            return sandbox(self.app_dir.name, args, timeout, work, self.out_dir if publish else None)

        def handle_render(self, value, context):
            if isinstance(value, dict):
                value = {"formats": ["html"], **value}
                if value["formats"] != ["html"]:
                    raise worker.AppError("INVALID_ARGUMENT", "This offline renderer supports HTML output only")
            return super().handle_render(value, context)

        def handle_health(self, value, context):
            worker.check_keys(value, set())
            ready = sandbox(self.app_dir.name, ["node", "/app/core/archify/bin/archify.mjs", "--help"], 10)[0] == 0
            return dict(core=self._core(), types=list(worker.TYPES), transport="isolated-process",
                        ready=ready, dockerReady=False, formats=["html"],
                        incomingWritable=os.access(self.out_dir, os.W_OK),
                        outDir=self.out_dir.relative_to(self.config["exchange_root"]).as_posix())

    runtime = None

    def configure(settings):
        nonlocal runtime
        if runtime is not None:
            raise worker.oiapp.failure("INVALID_FRAME", "already configured")
        runtime = Render(settings)

    def bind(action):
        def invoke(ctx, args):
            if runtime is None:
                raise worker.oiapp.failure("NOT_READY", "renderer missing configuration")
            try:
                return runtime.handle(dict(op=action, arguments=args, context=ctx))
            except worker.AppError:
                raise
            except Exception:
                raise worker.oiapp.failure("RENDER_FAILED", "offline renderer error") from None

        return invoke

    service = worker.oiapp.Server(handlers={k: bind(k) for k in worker.HANDLERS}, max_workers=worker.MAX_CALLS)
    service.configure = configure
    return worker.oiapp.run(service)


if __name__ == "__main__":
    raise SystemExit(main())
