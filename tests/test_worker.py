"""The worker must not forward an unbound or ambiguous grant to the manager."""
import io
import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app import worker


class WorkerScope(unittest.TestCase):
    def test_store_preview_forwards_declared_inputs_and_selections(self):
        from sdk.generate import TOOLS

        self.assertEqual(worker.ACTIONS["preview"], TOOLS["preview"])
        changes = worker.ACTIONS["preview"]["input_schema"]["properties"]["changes"]
        self.assertTrue(changes["additionalProperties"])  # Shared by other intents.
        fields = changes["properties"]
        self.assertEqual(fields["selections"]["additionalProperties"]["type"], "string")
        value = fields["inputs"]["additionalProperties"]["additionalProperties"]
        self.assertEqual((value["type"], value["maxLength"]), ("string", 96))
        self.assertRegex("runner-1", value["pattern"])
        self.assertNotRegex("not an id", value["pattern"])

        args = dict(ref="store-choice-example", changes=dict(
            selections={"db": "reuse-1"}, inputs={"notify": {"agent_id": "runner-1"}}))
        frame = dict(context=dict(access_identity="trusted", instance_ref="example"), handler="preview",
                     input=args, call_id="preview-1")
        grant = dict(identity="trusted", instance_ref="example", actions=["preview"], grant_file="/unused")
        plan = dict(state="ready", steps=[dict(id="db", kind="app", action="reuse"),
                                          dict(id="registry/notify", kind="registry", action="build"),
                                          dict(id="notify", kind="oiapp", action="install", requires=["db"])])
        with patch("app.worker.Path") as path, patch("app.worker.urllib.request.build_opener") as client:
            path.return_value.is_symlink.return_value = False
            path.return_value.read_text.return_value = "test"
            client.return_value.open.return_value = io.BytesIO(json.dumps(plan).encode())
            self.assertEqual(worker.invoke(dict(allowed_callers=[grant], port=8850), frame), plan)
            request = client.return_value.open.call_args.args[0]
            self.assertEqual(json.loads(request.data), dict(action="interaction.preview", input=args,
                                                          request_id="preview-1"))

    def test_field_hints_on_blocked_and_http_error_never_echo_input(self):
        ctx = dict(access_identity="trusted", instance_ref="example")
        grant = dict(identity="trusted", instance_ref="example", actions=["preview"], grant_file="/unused")
        config = dict(allowed_callers=[grant], port=8850)
        frame = dict(context=ctx, handler="preview", input={}, call_id="test")
        for status in (200, 400):
            with self.subTest(status=status), patch("app.worker.Path") as path, patch(
                    "app.worker.urllib.request.build_opener") as client:
                path.return_value.is_symlink.return_value = False
                path.return_value.read_text.return_value = "test"
                detail = dict(missing=["ref"], unexpected_count=1, extra=["untrusted-key"],
                              message="untrusted-value")
                if status == 200:
                    detail.update(state="blocked", code="invalid_fields")
                    client.return_value.open.return_value = io.BytesIO(json.dumps(detail).encode())
                else:
                    detail.update(error="invalid_fields")
                    client.return_value.open.side_effect = worker.urllib.error.HTTPError(
                        "http://127.0.0.1", 400, "", {}, io.BytesIO(json.dumps(detail).encode()))
                result = worker.invoke(config, frame)
                self.assertEqual(result["missing"], ["ref"])
                self.assertIn("ref", result["allowed_fields"])
                self.assertEqual(result["unexpected_count"], 1)
                self.assertNotIn("untrusted", str(result))
                self.assertNotIn("extra", result)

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
            system = worker.invoke(config, dict(frame, input=dict(view="system")))
            self.assertEqual(system["next"], "inspect")
            self.assertEqual(system["suggested_input"], {"view":"manager"})
            self.assertEqual(system["scope"], "host")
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


class OperationWait(unittest.TestCase):
    def test_one_call_waits_only_on_the_original_read(self):
        pending = dict(status="queued", operation_id="op-1")
        frame = dict(handler="get_operation", input=dict(plan_ref="p"))
        done = dict(pending, status="succeeded")
        event = threading.Event()
        with patch.object(worker, "invoke", side_effect=[pending, dict(pending,status="running"), done]) as invoke, \
                patch.object(event, "wait", return_value=False) as wait:
            self.assertEqual(worker.wait_for_operation({},frame,event), done)
            self.assertEqual(wait.call_count, 2)
            self.assertTrue(all(call.args[1] is frame and call.kwargs["timeout"] <= 5
                                for call in invoke.call_args_list))

    def test_multi_step_progress_fits_short_consumer_request(self):
        event = threading.Event()
        clock = [0]
        def elapse(seconds):
            clock[0] += seconds
            return False

        pending = dict(status="running", operation_id="op-progress", steps=[{"status":"running"}])
        with patch.object(worker, "invoke", return_value=pending), \
                patch.object(worker.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(event, "wait", side_effect=elapse):
            self.assertEqual(worker.wait_for_operation({}, {}, event), pending)
        self.assertGreater(clock[0], 0)
        self.assertLessEqual(clock[0], 10)

    def test_terminal_and_unconfirmed_states_return_without_polling(self):
        for status in ("failed","unknown","not_accepted","cancelled","succeeded"):
            with patch.object(worker, "invoke", return_value=dict(status=status,operation_id="op-1")) as invoke:
                self.assertEqual(worker.wait_for_operation({}, {}, threading.Event())["status"], status)
                self.assertEqual(invoke.call_count, 1)

    def test_cancel_and_deadline_bound_the_wait(self):
        event = threading.Event()
        with patch.object(worker,"invoke",return_value=dict(status="running",operation_id="op-1")) as invoke, \
                patch.object(worker,"WAIT_SECONDS",1):
            self.assertEqual(worker.wait_for_operation({}, {}, event)["status"],"running")
            event.set()
            self.assertIsNone(worker.wait_for_operation({}, {}, event))
            self.assertEqual(invoke.call_count,1)


class WorkerFrames(unittest.TestCase):
    def test_busy_remains_an_error_with_a_read_only_next_step(self):
        stream = io.BytesIO(b'{"type":"start","protocol":1}\n'
                            b'{"type":"invoke","call_id":"probe","handler":"healthcheck"}\n')
        with patch("sys.stdin", SimpleNamespace(buffer=stream)), patch.object(worker, "emit") as send, \
                patch.object(worker, "invoke", return_value=dict(error="busy")):
            worker.main()
        frame = send.call_args.kwargs
        self.assertEqual((frame["type"], frame["error"]["code"]), ("error", "BUSY"))
        self.assertIn("get_operation", frame["error"]["message"])

    def test_wait_does_not_block_another_call_and_cancel_stops_it(self):
        entered, stopped = threading.Event(), threading.Event()
        frame = dict(type="invoke", call_id="wait", handler="get_operation")

        def watch(config, request, cancel):
            entered.set()
            if cancel.wait(2):
                stopped.set()
            return dict(status="running")

        class Input:
            def readline(self, limit):
                return b'{"type":"start","protocol":1}'

            def __iter__(self):
                yield json.dumps(frame)
                if not entered.wait(2):
                    raise AssertionError("wait not started")
                yield json.dumps(dict(frame, call_id="other", handler="inspect"))
                yield json.dumps(dict(type="cancel",call_id="wait"))
                if not stopped.wait(2):
                    raise AssertionError("worker did not cancel wait")

        with patch("sys.stdin", SimpleNamespace(buffer=Input())), patch.object(worker, "emit") as send, \
                patch.object(worker, "wait_for_operation", side_effect=watch), \
                patch.object(worker, "invoke", return_value=dict(ok=True)):
            worker.main()
        self.assertEqual([call.kwargs.get("call_id") for call in send.call_args_list], [None,"other"])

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
