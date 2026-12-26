"""Build-time frpc provision. The manager never needs a writable executable path."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from providers.edge_runtime import FRP, frp_binary
from sdk.contract import require


def install(destination):
    with TemporaryDirectory() as scratch:
        pinned = os.getenv("DEVOPS_FRPC_SHA256")
        if pinned:
            src = Path(__file__).with_name("wheels") / "frpc"
            require(not src.is_symlink() and src.is_file() and
                    hashlib.sha256(src.read_bytes()).hexdigest() == pinned, "invalid_frpc")
            license = src.with_name("frpc.LICENSE")
        else:
            src = frp_binary(Path(scratch), None, False)
            license = src.with_name("LICENSE")
        destination.mkdir(mode=0o755)
        binary = destination / "frpc"
        shutil.copyfile(src, binary)
        binary.chmod(0o755)
        shutil.copyfile(license, destination / "LICENSE")
        version = subprocess.check_output([binary, "--version"], timeout=6).decode().strip()
        require(version == FRP, "frpc_version_mismatch")


if __name__ == "__main__":
    install(Path("/opt/loom/frp"))
