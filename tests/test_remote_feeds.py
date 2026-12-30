"""No live GitHub requests or container engines are needed."""
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from host import remote_feeds as feeds
from sdk.contract import Refusal
from sdk.manifest import snapshot


class Response(io.BytesIO):
    def __init__(self, payload=b"", status=200, redirect=None):
        super().__init__(payload)
        self.status = status
        self.length = len(payload)
        self.redirect = redirect

    def getheader(self, name, default=None):
        return self.redirect if name == "Location" else default


class ReleaseFeed(unittest.TestCase):
    def setUp(self):
        self.repo = "https://github.com/example/tool"
        self.sha = "1" * 40
        self.tag = "loom-ci-" + self.sha
        self.cfg = dict(kind="github_release", repository=self.repo, ref="main",
                        artifact="server", pin=self.sha)
        self.blob = b"service\n"
        self.source = dict(schema=1, repository=self.repo, commit=self.sha, artifact="server",
                           size=len(self.blob), sha256=hashlib.sha256(self.blob).hexdigest(),
                           dependencies={"loom-core": "2" * 40}, platform="linux/amd64")
        self.asset_url = "https://release-assets.githubusercontent.com/github-production-release-asset/41/" + \
                         "a0b9c4be-e2a7-4460-bdb4-bcddbab74836?example=1"

    def responses(self, redirect=None, manifest="source.json"):
        def asset(id_, name, data):
            return dict(id=id_, name=name, size=len(data), state="uploaded",
                        digest="sha256:" + hashlib.sha256(data).hexdigest(),
                        browser_download_url=f"{self.repo}/releases/download/{self.tag}/{name}")

        raw = json.dumps(self.source).encode()
        release = dict(tag_name=self.tag, target_commitish=self.sha, draft=False, prerelease=False,
                       assets=[asset(4, manifest, raw), asset(5, self.cfg["artifact"], self.blob)])
        docs = [dict(id=41, full_name=self.repo.split("github.com/")[1], private=False),
                dict(name="main", commit=dict(sha=self.sha)), release]
        return [Response(json.dumps(d).encode()) for d in docs] + [
            Response(raw), Response(status=302, redirect=redirect or self.asset_url), Response(self.blob)]

    def fetch(self, replies, **changes):
        requests = []
        self.requests = requests

        def connect(host, timeout):
            conn = Mock()
            conn.request.side_effect = lambda method, path, headers: requests.append((host, method, path, headers))
            conn.getresponse.return_value = replies.pop(0)
            return conn
        with patch.object(feeds, "HTTPSConnection", connect):
            return feeds.artifact({**self.cfg, **changes})

    def test_only_api_and_owning_repository_release_assets_receive_requests(self):
        item, data = self.fetch(self.responses())
        self.assertEqual((item, data), (self.source, self.blob))
        self.assertEqual([r[0] for r in self.requests], [feeds.API] * 5 + [feeds.CDN])
        self.assertEqual([r[2] for r in self.requests[:5]], [
            "/repos/example/tool", "/repos/example/tool/branches/main",
            "/repos/example/tool/releases/tags/" + self.tag,
            "/repos/example/tool/releases/assets/4", "/repos/example/tool/releases/assets/5"])
        self.assertNotIn("example=1", json.dumps(item))
        for _, method, _, headers in self.requests:
            self.assertEqual(method, "GET")
            self.assertEqual(set(headers), {"User-Agent", "Accept"})

    def test_oi_client_does_not_fall_back_to_server_manifest(self):
        self.repo = "https://github.com/wyw-ai/loom-oi"
        self.cfg.update(repository=self.repo, artifact="oic")
        self.source.update(repository=self.repo, artifact="oic")
        with self.assertRaisesRegex(Refusal, "missing_delivery"):
            self.fetch(self.responses())
        proof, data = self.fetch(self.responses(manifest="oic-source.json"))
        self.assertEqual((proof, data), (self.source, self.blob))
        self.source["artifact"] = "ois"
        with self.assertRaisesRegex(Refusal, "bad_delivery"):
            self.fetch(self.responses(manifest="oic-source.json"))

    def test_reject_unapproved_url_or_ref_before_network(self):
        for change in (dict(repository="https://bad.example/tool"), dict(repository=self.repo + "?query"),
                       dict(ref="../main"), dict(ref="test%2fmain"), dict(artifact="../server")):
            with self.subTest(change=change), self.assertRaises(Refusal):
                self.fetch([], **change)
            self.assertEqual(self.requests, [])

    def test_wrong_host_wrong_repository_or_second_redirect_stops(self):
        url = self.asset_url
        for target in (url.replace("https:", "http:"), url.replace("/41/", "/42/"),
                       url.replace(feeds.CDN, "example.org"), url.replace(feeds.CDN, feeds.CDN + ":8443"),
                       url.replace(feeds.CDN, feeds.CDN + "@example.org")):
            with self.subTest(redirect=target), self.assertRaises(Refusal):
                self.fetch(self.responses(target))
            self.assertEqual(len(self.requests), 5)
        replies = self.responses()
        replies[-1] = Response(status=302, redirect=url)
        with self.assertRaises(Refusal):
            self.fetch(replies)
        self.assertEqual(len(self.requests), 6)

    def test_release_or_manifest_drift_and_truncated_bytes(self):
        with self.assertRaises(Refusal):
            self.fetch(self.responses(), pin="3" * 40)
        for field, value in (("repository", "https://github.com/other/repo"), ("artifact", "other"),
                             ("commit", "2" * 40), ("sha256", "b" * 64), ("platform", "linux/arm64"),
                             ("size", 137438953472)):
            with self.subTest(field=field), patch.dict(self.source, {field: value}), self.assertRaises(Refusal):
                self.fetch(self.responses())
        for data in (b"short", self.blob + b"long", b"tampered"):
            replies = self.responses()
            replies[-1] = Response(data)
            with self.subTest(data=data), self.assertRaises(Refusal):
                self.fetch(replies)


class ApprovedImageFeed(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "deploy").mkdir()
        doc = dict(version=1, project="store",
                   artifacts=dict(db=dict(kind="image", source="offline", image="redis", version="7")),
                   units=dict(db=dict(provider="docker", artifact="db")))
        (self.root / "deploy/deployment.yaml").write_text(json.dumps(doc), encoding="utf8")
        self.record = dict(path=str(self.root), digest=snapshot(self.root), image_ref="redis@sha256:" + "b" * 64)
        self.src = dict(project="store", official="redis", revisions={"v7": self.record})
        self.cfg = dict(kind="image", location="redis", ref="v7")
        self.pins = {"redis:7": "sha256:" + "a" * 64}

    def test_reproducible_candidate_keeps_manifest_digest_and_image_id_separate(self):
        version, row = feeds.image(self.cfg, self.src, self.pins)
        self.assertTrue(version.startswith("img-"))
        self.assertEqual((version, row), feeds.image(self.cfg, self.src, self.pins))
        self.assertEqual(row["origin"]["artifact"], self.record["image_ref"])
        self.assertEqual(row["origin"]["sha256"], "a" * 64)
        self.assertEqual(row["digest"], self.record["digest"])
        self.assertNotIn("origin", self.record)

    def test_unapproved_image_tag_ref_and_snapshot_changes_are_rejected(self):
        for changes, pins in ((dict(ref="v8"), self.pins), (dict(location="another"), self.pins),
                              ({}, {}), ({}, {"redis:7": "latest"})):
            with self.subTest(changes=changes, pins=pins), self.assertRaises(Refusal):
                feeds.image({**self.cfg, **changes}, self.src, pins)
        with patch.dict(self.record, image_ref="other@sha256:" + "b" * 64), self.assertRaises(Refusal):
            feeds.image(self.cfg, self.src, self.pins)
        with patch.dict(self.src, retired=["v7"]), self.assertRaises(Refusal):
            feeds.image(self.cfg, self.src, self.pins)
        (self.root / "file").write_bytes(b"unreviewed")
        with self.assertRaises(Refusal):
            feeds.image(self.cfg, self.src, self.pins)
