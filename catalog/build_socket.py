"""Local transport for an isolated, single-concurrency Registry executor."""
import json
import os
from pathlib import Path
import shutil
import socket
import socketserver
import subprocess
import sys

LIMIT = 8192


def request(stream):
    data = stream.readline(LIMIT + 1)
    if len(data) > LIMIT or not data.endswith(b"\n") or not isinstance(json.loads(data), dict):
        raise ValueError("invalid build request")
    return data


def forward(path):
    data = request(sys.stdin.buffer)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(900)
        sock.connect(str(path))
        sock.sendall(data)
        sock.shutdown(socket.SHUT_WR)
        with sock.makefile("rb") as body:
            if not body.peek(1):
                raise RuntimeError("executor returned no archive")
            shutil.copyfileobj(body, sys.stdout.buffer, 1 << 20)


class Job(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(10)
        data = request(self.rfile)
        if json.loads(data).get("source_path"):
            raise ValueError("the seed builder only accepts remote sources")
        self.request.setblocking(True)
        # The child only sees the isolated executor's filesystem and environment.
        subprocess.run([sys.executable, "-Bu", str(Path(__file__).with_name("registry_build.py"))],
                       input=data, stdout=self.request, timeout=870, check=True)


def serve(path):
    # Only this container has write access to the shared socket volume.
    os.umask(0o077)
    if path.is_socket() and not path.is_symlink():
        path.unlink()
    with socketserver.UnixStreamServer(str(path), Job) as server:
        server.serve_forever()


if __name__ == "__main__":
    {"serve": serve, "forward": forward}[sys.argv[1]](Path(sys.argv[2]))
