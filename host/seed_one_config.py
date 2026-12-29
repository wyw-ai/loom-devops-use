"""Run the pinned source's host registration code in its own build process."""
import json
from pathlib import Path
import sys


def main():
    source, data = map(Path, sys.argv[1:])
    sys.path.insert(0, str(source / "scripts"))
    import host_tools

    host_tools.CHAT = source.parent / "loom-chat"
    host_tools.SCENE = source.parent / "3d-scene-use"
    host_tools.MEMORY = source.parent / "memory-use"
    one, auth, chat = json.load(sys.stdin)
    bindings = {"LOOM_AUTH_JSON": auth}
    services = host_tools.configure(data, one, bindings, 17842, 17841, progressive=True, chat_env=chat)
    print(json.dumps([one, bindings, services]))


if __name__ == "__main__":
    main()
