import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmarks.run import add, setup
from memory_light import recall
from memory_light.store import Store, now, sync_index


class RecallTest(unittest.TestCase):
    def setUp(self):
        scratch=Path(__file__).resolve().parents[1]/".local"
        scratch.mkdir(exist_ok=True)
        directory=TemporaryDirectory(dir=scratch)
        self.addCleanup(directory.cleanup)
        self.store=Store(Path(directory.name)/"test.db")
        self.store.initialize()
        with self.store.transaction() as db:
            setup(db)

    def query(self, **args):
        return recall.call(self.store,"memory.query",{"project":"lab","task":"edit",**args},"reader")

    def detail(self,turn,id,**args):
        return recall.call(self.store,"memory.get",{"project":"lab","turn_id":turn,"id":id,**args},"reader")

    def test_skip_does_not_connect(self):
        packet=recall.call(None,"memory.query",{"task_type":"greeting","query":"你好"},"anyone")
        self.assertEqual(("",[]),("".join(packet["metrics"]["route"]),packet["items"]))

    def test_isolation_covers_direct_ids_and_cache(self):
        args={"query":"双击中文乱码","environment":{"os":"Windows"}}
        packet=self.query(**args)
        self.assertEqual(["target-0"],[r["id"] for r in packet["items"]])
        self.assertTrue(self.query(**args)["cache_hit"])
        for id in ("private","foreign","pending","invented-id"):
            self.assertEqual("unavailable",self.detail(packet["turn_id"],id)["outcome"])
        with self.store.transaction() as db:
            db.execute("UPDATE memories SET status='forgotten' WHERE id='target-0'")
            sync_index(db,"target-0")
        self.assertEqual("unavailable",self.detail(packet["turn_id"],"target-0")["outcome"])
        self.assertNotIn("target-0",[r["id"] for r in self.query(**args)["items"]])
        with self.store.transaction() as db:
            db.execute("UPDATE clients SET revoked=1 WHERE id='reader'")
        self.assertEqual("unavailable",self.detail(packet["turn_id"],"target-0")["outcome"])
        with self.assertRaises(PermissionError):
            self.query(**args)

    def test_same_attribute_scope_precedence_known_and_exception(self):
        common={"attribute":"format","task_type":"report"}
        with self.store.transaction() as db:
            add(db,"global","rule","格式","先给结论",{**common,"behavior":"先给结论"},scope="global",project="*")
            add(db,"session","rule","格式","先写环境",{**common,"behavior":"先写环境"},scope="session",session="work")
        args={"task_type":"report","goal":"写周报"}
        self.assertEqual(["order"],[r["id"] for r in self.query(**args)["items"]])
        self.assertEqual(["session"],[r["id"] for r in self.query(session="work",**args)["items"]])
        self.assertEqual([],self.query(overrides={"format":"先写摘要"},**args)["items"])
        self.assertEqual("order",self.query(**args)["items"][0]["id"])
        self.assertEqual(1,self.query(known={"order":1},**args)["omitted"]["already_in_context"])
        self.assertEqual("conflict",self.query(task_type="briefing",goal="写简报")["outcome"])
        small=self.query(budget=20,**args)
        self.assertEqual("budget_exceeded",small["outcome"])
        self.assertGreater(small["required_tokens"],20)
        with self.store.transaction() as db:
            db.execute("INSERT INTO ended_sessions VALUES('lab','work',?)",(now(),))
        self.assertEqual("order",self.query(session="work",**args)["items"][0]["id"])

    def test_cumulative_budget_one_card_and_two_evidence_fragments(self):
        with self.store.transaction() as db:
            for i in range(3):
                db.execute("INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?)",
                           (str(i),"target-0","owner","lab","s",str(i),"user",now(),"核查"))
        first=self.query(query="双击中文乱码")
        turn=first["turn_id"]
        detail=self.detail(turn,"target-0",fields=["steps","evidence"])
        self.assertEqual(2,len(detail["items"][0]["evidence"]))
        tiny=self.detail(turn,"target-0",fields=["steps"],max_chars=4)
        self.assertIsInstance(tiny["items"][0]["steps"],list)
        self.assertIn("steps",tiny["items"][0]["truncated_fields"])
        self.assertEqual([],self.detail(turn,"target-0",fields=["evidence"])["items"][0]["evidence"])
        self.assertEqual("detail_limit",self.detail(turn,"target-1")["outcome"])
        self.assertEqual("unavailable",self.query(query="字号漂移",turn_id=turn,generation="new")["outcome"])
        self.assertEqual("unavailable",recall.call(self.store,"memory.get",
                         {"turn_id":turn,"id":"target-0","project":"lab"},"owner")["outcome"])
        small=self.query(query="双击中文乱码",budget=4)
        self.assertEqual("budget_exceeded",self.detail(small["turn_id"],"target-0")["outcome"])
        self.assertEqual(first["remaining_budget"]-detail["metrics"]["estimated_tokens"],detail["remaining_budget"])

    def test_checkpoint_visibility_and_idempotent_use(self):
        with self.store.transaction() as db:
            db.execute("UPDATE memories SET payload=? WHERE id='resume-note'",
                       ('{"tried":["唯一断点内容"],"refs":["target-0"]}',))
        resumed=self.query(task_type="resume",session="s1")
        self.assertIn("唯一断点内容",recall.compact(resumed["items"]))
        with self.store.transaction() as db:
            db.execute("UPDATE memories SET status='forgotten' WHERE id='target-0'")
            sync_index(db,"target-0")
        self.assertEqual([],self.query(task_type="resume",session="s1")["items"])
        self.assertEqual("unavailable",self.detail(resumed["turn_id"],"resume-note")["outcome"])
        args={"project":"lab","task":"edit","ids":[{"id":"target-1","version":1}]}
        self.assertEqual(1,recall.call(self.store,"memory.used",args,"reader")["updated"])
        self.assertEqual(0,recall.call(self.store,"memory.used",args,"reader")["updated"])

    def test_nested_checkpoint_after_global_grant_revocation(self):
        with self.store.transaction() as db:
            add(db,"global-source","experience","全局事实","限制分享的摘录",scope="global",project="*")
            add(db,"inner","checkpoint","上一个断点","沿用全局摘录",{"refs":["global-source"]},
                scope="session",session="nested")
            add(db,"current","checkpoint","延续任务","限制分享的摘录",{"refs":["inner"]},
                scope="task",session="nested",task="edit")
        packet=self.query(task_type="resume",session="nested")
        self.assertEqual(["current"],[i["id"] for i in packet["items"]])
        with self.store.transaction() as db:
            db.execute("DELETE FROM grants WHERE client='reader' AND project='*'")
        self.assertEqual([],self.query(task_type="resume",session="nested")["items"])
        self.assertEqual("unavailable",self.detail(packet["turn_id"],"current")["outcome"])
