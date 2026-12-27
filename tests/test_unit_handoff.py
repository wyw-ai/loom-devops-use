from copy import deepcopy
from pathlib import Path
import tempfile
from unittest import TestCase
from unittest.mock import patch

from manager.plan import deployment_ref
from manager.source_binding import suggest
from manager.unit_handoff import split
from providers import runtime
from sdk.contract import Refusal, compact, digest
from sdk.manifest import snapshot


class UnitHandoff(TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.base = self.root / "stage"
        self.doc = dict(project="mixed", version=1, artifacts={}, units={},
                        maintenance=dict(on_failure="rollback"))
        self.slot = dict(project="mixed", units={}, checks={})
        self.facts = {}
        self.source = dict(project="mixed", current="r2", provenance={})
        for name in ("writer", "reader", "legacy"):
            package = "notes-" + name
            folder = self.root / package
            folder.mkdir()
            path = folder / "app.yaml"
            path.write_text(compact(dict(name=package)), encoding="utf8")
            pin = snapshot(folder)
            artifact = "artifact-" + name
            self.doc["artifacts"][artifact] = dict(kind="oiapp", package=package, version=pin, source="offline")
            self.doc["units"][name] = dict(artifact=artifact, provider="oic")
            adoption = dict(sha256=digest(["installed", name]), revision=digest([name]))
            local = dict(host="office", channel="ops", config=str(self.root / "config"),
                         binary=str(self.root / "oic"))
            self.slot["units"][name] = dict(provider="oic", local=local, package=package,
                                             instance=name, adoption=adoption, releases={pin: str(path)})
            self.source["provenance"][pin] = dict(unit=name, digest=pin, release_id="old-receipt",
                                                  package_sha256=adoption["sha256"], version="2.1",
                                                  repository="https://github.com/demo/notes",
                                                  commit="a" * 40, note="PRIVATE", source_path="/PRIVATE")
            self.facts[name] = dict(state="match", digest=pin, ready=True, ownership="adoption",
                                    package_sha256=adoption["sha256"], revision=adoption["revision"],
                                    rollback_verified=True)
        self.facts["legacy"] = dict(state="drift", ready=False)
        self.site = dict(sources=dict(old=self.source),
                         environments=dict(team=dict(slots=dict(group=self.slot))))
        self.dep = dict(project="mixed", name="group", deployment=deployment_ref("team", "group"),
                        environment="team", state="running", release_id="rel-2", version="r2",
                        observed_at=1000, bindings={}, capabilities=[], policy={}, reservations={})
        self.rel = dict(project="mixed", release_id="rel-2", created=10, revision="r2", source="old",
                        spec=dict(document=self.doc, sequence=list(self.doc["units"]), templates={}),
                        artifacts={k: v["version"] for k, v in self.doc["artifacts"].items()})

    def handoff(self, units=("reader",)):
        return split(self.site, self.dep, self.rel, self.facts, units, self.base)

    def test_subset_is_reproducible_preserves_identity_and_never_calls_oic(self):
        before = deepcopy((self.site, self.dep, self.rel, self.facts))
        with patch("providers.local_oic._cli", side_effect=AssertionError("OIC invoked")), \
                patch("providers.runtime.action", side_effect=AssertionError("runtime mutated")):
            additions, rows = self.handoff()
            self.assertEqual(self.handoff(), (additions, rows))
        self.assertEqual((self.site, self.dep, self.rel, self.facts), before)
        app = "notes-reader"
        model = rows["project"][app]
        source, = additions["sources"].values()
        slot, = additions["slots"].values()
        installed = self.slot["units"]["reader"]
        self.assertEqual(slot["units"], {"reader": installed})
        self.assertIsNot(slot["units"]["reader"]["local"], installed["local"])
        self.assertTrue(slot["adopt_only"])
        rid, = rows["release"]
        dep = rows["deployment"][deployment_ref("team", app)]
        self.assertEqual(dep["versions"], {rid: {}})
        self.assertEqual(dep["release_id"], rid)
        release = rows["release"][rid]
        candidate = runtime.resolve(additions, model, source["current"])
        runtime.config_for(additions, app, candidate)
        candidate["artifacts"] = runtime.build(additions, candidate)
        self.assertEqual(release, dict(candidate, release_id=rid, created=10))
        self.assertEqual(rid, "rel-" + digest(candidate)[:32])
        self.assertEqual(candidate["artifacts"], {"artifact-reader": self.facts["reader"]["digest"]})
        self.assertNotIn("PRIVATE", str(additions))
        self.assertEqual(release["origin"]["kind"], "manual")
        self.assertEqual(release["origin"]["repository"], "https://github.com/demo/notes")
        self.assertFalse(release["origin"]["verified"])
        self.assertEqual(suggest(additions, model, release)["state"], "unbound")

    def test_explicit_names_preserve_each_unit_and_history(self):
        name = "writer"
        fact = self.facts[name]
        self.source["provenance"][fact["digest"]]["package_sha256"] = "d" * 64
        additions, rows = self.handoff({"writer": "editor", "reader": "viewer"})
        self.assertEqual(set(additions["slots"]), {"editor", "viewer"})
        src = additions["sources"][rows["project"]["editor"]["source"]]
        trace = src["provenance"][fact["digest"]]
        self.assertEqual(trace["package_sha256"], fact["package_sha256"])
        self.assertEqual(trace["previous_release_id"], "old-receipt")
        self.assertEqual(trace["historical_package_sha256"], "d" * 64)
        self.assertFalse(trace.get("verified"))

    def test_rejects_drift_dependencies_shared_ownership_and_in_use(self):
        for obj, k, v in (
            (self.facts["reader"], "ready", False),
            (self.facts["reader"], "rollback_verified", False),
            (self.facts["reader"], "digest", "f" * 64),
            (self.facts["reader"], "revision", "f" * 64),
            (self.dep, "bindings", {"database": {}}),
            (self.dep, "ingress", ["route"]),
            (self.dep, "policy", {"checks": ["verify"]}),
            (self.dep, "consumers", ["other"]),
            (self.slot, "data", {"database": "path"}),
            (self.slot["units"]["writer"], "instance", "reader"),
            (self.doc["units"]["legacy"], "requires", ["reader"]),
            (self.doc["artifacts"]["artifact-reader"], "source", "registry"),
            (self.rel["spec"], "sequence", ["reader", "reader", "writer"]),
            (self.source, "project", "other"),
        ):
            with self.subTest(change=k):
                original = dict(obj)
                obj[k] = v
                with self.assertRaises(Refusal):
                    self.handoff()
                obj.clear()
                obj.update(original)
        self.assertFalse(self.base.exists())

    def test_bad_batches_never_create_partial_entries(self):
        for units in ([], ["reader", "reader"], ["reader", "unknown"], ["reader", "legacy"],
                      {"reader": "group"}, {"reader": "mixed"},
                      {"reader": "app", "writer": "app"}, {"reader": "../app"}):
            with self.subTest(units=units), self.assertRaises(Refusal):
                self.handoff(units)
        self.assertFalse(self.base.exists())

    def test_replay_rejects_tampered_snapshot_without_overwrite(self):
        additions, _ = self.handoff()
        source, = additions["sources"].values()
        root = Path(source["revisions"][source["current"]]["path"])
        file = root / "deploy/deployment.json"
        file.write_text("keep", encoding="utf8")
        with self.assertRaisesRegex(Refusal, "source_changed"):
            self.handoff()
        self.assertEqual(file.read_text(), "keep")
        self.base = Path("untrusted")
        with self.assertRaisesRegex(Refusal, "invalid_path"):
            self.handoff()

    def test_does_not_write_into_existing_snapshot_or_claim_another_owner(self):
        self.source["revisions"] = {"r2": dict(path=str(self.base))}
        with self.assertRaisesRegex(Refusal, "invalid_path"):
            self.handoff()
        self.source.pop("revisions")
        self.site["environments"]["other"] = dict(slots=dict(extra=deepcopy(self.slot)))
        with self.assertRaisesRegex(Refusal, "duplicate_owner"):
            self.handoff()
        self.assertFalse(self.base.exists())

    def test_invalid_shape_is_specific_and_does_not_echo_private_fields(self):
        del self.rel["spec"]["document"]
        with self.assertRaisesRegex(Refusal, "^invalid_handoff_record$"):
            self.handoff()
