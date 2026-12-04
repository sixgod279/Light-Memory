import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from memory_light.store import Store, VersionConflict
from memory_light import recall


class StoreTest(unittest.TestCase):
    def setUp(self):
        scratch=Path(__file__).resolve().parents[1]/".local"
        scratch.mkdir(exist_ok=True)
        temp=tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(temp.cleanup)
        self.store=Store(Path(temp.name)/"test.sqlite3")
        self.store.initialize()
        self.store.call("project.create",{"id":"atlas"})
        self.store.call("client.create",{"id":"agent","projects":["atlas"]})

    def add(self,title="中文乱码",**fields):
        return self.store.call("memory.propose",{"project":"atlas","title":title,"confirmed":True,**fields})

    def act(self,action,row,**extras):
        return self.store.call("memory."+action,{"id":row["id"],"expected_version":row["version"],**extras})

    def test_concurrent_receipt_and_version(self):
        args={"project":"atlas","idempotency_key":"x","title":"独立事件","source":{"turn":"1","excerpt":"用户反馈"},
              "confirmed":True}
        with ThreadPoolExecutor(max_workers=4) as pool:
            replies=list(pool.map(lambda _:self.store.call("memory.propose",args,"agent"),range(4)))
        self.assertEqual([replies[0]]*4,replies)
        self.assertEqual("inbox",replies[0]["status"])
        with self.assertRaises(ValueError):
            self.store.call("memory.propose",{**args,"title":"其他内容"},"agent")
        with self.assertRaises(PermissionError):
            self.store.call("memory.review",{"id":replies[0]["id"],"expected_version":1},"agent")
        accepted=self.act("review",replies[0],decision="confirm")
        with self.assertRaises(VersionConflict):
            self.act("update",replies[0],summary="旧版本")
        reopened=Store(self.store.path)
        self.assertEqual("用户反馈",reopened.call("memory.detail",accepted)["sources"][0]["excerpt"])
        self.assertEqual(1,reopened.call("memory.list",{"project":"atlas"})["total"])

    def test_archive_atomic_isolation_and_restore(self):
        fact=self.add("白鹭测试标记",content="来源片段独特标记")
        rule=self.add("项目周报",kind="rule",payload={"attribute":"开头","behavior":"先写风险"},
                      relations=[{"id":fact["id"],"type":"依据"}])
        with self.assertRaises(RuntimeError):
            with self.store.transaction() as db:
                row=db.execute("SELECT * FROM memories WHERE id=?",(fact["id"],)).fetchone()
                self.store.archive(db,row)
                raise RuntimeError("模拟中断")
        self.assertEqual("active",self.store.call("memory.detail",fact)["status"])
        stored=self.act("archive",fact)
        with self.store.transaction() as db:
            for table in ("memories","sources","versions","memory_terms","relations"):
                text="".join(str(tuple(r)) for r in db.execute("SELECT * FROM "+table))
                self.assertNotIn("白鹭测试标记",text)
                self.assertNotIn("来源片段独特标记",text)
            self.assertEqual(1,db.execute("SELECT count(*) FROM forgotten_relations").fetchone()[0])
        self.assertEqual([],self.store.call("memory.detail",rule)["relations"])
        self.assertEqual(1,self.store.call("memory.list",{"status":"forgotten","query":"白鹭"})["total"])
        restored=self.act("restore",stored)
        self.assertEqual((fact["id"],"active"),(restored["id"],restored["status"]))
        self.assertEqual(1,len(self.store.call("memory.detail",rule)["relations"]))
        self.assertEqual("来源片段独特标记",self.store.call("memory.detail",restored)["content"])
        impact=self.act("delete",restored)
        self.assertIn(rule["id"],impact["affected"])
        self.act("delete",restored,confirm=True)
        self.assertEqual("pending",self.store.call("memory.detail",rule)["evidence"])

    def test_weekly_protection_expiry_and_aging(self):
        plain=self.add("旧经验")
        locked=self.add("始终保留",locked=True)
        cited=self.add("规则依据")
        self.add("格式",kind="rule",payload={"attribute":"format","behavior":"用表格"},
                 relations=[{"id":cited["id"],"type":"依据"}])
        session=self.add("本次对象",kind="scene",scope="session",session="s")
        self.store.call("session.end",{"project":"atlas","session":"s"})
        self.store.call("project.config",{"project":"atlas","settings":{"capture_mood":True}})
        mood=self.add("自述专注",kind="mood")
        with self.store.transaction() as db:
            db.execute("UPDATE memories SET created='2000-01-01T00:00:00Z', last_used=NULL")
            db.execute("UPDATE memories SET expires='2001-01-01T00:00:00Z' WHERE id=?",(mood["id"],))
        result=self.store.call("maintenance.run",{"week":"a","now":"2090-01-01T00:00:00Z"})
        self.assertEqual([plain["id"]],result["review"])
        self.assertEqual([session["id"]],result["archived"])
        self.assertEqual([mood["id"]],result["purged"])
        self.assertTrue(self.store.call("maintenance.run",{"week":"a"})["replayed"])
        self.store.call("maintenance.run",{"week":"b","now":"2090-01-09T00:00:00Z"})
        self.assertEqual("forgotten",self.store.call("memory.detail",plain)["status"])
        self.assertEqual("active",self.store.call("memory.detail",locked)["status"])
        self.assertEqual("active",self.store.call("memory.detail",cited)["status"])
        old=self.store.call("memory.detail",session)
        self.assertEqual("inbox",self.act("restore",old)["status"])
        with self.assertRaises(ValueError):
            self.store.call("memory.detail",mood)

    def test_backup_restore_integrity_relations_and_auth(self):
        client=self.store.call("client.create",{"id":"temporary","projects":["atlas"]})
        self.assertEqual("temporary",self.store.authenticate(client["token"]))
        a=self.add()
        b=self.add("相关项目",relations=[{"id":a["id"],"type":"适用于"}])
        backup=self.store.call("backup.create",{})
        self.act("delete",a,confirm=True)
        self.store.call("client.revoke",{"client":"temporary"})
        self.assertTrue(self.store.call("backup.restore",backup)["preview"])
        self.store.call("backup.restore",{"name":backup["name"],"confirm":True})
        self.assertEqual("中文乱码",self.store.call("memory.detail",a)["title"])
        self.assertEqual(a["id"],self.store.call("memory.detail",b)["relations"][0]["dst"])
        with self.assertRaises(PermissionError):
            self.store.authenticate(client["token"])
        path=self.store.path.parent/"backups"/backup["name"]
        with path.open("ab") as out:
            out.write(b"changed")
        with self.assertRaises(ValueError):
            self.store.call("backup.restore",{"name":backup["name"],"confirm":True})

    def test_project_archive_blocks_existing_turn_and_cache_but_preserves_grants(self):
        fact=self.add("迁移检查通过",content="同一份样例通过")
        search={"project":"atlas","query":"迁移检查","task_type":"lookup","task":"review"}
        read=lambda args:recall.call(self.store,"memory.query",args,"agent")
        found=read(search)
        self.assertEqual(fact["id"],found["items"][0]["id"])
        self.assertTrue(read(search)["cache_hit"])
        detail={"project":"atlas","turn_id":found["turn_id"],"id":fact["id"],"fields":["content"]}
        self.assertTrue(self.store.call("project.archive",{"project":"atlas"})["changed"])
        self.assertFalse(self.store.call("project.archive",{"project":"atlas"})["changed"])
        self.assertTrue(next(p for p in self.store.call("project.list",{})["items"] if p["id"]=="atlas")["archived_at"])
        with self.assertRaises(PermissionError):
            read(search)
        with self.assertRaises(PermissionError):
            self.store.call("memory.propose",{"project":"atlas","title":"新记录","idempotency_key":"sealed"},"agent")
        self.assertEqual("unavailable",recall.call(self.store,"memory.get",detail,"agent")["outcome"])
        # The local owner retains the original record and provenance while sharing is suspended.
        owner=self.store.call("memory.detail",fact)
        self.assertEqual(("active",fact["version"],"同一份样例通过"),(owner["status"],owner["version"],owner["content"]))
        with self.store.transaction() as db:
            db.execute("UPDATE memories SET created='2000-01-01T00:00:00Z' WHERE id=?",(fact["id"],))
        self.assertEqual([],self.store.call("maintenance.run",{"week":"sealed"})["review"])
        self.store.call("project.reopen",{"project":"atlas"})
        self.assertEqual("unavailable",recall.call(self.store,"memory.get",detail,"agent")["outcome"])
        self.assertEqual(fact["id"],read(search)["items"][0]["id"])

    def test_task_end_is_scoped_immediate_and_cannot_be_undone_by_restoring(self):
        def task_rule(session,task):
            return self.add("本次格式",kind="rule",scope="task",session=session,task=task,
                            payload={"attribute":"format","task_type":"write","behavior":"先写日期"})
        target=task_rule("s1","edit")
        other_task=task_rule("s1","submit")
        other_session=task_rule("s2","edit")
        session_rule=self.add("称谓",kind="rule",scope="session",session="s1",
                              payload={"attribute":"name","task_type":"write","behavior":"使用职务称谓"})
        def rules(session,task):
            pack=recall.call(self.store,"memory.query",{"project":"atlas","session":session,"task":task,
                             "task_type":"write","goal":"修改周报"},"agent")
            return [r["id"] for r in pack["items"]]
        self.assertIn(target["id"],rules("s1","edit"))
        end={"project":"atlas","session":"s1","task":"edit"}
        self.assertEqual(1,self.store.call("task.end",end)["affected"])
        self.assertEqual(0,self.store.call("task.end",end)["affected"])
        self.assertEqual([session_rule["id"]],rules("s1","edit"))
        self.assertIn(other_task["id"],rules("s1","submit"))
        self.assertIn(other_session["id"],rules("s2","edit"))
        self.assertIn(target["id"],self.store.call("maintenance.run",{"week":"ended"})["archived"])
        archived=self.store.call("memory.detail",target)
        self.assertEqual("ended_task",archived["reason"])
        restored=self.act("restore",archived)
        self.assertEqual("inbox",restored["status"])
        with self.assertRaises(ValueError):
            self.act("update",restored,expires=None,confirmed=True)


if __name__=="__main__":
    unittest.main()
