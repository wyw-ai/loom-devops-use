"""Operator-reviewed OIApp inputs. A subscription selects packages, never commands."""
from dataclasses import dataclass


@dataclass(frozen=True)
class App:
    repo: str
    folder: str
    worker: str = "go"
    files: tuple = ()
    platforms: tuple = ("linux", "windows")
    # Extra source files outside the app directory are flattened beside the script.
    shared: tuple = ()
    # Owner-bound profiles require an explicit repository selection. The publisher
    # and the isolated executor verify the full GitHub identity independently.
    owner: str = ""
    # Additional inputs to the compiler, relative to the pinned repository root.
    inputs: tuple = ()
    # Copy exactly these shared files to their declared archive destinations.
    mapped: tuple = ()

    @property
    def repository(self):
        return f"{self.owner}/{self.repo}" if self.owner else None


PROFILES = {
    "wechat-use": App(
        "loom-wechat-use", "apps/wechat-use", owner="wyw-ai", platforms=("linux",),
        inputs=("go.mod", "shared/bridge", "shared/protocol", "shared/realtime"),
    ),
    "wechat-link": App(
        "loom-wechat-use", "apps/wechat-link", "python", owner="wyw-ai", platforms=("linux",),
        files=("src/wechat_link_worker.py", "src/wechat_link.py", "src/wechat_link_sink.py", "src/wechat_one.py"),
        mapped=(("shared/protocol/python/oiapp.py", "src/oiapp.py"),),
    ),
}
