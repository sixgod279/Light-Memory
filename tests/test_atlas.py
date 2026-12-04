import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from benchmarks.run import add
from memory_light.atlas import SNAPSHOT, atlas_html, graph_page
from memory_light.server import Service
from memory_light.store import Store


class AtlasTest(unittest.TestCase):
    def setUp(self):
        root=Path(__file__).resolve().parents[1]/".local"
        root.mkdir(exist_ok=True)
        tmp=tempfile.TemporaryDirectory(dir=root)
        self.addCleanup(tmp.cleanup)
        self.store=Store(Path(tmp.name)/"atlas.db")
        self.store.initialize()

    def page(self, archive=False, **args):
        return graph_page(self.store,{"project":"default",**args},archive)

    def test_chinese_log_for_existing_history_and_archived_title(self):
        from memory_light.store import audit
        with self.store.transaction() as db:
            add(db,"log-example","experience","导出样例","公开摘要",{},project="default")
            audit(db,"confirm","log-example")
        def latest():
            page = json.loads(SNAPSHOT.search(atlas_html(self.store,"default",{})).group(1))
            return page["logs"][0]["text"]
        self.assertEqual(latest(),"已确认入脑：「导出样例」")
        log = self.store.call("audit.list",{"limit":1})["items"][0]
        self.assertEqual((log["action"],log["description"]),("confirm",latest()))
        with self.store.transaction() as db:
            self.store.archive(db,db.execute("SELECT * FROM memories WHERE id='log-example'").fetchone())
        self.assertEqual(latest(),"已将一条记忆移入遗忘层")
        self.assertNotIn("导出样例",str(self.store.call("audit.list",{})["items"]))

    def test_cluster_pages_fuzzy_archive_and_restored_focus(self):
        with self.store.transaction() as db:
            for i in range(304):
                add(db,f"active-{i:03}","experience",f"工作笔记 {i}","公开摘要",
                    {"group":"主题"+str(i%53)},project="default",region=("额叶","颞叶")[i%2])
            for i in range(101):
                key=f"zz-{i:03}"
                name="温度传感校准" if i==100 else f"归档 {i}"
                add(db,key,"experience",name,"archive-only-marker",{"group":"主题0"},project="default",
                    evidence="pending" if i==1 else "verified",content="藏在完整步骤中的关键词" if i==100 else "")
                self.store.archive(db,db.execute("SELECT * FROM memories WHERE id=?",(key,)).fetchone())
        active=self.page()
        self.assertTrue(active["page"]["grouped"])
        self.assertEqual(106,active["page"]["units"])
        self.assertEqual(48,len(active["nodes"]))
        leaves=set()
        for offset in (0,48,96):
            for n in self.page(offset=offset)["nodes"]:
                self.assertNotIn((n["region"],n["group"]),leaves)
                leaves.add((n["region"],n["group"]))
        self.assertEqual(106,len(leaves))
        rep=active["nodes"][0]
        opened=self.page(region=rep["region"],group=rep["group"],section=rep["section"])
        self.assertFalse(opened["page"]["grouped"])
        self.assertEqual(rep["count"],opened["total"])
        archive=self.page(True)
        self.assertEqual({"count":101,"facts":100,"pending":1},archive["stats"]["forgotten"])
        next_ids=[n["id"] for n in self.page(True,offset=80)["nodes"]]
        self.assertEqual(21,len(next_ids))
        self.assertIn("zz-100",next_ids)
        hit=self.page(True,query="温传校")["nodes"]
        self.assertEqual(["zz-100"],[n["id"] for n in hit])
        self.assertEqual(["zz-100"],[n["id"] for n in self.page(True,query="完整步骤")["nodes"]])
        self.assertNotIn("完整步骤",json.dumps(hit,ensure_ascii=False))
        html=atlas_html(self.store,"default",{})
        self.assertNotIn("archive-only-marker",html)
        self.assertEqual(48,len(json.loads(SNAPSHOT.search(html)[1])["nodes"]))
        self.store.call("memory.restore",{"id":hit[0]["id"],"expected_version":hit[0]["version"]})
        focused=self.page(focus="zz-100")
        self.assertFalse(focused["page"]["grouped"])
        self.assertIn("zz-100",[n["id"] for n in focused["nodes"]])
        self.assertEqual(100,focused["stats"]["forgotten"]["count"])

    def test_only_explicit_local_moods_and_owner_access(self):
        with self.store.transaction() as db:
            for key,kind,payload in [
                ("self","mood",{"user_report":"我很开心","inference":"可能专注"}),
                ("guess","mood",{"inference":"可能专注"}),
                ("none","mood",{"agent_tone":"开心","inference":"无法判断"}),
                ("note","experience",{"user_report":"难过"})]:
                add(db,key,kind,"记录","解决根因，复测成功",payload,region="杏仁核",project="default")
        mood=self.page()["page"]["moods"]
        self.assertEqual((1,1),(mood["stated"],mood["inferred"]))
        self.assertEqual([{"愉悦":1,"专注":1}]*3,mood["windows"])
        self.assertEqual([{}, {}, {}],self.page(True)["page"]["moods"]["windows"])
        server=SimpleNamespace(store=self.store,lock=threading.RLock())
        for action in ("atlas.forgotten","atlas.active"):
            with self.assertRaises(PermissionError):
                Service.operate(server,action,{"project":"default"},"client")
