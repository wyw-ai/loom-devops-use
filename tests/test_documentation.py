"""Read release documentation without a provisioned site or network."""
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from sdk import documentation as docs
from sdk.contract import Refusal


class Documentation(TestCase):
    def test_build_section_is_addressable_from_guide(self):
        section = dict(doc="deployment", section="build.targets")
        self.assertIn('section="build.targets"', docs.lookup(dict(doc="guide"))["text"])
        self.assertIn("target=download", docs.lookup(section)["text"])

    def test_quick_reference_matches_guide_and_compiles(self):
        from sdk.manifest import manifest
        index = docs.lookup({})
        page = docs.lookup(dict(doc="guide"))
        self.assertNotIn("cursor", page)
        guide = page["text"]
        self.assertIn(index["guide"], guide)
        self.assertLess(len(docs.compact(index).encode()), 4000)
        yaml = re.search(r"~~~yaml\n(.*?)~~~", index["guide"], re.S)[1]
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "worker.py").write_text("pass", encoding="utf8")
            (root / "deploy").mkdir()
            (root / "deploy/deployment.yaml").write_text(yaml, encoding="utf8")
            spec = manifest(root, "deploy/deployment.yaml", "report-worker")
            self.assertEqual(spec["missing"], [])
            unit = spec["document"]["units"]["worker"]
            self.assertEqual(unit["provider"], "native")
            self.assertEqual(unit["bindings"], {"database": "db"})
            self.assertTrue(spec["document"]["dependencies"]["db"]["allocate"])

    def test_partial_matches_are_separate_scoped_and_limited(self):
        args = dict(query="Compose service nonexistent", doc="deployment", limit=1,
                    before=0, after=0)
        result = docs.lookup(args)
        self.assertEqual(result["items"], [])
        suggestion, = result["related"]
        self.assertEqual(suggestion["matched"], ["Compose", "service"])
        self.assertEqual(suggestion["doc"], "deployment")
        self.assertEqual(suggestion["text"].lower(), "compose")
        self.assertNotIn("cursor", result)
        self.assertNotIn("related", docs.lookup(dict(query="Compose service")))
        self.assertNotIn("related", docs.lookup(dict(query="nomatches nowhere")))

    def test_workflows_have_direct_lookups_without_project_identifiers(self):
        for terms, doc in (("本地 工作区 快照 来源", "guide"),
                           ("changes.inputs changes.selections", "guide"),
                           ("native 输入槽 bindings", "guide"),
                           ("Compose 同仓多应用 示例", "deployment"),
                           ("共享依赖 契约 示例", "deployment"),
                           ("deployment_inputs_required", "guide")):
            with self.subTest(terms=terms):
                result = docs.lookup(dict(query=terms, doc=doc, limit=1))
                hit, = result["items"]
                chapter = docs.lookup(dict(doc=doc, section=hit["section"]))
                self.assertTrue(all(term in chapter["text"] for term in terms.split()))
                self.assertNotIn("cursor", chapter)

    def test_catalog_and_exact_context(self):
        index = docs.lookup({})
        self.assertEqual({row["doc"] for row in index["items"]}, set(docs.DOCUMENTS))
        self.assertIn("deployment.yaml", index["guide"])
        page = docs.lookup(dict(query="同仓多应用", before=3, after=7, doc="deployment"))
        hit = page["items"][0]
        self.assertEqual(page["version"], index["version"])
        body = (docs.ROOT / hit["file"]).read_text(encoding="utf8")
        self.assertEqual(hit["text"], body[hit["start"]:hit["end"]])
        self.assertEqual(hit["text"][3:-7], "同仓多应用")
        self.assertEqual(hit["line"], body.count("\n", 0, hit["offset"]) + 1)
        self.assertIn("同仓多应用", hit["section"])
        self.assertEqual(docs.lookup(dict(query=".*[]"))["items"], [])

    def test_match_multiple_keywords_and_exact_zero_context(self):
        page = docs.lookup(dict(query="LOOM.EVENTS/STORE redis", doc="deployment",
                                before=0, after=0))
        self.assertTrue(page["items"])
        self.assertTrue(all(hit["text"] == "loom.events/store" for hit in page["items"]))
        self.assertFalse(docs.lookup(dict(query="redis nosuchotherword"))["items"])

    def test_paging_has_no_omissions_and_respects_budget(self):
        args = dict(doc="deployment", query="Compose", before=1000, after=1000, limit=10)
        offsets = []
        while True:
            page = docs.lookup(args)
            self.assertLessEqual(sum(len(h["text"]) for h in page["items"]), docs.MAX_PAGE)
            self.assertLess(len(docs.compact(page).encode()), 7500)
            offsets.extend(h["offset"] for h in page["items"])
            if not page.get("cursor"):
                break
            self.assertNotEqual(args.get("cursor"), page["cursor"])
            args.update(cursor=page["cursor"])
        body = (docs.ROOT / docs.DOCUMENTS["deployment"][1]).read_text(encoding="utf8")
        self.assertEqual(offsets, [m.start() for m in re.finditer("compose", body, re.I)])

    def test_read_by_offset_then_cursor(self):
        args = dict(doc="sharing", offset=6, length=65)
        parts = []
        while True:
            page = docs.lookup(args)
            parts.append(page["text"])
            if not page.get("cursor"):
                break
            self.assertEqual(page["end"], page["next_offset"])
            args.update(cursor=page["cursor"])
        self.assertEqual("".join(parts), docs.lookup(dict(doc="sharing"))["text"][6:])

    def test_every_section_is_addressable_and_stops_at_its_own_end(self):
        for info, body in docs._library()[0].values():
            spans = list(docs._sections(body, info["title"]))
            titles = [title for _, _, title in spans]
            self.assertEqual(len(set(titles)), len(titles))
            if len(body) > 2000:
                entry = next(i for i in docs.lookup({})["items"] if i["doc"] == info["doc"])
                self.assertEqual(entry["sections"], titles)
            for start, end, title in spans:
                page = docs.lookup(dict(doc=info["doc"], section=title))
                self.assertEqual(page["text"], body[start:end])
                self.assertEqual((page["start"], page["end"]), (start, end))
                self.assertNotIn("cursor", page)

    def test_multibyte_reads_fit_receipts_without_omission(self):
        body = "# 标题\n" + '中文🌐"\\\n' * 1400 + "# 结尾\n尾巴"
        library = {"test": (dict(doc="test", title="test", file="test.md"), body)}
        with patch.object(docs, "_library", return_value=(library, "test-version")):
            for args in [dict(doc="test", section="标题"), dict(doc="test", length=4000)]:
                parts = []
                while True:
                    page = docs.lookup(args)
                    self.assertLess(len(docs.compact(page).encode()), 7500)
                    self.assertTrue(page["text"])
                    parts.append(page["text"])
                    if "cursor" not in page:
                        break
                    self.assertNotEqual(page["cursor"], args.get("cursor"))
                    args["cursor"] = page["cursor"]
                self.assertGreater(len(parts), 1)
                self.assertEqual("".join(parts), body.split("# 结尾")[0] if "section" in args else body)

    def test_section_parameters_exclude_other_modes(self):
        for args in (dict(section="x"), dict(doc="guide", section=[]),
                     dict(doc="guide", section="not-a-section"),
                     dict(doc="guide", section="确认可用范围", offset=0),
                     dict(doc="guide", section="确认可用范围", length=50),
                     dict(doc="guide", section="确认可用范围", query="端口")):
            with self.subTest(args=args), self.assertRaises(Refusal):
                docs.lookup(args)

    def test_cursor_scope_and_document_change(self):
        args = dict(query="Redis", limit=1)
        cursor = docs.lookup(args)["cursor"]
        for extra in [dict(query="postgres"), dict(doc="deployment"), dict(before=10), dict(limit=2)]:
            with self.subTest(extra=extra), self.assertRaisesRegex(Refusal, "stale_cursor"):
                docs.lookup({**args, **extra, "cursor": cursor})
        library, _ = docs._library()
        with patch.object(docs, "_library", return_value=(library, "changed")):
            with self.assertRaisesRegex(Refusal, "stale_cursor"):
                docs.lookup(dict(args, cursor=cursor))

    def test_closed_corpus_and_strict_parameters(self):
        for args in (dict(doc="../site.json"), dict(doc=[]), dict(path="docs"),
                     dict(doc="guide", before=5), dict(query=""), dict(query="  "),
                     dict(query="."*101), dict(query="x", offset=0), dict(query="x", limit=True),
                     dict(query="x", before=-1), dict(query="x", after=1001),
                     dict(query="x", cursor="123"), dict(doc="guide", length=4001),
                     dict(doc="sharing", offset=10000), dict(doc="guide", length=0)):
            with self.subTest(args=args), self.assertRaises(Refusal):
                docs.lookup(args)

    def test_minimal_example_is_an_actual_deployable_manifest(self):
        from sdk.applications import candidates, compile_spec
        text = docs.lookup(dict(doc="deployment", length=4000))["text"]
        sample = re.findall(r"~~~(dockerfile|yaml)\n(.*?)~~~", text, re.S)
        with TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "Dockerfile").write_text(sample[0][1], encoding="utf8")
            (root / "deploy").mkdir()
            (root / "deploy/deployment.yaml").write_text(sample[1][1], encoding="utf8")
            row, = candidates(root, "hello-web")
            self.assertEqual(compile_spec(row)["missing"], [])
            self.assertEqual(row["manifest"]["endpoints"]["public"]["port"], 8080)
