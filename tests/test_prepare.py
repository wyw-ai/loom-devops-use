"""Operator enrollment without a running Manager or an inherited workspace."""
from contextlib import closing
from hashlib import sha256
from http.server import ThreadingHTTPServer
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from app.worker import BindingError, invoke, resolve
from providers.oic import instance_ref
from ci import bootstrap as packages, build
from host import adoption_docker, bootstrap, catalog, inventory, lifecycle, prepare
from manager.state import Store
from sdk.contract import Refusal, compact, loads
from start import read, save


def port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1",0))
        return listener.getsockname()[1]


class PrepareHost(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        cls.base = root / "installed"
        cls.commit = "a"*40
        package = root / "manager"
        with patch.object(build,"clean_commit",return_value=cls.commit), \
             patch.dict(os.environ,GITHUB_SHA=cls.commit):
            build.main(package)
        bridge = root / "bridge"
        bridge.write_bytes(b"\x7fELF\x02\x01" + bytes(12) + b"\x3e\x00" + bytes(60))
        packages.distribution(root,"1.0.1",cls.commit,bridge,package)
        cls.archive = root / "devops-host-linux-amd64.zip"
        cls.digest = sha256(cls.archive.read_bytes()).hexdigest()
        with ZipFile(cls.archive) as z:
            z.extractall(cls.base)
        changed = patch.object(prepare,"BASE",cls.base)
        changed.start()
        cls.addClassCleanup(changed.stop)

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.grant = self.root / "manager.token"
        self.token = "n"*40
        save(self.grant,self.token)
        self.path = self.root / "request.json"
        self.out = self.root / "prepared"
        self.ref = "inst-"+"a"*30
        self.access = dict(instance_ref=self.ref, identity=f"paired:grant-1:{self.ref}",
                           actions=["inspect","history"])
        self.config = dict(mode="adopt",site=str(self.root / "state"),actor="agent",
                           port=port(),agent_grant_file=str(self.grant))
        self.request = dict(version=1, host_port=port(), archive=str(self.archive), sha256=self.digest,
                            access=self.access, target=self.config)
        save(self.path,self.request)
        env = patch.dict(os.environ, LOOM_DEVOPS_LOCAL_AGENT=self.token)
        env.start()
        self.addCleanup(env.stop)

    def legacy(self):
        with closing(Store(self.root / "state")) as db:
            save(db.path / "site.json", dict(version=1, grants=dict(agent=catalog._grant("agent")),
                 sources={},environments=dict(team=dict(slots={}))))
            db.put("project","old",dict(project="old"))
            return (db.path / "site.json").read_bytes()

    def test_installed_cli_and_new_oi_binding_work_with_manager_down(self):
        before = self.legacy()
        def cli(*args):
            result = subprocess.run([sys.executable,"-B",str(self.base/"host/prepare.py"),str(self.path),*args],
                                    cwd=self.root, capture_output=True, timeout=20)
            self.assertNotIn(self.token.encode(),result.stdout + result.stderr)
            self.assertEqual(result.returncode,0,result.stdout)
            return loads(result.stdout)
        observed = cli()
        self.assertEqual(observed["handoff"],["read_only"])
        self.assertFalse(self.out.exists())
        self.assertEqual(cli("--apply",observed["fingerprint"])["state"], "prepared")
        app = read(self.out / "oiapp.json")
        self.assertEqual(app["allowed_callers"][0]["actions"],["inspect","history"])
        with self.assertRaises(ValueError):
            resolve(app, {"instance_ref": self.ref, "access_identity": self.access["identity"]}, "docs")
        self.assertNotIn(self.token,compact(app))
        with ThreadingHTTPServer(("127.0.0.1",app["host_port"]), lifecycle.Handler) as http:
            http.journal = lifecycle.Journal(self.out / "policy.json")
            worker = Thread(target=http.serve_forever, daemon=True)
            worker.start()
            try:
                frame = dict(handler="inspect",input=dict(view="system"), call_id="inspect",
                             context=dict(instance_ref=self.ref,access_identity=self.access["identity"]))
                result = invoke(app,frame)
                self.assertEqual(result["state"],"legacy")
                self.assertEqual(result["runtime"]["health"],"unverified")
                self.assertIsNone(result["containers"])
                with self.assertRaises(ValueError):
                    invoke(app,dict(frame, handler="apply"))
            finally:
                http.shutdown()
                worker.join()
        self.assertEqual((self.root / "state/site.json").read_bytes(),before)
        with self.assertRaisesRegex(Refusal,"already_prepared"):
            prepare.execute(self.path,apply=observed["fingerprint"])

    def test_archive_pin_extracted_tree_and_authority_checked(self):
        with self.assertRaisesRegex(Refusal,"host_digest_mismatch"):
            prepare.verify_kit(self.archive,"0"*64)
        extra = self.base / "unexpected"
        extra.write_text("extra")
        try:
            with self.assertRaisesRegex(Refusal,"unexpected_host_file"):
                prepare.execute(self.path)
        finally:
            extra.unlink()
        for delta in (dict(actions=["inspect","apply"]),dict(identity="paired:grant-1:other"),
                      dict(command="ignored"),dict(instance_ref="other")):
            save(self.path,dict(self.request,access=dict(self.access,**delta)))
            with self.assertRaises(Refusal):
                prepare.execute(self.path)
        self.assertFalse(self.out.exists())

    def test_grant_drift_prevents_apply_and_missing_store_cannot_initialize(self):
        with self.assertRaisesRegex(Refusal,"identity_missing"):
            prepare.execute(self.path)
        self.assertFalse((self.root / "state").exists())
        self.legacy()
        result = prepare.execute(self.path)
        save(self.grant,"s"*40)
        with self.assertRaisesRegex(Refusal,"existing_manager_grant_required"):
            prepare.execute(self.path,apply=result["fingerprint"])
        self.assertFalse(self.out.exists())

    def test_prepared_consumer_derived_from_pinned_publication(self):
        old = self.legacy()
        pub = self.root / "publication.json"
        ref = instance_ref("ch", "host", "loom-devops", "loom-devops")
        who = f"consumer:{ref}:ops.team"
        receipt = dict(instance_id="ois_fixture", host="host", channel="ch", app="loom-devops",
                       package="loom-devops", instance_ref=ref, expected_identity=who,
                       connected=True, created=False, ready=False, registered=False, published=False,
                       next="review_install_plan")
        save(pub, receipt)
        access = dict(publication_file=str(pub), actions=["inspect", "docs"])
        save(self.path, dict(self.request, access=access))
        preview = prepare.execute(self.path)
        self.assertEqual(preview["host_actions"], ["inspect"])
        save(pub, dict(receipt, instance_id="ois_other"))
        with self.assertRaisesRegex(Refusal, "stale_plan"):
            prepare.execute(self.path, apply=preview["fingerprint"])
        save(pub, receipt)
        prepare.execute(self.path, apply=preview["fingerprint"])
        app = read(self.out / "oiapp.json")
        ctx = dict(ois_instance_id=receipt["instance_id"], access_identity=who, instance_ref=ref)
        config, row = resolve(app, ctx, "inspect")
        self.assertEqual(resolve(app, ctx, "docs"), (config, row))
        self.assertEqual(config["host_port"], self.request["host_port"])
        self.assertEqual(row["host_grant_file"], str(self.out / "host.token"))
        self.assertEqual(row["grant_file"], str(self.grant))
        self.assertNotIn(self.token, (self.out / "binding.json").read_text())
        with self.assertRaisesRegex(BindingError, "binding_mismatch"):
            resolve(app, dict(ctx, ois_instance_id="ois_other"), "inspect")
        with self.assertRaisesRegex(BindingError, "access_denied"):
            resolve(app, ctx, "apply")
        self.assertEqual((self.root / "state/site.json").read_bytes(), old)

    def test_explicit_adoption_only_plans_with_approved_existing_actor(self):
        old = self.legacy()
        self.access.update(intent="adopt_system",actions=["inspect","options","preview","apply","get_operation"])
        self.config.update(home=str(self.root/"pair"),project="primary",container="manager",
                           bindings=dict(team="a"),ports=[port(),port()],runtime_image="sha256:"+"b"*64)
        info = "id linux amd64"
        with patch.object(bootstrap,"_cli",return_value=info), \
             patch.object(inventory,"containers",return_value=[]), \
             patch.object(inventory,"health",return_value=dict(health="ok")), \
             patch.object(adoption_docker.Docker,"observe",return_value="old"), \
             patch.object(adoption_docker.Docker,"stop_old") as stop:
            save(self.path,self.request)
            with self.assertRaisesRegex(Refusal,"self_grant_required"):
                prepare.execute(self.path)
            self.config["register_self_for"] = "agent"
            save(self.path,self.request)
            view = prepare.execute(self.path)
            self.assertIn("management_window_required",view["handoff"])
            result = prepare.execute(self.path,apply=view["fingerprint"])
            self.assertFalse(result["stops_current_manager"])
            stop.assert_not_called()
        self.assertEqual((self.root/"state/site.json").read_bytes(),old)
        self.assertFalse((self.root/"pair").exists())
        control = lifecycle.policy(self.out/"policy.json")
        self.assertNotIn("preapproved",control["callers"]["operator"])
        self.assertFalse(control["target"]["allow_management_pause"])

    def test_cold_build_and_prepare_never_run_up_or_accept_custom_arguments(self):
        target = dict(mode="initialize",project="demo",empty_project=True,agent_grant_file=str(self.grant),
                      port=port(),pg_image="sha256:"+"a"*64,redis_image="sha256:"+"c"*64)
        self.access.update(intent="initialize",actions=["inspect","options","preview","apply","get_operation"])
        self.request["target"] = target
        runtime = "sha256:"+"2"*64
        calls = []
        def command(*args,**kwargs):
            calls.append(args)
            if args[0] == "info":
                return "engine linux amd64"
            if args[0] == "build":
                self.assertEqual(args[-1],str(self.base))
                Path(args[args.index("--iidfile")+1]).write_text(runtime)
                return ""
            if args[0] == "image":
                return args[-1]
            if args[0] == "compose":
                self.assertEqual(args[1],"version")
                return "2"
            self.assertEqual(args[1],"ls")
            return ""
        with patch.object(bootstrap,"_cli",command):
            save(self.path,dict(self.request,target=dict(target,command="unsafe")))
            with self.assertRaises(Refusal):
                prepare.execute(self.path)
            save(self.path,self.request)
            first = prepare.execute(self.path)
            self.assertEqual(first["state"],"build_required")
            self.assertEqual(prepare.execute(self.path,build=first["fingerprint"])["runtime_image"],runtime)
            self.assertFalse(self.out.exists())
            target["runtime_image"] = runtime
            save(self.path,self.request)
            ready = prepare.execute(self.path)
            with self.assertRaisesRegex(Refusal,"stale_plan"):
                prepare.execute(self.path,apply=first["fingerprint"])
            prepare.execute(self.path,apply=ready["fingerprint"])
        self.assertNotIn(self.token,str(calls))
        self.assertNotIn(self.token,(self.out/"policy.json").read_text())
        self.assertNotIn("up", [a for cmd in calls for a in cmd])
