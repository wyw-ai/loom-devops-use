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
    one, auth, chat, approved = json.load(sys.stdin)
    bindings = {"LOOM_AUTH_JSON": auth}
    services = host_tools.configure(data, one, bindings, 17842, 17841, progressive=True, chat_env=chat)
    # The general workbench catalog includes optional integrations. Register
    # only local tools and the actions actually mounted on this lab channel.
    available = {tool["id"] for tool in host_tools.catalog()} | set(approved)
    tools = json.loads(one["ONE_TOOLS_JSON"])
    registration, = json.loads(bindings["LOOM_HOST_TOOLS_JSON"])
    one["ONE_TOOLS_JSON"] = json.dumps([tool for tool in tools if tool["id"] in available])
    registration["tools"] = [tool for tool in registration["tools"] if tool["id"] in available]
    if {tool["id"] for tool in registration["tools"]} != available:
        raise ValueError("Incomplete local tool registration")
    bindings["LOOM_HOST_TOOLS_JSON"] = json.dumps([registration])
    print(json.dumps([one, bindings, services]))


if __name__ == "__main__":
    main()
