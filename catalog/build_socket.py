"""Local transport for an isolated, single-concurrency Registry executor."""
import json
import os
from pathlib import Path
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile

LIMIT = 8192


def request(stream):
    data = stream.readline(LIMIT + 1)
    if len(data) > LIMIT or not data.endswith(b"\n") or not isinstance(json.loads(data), dict):
        raise ValueError("invalid build request")
    return data


def relay(data, source, write):
    """Forward exactly the declared body, never waiting for a peer to close."""
    task = json.loads(data)
    size = task.get("archive_size", 0)
    if "archive_size" in task or "archive_sha256" in task:
        if type(size) is not int or not 0 < size <= 64 << 20 or "archive_sha256" not in task:
            raise ValueError("invalid source archive")
    write(data)
    while size:
        chunk = source.read(min(size, 1 << 20))
        if not chunk:
            raise ValueError("incomplete source archive")
        write(chunk)
        size -= len(chunk)


def forward(path):
    data = request(sys.stdin.buffer)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(900)
        sock.connect(str(path))
        relay(data, sys.stdin.buffer, sock.sendall)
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
        # The child only sees the isolated executor's filesystem and environment.
        with tempfile.TemporaryFile() as payload:
            relay(data, self.rfile, payload.write)
            payload.seek(0)
            self.request.setblocking(True)
            subprocess.run([sys.executable, "-Bu", str(Path(__file__).with_name("registry_build.py"))],
                           stdin=payload, stdout=self.request, timeout=870, check=True)


def serve(path):
    # Only this container has write access to the shared socket volume.
    os.umask(0o077)
    if path.is_socket() and not path.is_symlink():
        path.unlink()
    with socketserver.UnixStreamServer(str(path), Job) as server:
        server.serve_forever()


if __name__ == "__main__":
    {"serve": serve, "forward": forward}[sys.argv[1]](Path(sys.argv[2]))
