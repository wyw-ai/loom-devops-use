"""Local enrollment, rotation and revocation must never imply Manager or host authority."""

import io
import json
import os
from pathlib import Path
import secrets
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from app import worker
from host import oi_binding as binding
from providers.oic import instance_ref
from sdk.contract import Refusal
from start import save


class Binding(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.grant = self.home / "worker.key"
        save(self.grant, secrets.token_hex(32))
        self.issuer = "ois_" + secrets.token_hex(16)
        self.ref = instance_ref("channel", "host", "loom-devops", "loom-devops")
        self.gid = "grant_" + secrets.token_hex(16)
        self.pair = f"paired:{self.gid}:{self.ref}"
        self.alias = f"consumer:{self.ref}:team.qa"
        self.policy = self.home / "grants.json"
        self.rec = dict(
            instance_id=self.issuer,
            instance_ref=self.ref,
            expected_identity=self.pair,
            channel="channel",
            host="host",
            package="loom-devops",
            app="loom-devops",
            registered=True,
            published=True,
            ready=True,
            connected=True,
        )
        self.ctx = dict(instance_ref=self.ref, access_identity=self.pair, ois_instance_id=self.issuer)
        self.cfg = dict(binding_file=str(self.policy))
        self.response = patch.object(binding, "exchange", return_value={"items": [{"kind": "application"}]})
        self.http = self.response.start()
        self.addCleanup(self.response.stop)

    def bind(self, **kw):
        options = dict(rec=self.rec, port=18761, grant_file=self.grant, actions=["inspect"], path=self.policy)
        return binding.bind(**dict(options, **kw))

    def test_exact_binding_and_revocation(self):
        with patch.object(Path, "home", return_value=self.home):
            self.assertEqual(self.bind(path=None)["visible_items"], 1)
            self.assertFalse(self.bind(path=None)["changed"])
            cfg, grant = worker.resolve({}, self.ctx, "inspect")
            self.assertEqual(cfg, {"port": 18761})
            self.assertEqual(grant["grant_id"], self.gid)
            path = worker.policy_path(self.issuer, self.ref)
            self.assertNotIn(self.grant.read_text(), path.read_text())
            self.assertEqual(binding.revoke(path, self.gid, None)["removed"], 1)
            self.assertEqual(binding.revoke(path, self.gid, None)["removed"], 0)
            with self.assertRaisesRegex(worker.BindingError, "access_denied"):
                worker.resolve({}, self.ctx, "inspect")

    def test_no_cross_scope_or_permission_union(self):
        self.bind()
        secondary = "connection:" + "a" * 64 + ":" + self.alias
        self.bind(rec=dict(self.rec, expected_identity=secondary), actions=["inspect", "history"])
        worker.resolve(self.cfg, dict(self.ctx, access_identity=secondary), "history")
        for ctx, action in [
            (self.ctx, "history"),
            (self.ctx, "apply"),
            (dict(self.ctx, instance_ref="inst-" + "a" * 30), "inspect"),
            (dict(self.ctx, ois_instance_id="another"), "inspect"),
            (dict(self.ctx, ois_instance_id=None), "inspect"),
            (dict(self.ctx, access_identity=self.alias), "inspect"),
            (dict(self.ctx, access_identity=secondary.replace("a" * 64, "b" * 64)), "inspect"),
            (dict(self.ctx, access_identity="anonymous:" + self.ref), "inspect"),
        ]:
            with self.subTest(ctx=ctx, action=action), self.assertRaises(worker.BindingError):
                worker.resolve(self.cfg, ctx, action)
        with self.assertRaisesRegex(worker.BindingError, "binding_mismatch"):
            worker.resolve(dict(self.cfg, port=12345), self.ctx, "inspect")
        with self.assertRaisesRegex(worker.BindingError, "binding_invalid"):
            worker.resolve(dict(self.cfg, allowed_callers=[]), self.ctx, "inspect")

    def test_failed_replacement_cannot_damage_live_binding(self):
        self.bind()
        old = self.policy.read_bytes()
        newer = self.home / "new.key"
        save(newer, secrets.token_hex(32))
        with self.assertRaisesRegex(Refusal, "requires_replace"):
            self.bind(grant_file=newer)
        self.http.side_effect = Refusal("denied")
        with self.assertRaisesRegex(Refusal, "manager_grant_denied"):
            self.bind(grant_file=newer, replace=True)
        self.assertEqual(old, self.policy.read_bytes())
        self.http.side_effect = None
        self.bind(grant_file=newer, replace=True)
        self.assertEqual(worker.resolve(self.cfg, self.ctx, "inspect")[1]["grant_file"], str(newer))

    def test_revoke_one_connection_of_multiple_with_same_alias(self):
        other = "connection:" + "a" * 64 + ":" + self.alias
        self.bind(rec=dict(self.rec, expected_identity=self.alias))
        rec = dict(self.rec, expected_identity=other)
        self.bind(rec=rec)
        with self.assertRaisesRegex(Refusal, "connection_required"):
            binding.revoke(self.policy, None, "team.qa")
        self.assertEqual(binding.revoke(self.policy, None, "team.qa", receipt=rec)["removed"], 1)
        worker.resolve(self.cfg, dict(self.ctx, access_identity=self.alias), "inspect")
        with self.assertRaisesRegex(worker.BindingError, "access_denied"):
            worker.resolve(self.cfg, dict(self.ctx, access_identity=other), "inspect")

    def test_mismatched_oic_reply_is_not_an_approval(self):
        args = SimpleNamespace(
            publication=None,
            grant_id="grant_" + "b" * 32,
            consumer_env=None,
            oic="oic",
            oic_config="client.yaml",
            connection="default",
            app="loom-devops",
        )
        result = SimpleNamespace(returncode=0, stdout=json.dumps(dict(self.rec, connection="default")).encode())
        with patch.object(binding.subprocess, "run", return_value=result):
            with self.assertRaisesRegex(Refusal, "publication_mismatch"):
                binding.publication(args)
            args.grant_id = self.gid
            self.assertEqual(binding.publication(args)["expected_identity"], self.pair)

    def test_duplicate_rules_and_missing_grant_rejected(self):
        self.bind()
        data = worker.read_policy(self.policy)
        save(self.policy, dict(data, grants=data["grants"] * 2))
        with self.assertRaisesRegex(worker.BindingError, "binding_invalid"):
            worker.resolve(self.cfg, self.ctx, "inspect")
        save(self.policy, data)
        self.grant.unlink()
        with self.assertRaisesRegex(worker.BindingError, "grant_unavailable"):
            worker.invoke(self.cfg, dict(handler="inspect", input={}, call_id="test", context=self.ctx))

    def test_manager_only_approval_does_not_overwrite_host_handoff(self):
        self.bind()
        data = worker.read_policy(self.policy)
        data["grants"][0]["host_grant_file"] = str(self.home / "host.key")
        data["host_port"] = 18762
        save(self.policy, data)
        with self.assertRaisesRegex(Refusal, "prepared_host_binding"):
            self.bind(replace=True)
        self.assertEqual(data, worker.read_policy(self.policy))

    def test_genuine_local_publication_required(self):
        receipt = self.home / "publication"
        args = SimpleNamespace(publication=receipt, grant_id=None, consumer_env=None)
        for delta in (
            dict(connected=False),
            dict(published=False),
            dict(instance_id=""),
            dict(host="wrong"),
            dict(package="other"),
            dict(channel="alt"),
        ):
            save(receipt, dict(self.rec, **delta))
            with self.assertRaises(Refusal):
                binding.publication(args)
        save(receipt, self.rec)
        self.assertEqual(binding.publication(args), self.rec)

    def test_unconfigured_bundle_is_diagnostic_not_an_authorization(self):
        output = io.BytesIO()
        frames = [
            dict(type="start", protocol=1),
            dict(
                type="invoke",
                call_id="trial",
                handler="inspect",
                input=dict(access_identity=self.pair),
                context=dict(self.ctx, ois_instance_id=None),
            ),
        ]
        stdin = io.BytesIO(b"".join(json.dumps(f).encode() + b"\n" for f in frames))
        with (
            patch("sys.stdin", SimpleNamespace(buffer=stdin)),
            patch("sys.stdout", SimpleNamespace(buffer=output)),
        ):
            worker.main()
        ready, denied = map(json.loads, output.getvalue().splitlines())
        self.assertEqual(ready["type"], "ready")
        self.assertEqual(denied["error"]["code"], "BINDING_REQUIRED")
        self.assertNotIn(self.gid, str(denied))

    @unittest.skipIf(os.name == "nt", "POSIX owner mode")
    def test_reject_world_readable_grant(self):
        self.grant.chmod(0o644)
        with self.assertRaisesRegex(Refusal, "private_manager_grant_required"):
            self.bind()
        self.http.assert_not_called()
