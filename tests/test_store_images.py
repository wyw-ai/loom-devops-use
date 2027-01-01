"""Blank environment through store/operation/publication journals, with fake Docker."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from executor.jobs import drain
from manager import catalog, interaction, store, store_images, store_sources
from manager.state import Store
from providers import replicas, runtime
from sdk.contract import Refusal, compact


IMAGE = "sha256:" + "a" * 64
MANIFEST = "sha256:" + "b" * 64
URL = "https://github.com/example/team-catalog"


class StoreImages(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Store(Path(folder.name) / "site")
        self.addCleanup(self.db.close)
        self.grant = {key: ["*"] for key in (
            "actions", "approvals", "deployments", "environments", "projects", "sources", "data")}
        self.env = dict(slots={}, store_runtime="docker")
        self.site = dict(version=1, sources={}, grants=dict(user=self.grant),
                         environments=dict(team=self.env), network=dict(namespace="lab"))
        self.write()
        self.rows, self.networks, self.calls = {}, {}, []
        self.ports = {"8080/tcp": {}}
        self.pin, self.remote = IMAGE, False
        for obj, attr, fn in ((runtime, "docker", self.docker), (runtime, "current", self.rows.get),
                              (replicas, "_internal_probe", lambda row, slot: None)):
            stub = patch.object(obj, attr, side_effect=fn)
            stub.start()
            self.addCleanup(stub.stop)

    def write(self):
        (self.db.path / "site.json").write_text(compact(self.site), encoding="utf8")

    def source(self, image="example/notes:1", **fields):
        item = dict(id="notes", name="Notes", kind="app", category="Tools", description="Notes",
                    version="1", platforms=["linux"], source=dict(image=image, **fields))
        feed = store_sources.validate(dict(id="team", name="Team", version=1, items=[item]), URL)
        self.db.put("store_source", "team", store_sources.snapshot(feed, URL, "d"*40))

    def docker(self, *args, **_):
        self.calls.append(args)
        op = args[0]
        if op == "image":
            if "ExposedPorts" in args[-2]:
                if self.remote:
                    raise Refusal("provider_failed")
                return self.pin + " " + compact(self.ports)
            if "Config.Env" in args[-2]:
                return compact(["PG_VERSION=17.2", "REDIS_VERSION=7.4.1"])
            self.assertEqual(args[-1], IMAGE)
            return self.pin
        if op == "manifest":
            return compact([dict(Descriptor=dict(digest=MANIFEST, platform=dict(os="linux", architecture="amd64")),
                                 SchemaV2Manifest=dict(config=dict(digest=IMAGE)))])
        if op == "version":
            return "linux/amd64"
        if op == "pull":
            self.assertTrue(args[1].endswith("@" + MANIFEST))
            return ""
        if op == "network":
            if args[1] == "ls":
                name = args[args.index("--filter")+1].removeprefix("name=^").removesuffix("$")
                return name if name in self.networks else ""
            name = args[-1]
            if args[1] == "create":
                self.assertIn("--internal", args)
                self.assertNotIn(name, self.networks)
                self.networks[name] = args[args.index("--label")+1].removeprefix("loom.store=")
                return name
            self.assertEqual(args[1], "inspect")
            return "true bridge " + (self.networks[name] if "loom.store" in args[-2] else name)
        if op == "run":
            self.assertIn(IMAGE, args)
            self.assertNotIn("-p", args)
            self.assertEqual(args[args.index("--pull")+1], "never")
            name = args[args.index("--name")+1]
            self.assertNotIn(name, self.rows)
            network = args[args.index("--network")+1]
            self.assertIn(network, self.networks)
            labels = dict(args[i+1].split("=", 1) for i, flag in enumerate(args) if flag == "--label")
            mounts = []
            for i, flag in enumerate(args):
                if flag == "--mount":
                    parts = args[i+1].split(",")
                    mounts.append(dict(Type="bind", Source=parts[1].split("=", 1)[1],
                                       Destination=parts[2].split("=", 1)[1], RW="readonly" not in parts))
            cid = f"{len(self.calls):064x}"
            self.rows[name] = dict(Name="/" + name, Image=IMAGE, Id=cid, Config=dict(Labels=labels), Mounts=mounts,
                State=dict(Running=True), NetworkSettings=dict(Networks={network: {}}),
                HostConfig=dict(NetworkMode=network, PortBindings={}))
            return cid
        self.assertEqual(op, "exec")
        return ""

    def ask(self, action, **args):
        return interaction.interact(self.db, "user", action, args)

    def preview(self, item="team/notes", environment="team"):
        choice, = self.ask("options", intent="install", item=item, environment=environment)["items"]
        return self.ask("preview", ref=choice["ref"])

    def ready(self, item="team/notes", environment="team"):
        plan = self.preview(item, environment)
        self.assertEqual(plan["state"], "ready", plan)
        self.assertNotIn("_image", compact(plan))
        self.assertNotIn(str(self.db.path), compact(plan))
        return plan["plan_ref"]

    def step(self, ref):
        return self.db.get("store_plan", ref)["steps"][0]

    def finish(self, ref, status="succeeded"):
        receipt = self.ask("apply", plan_ref=ref, confirm=True)
        for _ in range(6):
            store.tick(self.db)
            drain(self.db)
            result = self.ask("get_operation", operation_id=receipt["operation_id"])
            if result["status"] not in ("running", "queued"):
                self.assertEqual(result["status"], status, result)
                return result
        self.fail(result)

    def test_blank_environment_publication_and_idempotent_replay(self):
        self.source()
        ref = self.ready()
        self.assertFalse(self.db.all("project"))
        self.assertFalse(self.db.all("store_placement"))
        self.assertEqual([c[0] for c in self.calls], ["image"])
        receipt = self.finish(ref)
        self.assertEqual(receipt["operation_id"], self.finish(ref)["operation_id"])
        self.assertEqual(self.preview()["state"], "no_change")
        row, = self.db.all("store_placement").values()
        conf = row["slot"]["units"]["server"]
        self.assertTrue(conf["internal"] and conf["restricted"])
        self.assertEqual(conf["container_port"], 8080)
        self.assertEqual(len(self.db.all("deployment")), 1)
        self.assertEqual(len(self.rows), 1)
        self.assertEqual(len(self.networks), 1)

    def test_choose_reuse_or_create_another_isolated_instance(self):
        self.source()
        option, = self.ask("options", intent="install", item="team/notes", environment="team")["items"]
        self.assertIn("placement", option["optional"])

        def preview(strategy, **params):
            changes = dict(placement=dict(notes=dict(strategy=strategy, **params)))
            return self.ask("preview", ref=option["ref"], changes=changes)

        first = preview("reuse")
        self.assertEqual((first["state"], first["code"]), ("blocked", "store_reuse_required"))
        self.assertFalse(self.calls)
        self.finish(self.ready())
        old, = self.db.all("deployment").values()
        one = preview("reuse")
        self.assertEqual(one["state"], "no_change")
        candidate, = one["steps"][0]["placement"]["candidates"]
        self.assertEqual(preview("reuse", ref="reuse-stale")["code"], "stale_option")
        plan = preview("new")
        self.assertEqual(plan["state"], "ready", plan)
        step, = plan["steps"]
        self.assertNotEqual(step["deployment"], old["deployment"])
        self.assertNotIn("_image", compact(plan))
        self.assertNotIn(str(self.db.path), compact(plan))
        operation = self.finish(plan["plan_ref"])
        self.assertEqual(self.finish(plan["plan_ref"])["operation_id"], operation["operation_id"])
        self.assertEqual(len(self.rows), 2)
        self.assertEqual(len(self.networks), 2)
        self.assertEqual(self.db.get("deployment", old["deployment"]), old)
        ambiguous = preview("reuse")
        self.assertEqual(ambiguous["code"], "select_existing_service")
        self.assertEqual(len(ambiguous["steps"][0]["placement"]["candidates"]), 2)
        selected = preview("reuse", ref=candidate["ref"])
        self.assertEqual(selected["state"], "no_change")
        self.assertEqual(selected["steps"][0]["deployment"], old["deployment"])

    def test_remote_image_pins_manifest_then_checks_config(self):
        self.remote = True
        self.source(port=8080)
        ref = self.ready()
        self.assertFalse(any(c[0] == "pull" for c in self.calls))
        self.finish(ref)
        self.assertEqual([c for c in self.calls if c[0] == "pull"], [("pull", "example/notes@" + MANIFEST)])

    def test_another_environment_reuses_the_recipe_not_the_instance(self):
        self.source()
        self.site["environments"]["qa"] = dict(slots={}, store_runtime="docker")
        self.write()
        self.finish(self.ready())
        self.finish(self.ready(environment="qa"))
        placements = list(self.db.all("store_placement").values())
        self.assertEqual({p["environment"] for p in placements}, {"team", "qa"})
        self.assertEqual(len({p["source"] for p in placements}), 1)
        self.assertEqual(len({p["name"] for p in placements}), 2)
        self.assertEqual(len(self.networks), 2)
        self.assertEqual(len(self.rows), 2)
        self.assertEqual(self.preview(environment="qa")["state"], "no_change")

    def test_third_party_data_image_retains_catalog_identity(self):
        self.source("postgres@" + MANIFEST)
        self.finish(self.ready())
        row, = self.db.all("store_placement").values()
        self.assertEqual(row["slot"]["data_service"], "postgres")
        self.assertEqual(row["record"]["store_key"], "team/notes")
        self.assertIsNone(catalog.official_id(row["record"]))
        self.assertEqual(self.preview()["state"], "no_change")
        self.assertEqual(self.preview("loom/postgres")["state"], "ready")

    def test_other_environment_trial_slot_does_not_block_or_supply_storage(self):
        self.site["sources"]["trial"] = dict(project="trial-db", official="postgres", current="v1",
                                               revisions=dict(v1={}))
        self.site["environments"]["other"] = dict(slots=dict(
            test=dict(project="trial-db", units={}, data=dict(db="must-not-reuse"))))
        self.write()
        ref = self.ready("loom/postgres")
        step = self.step(ref)
        self.assertEqual(step["application"], "postgres")
        self.assertNotEqual(step["source"], "trial")
        self.finish(ref)
        placement, = self.db.all("store_placement").values()
        self.assertNotIn("must-not-reuse", compact(placement))
        self.assertEqual(self.preview("loom/postgres")["state"], "no_change")

    def test_blank_third_party_suite_then_complete_reuse(self):
        sample = dict(kind="app", category="Tools", description="Suite", version="1", platforms=["linux"])
        items = [dict(sample, name=key, id=key, source=dict(image=image)) for key, image in (
            ("data", "postgres:17-alpine"), ("events", "redis:7.4-alpine"), ("api", "example/notes:1"))]
        items.append(dict(sample, kind="suite", id="stack", name="Stack", members=[i["id"] for i in items]))
        feed = store_sources.validate(dict(id="team", name="Team", version=1, items=items), URL)
        self.db.put("store_source", "team", store_sources.snapshot(feed, URL, "d"*40))
        result = self.finish(self.ready("team/stack"))
        self.assertEqual([s["state"] for s in result["steps"]], ["succeeded"] * 3)
        self.assertEqual(len(self.networks), 3)
        self.assertEqual(len(self.db.all("store_installation")), 4)
        self.assertEqual(self.preview("team/stack")["state"], "no_change")

    def test_separate_storage_and_networks_for_data_services(self):
        for item in ("loom/postgres", "loom/redis"):
            ref = self.ready(item)
            step = self.step(ref)
            store_images.prepare(self.db, "user", "team", step)
            _, local = store_images._paths(self.db, step)
            secret = (local / "auth").read_bytes()
            marker = local / "data" / "marker"
            marker.write_bytes(b"kept")
            receipt = self.finish(ref)
            self.assertEqual((local / "auth").read_bytes(), secret)
            self.assertEqual(marker.read_bytes(), b"kept")
            self.assertNotIn(secret.decode().strip(), compact(receipt))
            self.assertEqual(self.preview(item)["state"], "no_change")
        self.assertEqual(len(self.networks), 2)
        self.assertEqual(len(self.rows), 2)
        self.assertEqual(len({r["Mounts"][0]["Source"] for r in self.rows.values()}), 2)

    def test_preview_authorization_and_apply_time_revocation(self):
        self.source()
        self.grant["sources"] = []
        self.write()
        self.assertEqual(self.preview()["code"], "denied")
        self.assertFalse(self.calls)
        self.grant["sources"] = ["*"]
        self.write()
        ref = self.ready()
        self.grant["approvals"] = ["save_project"]
        self.write()
        result = self.finish(ref, "failed")
        self.assertEqual(result["code"], "approval_required")
        self.assertFalse(self.networks)
        self.assertFalse(self.db.all("store_placement"))

    def test_changed_pin_or_location_rejects_before_first_write(self):
        self.source()
        step = self.step(self.ready())
        self.site["network"]["namespace"] = "another"
        self.write()
        with self.assertRaisesRegex(Refusal, "stale_plan"):
            store_images.prepare(self.db, "user", "team", step)
        self.site["network"]["namespace"] = "lab"
        self.write()
        self.pin = MANIFEST
        with self.assertRaisesRegex(Refusal, "image_changed"):
            store_images.prepare(self.db, "user", "team", step)
        self.assertFalse(self.networks)
        self.assertFalse(self.rows)

    def test_foreign_network_rejected_no_enrollment(self):
        self.source()
        ref = self.ready()
        self.networks[self.step(ref)["_image"]["network"]] = "other-owner"
        self.assertEqual(self.finish(ref, "failed")["code"], "store_image_conflict")
        self.assertFalse(self.rows)
        self.assertFalse(self.db.all("store_placement"))
        self.assertFalse(self.db.all("project"))

    def test_slot_and_project_claimed_after_preview(self):
        self.source()
        step = self.step(self.ready())
        self.env["slots"][step["slot"]] = dict(project="something_else")
        self.write()
        with self.assertRaisesRegex(Refusal, "store_image_conflict"):
            store_images.prepare(self.db, "user", "team", step)
        self.env["slots"].clear()
        self.write()
        self.db.put("project", "notes", dict(project="notes", source="other"))
        with self.assertRaisesRegex(Refusal, "project_conflict"):
            store_images.prepare(self.db, "user", "team", step)
        self.assertFalse(self.networks)

    def test_recheck_digest_after_prepare_does_not_replace_the_file(self):
        self.source()
        ref = self.ready()
        step = self.step(ref)
        store_images.prepare(self.db, "user", "team", step)
        path = store_images._paths(self.db, step)[0] / "deploy" / "deployment.yaml"
        path.write_text("changed", encoding="utf8")
        self.assertEqual(self.finish(ref, "failed")["code"], "source_changed")
        self.assertEqual(path.read_text(), "changed")
        self.assertFalse(self.db.all("project"))
        self.assertFalse(self.db.all("store_placement"))

    def test_real_image_and_port_requirements(self):
        self.source(image="example/notes:latest")
        self.assertEqual(self.preview()["code"], "store_image_pin_required")
        self.source()
        self.ports["8443/tcp"] = {}
        self.assertEqual(self.preview()["code"], "store_image_port_required")
        self.source(port=8443)
        self.ready()
        del self.env["store_runtime"]
        self.write()
        self.assertEqual(self.preview()["code"], "store_image_host_required")
