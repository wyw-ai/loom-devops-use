from copy import deepcopy
from unittest import TestCase

from manager.source_binding import plan, suggest
from manager.state import Grant
from sdk.contract import Refusal, check


class SourceBinding(TestCase):
    def setUp(self):
        self.project = dict(project="notes", revision=3, source="old", manifest="deploy/app.yaml")
        self.release = dict(project="notes", source="old", release_id="rel", revision="v1",
                            digest="a" * 64, manifest=self.project["manifest"])
        self.old = dict(project="notes", current="v1", revisions=dict(
            v1=dict(path="/opt/old", digest=self.release["digest"])))
        repository = "https://github.com/team/notes"
        self.cfg = dict(kind="github_release", ref="main", repository=repository,
                        artifact="notes", template="base", replace="bin/notes", inbox="/private/feed")
        self.proof = dict(kind="github_release", repository=repository, ref="main", artifact="notes",
                          verified=True, commit="1" * 40, sha256="2" * 64)
        self.new = dict(project="notes", current="head", upstream=self.cfg, revisions=dict(
            base=dict(path="/opt/base", digest=self.release["digest"], origin=self.proof),
            head=dict(path="/opt/head", digest="b" * 64,
                      origin=dict(self.proof, commit="3" * 40, sha256="4" * 64))))
        self.site = dict(sources=dict(old=self.old, feed=self.new))

    def propose(self, **kw):
        return plan(self.site, self.project, self.release, **kw)

    def inspect(self):
        return suggest(self.site, self.project, self.release)

    def test_unique_match_uses_history_and_only_switches_future_builds(self):
        before = deepcopy((self.site, self.project, self.release))
        view = self.inspect()
        self.assertEqual((view["state"], view["source"], view["evidence"]),
                         ("matched", "feed", "snapshot"))
        self.assertNotIn("/private", str(view))
        request = self.propose()
        check("save_project", request, preflight=True)
        self.assertEqual(request, dict(mode="update", project="notes", expected_revision=3,
                                       source="feed", manifest="deploy/app.yaml"))
        self.assertEqual((self.site, self.project, self.release), before)
        self.project["source"] = "feed"
        self.assertEqual(self.inspect()["state"], "bound")
        with self.assertRaises(Refusal):
            self.propose()

    def test_never_guesses_from_equal_revision_or_other_application(self):
        self.new["project"] = "another"
        self.assertEqual(self.inspect()["state"], "unbound")
        with self.assertRaises(Refusal):
            self.propose(source="feed")
        self.new["project"] = "notes"
        self.new["revisions"]["v1"] = self.new["revisions"].pop("base")
        self.cfg["template"] = "v1"
        self.new["revisions"]["v1"]["digest"] = "b" * 64
        self.assertEqual(self.inspect()["state"], "unverified")

    def test_explicit_key_disambiguates_but_never_reveals_hidden_matches(self):
        self.site["sources"]["other"] = deepcopy(self.new)
        self.assertEqual(self.inspect()["state"], "ambiguous")
        with self.assertRaisesRegex(Refusal, "source_binding_ambiguous"):
            self.propose()
        self.assertEqual(self.propose(source="other")["source"], "other")
        self.site["grants"] = dict(test=dict(projects=["notes"], sources=["old", "feed"]))
        grant = Grant(self.site, "test")
        view = suggest(self.site, self.project, self.release, grant)
        self.assertEqual(view["source"], "feed")
        self.assertNotIn("other", str(view))
        with self.assertRaises(Refusal):
            self.propose(source="other", grant=grant)
        grant.data["sources"].remove("old")
        self.assertNotIn("source", suggest(self.site, self.project, self.release, grant))

    def test_stale_paths_and_untrusted_receipts_are_not_actionable(self):
        for obj, key, value in (
            (self.old["revisions"]["v1"], "digest", "5" * 64),
            (self.release, "pruned", True),
            (self.release, "manifest", "another.yaml"),
            (self.new, "retired", ["base"]),
            (self.new, "manifest", "another.yaml"),
            (self.new["revisions"]["head"], "path", "/allowed/../elsewhere"),
            (self.new["revisions"]["head"]["origin"], "verified", False),
            (self.cfg, "replace", "../bin/notes"),
            (self.cfg, "inbox", "relative/path"),
            (self.cfg, "repository", "https://example.com/team/notes"),
            (self.cfg, "ref", "other"),
            (self.cfg, "artifact", "other"),
            (self.proof, "verified", False),
        ):
            with self.subTest(key=key, value=value):
                original = dict(obj)
                obj[key] = value
                self.assertNotIn("source", self.inspect())
                with self.assertRaises(Refusal):
                    self.propose(source="feed")
                obj.clear()
                obj.update(original)

    def _package(self):
        self.new["revisions"]["base"]["digest"] = "d" * 64
        version = "6" * 64
        self.release.update(spec=dict(sequence=["worker"], document=dict(
            units=dict(worker=dict(provider="oic", artifact="app")),
            artifacts=dict(app=dict(source="offline", version=version)))), artifacts=dict(app=version))
        return dict(unit="worker", project="notes", source="old", digest=version, release_id="rel",
                    repository=self.cfg["repository"], commit=self.proof["commit"],
                    package_sha256=self.proof["sha256"], github_verified=True)

    def test_release_scoped_provenance_requires_package_and_commit(self):
        claim = self._package()
        self.site["provenance"] = dict(rel=dict(worker=claim))
        self.assertEqual(self.inspect()["evidence"], "package")
        for k, v in (("release_id", "wrong"), ("source", "wrong"), ("project", "wrong"),
                     ("digest", "5" * 64), ("commit", "6" * 40), ("github_verified", False),
                     ("package_sha256", "1" * 64), ("repository", "https://github.com/team/other")):
            with self.subTest(key=k):
                current = claim[k]
                claim[k] = v
                with self.assertRaises(Refusal):
                    self.propose()
                claim[k] = current

    def test_digest_index_cannot_vouch_for_unrelated_units(self):
        claim = self._package()
        self.old["provenance"] = {claim["digest"]: claim}
        self.assertEqual(self.inspect()["evidence"], "package")
        self.release["spec"]["sequence"].append("another")
        self.assertEqual(self.inspect()["state"], "unverified")

    def test_workspace_history_and_image_pin(self):
        self.new["upstream"] = dict(kind="workspace", workspace="/server/source")
        for row in self.new["revisions"].values():
            row["origin"] = dict(kind="workspace", sha256=row["digest"], verified=True)
        self.assertEqual(self.inspect()["evidence"], "snapshot")
        self.new["upstream"] = dict(kind="image", location="team/api", ref="base",
                                    manifest=self.project["manifest"])
        self.new["revisions"]["base"]["digest"] = "c" * 64
        for row in self.new["revisions"].values():
            row["origin"] = dict(kind="image", sha256="7" * 64, verified=True, location="team/api")
        self.release.update(spec=dict(sequence=["worker"], document=dict(
            units=dict(worker=dict(provider="docker", artifact="img")),
            artifacts=dict(img=dict(source="registry")))), artifacts=dict(img="sha256:" + "7" * 64))
        self.assertEqual(self.inspect()["evidence"], "image")
