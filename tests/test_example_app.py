"""Exercise the optional example using the public interaction API and real HTTP."""
from contextlib import closing
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from urllib.parse import urlsplit

from executor.jobs import drain
from manager.api import call
from manager.example_app import _adapter, example, started
from manager.state import Store
from sdk.contract import ACTION_GROUP, Refusal, compact


def request(url, path="/health"):
    target = urlsplit(url)
    with closing(HTTPConnection(target.hostname, target.port, timeout=3)) as client:
        client.request("GET", path)
        response = client.getresponse()
        return response.status, response.read().decode("utf-8")


class Example(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)

    def test_opt_in_and_repeatable_setup(self):
        with started(self.home) as url:
            self.assertIsNone(url)
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual(example(self.home), example(self.home))
        source = self.home / "hello/sources/v1/deploy/content.json"
        source.write_text("changed")
        with self.assertRaisesRegex(Refusal, "example_source_changed"):
            example(self.home)
        self.assertEqual(source.read_text(), "changed")

    def test_adapter_refuses_unknown_input_and_changed_artifacts(self):
        example(self.home)
        root = self.home / "hello"
        self.assertFalse(_adapter(root, dict(action="run", unit="web")))
        self.assertFalse(_adapter(root, dict(action="build", revision="../", artifact="page")))
        build = dict(action="build", revision="v1", artifact="page")
        digest = _adapter(root, build)["digest"]
        with started(self.home) as url:
            args = dict(unit="web", artifact=digest)
            self.assertTrue(_adapter(root, dict(action="apply", **args))["ok"])
            (root / "artifacts" / digest).write_text("{}")
            self.assertEqual(request(url)[0], 503)
            with self.assertRaisesRegex(ValueError, "artifact_changed"):
                _adapter(root, dict(action="probe", **args))
            (root / "sources/v1/deploy/content.json").write_text("{}")
            self.assertFalse(_adapter(root, build))

    def test_launch_update_rollback_and_reopen(self):
        sources, slots = example(self.home)
        grant = dict(actions=list(ACTION_GROUP), approvals=["*"], projects=["hello"],
                     sources=["hello-example"], environments=["local"], deployments=["*"],
                     intents=["*"], audit=["*"])
        site = dict(version=1, sources=sources, grants=dict(operator=grant),
                    environments=dict(local=dict(slots=slots)))
        db = Store(self.home / "state")
        self.addCleanup(db.close)
        (db.path / "site.json").write_text(compact(site), encoding="utf-8")

        def invoke(action, **args):
            return call(db, "operator", "interaction." + action, args)

        def plan(intent, **args):
            item, = invoke("options", intent=intent, application="hello", environment="local")["items"]
            draft = invoke("preview", ref=item["ref"], **args)
            self.assertEqual(draft["state"], "ready", draft)
            return draft["plan_ref"]

        def execute(ref):
            job = invoke("apply", plan_ref=ref, confirm=True)
            drain(db)
            final = invoke("get_operation", operation_id=job["operation_id"])
            self.assertEqual(final["status"], "succeeded", final)
            return final

        with started(self.home) as url:
            self.assertTrue(url.startswith("http://127.0.0.1:"))
            ref = plan("launch")
            self.assertEqual(request(url)[0], 503)
            first = execute(ref)
            digest = db.get("release", first["release_id"])["artifacts"]["page"]
            status, body = request(url)
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body), dict(application="hello", status="ok",
                                                     version="v1", artifact=digest))
            self.assertIn("v1", request(url, "/")[1])
            self.assertEqual(request(url, "/active")[0], 404)
            execute(plan("update", revision="v2"))
            self.assertIn("v2", request(url, "/")[1])
            execute(plan("rollback"))
            self.assertEqual(request(url), (status, body))
        self.assertFalse((self.home / "hello/port").exists())
        with started(self.home) as url:
            self.assertEqual(request(url), (status, body))
            execute(plan("stop"))
            self.assertEqual(request(url)[0], 503)
        with started(self.home) as url:
            self.assertEqual(request(url)[0], 503)
            execute(plan("start"))
            self.assertEqual(request(url), (status, body))
            execute(plan("undeploy"))
            self.assertEqual(request(url)[0], 503)
