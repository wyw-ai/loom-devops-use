"""Build redistributable, deterministic manager and OIApp archives without site data."""

import argparse
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo

from sdk.generate import TOOLS

ROOT = Path(__file__).resolve().parent


def archive(paths, out, prefix=""):
    with ZipFile(out, "x") as package:
        for path in sorted(paths):
            source = ROOT / path
            if source.is_symlink() or not source.resolve().is_relative_to(ROOT):
                raise ValueError("Invalid release input")
            info = ZipInfo(path.removeprefix(prefix))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            body = source.read_bytes()
            if source.suffix in {".py", ".txt", ".json", ".yaml", ".html", ".css", ".js", ".svg", ".md"}:
                body = body.replace(b"\r\n", b"\n")
            if path.endswith(".py"):
                compile(body, path, "exec")
            package.writestr(info, body)
    return hashlib.sha256(out.read_bytes()).hexdigest()


def build(output):
    actions = json.loads((ROOT / "app/app.yaml").read_text(encoding="utf-8"))["actions"]
    if actions != TOOLS:
        raise ValueError(
            "Run python -B -m sdk.generate and review the resulting contract"
        )
    names = [
        "devops.py",
        "start.py",
        "manager/local_site.py",
        "manager/local_pg.py",
        "manager/pg_binary.py",
        "manager/example_app.py",
        "bundle.py",
        "requirements.txt",
        "manager/api.py",
        "manager/interaction.py",
        "manager/fleet.py",
        "manager/host_inventory.py",
        "manager/host_join.py",
        "executor/host.py",
        "docs/spec/reference/hosts.md",
        "web/hosts.js",
        "manager/assembly.py",
        "manager/store.py",
        "manager/store_sources.py",
        "manager/store_native.py",
        "manager/store_install.py",
        "manager/store_delivery.py",
        "manager/store_workers.py",
        "manager/store_reuse.py",
        "manager/store_github.py",
        "manager/store_images.py",
        "providers/store_host.py",
        "catalog/official.json",
        "web/store.js",
        "manager/sharing.py",
        "catalog/loom.yaml",
        "sdk/documentation.py",
        "docs/agent-guide.md",
        "docs/delivery.md",
        "docs/spec/reference/app-center.md",
        "docs/spec/reference/store-nodes.md",
        "docs/application-deployment.md",
        "deploy/devops/deployment.yaml",
        "deploy/probe-server/deployment.yaml",
        "manager/units.py",
        "manager/rollout.py",
        "manager/surface.py",
        "manager/edge_control.py",
        "manager/edge_adopt.py",
        "manager/links.py",
        "manager/gateways.py",
        "manager/builds.py",
        "manager/lifecycle.py",
        "manager/package_versions.py",
        "providers/build_oi.py",
        "executor/packages.py",
        "manager/sources.py",
        "manager/adoption.py",
        "manager/unit_handoff.py",
        "manager/compose_handoff.py",
        "manager/compose_promotion.py",
        "manager/compose_registration.py",
        "providers/managed_compose.py",
        "manager/source_binding.py",
        "providers/live_inventory.py",
        "manager/distribution.py",
        "manager/registry_build.py",
        "manager/registry_recipes.py",
        "catalog/registry.json",
        "web/distribution.js",
        "providers/edge_oi.py",
        "providers/edge_runtime.py",
        "web/inventory.js",
        "web/builds.js",
        "web/artifacts.js",
        "web/fabric.js",
        "manager/options.py",
        "sdk/generate.py",
        "manager/intake.py",
        "manager/catalog.py",
        "manager/provenance.py",
        "manager/catalog_launch.py",
        "providers/data_service.py",
        "providers/official_apps.py",
        "providers/local_oic.py",
        "providers/local_bundle.py",
        "providers/github.py",
        "providers/github_access.py",
        "providers/github_app.py",
        "providers/github_managed.py",
        "vendor/github_use/ORIGIN.json",
        "vendor/github_use/broker.py",
        "vendor/github_use/github_read.py",
        "vendor/github_use/managed.py",
        "vendor/github_use/register.py",
        "vendor/github_use/web_app.py",
        "vendor/github_use/web_manifest.py",
        "providers/server_recipes.py",
        "web/github.js",
        "manager/ingress.py",
        "manager/routing.py",
        "providers/network.py",
        "providers/gateway.py",
        "providers/replicas.py",
        "providers/checks.py",
        "manager/import_sqlite.py",
        "manager/state.py",
        "manager/cluster.py",
        "manager/fabric.py",
        "manager/machine.py",
        "executor/remote.py",
        "manager/plan.py",
        "manager/resources.py",
        "manager/placement.py",
        "providers/allocations.py",
        "manager/maintenance.py",
        "manager/iteration.py",
        "manager/supervision.py",
        "providers/distribution.py",
        "providers/ra.py",
        "providers/runtime.py",
        "providers/state_mounts.py",
        "providers/oic.py",
        "web/index.html",
        "web/page.py",
        "web/theme.css",
        "web/app.js",
        "web/symbols.svg",
        "web/fonts/inter.woff2",
        "web/fonts/inter-OFL.txt",
        "web/server.py",
        "web/loom_login.py",
        "web/sessions.py",
        "sdk/manifest.py",
        "sdk/applications.py",
        "sdk/discovery.py",
        "sdk/discovery_compose.py",
        "sdk/contract.py",
        "executor/jobs.py",
    ]
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as staging:
        scratch = Path(staging)
        digests = {
            "manager.zip": archive(names, scratch / "manager.zip"),
            "loom-devops.zip": archive(
                ["app/worker.py", "app/app.yaml"],
                scratch / "loom-devops.zip",
                "app/",
            ),
        }
        # sha256sum on Linux treats a CR in a Windows line ending as part of the filename.
        (scratch / "SHA256SUMS").write_bytes(
            "".join(f"{v}  {k}\n" for k, v in digests.items()).encode("ascii")
        )
        output.mkdir()
        for filename in (*digests, "SHA256SUMS"):
            (scratch / filename).replace(output / filename)
    return digests


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    print(json.dumps(build(parser.parse_args().directory)))
