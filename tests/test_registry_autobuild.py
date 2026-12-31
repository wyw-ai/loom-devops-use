"""Offline end-to-end registry builds. Real git, executor subprocess, candidate inbox and plans."""
import io
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

from catalog import build, registry_build, registry_lane


class SourceBuildTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = root = Path(scratch.name)
        self.repo = root / "loom-oi"
        self.repo.mkdir()
        for name in ("art", "spool"):
            (root / name).mkdir()
        build.git(self.repo, "init", "-q", "-b", "main")
        self.apps = ["obsidian", *build.CHILDREN]
        self.rule = dict(repository="fixture/loom-oi", source_path=str(self.repo), visibility="private",
                         channels=["local"], app=self.apps, bundle=["workspace"],
                         managed=["app/" + n for n in self.apps] + ["bundle/workspace"])
        self.config = dict(argv=[sys.executable, "-Bu", str(Path(registry_build.__file__).resolve())],
                           repositories=["loom-oi"])
        self.policy = dict(publisher="local", spool=str(root / "spool"), directory=str(root / "art"),
                           source_build=self.config, repositories={"loom-oi": self.rule})
        self.site = registry_lane.Publisher(self.policy)

    def source(self, files):
        for name, text in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        build.git(self.repo, "add", ".")
        build.git(self.repo, "-c", "user.name=Fixture", "-c", "user.email=t@example.invalid",
                  "commit", "--no-gpg-sign", "-qm", "Fixture")
        return build.git(self.repo, "rev-parse", "HEAD")

    def offer(self, app="obsidian", kind="app"):
        row, = self.site.request(dict(action="build_options", application=app, package_kind=kind))["items"]
        return row

    def run_job(self, row, oid="1"):
        args = dict(key=row["key"], operation_id="reg-build-op-" + oid * 32)
        self.assertEqual("queued", self.site.request(dict(action="build_submit", **args))["status"])
        self.assertIn(self.site.request(dict(action="build_submit", **args))["status"],
                      {"queued", "running", "succeeded"})
        for _ in range(600):
            result = self.site.request(dict(action="build_status", **args))
            if result["status"] not in ("running", "queued"):
                self.assertEqual(result["status"], "succeeded", result)
                self.assertEqual(result, self.site.request(dict(action="build_submit", **args)))
                return result
            time.sleep(0.025)
        self.fail("executor timed out")

    def test_build_from_pinned_git_tree_and_rebuild_newer_than_pending(self):
        commit = self.source({"apps/obsidian/app.yaml": "app: {code: obsidian}\nruntime: {command: [python, worker.py]}",
                              "apps/obsidian/worker.py": "print(4)"})
        first = self.offer()
        self.assertEqual(first, self.offer())
        self.assertEqual(first["commit"], commit)
        self.assertNotIn(str(self.repo), json.dumps(first))
        self.source({"apps/obsidian/worker.py": "print(9)"})
        job = self.run_job(first)
        self.assertEqual({r["platform"] for r in job["items"]}, {"windows", "linux"})
        for artifact in job["items"]:
            with zipfile.ZipFile(self.site.inbox / (artifact["sha256"] + ".zip")) as f:
                self.assertEqual(f.read("worker.py"), b"print(4)")
        row, = self.site.inventory()[0]["choices"]
        self.assertEqual(row["commit"], commit)
        self.assertGreater(registry_lane.version(dict(manifest=self.offer())),
                           registry_lane.version(dict(manifest=first)))
        self.assertFalse(self.site.released())

    def test_restart_replays_original_job_even_after_partial_intake(self):
        commit = self.source({"apps/obsidian/app.yaml": "app: {code: obsidian}\nruntime: {command: [python, worker.py]}",
                              "apps/obsidian/worker.py": "print(4)"})
        first = self.offer()
        result = self.run_job(first)
        request = dict(action="build_status", key=first["key"], operation_id="reg-build-op-" + "1" * 32)
        # Recreate the exact durable state after one platform was staged and
        # the publisher went away before writing its terminal checkpoint.
        jobfile = self.site.builder().work / (request["operation_id"] + ".json")
        job = json.loads(jobfile.read_bytes())
        job.pop("items")
        registry_lane.save(jobfile, dict(job, status="running"))
        entry = next(self.site.pending())
        registry_build.candidates.metadata(self.site.inbox, entry).unlink()
        self.source({"apps/obsidian/worker.py": "print(9)"})
        self.site = registry_lane.Publisher(self.policy)
        self.site.recover()
        for _ in range(300):
            status = self.site.request(request)
            if status["status"] != "running":
                break
            time.sleep(0.025)
        self.assertEqual(result, status)
        self.assertEqual([row["commit"] for row in self.site.pending()], [commit, commit])
        self.assertFalse(self.site.released())

    def test_disallowed_recipes_and_unpinned_jobs_never_run(self):
        self.assertEqual([], self.site.request(dict(action="build_options", application="unknown"))["items"])
        self.config["packages"] = ["bundle/workspace"]
        self.assertEqual([], self.site.request(dict(action="build_catalog"))["items"])
        with self.assertRaisesRegex(ValueError, "stale_option"):
            self.site.request(dict(action="build_submit", key="a" * 64,
                                   operation_id="reg-build-op-" + "1" * 32))
        with self.assertRaisesRegex(ValueError, "invalid_candidate"):
            self.site.request(dict(action="build_submit", key="a" * 64, operation_id="../../bad"))

    def test_public_zip_checks_commit_and_limits_input_files(self):
        commit = "a" * 40
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as z:
            z.writestr(f"loom-oi-{commit}/apps/obsidian/app.yaml", "app: {code: obsidian}")
            z.writestr(f"loom-oi-{commit}/extra", "not allowed")
        with patch("urllib.request.urlopen", side_effect=lambda *a, **kw: io.BytesIO(data.getvalue())):
            registry_build._snapshot("fixture/loom-oi", commit, self.root, self.repo, {"apps/obsidian"})
            self.assertTrue((self.repo / "apps/obsidian/app.yaml").exists())
            self.assertFalse((self.repo / "extra").exists())
            (self.root / "source.zip").unlink()
            with self.assertRaisesRegex(ValueError, "invalid_candidate"):
                registry_build._snapshot("fixture/loom-oi", "b" * 40, self.root, self.repo, {"apps/obsidian"})

    def test_public_executor_replays_reviewed_github_archive_without_credentials(self):
        del self.rule["source_path"]
        self.rule["visibility"] = "public"
        commit = "e" * 40
        with patch("urllib.request.urlopen", return_value=io.BytesIO(commit.encode())) as get:
            row = self.offer()
        self.assertEqual(get.call_args.args[0].full_url,
                         "https://api.github.com/repos/fixture/loom-oi/commits/main")
        task = dict(publisher=row["publisher"], platforms=row["platforms"], commit=commit,
                    source="fixture/loom-oi", recipe="obsidian", version=row["version"])
        source, output = io.BytesIO(), io.BytesIO()
        with zipfile.ZipFile(source, "w") as z:
            z.writestr(f"loom-oi-{commit}/apps/obsidian/app.yaml",
                       "app: {code: obsidian}\nruntime: {command: [python, worker.py]}\n"
                       "docs: {index: docs/catalog.yml}")
            z.writestr(f"loom-oi-{commit}/apps/obsidian/worker.py", "pass")
            z.writestr(f"loom-oi-{commit}/apps/obsidian/docs/catalog.yml",
                       "documents: [{id: intro, title: Introduction, file: intro.txt}]")
            z.writestr(f"loom-oi-{commit}/apps/obsidian/docs/intro.txt", "Published")
            z.writestr(f"loom-oi-{commit}/apps/obsidian/docs/private.txt", "Not published")
        source.seek(0)
        with patch("urllib.request.urlopen", return_value=source) as get:
            registry_build.execute(task, output)
        self.assertEqual(get.call_args.args[0], "https://codeload.github.com/fixture/loom-oi/zip/" + commit)
        output.seek(0)
        rows = registry_build._read_output(output, self.root, dict(row, repo="loom-oi"), self.policy)
        self.assertEqual([item["commit"] for item in rows], [commit, commit])
        for item in rows:
            with zipfile.ZipFile(self.root / (item["sha256"] + ".zip")) as z:
                self.assertEqual(set(z.namelist()), {"app.yaml", "worker.py", "docs/catalog.yml", "docs/intro.txt"})
        self.assertFalse(list(self.site.pending()))

    def test_first_bundle_then_member_update_and_reuse(self):
        # Simulate the native compiler only; all manifests, ZIPs and pins are real.
        self.config["argv"] = [sys.executable, "-B", "-c",
            "import sys,json;sys.path.insert(0,sys.argv[1]);import registry_build as w;"
            "w.build.native=lambda *a:b'worker';w.execute(json.load(sys.stdin),sys.stdout.buffer)",
            str(Path(registry_build.__file__).parent)]
        paths = {"go.mod": "module test", "go.sum": "", "internal/protocol/dummy": "x",
                 "scripts/workspace/bundle.yaml": json.dumps(dict(version=1, bundle=dict(code="workspace"),
                     packages=[dict(path="./apps/" + n + "/app.yaml") for n in build.CHILDREN]))}
        for name in build.CHILDREN:
            pattern = "app.yaml.tmpl" if name == "shell" else "app.yaml"
            paths[f"apps/{name}/{pattern}"] = json.dumps(dict(
                version=1, app=dict(code=name), runtime=dict(command=["./runtime/oiapp-" + name])))
        self.source(paths)
        result = self.run_job(self.offer("workspace", "bundle"))
        self.assertEqual(len(result["items"]), 10)
        def publish(name, kind):
            choice, = [x for x in self.site.inventory()[0]["choices"]
                       if x["application"] == name and x["kind"] == kind]
            plan = self.site.plan(choice["key"])
            entries = json.loads((self.site.work / (plan["fingerprint"] + ".json")).read_bytes())["entries"]
            for row in entries:
                sha = row["sha256"]
                (self.site.art / (sha + ".zip")).write_bytes((self.site.work / (sha + ".zip")).read_bytes())
                registry_lane.save(self.site.art / (sha + ".json"), row)
                path = self.site.art / "access.json"
                acl = json.loads(path.read_bytes()) if path.exists() else {}
                acl[sha] = self.rule["channels"]
                registry_lane.save(path, acl)
            return entries
        for name in build.CHILDREN:
            publish(name, "app")
        publish("workspace", "bundle")
        self.run_job(self.offer("filesystem"), "2")
        entries = publish("filesystem", "app")
        self.assertEqual([x["kind"] for x in entries], ["app", "app", "bundle", "bundle"])
        reused = self.run_job(self.offer("workspace", "bundle"), "3")
        self.assertEqual(len(reused["items"]), 2)
        publish("workspace", "bundle")


if __name__ == "__main__":
    unittest.main()
