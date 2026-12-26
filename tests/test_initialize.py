"""Exercise the pinned Compose launch contract and real first install/CI receipt in PostgreSQL."""
from contextlib import closing
import hashlib
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from host import bootstrap, catalog, feeds, inventory, main
from manager.state import Store
from release import build
from sdk.contract import Refusal, compact, digest, loads
from start import save


def config(root):
    grant = root / "agent.token"
    save(grant, "x"*40)
    return dict(mode="initialize", empty_project=True, project="team1", nodes=["a", "b"],
                agent_grant_file=str(grant),
                version="demo", port=17256, sha256="a"*64, runtime_image="sha256:"+"1"*64,
                redis_image="sha256:"+"2"*64, pg_image="sha256:"+"3"*64,
                upstream=dict(kind="github_release",ref="main",repository="https://github.com/demo/devops",
                              manager=True, artifact="manager.zip"))


class IsolatedDocker(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = config(Path(tmp.name).resolve())
        self.probe = dict(health="ok", release=self.cfg["sha256"])
        self.runtime = []
        for i, name in enumerate(sorted(bootstrap.SERVICES)):
            key = {"db":"pg_image","redis":"redis_image"}.get(name,"runtime_image")
            self.runtime.append(dict(project="team1", service=name, container_id=f"{i:064x}",
                                     status="exited" if name in ("seed","init") else "running",
                                     image=self.cfg[key]))
        self.receipt = dict(policy=digest(self.cfg), initial=self.cfg["sha256"], operation="launch",
                            grant_proof=digest(["launch", "x"*40]),
                            artifact=self.cfg["sha256"], identity="only-team1", release_id="release-1",
                            applications=1, deployments=1, releases=1, pending=0)
        self.commands = []
        self.busy = None
        self.wrong = None
        self.policy = digest(self.cfg)
        fake = patch.object(bootstrap, "docker", self.respond)
        fake.start()
        self.addCleanup(fake.stop)

    def respond(self, host, *argv, env, timeout):
        self.assertEqual(host, "--host=unix:///var/run/docker.sock")
        self.assertNotIn("DOCKER_CONTEXT", env)
        self.assertNotIn("COMPOSE_FILE", env)
        self.assertNotIn("LOOM_DEVOPS_DATABASE_URL", env)
        self.commands.append(argv)
        if argv[0] in ("container","network","volume"):
            self.assertTrue(argv[-1] in ("label=com.docker.compose.project=team1","name=^/?team1[_-]"))
            return "busy" if argv[0] == self.busy else ""
        if argv[0] == "image":
            return argv[-1]
        if argv[0] == "info":
            return "engine"
        if argv[0] == "compose":
            if argv[1] == "version":
                return "2.34"
            self.assertEqual(argv[argv.index("-p")+1], "team1")
            self.assertEqual(argv[argv.index("-f")+1], str(bootstrap.COMPOSE))
            self.assertEqual(env["DEVOPS_PORT"], str(self.cfg["port"]))
            if "config" in argv:
                return "\n".join(bootstrap.SERVICES)
            self.assertIn("up", argv)
            self.assertIn("--no-build", argv)
            self.assertIn("--no-recreate", argv)
            self.assertIn("never", argv)
            return ""
        if argv[0] == "inspect":
            if "NetworkSettings" in argv[4]:
                return compact([dict(HostIp="127.0.0.1",HostPort=str(self.cfg["port"]))])
            return "\n".join([self.policy]*len(self.runtime))
        if argv[0] == "exec":
            self.assertEqual(argv[2:], tuple(bootstrap.COMMAND+["observe"]))
            return compact(dict(self.receipt, identity="another") if argv[1] == self.wrong else self.receipt)
        self.fail(argv)

    def test_preflight_observes_only_approved_project_and_local_engine(self):
        with patch.dict(os.environ, DOCKER_CONTEXT="other", COMPOSE_FILE="other"):
            first = bootstrap.preflight(self.cfg)
            self.assertEqual(first["state"], "ready")
            self.assertNotEqual(bootstrap.preflight(dict(self.cfg,version="other"))["fingerprint"],
                                first["fingerprint"])
        for resource in ("network","volume","container"):
            self.busy = resource
            with self.assertRaisesRegex(Refusal, "project_in_use"):
                bootstrap.preflight(self.cfg)
        self.assertFalse(any("up" in args for args in self.commands))

    def test_no_foreign_scope_or_unpinned_image(self):
        for delta in (dict(inventory_projects=["another"]), dict(site="/legacy"),
                      dict(pg_image="postgres:latest"), dict(project="../legacy"),
                      dict(nodes=["a","b","c"]), dict(upstream={})):
            with self.assertRaises(Refusal):
                bootstrap.preflight(dict(self.cfg, **delta))
        self.assertFalse(any("up" in args for args in self.commands))

    def test_credential_rotation_invalidates_preview_and_never_reaches_cli(self):
        fingerprint = bootstrap.preflight(self.cfg)["fingerprint"]
        self.assertNotIn("x"*40, str(self.commands))
        path = Path(self.cfg["agent_grant_file"])
        save(path, "y"*40)
        with self.assertRaisesRegex(Refusal,"stale_plan"):
            bootstrap.initialize(self.cfg,fingerprint,"op",progress=lambda _:None)
        self.assertIsNone(bootstrap.managed(self.cfg,self.runtime,self.probe))
        if os.name != "nt":
            path.chmod(0o644)
            with self.assertRaisesRegex(Refusal,"private_file_required"):
                bootstrap.preflight(self.cfg)
        path.unlink()
        with self.assertRaisesRegex(Refusal,"agent_grant_required"):
            bootstrap.preflight(self.cfg)

    def test_change_during_source_verification_never_launches(self):
        fingerprint = bootstrap.preflight(self.cfg)["fingerprint"]
        def changed(*_):
            self.busy = "volume"
            return {}
        with patch.object(bootstrap, "_override", changed), self.assertRaisesRegex(Refusal,"project_in_use"):
            bootstrap.initialize(self.cfg, fingerprint, "launch", progress=lambda _:None)
        self.assertFalse(any("up" in args for args in self.commands))

    def test_requires_two_matching_replicas_and_private_entry(self):
        self.assertIsNone(bootstrap.managed(self.cfg, self.runtime[1:], self.probe))
        self.wrong = next(c["container_id"] for c in self.runtime if c["service"]=="devops-b")
        self.assertIsNone(bootstrap.managed(self.cfg, self.runtime, self.probe))
        self.wrong = None
        self.policy = "wrong-owner"
        self.assertIsNone(bootstrap.managed(self.cfg, self.runtime, self.probe))
        self.policy = digest(self.cfg)
        self.assertIsNone(bootstrap.managed(self.cfg, self.runtime, dict(health="ok",release="foreign")))
        with patch.object(inventory,"health",return_value=self.probe), \
             patch.object(inventory,"containers",return_value=self.runtime):
            view, _, _ = inventory.profile(self.cfg)
        self.assertEqual(view["state"],"managed")
        self.assertEqual(view["self_deployment"], catalog.DEPLOYMENT)

    def test_compose_invoked_once_and_requires_matching_operation(self):
        fingerprint = bootstrap.preflight(self.cfg)["fingerprint"]
        with patch.object(bootstrap,"_override",return_value={}), \
             patch.object(bootstrap,"containers",return_value=self.runtime), \
             patch.object(bootstrap,"health",return_value=self.probe):
            stages = []
            result = bootstrap.initialize(self.cfg, fingerprint, "launch", progress=stages.append)
            self.assertEqual(result["state"],"succeeded")
            self.assertEqual(stages,["verifying_source","creating_cluster","checking_cluster"])
            self.assertEqual(sum("up" in args for args in self.commands),1)
            with self.assertRaisesRegex(Refusal,"unexpected_release"):
                bootstrap.initialize(self.cfg, fingerprint, "foreign", progress=lambda _:None)
        self.assertFalse(any("down" in args for args in self.commands))


class FirstInstall(TestCase):
    def test_real_initial_claim_and_rediscovery_of_next_ci_release(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            host, inbox = root / "host", root / "inbox"
            host.mkdir()
            build(root / "dist")
            package = root / "dist/manager.zip"
            cfg = config(root)
            cfg["upstream"]["inbox"] = str(inbox)
            def deliver(run):
                sha = hashlib.sha256(package.read_bytes()).hexdigest()
                folder = inbox / str(run)
                folder.mkdir(parents=True)
                (folder / sha).write_bytes(package.read_bytes())
                save(folder / "receipt-1-manager.zip.json", dict(schema=1,repository=cfg["upstream"]["repository"],
                     artifact="manager.zip", platform="linux/amd64", commit=str(run)*40, sha256=sha,
                     ref="refs/heads/main", run_id=run, sequence=[run,1], size=package.stat().st_size))
                return sha

            cfg["sha256"] = deliver(1)
            with patch.object(bootstrap,"INBOX",str(inbox)):
                services = bootstrap._override(cfg,"op-1")["services"]
            self.assertEqual(set(services),bootstrap.SERVICES)
            self.assertNotIn("x"*40, compact(services))
            self.assertTrue(services["seed"]["volumes"][0]["read_only"])
            keys = root / "keys"
            keys.mkdir()
            with patch.dict(os.environ, **services["seed"]["environment"]), \
                 patch.object(bootstrap,"GRANT",cfg["agent_grant_file"]), \
                 patch.object(bootstrap.cluster,"seed"), patch.object(main,"seed"):
                bootstrap.seed(host, keys)
                self.assertEqual((host/"oi.token").read_text(),"x"*40)
                with self.assertRaisesRegex(Refusal,"project_in_use"):
                    bootstrap.seed(host, keys)
            self.assertTrue(services["feeds"]["volumes"][1]["read_only"])
            self.assertEqual(services["feeds"]["networks"],["internal"])
            receipt = services["init"]["environment"]["LOOM_INITIAL_RECEIPT"]
            self.assertEqual(loads(receipt)["origin"]["sha256"], cfg["sha256"])
            with patch.dict(os.environ, LOOM_CLUSTER_NODES="a,b", LOOM_INITIAL_RECEIPT=receipt), \
                 patch.object(bootstrap, "BASE", root), \
                 patch.object(main,"database",lambda home:Store(home / "site")):
                bootstrap.prepare(host)
                with self.assertRaisesRegex(Refusal,"project_in_use"):
                    bootstrap.prepare(host)
                with closing(Store(host / "site")) as db:
                    self.assertEqual(db.base_site()["source_socket"],str(host / "feeds.sock"))
                    src = db.base_site()["sources"]["devops"]
                    self.assertEqual(src["revisions"][src["current"]]["origin"]["commit"], "1"*40)
                    operation, = db.pending().values()
                    self.assertEqual(operation["deployment"],catalog.DEPLOYMENT)
                    self.assertEqual(operation["status"],"queued")
                    with ZipFile(package,"a") as archive:
                        archive.writestr("revision","2")
                    sha = deliver(2)
                    revision, candidate = feeds.snapshot_candidate(host,src["upstream"],src)
                    self.assertNotEqual(revision,src["current"])
                    self.assertEqual(candidate["artifact"],sha)
                    self.assertEqual(candidate["sequence"],[2,1])
                    self.assertEqual(db.base_site()["sources"]["devops"],src)
