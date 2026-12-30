"""GitHub transport, deterministic official builds and host-only installation grants."""
from concurrent.futures import Future
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from host import adoption, feeds, github_kit, github_source as source
from providers import github, github_access
from sdk.contract import digest, Refusal
import release


COMMIT = "a" * 40
CFG = dict(kind="github_release", repository="https://github.com/" + source.DEVOPS,
           manager=True, ref="main", artifact="manager.zip", github_service="site-release")


class HostSource(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def test_rebuild_official_manager_with_no_checkout_execution(self):
        release.build(self.root / "ref")
        proof, data = source.build_from_tree(release.ROOT, source.DEVOPS, COMMIT, "manager.zip")
        self.assertEqual((self.root / "ref/manager.zip").read_bytes(), data)
        self.assertEqual(proof["sha256"], source._checksum(data))
        (self.root / "release.py").write_text("def build():\n    names = open('arbitrary')\n")
        with self.assertRaisesRegex(Refusal, "unsupported_build_recipe"):
            source.manager_zip(self.root)
        with self.assertRaisesRegex(Refusal, "unsupported_build_recipe"):
            source.build_from_tree(self.root, "other/devops", COMMIT, "manager.zip")

    def test_root_manifest_survives_source_unpack(self):
        output = BytesIO()
        with ZipFile(output, "w") as z:
            z.writestr("repo/deployment.yaml", b"version: 2\nproject: api\n")
            z.comment = COMMIT.encode()
        github.unpack_zip(output.getvalue(), self.root, source=True,
                          deadline=time.monotonic()+5, commit=COMMIT)
        self.assertEqual((self.root / "deployment.yaml").read_bytes(), b"version: 2\nproject: api\n")

    def test_reject_archive_switch_and_alias(self):
        for note, names in ((b"x"*40, ["repo/text"]), (COMMIT.encode(), ["repo/text", "repo/TEXT"]),
                            (COMMIT.encode(), ["repo/../escape"]),
                            (COMMIT.encode(), ["repo/deployment.yaml", "repo/Deployment.yaml"])):
            output = BytesIO()
            with ZipFile(output, "w") as z:
                for name in names:
                    z.writestr(name, b"x")
                z.comment = note
            with TemporaryDirectory() as folder, self.assertRaises(Refusal):
                github.unpack_zip(output.getvalue(), Path(folder), source=True,
                                  deadline=time.monotonic()+5, commit=COMMIT)

    def test_profile_excludes_inbox_and_all_personal_sessions(self):
        adoption.check_upstream(CFG)
        for bad in [dict(CFG, inbox=str(self.root)), dict(CFG, build_provider="other"),
                    dict(CFG, repository="https://github.com/elsewhere/repo")]:
            with self.assertRaises(Refusal):
                adoption.check_upstream(bad)
        for mode in ["gh_cli", "device", "anonymous"]:
            with patch.object(github_access, "binding", return_value=object()) as get, \
                    patch.object(github_access, "metadata", return_value=dict(mode=mode, authenticated=True)):
                with self.assertRaisesRegex(Refusal, "github_service_authorization_required"):
                    feeds.artifact(CFG)
                get.assert_called_once_with("site-release", service=True)
                with self.assertRaisesRegex(Refusal, "github_service_authorization_required"):
                    github_kit.stage(self.root/"missing", service="site-release")
                self.assertFalse((self.root/"missing").exists())

    def test_personal_requests_cannot_borrow_a_service_principal(self):
        with patch.object(github_access, "binding", return_value=object()), \
                patch.object(github_access, "metadata", return_value=dict(mode="installation", authenticated=True)):
            for kwargs in [{}, dict(build_provider="github_actions",workflow="web.yml",artifact="site")]:
                with self.assertRaisesRegex(Refusal, "github_access_denied"):
                    github.fetch(CFG["repository"],self.root/"target",actor="alice",**kwargs)
            self.assertFalse((self.root/"target").exists())

    def test_service_fetches_only_the_requested_oi_binary_and_proof(self):
        slug = "wyw-ai/loom-oi"
        for app, metadata in (("oic", "oic-source.json"), ("ois", "source.json")):
            requested = []
            data = app.encode()
            proof = dict(schema=1, commit=COMMIT, platform="linux/amd64", repository="https://github.com/" + slug,
                         dependencies={"loom-core": "b" * 40}, size=len(data), artifact=app,
                         sha256=source._checksum(data))

            def invoke(bound, action, args, **kw):
                self.assertEqual(action, "release_asset")
                requested.append(args["artifact"])
                return {metadata: json.dumps(proof).encode(), app: data}[args["artifact"]], None

            with patch.object(github_access, "invoke", side_effect=invoke):
                self.assertEqual(source.released(object(), slug, COMMIT, app), (proof, data))
                self.assertEqual(requested, [metadata, app])
                proof["artifact"] = "other"
                with self.assertRaisesRegex(Refusal, "wrong_artifact"):
                    source.released(object(), slug, COMMIT, app)
                self.assertEqual(requested, [metadata, app, metadata])

    def test_site_installation_matches_repository_and_keeps_actor_private(self):
        from manager import sources
        cfg = dict(CFG, github_service="site-installation", site_actor="release-reader",
                   build_provider="github_actions")
        db, bound = Mock(), object()
        body = b"official"
        item = dict(schema=1, commit=COMMIT, artifact=cfg["artifact"], size=len(body),
                    platform="linux/amd64", sha256=source._checksum(body), dependencies={})
        with patch("providers.github_managed.read_scope", return_value=self.root) as scope, \
                patch("providers.github_app.reader", return_value=bound) as reader, \
                patch.object(github_access, "metadata", side_effect=[
                    dict(mode="installation"), dict(commit=COMMIT)]), \
                patch.object(source, "released", return_value=(item, body)) as download:
            version, proof, received, _ = feeds.artifact(cfg, db=db)
        scope.assert_called_once_with(db, db.site.return_value, "release-reader")
        reader.assert_called_once_with("release-reader", source.DEVOPS, scope=self.root)
        download.assert_called_once_with(bound, source.DEVOPS, COMMIT, "manager.zip")
        self.assertEqual(received, body)
        self.assertTrue(version.startswith("actions-"))
        for public in (proof, sources.describe({"upstream": cfg})):
            self.assertNotIn("site_actor", public)
            self.assertNotIn("github_service", public)

    def test_site_release_does_not_fall_back_to_another_identity(self):
        cfg = dict(CFG, github_service="site-installation", site_actor="release-reader",
                   build_provider="github_actions")
        with patch.object(github_access, "binding", side_effect=AssertionError), \
                patch("providers.github_managed.read_scope", return_value=None) as scope, \
                patch("providers.github_app.reader", return_value=None) as reader:
            with self.assertRaisesRegex(Refusal, "github_configuration"):
                feeds.artifact(cfg)
            with self.assertRaisesRegex(Refusal, "github_configuration"):
                feeds.artifact(dict(cfg, build_provider="devops"), db=Mock())
            with self.assertRaisesRegex(Refusal, "github_access_denied"):
                feeds.artifact(cfg, db=Mock())
            reader.assert_not_called()
            scope.return_value = self.root
            with self.assertRaisesRegex(Refusal, "github_service_authorization_required"):
                feeds.artifact(cfg, db=Mock())

    def test_source_and_release_same_revision_do_not_share_origin(self):
        reference = source.manager_zip(release.ROOT)
        proof = dict(schema=1, commit=COMMIT, platform="linux/amd64", repository=CFG["repository"],
                     dependencies={}, size=len(reference), artifact="manager.zip",
                     sha256=source._checksum(reference))
        def incoming(_bound, _action, args, **kw):
            return (json.dumps(proof).encode() if args["artifact"] == "source.json" else reference), None
        with patch.object(github_access, "binding", return_value=object()), \
                patch.object(github_access, "metadata", side_effect=lambda b,a,v:
                             dict(mode="installation") if a=="status" else dict(commit=COMMIT)), \
                patch.object(github_access, "invoke", side_effect=incoming), \
                patch.object(github, "fetch", return_value=COMMIT) as fetch, \
                patch.object(source, "manager_zip", return_value=reference):
            with self.assertRaisesRegex(Refusal, "github_revision_changed"):
                feeds.artifact(dict(CFG, pin="f"*40))
            first, built, data, _ = feeds.artifact(CFG)
            self.assertEqual(fetch.call_args.kwargs, dict(revision=COMMIT,service="site-release"))
            second, downloaded, other, _ = feeds.artifact(dict(CFG, build_provider="github_actions"))
            self.assertEqual(data, other)
            self.assertNotEqual(first, second)
            self.assertNotIn("github_service", built)
            self.assertEqual((built["build_provider"], downloaded["build_provider"]),("devops","github_actions"))
            proof["commit"] = "b"*40
            with self.assertRaisesRegex(Refusal,"wrong_artifact"):
                feeds.artifact(dict(CFG, build_provider="github_actions"))

    def test_pending_import_is_shared_across_checks_and_rechecks_revision(self):
        site = {"sources":{"devops":{"upstream":CFG}}}
        db = Mock()
        db.base_site.return_value = site
        pool, future = Mock(), Future()
        pool.submit.return_value = future
        queue = feeds.Imports(pool, self.root, self.root)
        src = site["sources"]["devops"]
        key = digest(src)
        for _ in range(2):
            with self.assertRaisesRegex(Refusal,"github_build_pending"):
                queue.check(db,"devops",key,budget=0)
        pool.submit.assert_called_once()
        src["current"] = "build-a"
        future.set_result(("build-a",digest(src)))
        with self.assertRaisesRegex(Refusal,"source_changed"):
            queue.check(db,"devops",key,budget=0)
        self.assertEqual(queue.check(db,"devops",digest(src),budget=0),"build-a")
        self.assertFalse(queue.jobs)

    def test_old_completion_is_not_a_new_upstream_check(self):
        src = dict(upstream=CFG, current="one")
        db = Mock()
        db.base_site.return_value = {"sources":{"manager":src}}
        pool = Mock()
        first, second = Future(), Future()
        pool.submit.side_effect = [first, second]
        imports = feeds.Imports(pool,self.root,self.root)
        with self.assertRaisesRegex(Refusal, "github_build_pending"):
            imports.check(db,"manager",digest(src),budget=0)
        with patch.object(feeds.time,"monotonic",return_value=5):
            first.set_result(("one",digest(src)))
        with patch.object(feeds.time,"monotonic",return_value=66), \
                self.assertRaisesRegex(Refusal,"github_build_pending"):
            imports.check(db,"manager",digest(src),budget=0)
        self.assertEqual(pool.submit.call_count,2)
