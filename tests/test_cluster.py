"""Independent site connections exercise elections, outbox and final-write fences."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from manager import cluster, fabric
from manager.state import Store
from sdk.contract import Refusal, compact, digest


class Handoff(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.a = Store(Path(tmp.name))
        self.addCleanup(self.a.close)
        self.b = self.a.reopen()
        self.addCleanup(self.b.close)
        self.site = self.a.site_id
        self.a.path.joinpath("site.json").write_text('{"version":1}', encoding="utf8")
        fabric.initialize(self.a)
        patcher = patch.dict(os.environ, LOOM_CLUSTER_NODES="a,b")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.op = dict(operation_id="op-x", plan_ref="plan-x", status="running",
                       action="publish", steps=[], rollout=dict(verb="switch",
                       remaining=["b","a"], done=[], artifact="c"*64, baseline="d"*64))
        self.a.put("plan", "plan-x", {"site_hash":digest(self.a.site())})

    def scalar(self, query):
        return self.b.db.execute(query, (self.site,)).fetchone()[0]

    def takeover(self):
        with self.b.atomic():
            self.assertIsNone(fabric.elected(self.b, "b", "peer"))
            self.b.db.execute("UPDATE loom_devops.coordinator SET expires_at=clock_timestamp() "
                              "WHERE site_id=%s", (self.site,))
            self.assertEqual(fabric.elected(self.b, "b", "peer"), 2)

    def dispatch(self):
        with self.a.atomic():
            self.assertEqual(fabric.elected(self.a, "a", "original"), 1)
            cluster._send(self.a, self.op, "a", 1)
            self.key = self.op["rollout"]["request"]
            self.a.db.execute("""
                INSERT INTO loom_devops.executions(site_id,request_id,operation_id,target,artifact,
                owner,epoch,status) SELECT site_id,request_id,operation_id,target,artifact,owner,
                epoch,'running' FROM loom_devops.dispatch WHERE site_id=%s""", (self.site,))

    def guard(self):
        with self.a.atomic():
            fabric.authorize_target(self.a,"b",self.key,1,"c"*64)

    def test_write_and_outbox_abort_together(self):
        with self.assertRaises(Refusal):
            with self.a.atomic():
                self.a.put("operation", "op-x", dict(self.op,status="queued"))
                self.assertIsNone(self.b.get("operation", "op-x", False))
                fabric.emit(self.a,"event","manager","observer","op-x-queued",dict(changed=True))
        self.assertIsNone(self.b.get("operation", "op-x", False))
        self.assertEqual(self.scalar("SELECT count(*) FROM loom_devops.bus_outbox WHERE site_id=%s"),0)

    def test_stale_process_cannot_switch_after_takeover(self):
        self.dispatch()
        self.takeover()
        with self.assertRaisesRegex(Refusal, "stale_dispatch"):
            self.guard()
        with self.b.atomic():
            cluster._advance(self.b,self.b.get("operation", "op-x"), "b", 2)
        with self.assertRaisesRegex(Refusal, "stale_dispatch"):
            self.guard()
        self.assertEqual(self.scalar("SELECT epoch FROM loom_devops.dispatch WHERE site_id=%s"),2)
        self.assertEqual(self.scalar("SELECT count(*) FROM loom_devops.bus_outbox WHERE site_id=%s"),1)
        self.assertFalse(self.scalar("SELECT activated FROM loom_devops.executions WHERE site_id=%s"))

    def test_last_writer_rejects_duplicate_and_rollback_of_fence(self):
        self.dispatch()
        with self.assertRaises(ValueError):
            with self.a.atomic():
                fabric.authorize_target(self.a,"b",self.key,1,"c"*64)
                raise ValueError("pointer write failed")
        self.guard()
        with self.assertRaisesRegex(Refusal, "stale_dispatch"):
            self.guard()
        self.assertEqual(self.scalar("SELECT epoch FROM loom_devops.target_fence WHERE site_id=%s"),1)

    def test_authority_change_invalidates_admission(self):
        self.dispatch()
        self.a.path.joinpath("site.json").write_text(compact(dict(version=1,grants={})),encoding="utf8")
        with self.assertRaisesRegex(Refusal, "authority_changed"):
            self.guard()

    def test_no_dispatch_if_previous_replica_has_disappeared(self):
        self.op["rollout"].update(remaining=["a"],done=["b"],verify_pair="b",resume_after=cluster._seconds(self.a)-1)
        self.a.put("operation","op-x",self.op)
        cluster.tick(self.a,"a","first","d"*64)
        self.assertEqual(self.scalar("SELECT count(*) FROM loom_devops.dispatch WHERE site_id=%s"),0)
        cluster.tick(self.b,"b","peer","c"*64)
        cluster.tick(self.a,"a","first","d"*64)
        self.assertEqual(self.scalar("SELECT count(*) FROM loom_devops.dispatch WHERE site_id=%s"),0)
        self.heartbeat("b", "c"*64)
        cluster.tick(self.a,"a","first","d"*64)
        self.assertEqual(self.scalar("SELECT target FROM loom_devops.dispatch WHERE site_id=%s"),"a")

    def heartbeat(self, node, release):
        self.b.db.execute("INSERT INTO loom_devops.executor_members VALUES (%s,%s,'worker',%s,clock_timestamp())",
                          (self.site, node, release))

    def test_dead_unclaimed_executor_is_replaced_once(self):
        self.op["rollout"].update(verb="job", remaining=["b"], pool=["b","a"], attempted=[])
        with self.a.atomic():
            fabric.elected(self.a,"a","first")
            cluster._send(self.a, self.op, "a", 1)
        self.heartbeat("a","d"*64)
        cluster.tick(self.a,"a","first","d"*64)
        cluster.tick(self.a,"a","first","d"*64)
        dispatched = self.b.db.execute("SELECT target,settled_at IS NULL FROM loom_devops.dispatch "
                                       "WHERE site_id=%s ORDER BY target",(self.site,)).fetchall()
        self.assertEqual(dispatched,[("a",True),("b",False)])
        self.assertEqual(self.b.get("operation","op-x")["rollout"]["attempted"],["b"])

    def test_unresponsive_executor_cannot_be_replaced_after_claim(self):
        self.op["rollout"].update(verb="job", remaining=["b"], pool=["b","a"], attempted=[])
        self.dispatch()
        self.heartbeat("a","d"*64)
        cluster.tick(self.a,"a","original","d"*64)
        self.assertEqual(self.scalar("SELECT count(*) FROM loom_devops.dispatch WHERE site_id=%s"),1)
        self.assertEqual(self.b.get("operation","op-x")["rollout"]["request"],self.key)

    def test_timeout_leaves_unknown_and_does_not_repeat(self):
        self.dispatch()
        self.a.db.execute("UPDATE loom_devops.dispatch SET deadline=clock_timestamp() WHERE site_id=%s",
                          (self.site,))
        for _ in range(2):
            cluster.tick(self.a,"a","original","d"*64)
        self.assertEqual(self.b.get("operation","op-x")["status"],"unknown")
        with self.assertRaises(Refusal):
            self.guard()
        self.assertEqual(self.scalar("SELECT count(*) FROM loom_devops.dispatch WHERE site_id=%s"),1)


class DelegatedApplication(TestCase):
    def test_business_application_bound_to_b_waits_for_its_receipt(self):
        # Use the normal application fixture, native build and persistent adapter log.
        from tests.test_management import Trial
        from executor import remote
        trial = Trial()
        self.addCleanup(trial.doCleanups)
        trial.setUp()
        trial.site["environments"]["team"]["executor"] = "b"
        trial.write()
        db = trial.db
        fabric.initialize(db)

        def deliver(kind):
            # This unit test isolates dispatch/receipt accounting. The Compose
            # tests additionally check every original envelope in Redis.
            db.db.execute("""
                INSERT INTO loom_devops.bus_inbox(site_id,id,sender,recipient,kind,request_id,payload)
                SELECT site_id,id,sender,recipient,kind,request_id,payload FROM loom_devops.bus_outbox
                WHERE site_id=%s AND kind=%s ON CONFLICT DO NOTHING""", (db.site_id,kind))

        with patch.dict(os.environ, LOOM_CLUSTER_NODES="a,b"):
            args = trial.plan("publish",project="demo",name="primary",environment="team",revision="one")
            op = trial.ask("publish",args)["operation_id"]
            cluster.tick(db,"a","one","1"*64)
            self.assertFalse((trial.root/"events").exists())
            deliver("command")
            remote.tick(db,"a",trial.root,trial.root)
            self.assertFalse((trial.root/"events").exists())
            remote.tick(db,"b",trial.root,trial.root)
            remote.tick(db,"b",trial.root,trial.root)
            cluster.tick(db,"a","one","1"*64)
            self.assertEqual(db.get("operation",op)["status"],"running")
            deliver("receipt")
            cluster.tick(db,"a","one","1"*64)
            self.assertEqual(db.get("operation",op)["status"],"succeeded")
            import json
            events = (trial.root/"events").read_text().splitlines()
            self.assertEqual(sum(json.loads(e)["action"] == "apply" for e in events),1)
