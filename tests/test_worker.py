"""The worker must not forward an unbound or ambiguous grant to the manager."""
import io
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app import worker


class WorkerScope(unittest.TestCase):
    def test_inventory_without_host_points_application_search_to_the_manager(self):
        grant = dict(identity="trusted", instance_ref="example", actions=["inspect"])
        frame = dict(context=dict(access_identity="trusted", instance_ref="example"),
                     handler="inspect", input=dict(view="inventory"), call_id="test")
        config = dict(allowed_callers=[grant])
        with patch("app.worker.Path") as path:
            missing = worker.invoke(config, frame)
            self.assertEqual(missing["code"], "host_not_connected")
            self.assertEqual(missing["next"], "inspect")
            self.assertIn("inspect(query=", missing["hint"])
            self.assertIn("省略 view", missing["hint"])
            self.assertEqual(worker.invoke(config, dict(frame, input=dict(view="system")))["next"], "stop")
            path.assert_not_called()

    def test_require_exact_instance_identity_and_action(self):
        ctx = dict(instance_ref="inst-lab", access_identity="consumer:inst-lab:READ")
        grant = dict(instance_ref="inst-lab", identity=ctx["access_identity"], actions=["inspect"],
                     grant_file="/unused")
        with patch("app.worker.Path") as path:
            for context, grants in [
                (dict(vmcp_id="inst-lab", access_identity=ctx["access_identity"]), [grant]),
                (dict(ctx, instance_ref="inst-other"), [grant]),
                (dict(ctx, access_identity="other"), [grant]),
                (ctx, [dict(grant, actions=["history"])]),
                (ctx, [dict(grant, actions="inspect")]),
                (ctx, [grant, grant]),
            ]:
                with self.subTest(context=context, grants=grants):
                    with self.assertRaises((ValueError, KeyError)):
                        worker.invoke(dict(allowed_callers=grants), dict(context=context, handler="inspect"))
            path.assert_not_called()


class WorkerFrames(unittest.TestCase):
    def test_an_answer_above_the_frame_budget_becomes_a_typed_error(self):
        output = io.BytesIO()
        with patch("sys.stdout", SimpleNamespace(buffer=output)):
            worker.emit(type="result", call_id="call-1", result={"blob": "a" * (1 << 20)})
        answer = json.loads(output.getvalue())
        self.assertEqual(answer["type"], "error")
        self.assertEqual(answer["call_id"], "call-1")
        self.assertEqual(answer["error"]["code"], "RESULT_TOO_LARGE")

    def test_ready_offers_json_and_a_start_frame_may_fill_the_budget(self):
        start = json.dumps({
            "type": "start", "protocol": 1,
            "config": {"port": 18851, "allowed_callers": [], "note": "x" * (700 * 1024)},
        }).encode() + b"\n"
        invoke = json.dumps({
            "type": "invoke", "call_id": "call-1", "handler": "inspect",
            "input": {}, "context": {"access_identity": "identity", "vmcp_id": "workbench",
                                     "instance_ref": "instance"},
        }).encode() + b"\n"
        output = io.BytesIO()
        stdin = SimpleNamespace(buffer=io.BytesIO(start + invoke))
        with patch("sys.stdin", stdin), patch("sys.stdout", SimpleNamespace(buffer=output)), \
                patch.object(worker, "invoke", return_value={"ok": True}):
            self.assertIsNone(worker.main())
        ready, result = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(ready["type"], "ready")
        self.assertEqual(ready["result_formats"], ["json"])
        self.assertEqual(result["type"], "result")
        self.assertEqual(result["result"], {"ok": True})


class DistributionResults(unittest.TestCase):
    @staticmethod
    def envelope(data):
        encode = lambda x: json.dumps(x, ensure_ascii=False, separators=(",", ":"))
        return len(encode(dict(_meta=dict(call_id="call_"+"a"*32),isError=False,
                               content=[dict(type="text",text=encode(data))],structuredContent=data)).encode())

    def test_confirmation_and_pins_fit_without_note_access(self):
        meta = dict(publisher="example",repository="https://github.com/example/sample",
                    builder="a"*40,builder_repository="example/build",run_id=12345678901)
        items=[]
        for platform in ("windows","linux"):
            base=dict(meta,arch="amd64",platform=platform,commit="b"*40,version="2026.1226.1010",
                      previous="2026.1226.1009",status="succeeded")
            items.append(dict(base,application="editor",kind="app",sha256="c"*64))
            items.append(dict(base,application="office",kind="bundle",sha256="d"*64,
                              derived_from="e"*64,trigger_sha256="c"*64,
                              packages=[dict(publisher="example",name=name,version="2026.1226.1010",
                                             sha256="c"*64) for name in ["editor","format","tools","reader"]]))
        op=dict(registry="test",application="editor",version="2026.1226.1010",action="distribute",
                status="succeeded",operation_id="dist-op-"+"a"*32,plan_ref="dist-plan-"+"b"*32,
                items=items,commit="b"*40,platforms=["linux","windows"],dependents=["office"],
                repository=meta["repository"],key="1"*64,fingerprint="2"*64,
                created=1800000000000,finished=1800000000010,hint="请回查发行版本和依赖。",next="inspect")
        self.assertGreater(self.envelope(op),8192)
        result=worker.distribution_result(op)
        self.assertLess(self.envelope(result),8192)
        for key in ("operation_id","plan_ref","commit","status"):
            self.assertEqual(result[key],op[key])
        for original,short in zip(items,result["items"]):
            self.assertEqual(dict(short,**{k:result[k] for k in meta}),original)
        items[-1]["repository"]="https://github.com/example/another"
        mixed=worker.distribution_result(op)
        self.assertEqual(mixed["items"][-1]["repository"],items[-1]["repository"])
        unrelated=dict(plan_ref="plan-123",items=items)
        self.assertIs(worker.distribution_result(unrelated),unrelated)

    def test_history_points_to_receipts_and_keeps_cursor(self):
        row=dict(action="distribute", application="editor", operation_id="dist-op-1",
                 items=[dict(packages=["details"*2000])], status="succeeded", platforms=["linux"])
        history=worker.distribution_result(dict(items=[row],cursor="5"))
        self.assertEqual(history["cursor"], "5")
        self.assertEqual(history["items"][0]["operation_id"], "dist-op-1")
        self.assertNotIn("items",history["items"][0])
        self.assertEqual(history["next"],"get_operation")
        args=dict(view="distribution",cursor="5")
        self.assertEqual(worker.distribution_input("history",args),dict(args,limit=5))
        self.assertEqual(worker.distribution_input("history",dict(args,limit=1)),dict(args,limit=1))
        self.assertEqual(worker.distribution_input("inspect",{}),{})
