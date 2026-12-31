"""Contract tests for native processes and isolated runtime adapters."""
from contextlib import ExitStack
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import yaml

from host import seed_sandbox, seed_stack
from sdk.contract import Refusal
from sdk.manifest import snapshot
from start import save


class NativeStackTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "devops"
        self.root.mkdir()
        self.source = self.base / "src"
        self.source.mkdir()
        self.stack = seed_stack.Stack(self.root, {}, "example")
        self.addCleanup(self.stack.close)

    def test_gateway_probe_uses_managed_page_credential(self):
        release = self.base / "gateway"
        release.mkdir()
        binary = self.base / "magpie"
        binary.write_bytes(b"gateway")
        save(release / "runtime.json", dict(executable=seed_stack.sha(binary)))
        with ExitStack() as stack:
            stack.enter_context(patch.object(seed_stack, "MAGPIE", binary))
            http = stack.enter_context(patch.object(seed_stack, "HTTPConnection")).return_value
            http.getresponse.return_value.status = 200
            start = stack.enter_context(patch.object(self.stack, "_start"))
            start.return_value.poll.return_value = None
            self.stack._magpie(stack, self.root, release)()
            expected = start.call_args.args[-1]["MAGPIE_WEB_KEY"]
            http.request.assert_called_once_with("GET", "/", headers={"Cookie": "magpie_web_3430=" + expected})

    def test_provider_diagnostics_are_bounded(self):
        from providers import runtime
        for why, expected in [("service_not_ready", "service_not_ready"),
                              ("runtime_download_failed", "runtime_download_failed"),
                              ("runtime_digest_mismatch", "runtime_digest_mismatch"),
                              ("runtime_platform_unavailable", "runtime_platform_unavailable"),
                              ("do not forward", "provider_rejected")]:
            with patch.object(runtime, "command", return_value=json.dumps(dict(ok=False, code=why))):
                with self.assertRaises(Refusal) as e:
                    runtime.adapter(dict(argv=["test"]), "probe", {})
                self.assertEqual(e.exception.code, expected)

    def test_store_runtime_failure_guidance(self):
        from manager import interaction, store
        for code in ("runtime_download_failed", "runtime_digest_mismatch", "runtime_platform_unavailable",
                     "provider_rejected"):
            with patch.object(store, "interact", return_value=dict(status="failed", code=code)):
                result = interaction.interact(None, "agent", "get_operation", dict(operation_id="store-op-example"))
            self.assertEqual(result.get("hint"), interaction.RUNTIME_HINTS.get(code))

    def test_private_channel_is_stable_and_bound_to_realm(self):
        profile = seed_stack.oi_profile(self.root, "example")
        self.assertEqual(seed_stack.oi_profile(self.root, "example"), profile)
        self.assertNotEqual(profile["env"]["ONE_LAB_ACCESS"], profile["env"]["ONE_LAB_CLIENT"])
        for row in profile["grants"]:
            if row["app"] == "shell":
                self.assertEqual(row["access"]["credential_env"], "ONE_LAB_ACCESS")
                self.assertEqual(row["channel"], "personal")
        with self.assertRaises(Refusal):
            seed_stack.oi_profile(self.root, "other")

    def test_diagram_build_is_repeatable_and_preserves_source(self):
        for part in ("core", "tools"):
            (self.source / part).mkdir()
            (self.source / part / "index").write_text(part)
        for part in ("worker.py", "oiapp.py"):
            (self.source / part).write_text("# source\n")
        save(self.source / "app.yaml", {"app": {"code": "diagram-use"},
                                        "runtime": {"command": ["python", "./worker.py"]}})
        before = snapshot(self.source)
        digest = self.stack.build("diagram", self.source, "renderer")
        self.assertEqual(digest, self.stack.build("diagram", self.source, "renderer"))
        release = self.base / "services/diagram" / digest
        self.assertEqual(snapshot(release), digest)
        self.assertEqual(snapshot(self.source), before)
        doc = yaml.safe_load((release / "app.yaml").read_text("utf8"))
        self.assertEqual(doc["runtime"]["command"][-1], "./transport.py")
        (release / "worker.py").write_text("# modified\n")
        with self.assertRaises(Refusal):
            self.stack.execute("diagram", self.source, dict(action="apply", unit="renderer", artifact=digest))

    def test_diagram_release_includes_only_indexed_documentation(self):
        for part in ("core", "tools", "docs"):
            (self.source / part).mkdir()
        for part in ("worker.py", "oiapp.py"):
            (self.source / part).write_text("# source\n")
        save(self.source / "app.yaml", {"app": {"code": "diagram-use"},
                                        "docs": {"index": "docs/index.yaml"},
                                        "runtime": {"command": ["python", "./worker.py"]}})
        save(self.source / "docs/index.yaml", {"documents": [
            {"id": "start", "title": "Guide", "file": "getting-started.md"},
            {"id": "choose", "title": "Choose", "file": "choose-diagram.md", "actions": ["guide", "example"]}]})
        (self.source / "docs/getting-started.md").write_text("Read me")
        (self.source / "docs/choose-diagram.md").write_text("Choose a diagram")
        (self.source / "docs/private.md").write_text("Draft")
        digest = self.stack.build("diagram", self.source, "renderer")
        docs = self.base / "services/diagram" / digest / "docs"
        self.assertEqual({p.name for p in docs.iterdir()}, {"index.yaml", "getting-started.md", "choose-diagram.md"})
        self.assertEqual((docs / "getting-started.md").read_text(), "Read me")
        self.assertEqual((docs / "choose-diagram.md").read_text(), "Choose a diagram")

    def test_processes_stop_in_dependency_order(self):
        order = []
        for name in ("lab", "one"):
            stack = ExitStack()
            stack.callback(order.append, name)
            self.stack.started[name] = ("digest", stack, None)
        with self.assertRaises(Refusal):
            self.stack._stop("lab")
        self.stack.close()
        self.stack.close()
        self.assertEqual(order, ["one", "lab"])

    @patch.dict(os.environ, LOOM_REDIS_URL="redis://redis")
    def test_durable_storage_must_be_a_local_allocation(self):
        folder = self.root / "allocations"
        folder.mkdir()
        allocation = folder / ("alloc-" + "f" * 24 + ".url")
        save(allocation, "postgres://postgres/chat")
        args = dict(binding_files=dict(chat_storage=str(allocation)),
                    bindings=dict(db=dict(allocation=allocation.stem)))
        self.assertEqual(seed_stack._one_urls(self.root, args), ("postgres://postgres/chat", "redis://redis"))
        with self.assertRaises(Refusal):
            seed_stack._one_urls(self.root, {**args, "bindings": {"db": {"allocation": "alloc-" + "a" * 24}}})

    def test_renderer_uses_only_isolated_toolchain_and_scratch(self):
        revision = "c" * 64
        path = self.base / "renderers" / revision / "tools/render.mjs"
        path.parent.mkdir(parents=True)
        path.touch()
        req = dict(version=revision, argv=["node", "/app/tools/render.mjs", "/work/input.json", "/out"])
        with patch.object(seed_sandbox, "BUS", self.base):
            cmd, env = seed_sandbox.render_command(req, self.root)
            self.assertEqual(cmd, ["node", path, self.root / "input.json", self.root / "out"])
            self.assertNotIn("DEEPSEEK_API_KEY", env)
            with self.assertRaises(ValueError):
                seed_sandbox.render_command({**req, "argv": ["node", "-e", "exit()"]}, self.root)
            with self.assertRaises(ValueError):
                seed_sandbox.render_command({**req, "version": "../path"}, self.root)
