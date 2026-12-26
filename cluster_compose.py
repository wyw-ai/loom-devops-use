"""Render the standalone cluster layout for a fresh site (2–32 manager/executor pairs)."""
import argparse
from pathlib import Path


def render(count):
    if not 2 <= count <= 32:
        raise ValueError("expected 2..32 nodes")
    template = Path(__file__).with_name("compose.cluster.yaml").read_text(encoding="utf-8")
    names = [chr(97+i) if i < 26 else f"node{i+1}" for i in range(count)]
    start, end = template.index("  devops-a:"), template.index("  edge:")
    services = []
    for role in ("devops", "executor"):
        block = template[template.index(f"  {role}-a:"):template.index(f"  {role}-b:")]
        for name in names:
            services.append(block.replace(f"{role}-a:", f"{role}-{name}:")
                            .replace("node-a:", f"node-{name}:").replace("LOOM_NODE: a", f'LOOM_NODE: "{name}"'))
    return (template[:start] + "".join(services) + template[end:]).replace(
        "LOOM_CLUSTER_NODES: a,b", "LOOM_CLUSTER_NODES: " + ",".join(names)).replace(
        "node-a:/node-a, node-b:/node-b", ", ".join(f"node-{n}:/node-{n}" for n in names)).replace(
        "devops-a:8850,devops-b:8850", ",".join(f"devops-{n}:8850" for n in names)).replace(
        "  node-a:\n  node-b:\n", "".join(f"  node-{n}:\n" for n in names))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("count", type=int)
    parser.add_argument("-o", "--output", required=True)
    args = parser.parse_args()
    layout = render(args.count)
    with Path(args.output).open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(layout)
