"""Exercise the host provider at its process boundary, without a Docker daemon."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from providers import live_inventory as inv, managed_compose as mc, runtime as rt
from sdk.contract import Refusal, compact, digest, loads


class ManagedCompose(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.directory = self.root / "stack"
        self.directory.mkdir()
        self.source = self.directory / "live.yaml"
        self.source.write_text("services: {}")
        self.env = self.directory / ".env"
        self.env.write_text("TOKEN=private-value")
        self.state = self.root / "state" / "dep-x"
        self.original, self.candidate = ["sha256:" + digest(x) for x in ("old", "new")]
        self.images = {self.original, self.candidate}
        self.project, self.name = "original-project", "app"
        self.files = [str(self.source)]
        self.services = {"app": {}, "unrelated": {}}
        self.row = dict(id=digest("original"), name="/original-app", image=self.original,
                        running=True, mode="stack_default", networks={"stack_default": {"NetworkID": "n"}},
                        mounts=[dict(Destination="/data", Type="volume", Name="stack_data", RW=True)],
                        ports={"80/tcp": [{"HostPort": "9000"}]}, project=self.project,
                        service=self.name, hash=digest("base"), health="healthy")
        self.changes = []
        self.fail = self.duplicate = False
        mock = patch.object(rt, "command", side_effect=self.command)
        mock.start()
        self.addCleanup(mock.stop)
        proof = inv.capture_container(self.project, self.name)
        self.observation = dict(project=self.project, identity=proof["identity"], files=[])
        self.conf = self.capture()
        self.slot = dict(project="logical", units={"app": dict(provider="docker", managed_compose=self.conf)})
        self.env_config = dict(slots={"target": self.slot})
        self.site = dict(environments={"production": self.env_config})
        self.dep = dict(project="logical", name="target", environment="production", deployment="dep-x")

    def capture(self, **kwargs):
        return mc.capture(self.observation, self.name, self.original, state_dir=self.state, **kwargs)

    def release(self, image):
        doc = dict(units={"app": dict(provider="docker", artifact="server")},
                   artifacts={"server": {"kind": "image"}})
        return dict(project="logical", artifacts={"server": image},
                    spec=dict(sequence=["app"], document=doc))

    def action(self, image, intent="apply", key="op:app"):
        release = self.release(image)
        slot = rt.config_for(self.env_config, "target", release)
        rt.action(self.site, slot, self.dep, release, self.name, intent, key)

    def observe(self, image):
        fact = inv.observe(self.site, self.dep, self.release(image))["units"]["app"]
        self.assertNotIn(str(self.root), compact(fact))
        self.assertNotIn("private-value", compact(fact))
        self.assertNotIn(self.row["id"], compact(fact))
        return fact

    def command(self, argv, *args, **kwargs):
        self.assertEqual(argv[0], "docker")
        command = argv[1]
        if command == "ps":
            self.assertIn("label=com.docker.compose.project=" + self.project, argv)
            self.assertIn("label=com.docker.compose.service=app", argv)
            return self.row["id"] + ("\n" + digest("foreign") if self.duplicate else "")
        if command == "inspect":
            self.assertEqual(argv[-1], self.row["id"])
            self.assertNotIn(".Config.Env", argv[-2])
            if "config_files" in argv[-2]:
                return compact([str(self.directory), ",".join(self.files), ""])
            return compact(list(self.row.values()))
        if command == "image":
            if argv[-1] not in self.images:
                raise Refusal("provider_failed")
            return argv[-1]
        if command in ("restart", "stop", "start", "rm"):
            self.assertEqual(argv, ["docker", command, self.row["id"]])
            self.changes.append(command)
            self.row.update(running=command in ("restart", "start"))
            return self.row["id"]
        self.assertEqual(command, "compose")
        if argv[2:] == ["version"]:
            return "v2"
        self.assertEqual(argv[2:10], ["--project-directory", str(self.directory), "-p", self.project,
                                     "--env-file", str(self.env), "-f", str(self.source)])
        files = [argv[i + 1] for i, option in enumerate(argv) if option == "-f"]
        fingerprint = digest("base")
        if len(files) > 1:
            recipe = loads(Path(files[-1]).read_bytes())
            image = recipe["services"]["app"]["image"]
            self.assertEqual(recipe, {"services": {"app": {"image": image}}})
            fingerprint = digest(image)
        if argv[-3:] == ["config", "--hash", "app"]:
            return "app " + fingerprint
        if argv[-3:] == ["config", "--format", "json"]:
            return compact(dict(services=self.services))
        self.assertEqual(argv[12:], ["up", "-d", "--no-deps", "--no-build", "--pull", "never",
                                     "--wait", "--wait-timeout", "90", "app"])
        self.assertEqual(len(files), 2)
        self.files = files
        self.changes.append(image)
        self.row.update(id=digest(len(self.changes)), image=image, hash=fingerprint, running=True,
                        health="unhealthy" if self.fail else "healthy")
        if self.fail:
            raise Refusal("provider_failed")
        return ""

    def test_repeatable_proof_and_read_only_inventory(self):
        self.assertEqual(self.capture(), self.conf)
        fact = self.observe(self.original)
        self.assertEqual(fact["identity"], self.observation["identity"])
        self.assertTrue(fact["rollback_verified"])
        self.action(self.original, "probe")
        self.assertFalse(self.state.exists())
        self.assertFalse(self.changes)
        self.assertNotIn("private-value", compact(self.conf))
        self.images.clear()
        self.assertFalse(self.observe(self.original)["rollback_verified"])

    def test_update_restart_stop_start_and_rollback_keep_the_same_project(self):
        self.action(self.candidate)
        self.assertEqual(self.observe(self.candidate)["state"], "match")
        instance = self.row["id"]
        self.action(self.candidate, "restart")
        self.action(self.candidate, "stop")
        self.action(self.candidate, "start")
        self.assertEqual(self.row["id"], instance)
        self.action(self.original)
        self.assertTrue(self.observe(self.original)["rollback_verified"])
        self.assertEqual(self.changes, [self.candidate, "restart", "stop", "start", self.original])
        self.assertEqual(self.source.read_text(), "services: {}")
        self.assertEqual(self.env.read_text(), "TOKEN=private-value")

    def test_failed_up_allows_only_original_operation_to_restore_and_probe(self):
        self.fail = True
        with self.assertRaisesRegex(Refusal, "provider_failed"):
            self.action(self.candidate)
        self.fail = False
        self.assertNotEqual(self.observe(self.candidate)["state"], "match")
        for key in ("op:app", "other:recovery:app"):
            with self.assertRaisesRegex(Refusal, "pending_rollout"):
                self.action(self.original, key=key)
        with patch.dict(self.row, id=digest("foreign")):
            with self.assertRaisesRegex(Refusal, "identity_changed"):
                self.action(self.original, key="op:recovery:app")
        with self.assertRaisesRegex(Refusal, "pending_rollout"):
            self.action(self.candidate, key="op:recovery:app")
        self.action(self.original, key="op:recovery:app")
        self.action(self.original, "probe")
        self.assertEqual(self.changes, [self.candidate, self.original])
        self.assertEqual(self.observe(self.original)["state"], "match")

    def test_recovery_can_replace_an_unhealthy_target_with_incomplete_network_attachments(self):
        self.fail = True
        with self.assertRaisesRegex(Refusal, "provider_failed"):
            self.action(self.candidate)
        self.fail = False
        previous = self.row["networks"]
        self.row.update(networks={}, running=False)
        execute = self.command

        def restoring(argv, *args, **kwargs):
            result = execute(argv, *args, **kwargs)
            if "up" in argv:
                self.row.update(networks=previous)
            return result

        with patch.object(rt, "command", side_effect=restoring):
            self.action(self.original, key="op:recovery:app")
        self.assertEqual(self.observe(self.original)["state"], "match")

    def test_a_successful_update_never_reuses_the_old_identity_or_accepts_a_clone(self):
        self.action(self.candidate)
        self.action(self.candidate, "probe")
        with patch.dict(self.row, id=digest("clone")):
            with self.assertRaisesRegex(Refusal, "identity_changed"):
                self.action(self.original)
        with patch.dict(self.row["networks"]["stack_default"], Aliases=["new-alias"]):
            with self.assertRaisesRegex(Refusal, "identity_changed"):
                self.action(self.candidate, "restart")
        self.assertEqual(self.changes, [self.candidate])

    def test_drift_and_duplicates_refused_before_any_mutation(self):
        for diff in (dict(id=digest("replacement")), dict(hash=digest("changed")), dict(mounts=[]),
                     dict(image=self.candidate), dict(networks={}), dict(ports={})):
            with self.subTest(change=diff), patch.dict(self.row, diff):
                self.assertEqual(self.observe(self.original)["state"], "drift")
                with self.assertRaises(Refusal):
                    self.action(self.candidate)
        self.duplicate = True
        with self.assertRaisesRegex(Refusal, "ambiguous_instance"):
            self.action(self.original, "restart")
        self.assertFalse(self.changes)

    def test_original_or_derived_files_changed(self):
        for path in (self.env, self.source):
            before = path.read_bytes()
            path.write_text("changed")
            with self.assertRaisesRegex(Refusal, "source_changed"):
                self.action(self.candidate)
            path.write_bytes(before)
        self.action(self.candidate)
        Path(self.files[-1]).write_text("{}")
        with self.assertRaisesRegex(Refusal, "source_changed"):
            self.action(self.original)
        self.assertEqual(self.changes, [self.candidate])

    def test_require_readiness_and_recoverable_topology(self):
        with patch.dict(self.row, health=None):
            with self.assertRaisesRegex(Refusal, "health_unverified"):
                self.capture()
            url = "http://127.0.0.1:9000/health"
            with patch.object(rt, "probe") as probe:
                self.capture(url=url)
                probe.assert_called_once_with(url, 90)
            with self.assertRaisesRegex(Refusal, "invalid_probe"):
                self.capture(url="http://external.invalid:9000/")
        with patch.dict(self.row, hash=digest("foreign-recipe")):
            with self.assertRaisesRegex(Refusal, "identity_changed"):
                self.capture()
        with patch.dict(self.services["app"], scale=2):
            with self.assertRaisesRegex(Refusal, "topology_changed"):
                self.capture()
        self.assertFalse(self.changes)

    def test_shared_service_namespaces_prevent_capture_and_update(self):
        for field in ("network_mode", "pid", "ipc", "uts"):
            for consumer, owner in (("unrelated", "app"), ("app", "unrelated")):
                with self.subTest(field=field, consumer=consumer), \
                        patch.dict(self.services[consumer], {field: "service:" + owner}):
                    with self.assertRaisesRegex(Refusal, "topology_changed"):
                        self.capture()
                    with self.assertRaisesRegex(Refusal, "topology_changed"):
                        self.action(self.candidate)
                    self.assertFalse(self.state.exists())
                    self.assertFalse(self.changes)

    def test_other_services_can_share_namespaces(self):
        self.services["app-worker"] = {}
        self.services["unrelated"] = {k: "service:app-worker" for k in ("network_mode", "pid", "ipc", "uts")}
        self.assertEqual(self.capture(), self.conf)
        self.action(self.candidate)
        self.assertEqual(self.changes, [self.candidate])

    def test_incompatible_slot_and_missing_images_refused(self):
        with patch.dict(self.slot["units"]["app"], observation=self.observation):
            with self.assertRaisesRegex(Refusal, "topology_changed"):
                self.action(self.candidate)
        for image in (self.original, self.candidate):
            self.images.remove(image)
            with self.assertRaises(Refusal):
                self.action(self.candidate)
            self.images.add(image)
        self.assertFalse(self.changes)
