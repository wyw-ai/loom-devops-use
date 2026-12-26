import hashlib
import json
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from executor.jobs import drain
from host import feeds
from manager import sources
from sdk.contract import Refusal
from sdk.manifest import snapshot
from tests import test_management


class SourceUpdates(TestCase):
    def setUp(self):
        self.t=t=test_management.Trial()
        self.addCleanup(t.doCleanups)
        t.setUp()
        t.start()
        self.home=t.root/"feed"
        self.home.mkdir()
        self.s=t.site["sources"]["source"]
        t.site["source_socket"]="/run/source-test"
        self.repo="https://github.com/author/demo"
        self.dep=t.target["deployment"]
        self.s["upstream"]=dict(kind="github_release",repository=self.repo,ref="main",
            template="two",replace="version",artifact="version",inbox=str(self.home))
        t.write()
        self.item=self.deliver()
        self.bridge=patch.object(sources,"request_sync",lambda _path,key,expected:feeds.sync(t.db,self.home,key,expected))
        self.bridge.start()
        self.addCleanup(self.bridge.stop)

    def deliver(self,n=1):
        payload=f"new build #{n}".encode()
        sha=hashlib.sha256(payload).hexdigest()
        entry=dict(artifact="version",repository=self.repo,commit=str(n)*40,sequence=[n,1],
                   run_id=n,platform="linux/amd64",ref="refs/heads/main",schema=1,
                   size=len(payload),sha256=sha)
        folder=self.home/str(n)
        folder.mkdir()
        (folder/sha).write_bytes(payload)
        (folder/"receipt-1.json").write_text(json.dumps(entry))
        return entry

    def inspect(self):
        return self.t.ask("interaction.inspect",dict(self.t.target,updates=True))

    def test_stateful_main_release_checks_both_sides(self):
        from manager.plan import compatible_data
        t = self.t
        t.slot.pop("compatible")
        reviewed = self.s["revisions"]["one"]["digest"]
        t.slot["data_contract"] = dict(source="source", artifact="version", repository=self.repo,
                                       reviewed={"one": reviewed}, revision="a"*40)
        t.write()
        self.item["dependencies"] = {"data-contract": "a"*40}
        (self.home/"1"/"receipt-1.json").write_text(json.dumps(self.item))
        info = self.inspect()
        option, = t.ask("interaction.options", dict(intent="update", **t.target))["items"]
        plan = t.ask("interaction.preview", dict(ref=option["ref"], revision=info["candidate"]))
        self.assertIn("plan_ref", plan)
        t.ask("interaction.apply", dict(plan_ref=plan["plan_ref"], confirm=True))
        drain(t.db)
        self.assertEqual(self.inspect()["update_state"], "current")
        old = dict(source="source", revision="one", digest=reviewed)
        new = dict(source="source", revision="new", origin=info["candidate_origin"])
        self.assertTrue(compatible_data(t.slot, new, old))
        self.assertTrue(compatible_data(t.slot, new, new))
        self.assertFalse(compatible_data(t.slot, new, dict(old, digest="b"*64)))
        self.assertFalse(compatible_data(t.slot, dict(old, source="other"), new))
        for change in (dict(dependencies={}), dict(dependencies={"data-contract": "b"*40}),
                       dict(ref="dev"), dict(repository="other"), dict(artifact="other"),
                       dict(verified=False), dict(run_id=None)):
            bad = dict(new, origin=dict(new["origin"], **change))
            self.assertFalse(compatible_data(t.slot, new, bad))
            self.assertFalse(compatible_data(t.slot, bad, new))
        self.assertFalse(compatible_data(dict(compatible=True, data_contract={}), new, old))

    def test_import_publish_and_origin_survive_source_change(self):
        t=self.t
        self.assertNotIn(str(self.home),str(t.ask("interaction.inspect",dict(application="demo"))))
        info=self.inspect()
        self.assertEqual(info["update_state"],"available")
        self.assertEqual(self.inspect()["candidate"],info["candidate"])
        self.assertEqual(t.ask("interaction.inspect",t.target)["version"],"one")
        option,=t.ask("interaction.options",dict(intent="update",**t.target))["items"]
        self.assertEqual(option["revision"],info["candidate"])
        plan=t.ask("interaction.preview",dict(ref=option["ref"],revision=info["candidate"]))
        self.assertEqual(plan["candidate_origin"],info["candidate_origin"])
        t.ask("interaction.apply",dict(plan_ref=plan["plan_ref"],confirm=True))
        drain(t.db)
        self.assertEqual(self.inspect()["update_state"],"current")
        site=t.db.site()
        row=site["sources"]["source"]
        row["upstream"]["ref"]="stable"
        row["revisions"][info["candidate"]].pop("origin")
        t.site=site
        t.write()
        status=t.ask("interaction.inspect",t.target)
        self.assertEqual(status["origin"]["ref"],"main")
        history=t.ask("interaction.history",dict(application="demo",kind="release"))
        self.assertEqual(history["items"][0]["origin"]["sha256"],self.item["sha256"])
        self.assertEqual(self.inspect()["update_state"],"unavailable")

    def test_delivery_describes_the_transport_without_exposing_the_inbox(self):
        source = self.inspect()["update_source"]
        self.assertEqual(source["delivery"], "ci_receipt")
        self.assertEqual(source["authorization"], "ci_receipt")
        self.assertNotIn(str(self.home), str(source))
        cfg = self.s["upstream"]
        cfg["transport"] = "github_release"
        self.assertEqual(sources.describe(self.s)["delivery"], "github_release")
        del cfg["transport"], cfg["inbox"]
        self.assertEqual(sources.describe(self.s)["delivery"], "github_release")

    def test_service_build_describes_delivery_without_the_service_reference(self):
        cfg = self.s["upstream"]
        cfg["github_service"] = "private-service-binding"
        source = sources.describe(self.s)
        self.assertEqual((source["delivery"], source["build_provider"]), ("github_use", "devops"))
        self.assertEqual(source["authorization"], "github_app")
        self.assertIn("DevOps", source["hint"])
        self.assertNotIn(cfg["github_service"], str(source))
        self.assertNotIn(str(self.home), str(source))
        cfg["build_provider"] = "github_actions"
        source = sources.describe(self.s)
        self.assertEqual((source["delivery"], source["build_provider"]), ("github_use", "github_actions"))
        self.assertIn("GitHub Actions", source["hint"])
        self.assertNotIn(cfg["github_service"], str(source))

    def test_service_refusals_only_offer_administrator_paths_and_redact_unknown_errors(self):
        self.bridge.stop()
        self.s["upstream"]["github_service"] = "private-service-binding"
        self.t.write()
        with patch.object(sources.socket, "AF_UNIX", 1, create=True), patch.object(sources.socket, "socket") as factory:
            reader = factory.return_value.__enter__.return_value.makefile.return_value.__enter__.return_value
            for upstream, public in (
                    ("github_service_authorization_required", "github_service_authorization_required"),
                    ("github_login_required", "github_service_authorization_required"),
                    ("github_access_denied", "github_service_access_denied"),
                    ("github_configuration", "github_service_configuration"),
                    ("github_not_found", "github_service_source_unavailable"),
                    ("github_build_pending", "github_build_pending"),
                    ("private-service-binding", None), (["invalid"], None)):
                with self.subTest(upstream=upstream):
                    reader.readline.return_value = json.dumps(dict(ok=False, code=upstream)).encode()
                    result = self.inspect()
                    self.assertNotIn("private-service-binding", str(result))
                    self.assertEqual(result["update_state"], "unavailable")
                    self.assertFalse(result["change"])
                    self.assertEqual(result.get("code"), public)
                    if public == "github_build_pending":
                        self.assertIn("后台构建中", result["hint"])
                        self.assertIn("当前运行版本未变更", result["hint"])
                    self.assertNotIn("个人登录", result["hint"])
                    if public in ("github_service_authorization_required", "github_service_access_denied"):
                        self.assertIn("apps/github-use/REGISTER.md", result["hint"])
                        self.assertIn("CI 签收", result["hint"])
                    else:
                        self.assertNotIn("安装向导", result["hint"])

    def test_rerun_same_build_keeps_the_revision_and_rejects_old_receipts(self):
        first = self.inspect()
        record = dict(self.item, run_id=9, sequence=[2, 1])
        folder = self.home / "9"
        folder.mkdir()
        sha = record["sha256"]
        (folder/sha).write_bytes((self.home/"1"/sha).read_bytes())
        receipt = folder / "receipt-1-version.json"
        receipt.write_text(json.dumps(record))
        second = self.inspect()
        self.assertEqual(second["candidate"], first["candidate"])
        self.assertEqual(second["candidate_origin"]["run_id"], 9)
        receipt.unlink()
        self.assertEqual(self.inspect()["update_state"], "unavailable")

    def test_directory_does_not_inline_full_provenance(self):
        from manager.interaction import directory_entry, public_names
        row = dict(kind="deployment", project="demo", deployment=self.dep,
                   domains=["one","two","three"], running_replicas=2,
                   origin=self.item, routes=[{"data":"z"*9000}], units=["s"]*200)
        small = directory_entry(row)
        self.assertEqual(small,dict(kind="deployment",application="demo", deployment=self.dep,
                         domains=["one","two"],domain_count=3,running_replicas=2))
        t=self.t
        self.inspect()
        listing=t.ask("interaction.inspect",{})["items"]
        self.assertFalse(any("origin" in x or "update_source" in x for x in listing))
        self.assertEqual(t.ask("interaction.inspect",dict(application="demo"))["update_source"]["repository"],self.repo)
        op=dict(operation_id="op-release",action="publish",deployment=self.dep)
        self.assertEqual(public_names(dict(op,status="running"))["next"], "get_operation")
        self.assertEqual(public_names(dict(op,status="succeeded"))["next"], "inspect")
        self.assertNotIn("next",public_names(dict(op,status="failed")))

    def test_stale_or_corrupt_cannot_substitute(self):
        i=self.inspect()
        self.deliver(2)
        newer=self.inspect()
        self.assertNotEqual(i["candidate"],newer["candidate"])
        (self.home/"2"/"receipt-1.json").unlink()
        self.assertEqual(self.inspect()["update_state"],"unavailable")
        (self.home/"1"/self.item["sha256"]).write_bytes(b"wrong")
        self.assertFalse(self.inspect()["change"])
        self.assertEqual(self.t.db.site()["sources"]["source"]["current"],newer["candidate"])

    def test_grant_limited_to_verified_build_and_deployment(self):
        t=self.t
        t.site["grants"]["operator"]["updates_only"]={self.dep:{
            k:self.item[k] for k in ("repository","sha256","commit")}}
        t.write()
        i=self.inspect()
        t.plan("publish",revision=i["candidate"],**t.target)
        for kw in (dict(revision="two"),dict(revision=i["candidate"],bindings={})):
            plan=t.ask("preflight",dict(action="publish",input=dict(kw,**t.target)))
            self.assertEqual(plan["code"],"denied")

    def test_workspace_has_separate_immutable_copy(self):
        t=self.t
        self.s["upstream"]=dict(kind="workspace",location="device / docs / project",workspace=str(t.root/"two"))
        t.write()
        info=self.inspect()
        self.assertEqual(info["update_state"],"available")
        version=info["candidate"]
        row=t.db.site()["sources"]["source"]["revisions"][version]
        (t.root/"two"/"version").write_text("edited")
        self.assertEqual(snapshot(Path(row["path"])),row["digest"])
        self.assertNotEqual(self.inspect()["candidate"],version)

    def test_not_authorized_never_contacts_provider(self):
        with patch.object(sources,"request_sync") as hook:
            with self.assertRaises(Refusal):
                self.t.ask("interaction.inspect",dict(self.t.target,updates=True),"readonly")
            hook.assert_not_called()

    def test_undocumented_and_manual_never_report_checked_current(self):
        for mode in ("manual","unbound"):
            self.s["upstream"]={"kind":"manual"} if mode=="manual" else None
            self.t.write()
            self.assertEqual(self.inspect()["update_state"],mode)
