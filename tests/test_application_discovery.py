"""Repository discovery is a read-only operation. No Docker daemon required."""
import json
import tempfile
import unittest
from pathlib import Path

from sdk.discovery import discover


class ApplicationDiscovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def write(self, path, content):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target

    def declare(self, project, **changes):
        doc = dict(version=2, project=project,
                   units={"web": dict(compose={"file": "compose.yaml", "service": "api"})})
        doc.update(changes)
        return self.write(f"deploy/{project}/deployment.yaml", json.dumps(doc))

    def test_no_deployment_entry(self):
        self.write("README.md", "Build via a separate repository")
        self.assertEqual(discover(self.root), [])

    def test_bootstrap_compose_does_not_add_a_second_copy_of_declared_applications(self):
        self.write("compose.yaml", "x-loom-discovery: {infer: false}\nservices:\n"
                   "  api: {image: example:1}\n  cache: {image: redis:7}\n")
        with self.assertRaisesRegex(ValueError, "explicit_manifest_required"):
            discover(self.root)
        self.declare("api")
        self.write("deploy/runtime.yaml", "services:\n  cache: {image: redis:7}\n")
        self.declare("cache", units={"cache": dict(compose=dict(file="deploy/runtime.yaml", service="cache"))})
        rows = discover(self.root)
        self.assertEqual([r["project"] for r in rows], ["api", "cache"])
        self.assertTrue(all(not r["inferred"] for r in rows))
        self.write("compose.yaml", "x-loom-discovery: {infer: no}\nservices:\n  api: {image: example:1}\n")
        with self.assertRaisesRegex(ValueError, "invalid_discovery_mode"):
            discover(self.root)

    def test_unclaimed_services_and_shared_dependencies(self):
        self.write("compose.yaml", """
x-base: &base
  command: serve
  image: example:1
services:
  init: {image: example:1, command: migrate}
  db:
    image: postgres:17
    depends_on: {init: {condition: service_completed_successfully}}
  api:
    <<: *base
    depends_on: [db]
    ports: ["127.0.0.1:6789:8081"]
    healthcheck:
      test: [CMD, curl, -f, 'http://localhost:8081/ready']
  worker:
    <<: *base
    command: compute
    depends_on: {api: {condition: service_healthy}}
""")
        self.declare("gateway", dependencies=dict(
            store=dict(kind="resource", capabilities=["postgres"],
                       share="suite.events/journal", allocate=True)))
        self.declare("postgres", units={"pg": dict(compose=dict(file="compose.yaml", service="db"))},
                     provides={"pg": dict(unit="pg", capabilities=["postgres"])})
        original = list(self.root.rglob("*"))
        gateway, pg, worker = discover(self.root)
        self.assertEqual(original, list(self.root.rglob("*")))
        self.assertEqual([gateway["project"], pg["project"], worker["project"]],
                         ["gateway", "postgres", "worker"])
        self.assertFalse(gateway["inferred"])
        self.assertTrue(worker["inferred"])
        self.assertEqual(list(gateway["manifest"]["dependencies"]), ["store"])
        self.assertEqual(gateway["manifest"]["dependencies"]["store"]["share"],
                         "suite.events/journal")
        self.assertEqual(gateway["manifest"]["endpoints"]["web"],
                         dict(unit="web", port=8081, protocol="http", health="/ready", default=True))
        self.assertEqual(worker["evidence"]["worker"]["runtime_fields"], ["command"])
        self.assertNotIn("endpoints", worker["manifest"])
        self.assertEqual(worker["manifest"]["dependencies"]["api"],
                         dict(kind="deployment", project="gateway", capabilities=[]))
        self.assertEqual(pg["missing"], ["pg:init:init"])

    def test_multi_unit_order_and_nested_build(self):
        self.write("deploy/compose.yaml", """
services:
  api:
    depends_on: [worker]
    build: {context: ../src, dockerfile: Dockerfile.release}
  worker: {image: jobs:1}
""")
        self.write("src/Dockerfile.release", "FROM scratch\nEXPOSE 9988\n")
        self.declare("pair", units={name: dict(compose=dict(file="deploy/compose.yaml",
                                                          service=name))
                                    for name in ("api", "worker")})
        self.write("deploy/sample/compose.yaml", "services: {unrelated: {image: example:1}}")
        row, = discover(self.root)
        self.assertEqual(row["manifest"]["units"]["api"]["requires"], ["worker"])
        self.assertNotIn("dependencies", row["manifest"])
        self.assertEqual(row["evidence"]["api"]["dockerfile"],
                         dict(file="src/Dockerfile.release", context="src"))
        self.assertEqual(row["evidence"]["api"]["ports"], [dict(port=9988, protocol="tcp")])

    def test_real_devops_compose_and_merge_defaults(self):
        source = Path(__file__).resolve().parents[1]
        for name in ("compose.yaml", "Dockerfile"):
            self.write(name, (source / name).read_text(encoding="utf-8"))
        db, manager = discover(self.root)
        self.assertEqual(db["project"], "db")
        self.assertEqual(db["evidence"]["db"]["init"], ["seed"])
        info = manager["evidence"]["devops"]
        self.assertEqual(info["dockerfile"], {"file": "Dockerfile", "context": "."})
        self.assertEqual(info["ports"], [dict(port=8850, protocol="tcp")])
        self.assertIn("devops:build_options", manager["missing"])

    def test_build_shared_from_initializer_and_partial_endpoint(self):
        self.write("Dockerfile", "FROM scratch\nEXPOSE 1234")
        self.write("compose.yml", """
services:
  seed: {image: combined:1, build: .}
  api:
    image: combined:1
    depends_on: {seed: {condition: service_completed_successfully}}
    healthcheck: {test: 'curl http://localhost:1234/check'}
""")
        self.declare("site", units=dict(web=dict(compose=dict(file="compose.yml", service="api"))),
                     endpoints={"web": dict(unit="web", protocol="http")})
        row, = discover(self.root)
        self.assertEqual(row["evidence"]["web"]["build_services"], ["seed"])
        self.assertEqual(row["manifest"]["endpoints"]["web"],
                         dict(port=1234, protocol="http", health="/check", default=True, unit="web"))

    def test_explicit_multiple_build_consumers(self):
        self.write("Dockerfile", "FROM scratch\nEXPOSE 8000\n")
        for project in ("api", "admin"):
            self.declare(project, units=dict(web=dict(dockerfile=dict(context=".", file="Dockerfile"))))
        self.assertEqual([row["project"] for row in discover(self.root)], ["admin", "api"])

    def test_docker_inference_only_reads_final_stage(self):
        self.write("Dockerfile", """FROM src:1 AS build
EXPOSE 9090
HEALTHCHECK CMD curl http://localhost:9090/old
FROM run:1
EXPOSE 8000/tcp 8001/udp
HEALTHCHECK CMD curl -f http://127.0.0.1:8000/check
""")
        row, = discover(self.root, project="My.App")
        self.assertEqual(row["project"], "my-app")
        self.assertEqual(row["missing"], ["default_endpoint"])
        self.assertEqual(row["evidence"]["web"]["ports"],
                         [dict(port=8000, protocol="http", health="/check"),
                          dict(port=8001, protocol="udp")])

    def test_external_inputs_not_read_or_returned(self):
        self.write("docker-compose.yml", """
services:
  api:
    build: {context: ../other}
    environment: [TOKEN=private-value, 'BIND=${ADDRESS:?required}']
    env_file: [../outside]
    secrets: [private]
    volumes: [./unread:/run/local]
    ports: [{target: 80, published: 8000}, "9000:53/udp"]
    networks: [remote]
networks:
  remote: {external: true}
""")
        row, = discover(self.root)
        self.assertEqual(set(row["missing"]), {"api:env_file", "api:variable:ADDRESS",
                                             "api:external_build_context", "api:host_mount",
                                             "api:external_network", "api:secrets", "default_endpoint"})
        self.assertNotIn("private-value", json.dumps(row))
        self.assertEqual({ep["port"] for ep in row["manifest"]["endpoints"].values()}, {80, 53})

    def test_manual_conflicts_and_invalid_explicit_manifest(self):
        self.write("compose.yaml", "services: {api: {image: app:1, expose: [80]}}")
        self.declare("api", endpoints=dict(site=dict(unit="web", protocol="tcp", port=999)))
        self.assertEqual(discover(self.root)[0]["missing"], ["web:port_conflict"])
        self.declare("duplicate")
        with self.assertRaisesRegex(ValueError, "duplicate_service.*api"):
            discover(self.root)
        self.write("deploy/duplicate/deployment.yaml", "version: 2\nproject: x\nproject: y")
        with self.assertRaisesRegex(ValueError, "deployment.yaml: invalid_or_duplicate_key"):
            discover(self.root)

    def test_invalid_manifests_never_fall_back(self):
        self.write("Dockerfile", "FROM scratch")
        self.write("server", "")
        for unit in [dict(native=dict(file="../outside")), dict(oiapp=dict(file="/outside")),
                     dict(native=dict(file="server"), oiapp=dict(file="server")),
                     dict(native=dict(file="server"), bindings={"slot": "undeclared"})]:
            with self.subTest(unit=unit), self.assertRaises(ValueError):
                self.declare("test", units=dict(app=unit))
                discover(self.root)
        self.declare("test", units=dict(app=dict(native=dict(file="server"))),
                     dependencies=dict(a=dict(kind="resource", capabilities=["store"],
                                              share="missing-role")))
        with self.assertRaisesRegex(ValueError, "invalid_share"):
            discover(self.root)

    def test_bad_compose_cannot_shadow_valid_input(self):
        for content in ["services: {api: {image: first, image: second}}",
                        "services: &cycle {api: *cycle}",
                        "services: {api: {image: a, depends_on: [b]}, b: {image: b, depends_on: [api]}}",
                        "services: {api: !!binary Zm9v}",
                        "include: ['../../other']\nservices: {api: {image: app:1}}",
                        "services: {api: {image: app:1, depends_on: [nonexistent]}}"]:
            with self.subTest(compose=content), self.assertRaises(ValueError):
                self.write("compose.yml", content)
                discover(self.root)

    def test_original_manifest_and_duplicate_identity(self):
        content = dict(version=1, project="widget",
                       artifacts=dict(package=dict(kind="oiapp", source="offline",
                                                   package="widget", version="v1.0")),
                       units=dict(widget=dict(provider="oic", artifact="package")))
        self.write("deployment.yaml", json.dumps(content))
        row, = discover(self.root)
        self.assertEqual(row["manifest"], content)
        self.write("deploy/deployment.yaml", json.dumps(content))
        with self.assertRaisesRegex(ValueError, "duplicate_project widget"):
            discover(self.root)


if __name__ == "__main__":
    unittest.main()
