"""Real PostgreSQL and gateway files. No GitHub account, Docker or internet needed."""
import unittest
from contextlib import closing
from unittest.mock import patch

from executor.jobs import drain
from manager import intake
from manager.api import call
from sdk.contract import Refusal, compact
from tests import test_ingress_integration as integration


class Intake(unittest.TestCase):
    def setUp(self):
        t = self.fixture = integration.IngressIntegration()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.db = t.db
        self.site = t.trial.site
        self.site["network"]["namespace"] = "team"
        self.grant = self.site["grants"]["operator"]
        self.grant.update(github_hosts=["team"], manage_environments=True)
        self.site["github"] = dict(team=dict(
            domains=["*-b.example.com"], static_image="nginx:1.28-alpine",
            slots=[dict(network="team-1"),
                   dict(network="team-2")]))
        t.trial.write()
        self.item = dict(repository="https://github.com/test/My.Site.git", environment="team",
                         domain="git-demo-b.example.com")
        self.env = dict(environment="staging", base="team", capacity=1, paused=False,
                        expected_revision=0, purpose="验证")
        self.commit = "1" * 40

        def github(repo, path, *, build_provider, branch, provenance, actor, **options):
            self.assertFalse(self.db.in_transaction)
            path.mkdir()
            body = self.commit
            if build_provider == "github_actions":
                provenance.update(private=True, run_id="42", sha256="a" * 64)
                body += options["artifact"]
            (path / "index.html").write_text(body)
            return self.commit

        self.fetch = t.mock("providers.github.fetch", side_effect=github)
        self.build = t.mock("providers.runtime.build", return_value={"web": "sha256:" + "a" * 64})
        self.run = t.mock("providers.replicas.action")
        t.mock("providers.replicas.verify")

    def preview(self, **changes):
        return intake.preview(self.db, "operator", dict(self.item, **changes))

    def submit(self, preview):
        return intake.publish(self.db, "operator", dict(plan_ref=preview["plan_ref"]))

    def execute(self, preview):
        op = self.submit(preview)
        self.assertEqual(op["status"], "queued")
        drain(self.db)
        final = self.fixture.ask("get_operation", dict(operation_id=op["operation_id"]))
        self.assertEqual(final["status"], "succeeded", final.get("code"))
        return final

    def catalog(self):
        return self.fixture.ask("discover", dict(include_choices=True))["choices"]["onboarding"]

    def monorepo(self):
        self.site["github"]["team"]["allow_dockerfile"] = True
        self.fixture.trial.write()
        shop = {"unit": "ui", "service": "front", "endpoint": "page", "protocol": "http", "inputs": []}

        def checkout(repo, path, **kwargs):
            path.mkdir()
            (path / "commit.txt").write_text(self.commit)
            (path / "Dockerfile").write_text("FROM scratch\nEXPOSE 8080\n")
            services = {}
            jobs = {"unit": "ui", "service": "jobs", "endpoint": "worker", "protocol": "http", "inputs": []}
            for name, options in (("shop", shop), ("jobs", jobs)):
                folder = path / "deploy" / name
                folder.mkdir(parents=True)
                service, unit = options["service"], options["unit"]
                services[service] = {"build": ".", "expose": [8080]}
                endpoint = {"unit": unit, "port": 8080, "protocol": options["protocol"]}
                if endpoint["protocol"] == "http":
                    endpoint["health"] = "/ready"
                doc = {
                    "version": 2, "project": name, "inputs": options["inputs"],
                    "units": {unit: {"compose": {"file": "compose.yaml", "service": service}}},
                    "endpoints": {options["endpoint"]: endpoint},
                }
                (folder / "deployment.yaml").write_text(compact(doc))
            (path / "compose.yaml").write_text(compact({"services": services}))
            return self.commit

        self.fetch.side_effect = checkout
        self.build.side_effect = lambda site, release: {
            name: "sha256:" + "a" * 64 for name in release["spec"]["document"]["artifacts"]}
        return shop

    def test_same_archive_has_independent_release_histories(self):
        self.monorepo()
        args = {"repository": self.item["repository"], "environment": "team"}
        shop = intake.preview(self.db, "operator", dict(args, project="shop"))
        first = self.execute(shop)
        jobs = intake.preview(self.db, "operator", dict(args, project="jobs"))
        self.execute(jobs)
        projects = intake._catalog(self.db)["projects"]
        a = projects["shop"]["revisions"][self.commit]
        b = projects["jobs"]["revisions"][self.commit]
        self.assertEqual(a["digest"], b["digest"])
        self.assertEqual(a["discovery"]["services"], ["front"])
        self.assertEqual(b["discovery"]["services"], ["jobs"])
        original = self.db.get("deployment", jobs["deployment"])
        self.commit = "2" * 40
        self.execute(intake.preview(self.db, "operator", dict(args, project="shop")))
        self.fixture.change("rollback", deployment=shop["deployment"], release_id=first["release_id"])
        self.assertEqual(self.db.get("deployment", shop["deployment"])["version"], shop["revision"])
        self.assertEqual(original, self.db.get("deployment", jobs["deployment"]))
        self.assertEqual(projects["jobs"], intake._catalog(self.db)["projects"]["jobs"])

    def test_moving_ref_cannot_reassign_live_slots(self):
        shop = self.monorepo()
        intake.configure(self.db, "operator", self.env)
        args = {"repository": self.item["repository"], "project": "shop", "environment": "team"}
        first = intake.preview(self.db, "operator", args)
        self.execute(first)
        self.execute(intake.preview(self.db, "operator", {"project": "shop", "environment": "staging"}))
        before = self.db.site()
        ask = self.fixture.ask
        self.commit = "2" * 40
        for field, changed in (("unit", "ui2"), ("endpoint", "changed"),
                               ("service", "replaced"), ("protocol", "tcp")):
            with self.subTest(field=field), patch.dict(shop, {field: changed}):
                with self.assertRaisesRegex(Refusal, "topology_change_requires_handoff"):
                    intake.preview(self.db, "operator", args)
                edit, = ask("options", {"intent": "app_edit", "application": "shop"})["items"]
                result = ask("preview", {"ref": edit["ref"], "changes": {"branch": "new"}})
                self.assertEqual(result["code"], "topology_change_requires_handoff")
                refreshed = ask("inspect", {"deployment": first["deployment"], "updates": True})
                self.assertEqual(refreshed["update_state"], "unavailable")
                self.assertEqual(self.db.site(), before)

    def test_promotion_uses_the_selected_revisions_inputs(self):
        shop = self.monorepo()
        intake.configure(self.db, "operator", self.env)
        first = intake.preview(self.db, "operator", {
            "repository": self.item["repository"], "project": "shop", "environment": "team"})
        op = self.execute(first)
        self.commit = "2" * 40
        shop["inputs"] = ["service_identity"]
        refreshed = self.fixture.ask("inspect", {"deployment": first["deployment"], "updates": True})
        self.assertEqual(refreshed["candidate"], self.commit)
        launch = {"project": "shop", "environment": "staging"}
        with self.assertRaisesRegex(Refusal, "deployment_inputs_required"):
            intake.preview(self.db, "operator", launch)
        old = intake.preview(self.db, "operator", dict(launch, release_id=op["release_id"]))
        self.assertEqual(old["discovery"], first["discovery"])
        self.execute(old)
        self.assertEqual(intake._catalog(self.db)["projects"]["shop"]["revision"], self.commit)

    def test_same_commit_separate_applications_and_no_manifest_overwrite(self):
        ask = self.fixture.ask
        self.site["github"]["team"]["allow_dockerfile"] = True
        self.fixture.trial.write()

        def checkout(repo, path, **kwargs):
            path.mkdir()
            (path / "compose.yaml").write_text(
                "services:\n  front:\n    build: .\n    ports: ['21080:8080']\n"
                "  jobs:\n    build: .\n    expose: [8080]\n")
            (path / "Dockerfile").write_text("FROM scratch\nEXPOSE 8080\n")
            (path / "deployment.yaml").write_text(
                "version: 2\nproject: shop\nunits:\n  ui:\n    compose: {file: compose.yaml, service: front}\n"
                "endpoints:\n  page: {unit: ui, protocol: http, port: 8080, health: /ready}\n")
            return self.commit
        self.fetch.side_effect = checkout

        def preview(**extra):
            option, = ask("options", dict(intent="github_register"))["items"]
            return ask("preview", dict(ref=option["ref"], changes=dict(repository=self.item["repository"], **extra)))
        blocked = preview()
        self.assertEqual(blocked["code"], "application_selection_required", blocked)
        self.assertEqual([r["application"] for r in blocked["candidates"]], ["jobs", "shop"])
        self.assertNotIn("plan_ref", blocked)
        self.assertFalse(self.catalog()["projects"])
        for project in ("shop", "jobs"):
            result = preview(application=project)
            self.assertEqual(result["state"], "ready", result)
            self.assertEqual(result["discovery"]["inferred"], project == "jobs")
            self.assertEqual(result["port"], 8080)
            ask("apply", dict(plan_ref=result["plan_ref"], confirm=True))
        self.assertEqual(len(self.catalog()["projects"]), 2)
        self.assertFalse(self.db.all("release"))
        for project in ("shop", "jobs"):
            plan = intake.preview(self.db, "operator", dict(project=project, environment="team"))
            self.assertIn("plan_ref", plan)
        self.assertEqual(self.db.get("project","shop")["manifest"], "deployment.yaml")
        self.assertEqual(self.db.get("project","jobs")["manifest"], "deploy/jobs/deployment.yaml")

    def test_new_repository_hint_only_when_authorized(self):
        query = dict(intent="register", application="missing")
        answer = self.fixture.ask("options", query)
        self.assertIn("github_register", answer["hint"])
        self.grant["github_hosts"] = []
        self.fixture.trial.write()
        answer = self.fixture.ask("options", query)
        self.assertNotIn("github_register", answer["hint"])
        for intent in ("github_register", "connect"):
            result = self.fixture.ask("options", dict(intent=intent))
            self.assertEqual((result["items"], result["next"]), ([], "stop"))
            self.assertIn("GitHub", result["hint"])
        self.fetch.assert_not_called()

    def test_agent_uses_only_the_url_and_refreshes_the_saved_repository(self):
        agent = self.site["grants"]["agent"] = dict(
            actions="discover status preflight get_operation publish save_project build deploy check_updates read_github_app".split(),
            approvals=["save_project", "publish", "read_github_app"],
            environments=["team"], github_hosts=["team"])
        self.fixture.trial.write()
        fetch = self.fetch.side_effect

        def read(repo, path, **options):
            if options["scope"] is None:
                raise Refusal("github_app_required")
            options["provenance"].update(authorization="github_app", private=True, installation_id=321)
            return fetch(repo, path, **options)

        self.fetch.side_effect = read
        ask = self.fixture.ask
        personal = "https://github.com/Alice/Site"
        register, = ask("interaction.options", dict(intent="github_register"), actor="agent")["items"]
        plan = ask("interaction.preview", dict(ref=register["ref"], changes=dict(repository=personal)), actor="agent")
        self.assertEqual(plan["candidate_origin"]["authorization"], "github_app")
        saved = ask("interaction.apply", dict(plan_ref=plan["plan_ref"], confirm=True), actor="agent")
        self.assertFalse(saved["deployed"])
        repository = "https://github.com/Example/Private"
        connect, = ask("interaction.options", dict(intent="connect"), actor="agent")["items"]
        self.assertEqual(connect["required"], ["repository"])
        draft = ask("interaction.preview", dict(ref=connect["ref"], repository=repository), actor="agent")
        self.assertEqual(draft["candidate_origin"]["authorization"], "github_app")
        ask("interaction.apply", dict(plan_ref=draft["plan_ref"], confirm=True), actor="agent")
        drain(self.db)
        self.commit = "2" * 40
        check = dict(deployment=draft["deployment"], updates=True)
        update = ask("interaction.inspect", check, actor="agent")
        self.assertEqual(update["update_state"], "available")
        self.assertEqual(update["candidate_origin"]["commit"], self.commit)
        self.assertEqual(update["update_source"]["authorization"], "github_app")
        self.assertIn("自动匹配", update["update_source"]["hint"])
        self.assertNotIn("installation_id", compact([plan, draft, update]))
        self.assertEqual([(call.args[0], call.kwargs["actor"]) for call in self.fetch.call_args_list],
                         [(personal, "agent"), (repository, "agent"), (repository, "agent")])
        agent["approvals"].remove("read_github_app")
        self.fixture.trial.write()
        denied = ask("interaction.inspect", check, actor="agent")
        self.assertEqual((denied["update_state"], denied["code"]), ("unavailable", "github_app_required"))
        self.assertIsNone(self.fetch.call_args.kwargs["scope"])

    def test_agent_gets_actionable_github_failures_without_retry_or_a_plan(self):
        running = self.preview()
        self.execute(running)
        ask = self.fixture.ask
        register, = ask("interaction.options", dict(intent="github_register"))["items"]
        connect, = ask("interaction.options", dict(intent="connect"))["items"]
        self.assertEqual(register["required"], ["repository"])
        repo = dict(repository="https://github.com/Example/Private")
        check = dict(deployment=running["deployment"], updates=True)
        before = self.db.all("github_preview")
        for code, hint in (
                ("github_app_required", "仓库也可能不存在"),
                ("github_app_scope", "加入该仓库"),
                ("github_authorization_pending", "组织所有者批准"),
                ("github_app_disconnected", "重新连接"),
                ("github_access_denied", "不要切换身份重试"),
                ("github_unavailable", "稍后用原参数重试")):
            with self.subTest(code=code):
                self.fetch.reset_mock()
                self.fetch.side_effect = Refusal(code, installation_id="hidden")
                for args in (dict(ref=register["ref"], changes=repo), dict(ref=connect["ref"], **repo)):
                    blocked = ask("interaction.preview", args)
                    self.assertEqual((blocked["state"], blocked["code"]), ("blocked", code))
                    self.assertIn(hint, blocked["hint"])
                    self.assertNotIn("plan_ref", blocked)
                    self.assertNotIn("hidden", compact(blocked))
                update = ask("interaction.inspect", check)
                self.assertEqual((update["update_state"], update["change"]), ("unavailable", False))
                self.assertEqual(update["code"], code)
                self.assertIn(hint, update["hint"])
                self.assertIn("已登记的快照", update["hint"])
                self.assertEqual(self.fetch.call_count, 3)
        self.assertEqual(self.db.all("github_preview"), before)

    def test_console_and_agent_return_identical_blocked_dependency_choices(self):
        ask = self.fixture.ask
        choice, = ask("options", dict(intent="connect", environment="team"))["items"]
        args = dict(repository=self.item["repository"], bindings={"db": {"strategy": "reuse"}})
        error = Refusal("reuse_unavailable", dependency="db",
                        dependency_choices=[dict(dependency="db", candidates=[], options=["auto", "new"])])
        with patch.object(intake, "preview", side_effect=error):
            direct = intake.call(self.db, "operator", "preview_github", dict(args, environment="team"))
            agent = ask("preview", dict(args, ref=choice["ref"]))
        self.assertEqual(direct["state"], "blocked")
        self.assertEqual(direct["dependency_choices"], error.details["dependency_choices"])
        self.assertEqual(direct, agent)

    def test_public_onboarding_uses_common_preview_and_apply(self):
        ask = self.fixture.ask
        options = ask("options", dict(intent="connect", environment="team"))
        item, = options["items"]
        self.assertEqual(item["required"], ["repository"])
        self.assertIn("domain", item["optional"])
        args = dict(ref=item["ref"], repository=self.item["repository"], domain=self.item["domain"])
        draft = ask("preview", args)
        self.assertEqual(draft["application"], "my-site")
        self.assertEqual(draft["next"], "apply")
        self.assertFalse(self.db.get("project", "my-site", False))
        submit = dict(plan_ref=draft["plan_ref"], confirm=True)
        op = ask("apply", submit)
        drain(self.db)
        final = ask("apply", submit)
        self.assertEqual(op["operation_id"], final["operation_id"])
        self.assertEqual(final["status"], "succeeded")
        self.fetch.assert_called_once()
        source = ask("inspect", dict(application="my-site"))["update_source"]
        self.assertEqual(source["authorization"], "personal_or_public")
        with self.assertRaises(Refusal):
            ask("preview", args)

    def test_actions_registration_and_refresh_follow_caller_and_pin_origin(self):
        ask = self.fixture.ask
        config = dict(build_provider="github_actions", branch="release/site",
                      workflow="build.yml", artifact="web-dist")
        self.site["grants"]["teammate"] = dict(self.grant)
        self.fixture.trial.write()
        option, = ask("options", dict(intent="github_register"))["items"]
        self.assertEqual(option["build_providers"], ["devops", "github_actions"])
        self.assertTrue(set(config).issubset(option["optional"]))
        p = ask("preview", dict(ref=option["ref"], changes=dict(
            repository=self.item["repository"], **config)))
        self.assertEqual(self.fetch.call_args.kwargs["actor"], "operator")
        self.assertEqual(p["candidate_origin"]["run_id"], "42")
        self.assertTrue(p["candidate_origin"]["private"])
        self.assertEqual(p["commit"], self.commit)
        self.assertNotEqual(p["revision"], p["commit"])
        ask("apply", dict(plan_ref=p["plan_ref"], confirm=True))
        app = dict(application="my-site")
        self.assertEqual(self.fetch.call_count, 1)
        self.assertEqual(ask("inspect", app)["update_source"]["authorization"], "personal")
        for row in (self.catalog()["projects"][0], ask("inspect", app)["update_source"]):
            self.assertEqual({k: row[k] for k in config}, config)
            self.assertEqual(row["revision"], p["revision"])
        launch, = ask("options", dict(app, intent="launch"))["items"]
        self.assertEqual(launch["candidate_origin"], p["candidate_origin"])
        self.commit = "2" * 40
        plan = ask("preview", dict(ref=launch["ref"]))
        self.assertEqual(plan["revision"], p["revision"])
        self.execute(plan)
        self.assertEqual(self.fetch.call_count, 1)
        check = dict(deployment=plan["deployment"], updates=True)
        comparison = ask("inspect", check, actor="teammate")
        self.assertEqual(comparison["update_state"], "available")
        self.assertEqual(comparison["origin"], p["candidate_origin"])
        self.assertEqual(comparison["candidate_origin"]["commit"], self.commit)
        self.assertEqual(self.fetch.call_args.kwargs["actor"], "teammate")
        self.assertEqual({k: self.fetch.call_args.kwargs[k] for k in config}, config)
        option, = ask("options", dict(deployment=plan["deployment"], intent="update"))["items"]
        update = ask("preview", dict(ref=option["ref"], revision=comparison["candidate"]))
        self.assertEqual(update["candidate_origin"], comparison["candidate_origin"])
        self.fetch.side_effect = Refusal("github_access_denied")
        ask("apply", dict(plan_ref=update["plan_ref"], confirm=True))
        drain(self.db)
        self.assertEqual(self.fetch.call_count, 2)
        self.assertEqual(ask("inspect", dict(deployment=plan["deployment"]))["version"],
                         comparison["candidate"])
        unavailable = ask("inspect", check)
        self.assertEqual(unavailable["update_state"], "unavailable")
        self.assertEqual(unavailable["code"], "github_access_denied")
        self.assertIn("个人 GitHub", unavailable["hint"])
        self.assertNotIn("安装向导", unavailable["hint"])
        self.assertFalse(unavailable["change"])
        self.assertEqual(self.fetch.call_count, 3)
        self.assertEqual(self.fetch.call_args.kwargs["actor"], "operator")

    def test_directory_matches_canonical_repository_only_for_authorized_callers(self):
        ask = self.fixture.ask
        self.site["grants"]["readonly"].update(projects=["my-site"], sources=[])
        self.site["grants"]["directory"] = dict(actions=["discover"], projects=["my-site"], sources=["*"])
        self.fixture.trial.write()
        option, = ask("options", dict(intent="github_register"))["items"]
        self.assertIn("inspect(query=", option["hint"])
        p = ask("preview", dict(ref=option["ref"], changes=dict(repository=self.item["repository"])))
        ask("apply", dict(plan_ref=p["plan_ref"], confirm=True))
        for url in (self.item["repository"], "https://github.com/test/my.site/"):
            match, = ask("inspect", dict(query=url))["items"]
            self.assertEqual(match["application"], "my-site")
            self.assertNotIn("update_source", match)
            for actor in ("readonly", "directory"):
                self.assertEqual(ask("inspect", dict(query=url), actor=actor)["items"], [])
                self.assertEqual(ask("inspect", dict(query="my-site"), actor=actor)["items"], [match])
        self.assertEqual(ask("inspect", dict(query="https://github.com/test/my"))["items"], [])
        self.fetch.assert_called_once()

    def test_switch_provider_same_commit_keeps_history_and_blocks_stale_preview(self):
        ask = self.fixture.ask
        first = self.preview()
        self.execute(first)
        target = dict(deployment=first["deployment"])
        app = dict(application="my-site")
        edit, = ask("options", dict(app, intent="app_edit"))["items"]
        self.assertEqual(edit["build_provider"], "devops")
        settings = dict(build_provider="github_actions", workflow="site.yml", artifact="site")
        stale = self.preview()
        change = ask("preview", dict(ref=edit["ref"], changes=dict(settings, display_name="New")))
        self.assertEqual(change["state"], "ready")
        self.assertNotEqual(change["revision"], first["revision"])
        self.assertEqual(change["commit"], first["commit"])
        self.assertEqual(ask("inspect", app)["update_source"]["build_provider"], "devops")
        before = self.fetch.call_count
        apply = dict(plan_ref=change["plan_ref"], confirm=True)
        op = ask("apply", apply)
        self.assertEqual(ask("apply", apply), op)
        self.assertEqual((op["action"], op["deployed"]), ("app_edit", False))
        self.assertEqual(ask("inspect", app)["display_name"], "New")
        self.assertEqual(ask("inspect", target)["origin"]["build_provider"], "devops")
        with self.assertRaisesRegex(Refusal, "stale_plan"):
            self.submit(stale)
        self.assertEqual(ask("preview", dict(ref=edit["ref"], changes=settings))["code"], "stale_option")
        self.assertEqual(self.fetch.call_count, before)
        self.assertEqual(self.catalog()["projects"][0]["build_provider"], "github_actions")
        update = self.preview()
        self.assertEqual(update["build_provider"], "github_actions")
        self.assertEqual(update["revision"], change["revision"])
        self.execute(update)
        self.assertEqual(ask("inspect", target)["origin"]["artifact"], "site")
        edit, = ask("options", dict(app, intent="app_edit"))["items"]
        back = ask("preview", dict(ref=edit["ref"], changes=dict(build_provider="devops")))
        ask("apply", dict(plan_ref=back["plan_ref"], confirm=True))
        source = ask("inspect", app)["update_source"]
        self.assertEqual(source["build_provider"], "devops")
        self.assertNotIn("workflow", source)
        self.assertNotIn("artifact", source)
        self.assertEqual(source["revision"], first["revision"])
        self.assertEqual(ask("inspect", target)["origin"]["artifact"], "site")

    def test_connect_and_edit_reject_invalid_options_before_remote_access(self):
        ask = self.fixture.ask
        connect, = ask("options", dict(intent="connect"))["items"]
        draft = dict(ref=connect["ref"], repository=self.item["repository"])
        settings = dict(build_provider="github_actions", workflow="build.yaml", artifact="site")
        for invalid in (dict(branch="../main"), dict(branch="release//v1"),
                        dict(build_provider="auto"), dict(workflow="foo.yml"),
                        dict(build_provider="github_actions"), dict(settings, workflow="../ci.yml"),
                        dict(settings, artifact="*")):
            with self.subTest(invalid=invalid):
                self.assertEqual(ask("preview", dict(draft, **invalid))["state"], "blocked")
        register, = ask("options", dict(intent="github_register"))["items"]
        for field in ("actor", "github_service", "service", "token", "account", "owner", "installation_id"):
            with self.subTest(field=field):
                with self.assertRaisesRegex(Refusal, "invalid_fields"):
                    ask("preview", dict(draft, **{field:"untrusted"}))
                changes = dict(repository=draft["repository"], **{field:"untrusted"})
                blocked = ask("preview", dict(ref=register["ref"], changes=changes))
                self.assertEqual(blocked["code"], "invalid_fields")
                self.assertNotIn("untrusted", str(blocked))
        bad_url = dict(repository="https://github.com/Example/Private?token=untrusted")
        for args in (dict(draft, **bad_url), dict(ref=register["ref"], changes=bad_url)):
            blocked = ask("preview", args)
            self.assertEqual(blocked["code"], "invalid_github_url")
            self.assertIn("https://github.com/owner/repo", blocked["hint"])
            self.assertNotIn("untrusted", str(blocked))
        edit, = ask("options", dict(intent="app_edit", application="demo"))["items"]
        self.assertNotIn("build_provider", edit["optional"])
        self.assertEqual(ask("preview", dict(ref=edit["ref"], changes=settings))["state"], "blocked")
        self.fetch.assert_not_called()
        plan = ask("preview", dict(draft, **settings))
        self.assertEqual(plan["workflow"], "build.yaml")
        self.execute(plan)
        self.fetch.assert_called_once()
        option, = ask("options", dict(intent="app_edit", application="my-site"))["items"]
        self.fetch.side_effect = Refusal("github_login_required")
        denied = ask("preview", dict(ref=option["ref"], changes=dict(branch="private")))
        self.assertEqual(denied["code"], "github_login_required")
        self.assertIn("无需自建 GitHub App", denied["hint"])
        self.assertIn("勿向 Agent", denied["hint"])
        self.assertEqual(self.catalog()["projects"][0]["branch"], "HEAD")

    def test_old_registration_refresh_does_not_imply_remote_proof_on_cache_failure(self):
        ask = self.fixture.ask
        p = self.preview()
        self.execute(p)
        check = dict(deployment=p["deployment"], updates=True)
        with self.db.atomic():
            data = intake._catalog(self.db)
            entry = data["projects"]["my-site"]
            for k in ("revision", "build_provider", "branch"):
                del entry[k]
            del entry["revisions"][p["commit"]]["origin"]
            self.db.put("catalog", "github", data)
        before = self.catalog()["projects"][0]
        self.assertEqual((before["build_provider"], before["branch"]), ("devops", "HEAD"))
        self.assertEqual(ask("inspect", check)["update_state"], "current")
        self.assertEqual(self.fetch.call_args.kwargs["build_provider"], "devops")
        for f in self.db.path.glob("github/*/index.html"):
            f.write_text("changed")
        result = ask("inspect", check)
        self.assertEqual(result["candidate"], result["current"])
        self.assertEqual(result["update_state"], "unavailable")
        self.assertFalse(result["change"])
        self.assertIn("已登记", result["hint"])

    def test_repeated_actions_runs_preserve_the_published_evidence(self):
        ask = self.fixture.ask
        p = self.preview(build_provider="github_actions", workflow="site.yml", artifact="site")
        op = self.execute(p)
        check = dict(deployment=p["deployment"], updates=True)
        repeat = self.preview()
        self.assertEqual(repeat["revision"], p["revision"])
        self.assertEqual(repeat["candidate_origin"], p["candidate_origin"])
        self.assertEqual(ask("inspect", check)["update_state"], "current")
        fetch = self.fetch.side_effect

        def new_run(*args, **kwargs):
            revision = fetch(*args, **kwargs)
            kwargs["provenance"].update(run_id="43", sha256="b" * 64)
            return revision

        self.fetch.side_effect = new_run
        refreshed = ask("inspect", check)
        self.assertEqual(refreshed["update_state"], "available")
        self.assertEqual(refreshed["origin"], p["candidate_origin"])
        self.assertNotEqual(refreshed["candidate"], p["revision"])
        self.assertEqual(refreshed["candidate_origin"]["run_id"], "43")
        self.assertEqual(self.submit(p)["operation_id"], op["operation_id"])
        with self.assertRaisesRegex(Refusal, "stale_plan"):
            self.submit(repeat)
        self.fetch.side_effect = Refusal("github_no_matching_run")
        unavailable = ask("inspect", check)
        self.assertEqual(unavailable["candidate"], refreshed["candidate"])
        self.assertEqual(unavailable["update_state"], "unavailable")
        self.assertFalse(unavailable["change"])
        self.assertEqual(unavailable["code"], "github_no_matching_run")
        intake.configure(self.db, "operator", self.env)
        reuse, = ask("options", dict(intent="reuse", environment="staging", application="my-site"))["items"]
        self.assertEqual(reuse["candidate_origin"], p["candidate_origin"])
        plan = ask("preview", dict(ref=reuse["ref"]))
        self.assertEqual(plan["revision"], p["revision"])
        self.execute(plan)
        self.assertEqual(self.catalog()["projects"][0]["revision"], refreshed["candidate"])
        self.assertEqual(ask("inspect", dict(deployment=plan["deployment"]))["origin"], p["candidate_origin"])

    def test_two_replicas_pinned_commit_repeat_and_reopen(self):
        self.assertEqual(self.catalog()["environments"][0]["used"], 0)
        old = self.db.site()
        p = self.preview()
        self.assertEqual(self.db.site(), old)
        self.assertFalse(p["updating"])
        self.assertEqual(p["project"], "my-site")
        self.assertNotIn("my-site", self.db.all("project"))
        self.assertNotIn(str(self.db.path), compact(p))
        self.build.assert_not_called()
        self.commit = "2" * 40
        op = self.execute(p)
        self.assertEqual(self.fetch.call_count, 1)
        self.assertEqual(self.submit(p)["operation_id"], op["operation_id"])
        with closing(self.db.reopen()) as db:
            info = call(db, "operator", "status", dict(target=dict(deployment=p["deployment"])))
            self.assertEqual(info["version"], "1" * 40)
            self.assertEqual(info["routes"][0]["url"], "https://" + self.item["domain"] + "/")
            self.assertEqual(info["routes"][0]["members"], ["blue", "green"])
        updated = self.preview()
        self.assertTrue(updated["updating"])
        self.execute(updated)
        self.assertEqual(self.catalog()["projects"][0]["commit"], self.commit)
        self.assertEqual(self.catalog()["environments"][0]["used"], 1)
        slot = self.db.site()["environments"]["team"]["slots"][p["name"]]
        self.assertEqual(slot["units"]["web"]["network"], "team-1")
        self.assertTrue(slot["units"]["web"]["internal"])
        self.assertEqual(len(self.db.all("release")), 2)
        self.fixture.change("rollback", deployment=p["deployment"], release_id=op["release_id"])
        self.assertEqual(self.db.get("deployment", p["deployment"])["version"], "1" * 40)
        self.fixture.change("undeploy", deployment=p["deployment"])
        self.assertEqual(self.catalog()["environments"][0]["used"], 0)

    def test_existing_environment_inherits_host_executor(self):
        intake.configure(self.db, "operator", self.env)
        self.assertNotIn("executor", self.db.site()["environments"]["staging"])
        self.site["environments"]["team"]["executor"] = "b"
        self.fixture.trial.write()
        with closing(self.db.reopen()) as db:
            self.assertEqual(db.site()["environments"]["staging"]["executor"], "b")
            self.assertNotIn("staging", db.base_site()["environments"])

    def test_register_without_slot_then_build_launch_promote_and_connect(self):
        ask = self.fixture.ask
        option, = ask("options", dict(intent="github_register"))["items"]
        plan = ask("preview", dict(ref=option["ref"], changes=dict(repository=self.item["repository"])))
        self.assertEqual(plan["state"], "ready")
        self.assertNotIn("environment", plan)
        self.assertEqual(self.catalog()["projects"], [])
        approved = dict(plan_ref=plan["plan_ref"], confirm=True)
        saved = ask("apply", approved)
        self.assertEqual(saved["status"], "succeeded")
        self.assertEqual(saved["application"], "my-site")
        self.assertEqual(ask("apply", approved), saved)
        receipt = ask("get_operation", dict(plan_ref=plan["plan_ref"]))
        self.assertEqual(receipt["operation_id"], saved["operation_id"])
        self.assertNotIn("deployment", receipt)
        self.assertEqual(self.catalog()["environments"][0]["used"], 0)
        self.assertFalse(self.db.all("release"))
        self.build.assert_not_called()
        self.run.assert_not_called()

        edit, = ask("options", dict(intent="app_edit", application="my-site"))["items"]
        draft = ask("preview", dict(ref=edit["ref"], changes=dict(
            display_name="My Site", description="My description")))
        ask("apply", dict(plan_ref=draft["plan_ref"], confirm=True))
        commit = self.commit
        self.commit = "2" * 40
        build, = ask("options", dict(intent="build", application="my-site"))["items"]
        build_plan = ask("preview", dict(ref=build["ref"]))
        ask("apply", dict(plan_ref=build_plan["plan_ref"], confirm=True))
        drain(self.db)
        op = ask("get_operation", dict(plan_ref=build_plan["plan_ref"]))
        self.assertEqual(op["status"], "succeeded")
        self.assertEqual(self.catalog()["environments"][0]["used"], 0)
        option, = ask("options", dict(application="my-site", environment="team", intent="launch"))["items"]
        internal = ask("preview", dict(ref=option["ref"]))
        self.assertNotIn("domain", internal)
        self.assertEqual(internal["commit"], commit)
        ask("apply", dict(plan_ref=internal["plan_ref"], confirm=True))
        drain(self.db)
        self.assertEqual(ask("get_operation", dict(plan_ref=internal["plan_ref"]))["status"], "succeeded")
        self.assertFalse(self.db.get("deployment", internal["deployment"]).get("ingress"))
        self.fetch.assert_called_once()
        self.execute(self.preview(project="my-site"))
        before = self.build.call_count
        intake.configure(self.db, "operator", self.env)
        options = ask("options", dict(application="my-site", environment="staging", intent="reuse"))
        picked, = [row for row in options["items"] if row["release_id"] == op["release_id"]]
        promote = ask("preview", dict(ref=picked["ref"]))
        self.assertEqual(promote["commit"], commit)
        ask("apply", dict(plan_ref=promote["plan_ref"], confirm=True))
        drain(self.db)
        self.assertEqual(ask("get_operation", dict(plan_ref=promote["plan_ref"]))["status"], "succeeded")
        self.assertEqual(self.build.call_count, before)
        self.assertEqual(self.db.get("deployment", promote["deployment"])["release_id"], op["release_id"])
        self.assertEqual(self.catalog()["projects"][0]["commit"], self.commit)
        self.assertEqual(self.db.get("project", "my-site")["display_name"], "My Site")
        self.assertEqual(self.db.get("project", "my-site")["description"], "My description")

    def test_registration_expiry_reauthorization_and_snapshot(self):
        operations = self.db.all("operation")
        changes = dict(repository=self.item["repository"])
        p = intake.preview_registration(self.db, "operator", changes)
        approve = dict(plan_ref=p["plan_ref"], confirm=True)
        with self.assertRaisesRegex(Refusal, "denied"):
            intake.register(self.db, "readonly", approve)
        with self.assertRaisesRegex(Refusal, "confirmation_required"):
            intake.register(self.db, "operator", dict(approve, confirm=False))
        with patch("manager.intake.now", return_value=p["expires_at"] + 1):
            with self.assertRaisesRegex(Refusal, "plan_expired"):
                intake.register(self.db, "operator", approve)
        for f in self.db.path.glob("github/*/index.html"):
            f.write_text("changed")
        with self.assertRaisesRegex(Refusal, "source_changed"):
            intake.register(self.db, "operator", approve)
        self.assertNotIn("my-site", self.db.all("project"))
        self.assertEqual(self.db.all("operation"), operations)

    def test_internal_only_connect_without_network_permissions(self):
        self.grant["actions"].remove("set_ingress")
        self.site.pop("network")
        self.site["github"]["team"].pop("domains")
        self.site["environments"]["team"].pop("ingress")
        self.fixture.trial.write()
        preview = intake.preview(self.db, "operator", dict(repository=self.item["repository"],
                                                          environment="team"))
        self.execute(preview)
        self.assertFalse(self.db.get("deployment", preview["deployment"]).get("ingress"))
        self.fixture.probe.assert_not_called()

    def test_new_environment_capacity_and_admission(self):
        env = intake.configure(self.db, "operator", self.env)
        self.assertFalse(env["base"])
        self.assertEqual(env["revision"], 1)
        with self.assertRaisesRegex(Refusal, "stale_revision"):
            intake.configure(self.db, "operator", self.env)
        first = self.preview(environment="staging")
        self.execute(first)
        with self.assertRaisesRegex(Refusal, "pool_full"):
            self.preview(environment="staging", project="more", domain="more-b.example.com")
        self.execute(self.preview(domain="other-b.example.com"))
        self.assertEqual(self.catalog()["environments"][0]["remaining"], 0)
        intake.configure(self.db, "operator", dict(self.env, paused=True, expected_revision=1))
        with self.assertRaisesRegex(Refusal, "admissions_paused"):
            self.preview(environment="staging")
        self.assertEqual(self.db.get("deployment", first["deployment"])["state"], "running")
        with self.assertRaisesRegex(Refusal, "invalid_capacity"):
            intake.configure(self.db, "operator", dict(self.env, expected_revision=2, capacity=3))

    def test_stale_parallel_preview_and_failed_first_publish(self):
        p = self.preview()
        other = self.preview(project="other", domain="other-b.example.com")
        self.execute(p)
        with self.assertRaisesRegex(Refusal, "stale_plan"):
            self.submit(other)
        self.assertNotIn("other", self.db.all("project"))
        self.build.side_effect = Refusal("provider_failed")
        queued = self.submit(self.preview(project="other", domain="other-b.example.com"))
        drain(self.db)
        self.assertEqual(self.db.get("operation", queued["operation_id"])["status"], "failed")
        self.assertEqual(self.catalog()["environments"][0]["used"], 1)
        self.assertEqual(self.db.get("deployment", p["deployment"])["state"], "running")

    def test_scope_and_snapshot(self):
        with self.assertRaisesRegex(Refusal, "denied"):
            intake.preview(self.db, "readonly", self.item)
        with self.assertRaisesRegex(Refusal, "denied"):
            intake.configure(self.db, "readonly", self.env)
        with self.assertRaisesRegex(Refusal, "domain_denied"):
            self.preview(domain="x-a.example.com")
        with self.assertRaisesRegex(Refusal, "domain_denied"):
            self.preview(domain="x.dev-b.example.com")
        self.fetch.assert_not_called()
        with self.assertRaisesRegex(Refusal, "project_conflict"):
            self.preview(project="demo")
        p = self.preview()
        with self.assertRaisesRegex(Refusal, "denied"):
            intake.publish(self.db, "readonly", dict(plan_ref=p["plan_ref"]))
        for f in self.db.path.glob("github/*/index.html"):
            f.write_text("changed")
        with self.assertRaisesRegex(Refusal, "source_changed"):
            self.submit(p)
        self.assertNotIn("my-site", self.db.all("project"))
        self.assertFalse(self.db.pending())

    def test_existing_domain_reserved_and_role_not_promoted(self):
        self.site["environments"]["team"]["ingress"]["projects"]["demo"]["domains"].append(
            self.item["domain"])
        self.fixture.trial.write()
        with self.assertRaisesRegex(Refusal, "domain_conflict"):
            self.preview()
        self.execute(self.preview(domain="second-b.example.com"))
        rows = self.fixture.ask("discover", dict(include_choices=True), actor="readonly")
        self.assertNotIn("my-site", compact(rows))
        self.assertNotIn("onboarding", rows["choices"])
        self.assertNotIn("github", compact(self.db.site()["grants"]["readonly"]))

    def test_expiration_and_policy_revocation(self):
        p = self.preview()
        with patch("manager.intake.now", return_value=p["expires_at"] + 1):
            with self.assertRaisesRegex(Refusal, "plan_expired"):
                self.submit(p)
        self.grant.pop("github_hosts")
        self.fixture.trial.write()
        with self.assertRaisesRegex(Refusal, "stale_plan"):
            self.submit(p)
        self.assertNotIn("onboarding", self.fixture.ask("discover", dict(include_choices=True))["choices"])
        with self.assertRaisesRegex(Refusal, "denied"):
            self.preview()
