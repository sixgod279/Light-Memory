import json
import tempfile
import threading
import unittest
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from memory_light import workflows
from memory_light.api import dispatch
from memory_light.store import Store, now


class WorkflowsTest(unittest.TestCase):
    def setUp(self):
        local=Path(__file__).resolve().parents[1]/".local"/"tests"
        local.mkdir(parents=True,exist_ok=True)
        self.scratch=tempfile.TemporaryDirectory(dir=local)
        self.addCleanup(self.scratch.cleanup)
        self.store=Store(Path(self.scratch.name)/"test.sqlite")
        self.store.initialize()
        with self.store.transaction() as db:
            for user in ("a","b","other"):
                db.execute("INSERT INTO clients(id,name,token_hash) VALUES(?,?,?)",(user,user,"unusable-"+user))
                db.execute("INSERT INTO grants VALUES(?,?,1)",(user,"default"))

    def invoke(self,action,actor="owner",**args):
        return workflows.call(self.store,action,args,actor)

    def fact(self):
        with self.store.transaction() as db:
            return self.store.propose(db,{"kind":"fact","title":"TEST_SIGNAL","confirmed":True},"owner")

    def test_event_replay_consent_and_reopen(self):
        event=dict(project="default",event_id="dialog-1",turn="t1",session="s1",speaker="user",excerpt="把复现步骤留到工单。")
        with self.assertRaises(ValueError):
            self.invoke("event.submit","a",**event)
        self.invoke("event.submit","a",**event,consent=True)
        restarted=Store(self.store.path)
        self.assertEqual(workflows.tick(restarted)["processed"],1)
        result=self.invoke("event.submit","a",**event,consent=True)
        self.assertEqual(result["state"],"processed")
        self.assertEqual(result["result"]["status"],"inbox")
        with closing(restarted.connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM memories").fetchone()[0],1)
            self.assertEqual(tuple(db.execute("SELECT excerpt,data FROM intake").fetchone()),("","{}"))
        with self.assertRaises(ValueError):
            self.invoke("event.submit","a",**dict(event,excerpt="另一个消息"),consent=True)

    def test_mood_opt_in_and_expiry(self):
        event=dict(project="default",event_id="off",turn="t1",session="s1",speaker="user",excerpt="这版再改一下",
                   event_type="mood",data={"agent_tone":"温和","inference":"无法判断"},consent=True)
        self.assertEqual(self.invoke("event.submit","a",**event)["state"],"skipped")
        with self.store.transaction() as db:
            db.execute("""UPDATE projects SET settings='{"capture_mood":true}' WHERE id='default'""")
        self.invoke("event.submit","a",**dict(event,event_id="on",at=now()))
        workflows.tick(self.store)
        with closing(self.store.connect()) as db:
            mood=db.execute("SELECT * FROM memories WHERE kind='mood'").fetchone()
            self.assertEqual(mood["privacy"],"local")
            self.assertTrue(mood["expires"])
            self.assertEqual(json.loads(mood["payload"])["inference"],"无法判断")
        ordinary=dict(project="default",session="s2",turn="t2",event_type="note",consent=True)
        self.invoke("event.submit","a",**ordinary,event_id="u2",speaker="user",excerpt="我很开心，终于跑通测试。")
        self.invoke("event.submit","a",**ordinary,event_id="a2",speaker="agent",excerpt="我会记录验证。",
                    data={"mood":{"agent_tone":"平和"}})
        workflows.tick(self.store)
        with closing(self.store.connect()) as db:
            rows=db.execute("SELECT payload FROM memories WHERE kind='mood' AND session='s2'").fetchall()
            self.assertEqual(len(rows),1)
            self.assertEqual(json.loads(rows[0][0]),{"user_report":"开心","inference":"可能松了一口气","agent_tone":"平和"})

    def test_problem_capture_defaults_apply_to_legacy_settings_and_respect_opt_out(self):
        def capture_options(project="default"):
            return dispatch(self.store,"project.capture_settings",{"project":project},"a")
        self.assertTrue(self.store.call("project.create",{"id":"next"})["settings"]["capture_problems"])
        with self.assertRaises(PermissionError):
            capture_options("next")
        with self.store.transaction() as db:
            db.execute("UPDATE projects SET settings='{}' WHERE id='default'")
        self.assertEqual(capture_options(),{"project":"default","capture_problems":True,"capture_mood":False})
        event={"project":"default","session":"work","turn":"tool-1","speaker":"tool","excerpt":"复测输出与预期一致",
               "event_type":"problem","consent":True,"data":{"signal":"validated","observed":"用例通过","acceptance":"正确输出",
               "title":"修复导出","payload":{"expected":"正确输出","steps":["修复","复测"]}}}
        self.invoke("event.submit","a",event_id="auto-1",**event)
        workflows.tick(self.store)
        saved=self.invoke("event.status","a",project="default",event_id="auto-1")
        self.assertEqual(saved["result"]["status"],"inbox")
        self.invoke("event.submit","a",event_id="pending-off",**dict(event,turn="tool-2"))
        self.store.call("project.config",{"project":"default","settings":{"capture_problems":False}})
        self.store.initialize()
        self.assertFalse(capture_options()["capture_problems"])
        workflows.tick(self.store)
        self.assertEqual(self.invoke("event.status","a",project="default",event_id="pending-off")["state"],"skipped")
        self.assertEqual(self.invoke("event.submit","a",event_id="off",**event)["state"],"skipped")

    def test_habit_consensus_rejection_and_new_independent_evidence(self):
        observation=dict(project="default",session="s1",task_type="writing",attribute="顺序",
                         behavior="先写风险",excerpt="我把风险挪到第一段",origin="user")
        self.assertEqual(self.invoke("habit.observe","a",turn="1",**observation)["state"],"observed")
        self.assertEqual(self.invoke("habit.observe","b",turn="1",**observation)["state"],"duplicate")
        self.assertEqual(self.invoke("habit.observe","a",turn="2",**observation)["state"],"observed")
        self.assertEqual(self.invoke("habit.observe","a",turn="3",**dict(observation,origin="agent"))["state"],"skipped")
        candidate=self.invoke("habit.observe","a",turn="3",**dict(observation,session="s2"))
        self.assertEqual(candidate["state"],"candidate")
        with self.assertRaises(PermissionError):
            self.invoke("habit.review","a",**candidate,expected_version=1,decision="confirm")
        self.invoke("habit.review",id=candidate["id"],expected_version=1,decision="reject")
        self.assertEqual(self.invoke("habit.observe","a",turn="3",**dict(observation,session="s2"))["state"],"duplicate")
        other=self.invoke("habit.observe","a",turn="4",**observation)
        self.assertNotEqual(other["id"],candidate["id"])
        self.assertEqual(self.invoke("habit.review",id=other["id"],expected_version=1,decision="confirm")["status"],"active")

    def test_problem_lifecycle_and_collision(self):
        data=dict(project="default",title="中文 CSV 双击乱码",source={"speaker":"user","turn":"t1","session":"s1","excerpt":"双击乱码"},
             payload={"component":"导出器","environment":{"os":"Windows"},"expected":"中文可读",
                      "symptom":"测试文件乱码","steps":["写入 UTF-8 BOM","重导出"],"short_answer":"写入 BOM"})
        card=self.invoke("problem.capture","a",idempotency_key="prob1",**data)
        self.assertEqual(card["evidence"],"pending")
        duplicate=self.invoke("problem.capture","b",idempotency_key="another-client",**data)
        self.assertEqual(duplicate,{"state":"duplicate"})
        second=self.invoke("problem.capture",idempotency_key="prob2",**dict(data,source=dict(data["source"],turn="t2")))
        self.assertIn(card["id"],second["possible_matches"])
        feedback=dict(method="按前后样例双击",result="中文可读",by="user",source="实测消息 t2",criteria="中文可读")
        with self.assertRaises(PermissionError):
            self.invoke("problem.verify","a",id=card["id"],expected_version=1,verification=feedback)
        ok=self.invoke("problem.verify",id=card["id"],expected_version=1,verification=feedback)
        self.assertEqual(ok["evidence"],"verified")
        combined=self.invoke("problem.merge",id=second["id"],expected_version=1,target=card["id"],target_version=ok["version"])
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM sources WHERE memory_id=?",(card["id"],)).fetchone()[0],2)
        revoked=self.invoke("problem.verify",id=card["id"],expected_version=combined["version"],outcome="invalid",
                            verification=dict(feedback,result="换环境后失败"))
        self.assertNotEqual(revoked["evidence"],"verified")

    def test_checkpoint_and_handoff_are_rechecked(self):
        fact=self.fact()
        args=dict(project="default",session="s1",task="build",goal="验收",tried=["TEST_SIGNAL"],refs=[fact["id"]],idempotency_key="break1")
        self.invoke("checkpoint.save","a",**args)
        self.assertEqual(self.invoke("checkpoint.get",project="default",session="s1")["tried"],["TEST_SIGNAL"])
        task=self.invoke("handoff.request",sender="a",user_request="请 b 复核 TEST_SIGNAL",project="default",to="b",summary="复核 TEST_SIGNAL",
                         refs=[fact["id"]],idempotency_key="h1")
        with self.assertRaises(PermissionError):
            self.invoke("handoff.claim","other",id=task["id"])
        claimed=self.invoke("handoff.claim","b",id=task["id"],idempotency_key="worker1")
        repeated=self.invoke("handoff.claim","b",id=task["id"],idempotency_key="worker1")
        self.assertEqual(claimed["claim_token"],repeated["claim_token"])
        with self.assertRaises(ValueError):
            self.invoke("handoff.claim","b",id=task["id"],idempotency_key="worker2")
        args=dict(id=task["id"],claim_token=claimed["claim_token"],result="已核对 TEST_SIGNAL",refs=[fact["id"]])
        self.assertEqual(self.invoke("handoff.finish","b",**args),self.invoke("handoff.finish","b",**args))
        self.store.call("memory.archive",{"id":fact["id"],"expected_version":fact["version"]},"owner")
        self.assertEqual(self.invoke("checkpoint.get",project="default")["outcome"],"miss")
        result=self.invoke("handoff.status","a",id=task["id"])
        self.assertEqual((result["summary"],result["result"],result["refs"]),("","",[]))

    def test_revoke_during_queue_and_retry_after_grant(self):
        event=dict(project="default",event_id="outbox",turn="t1",session="s1",speaker="user",excerpt="批准保存",consent=True)
        self.invoke("event.submit","a",**event)
        self.store.call("client.revoke",{"client":"a","project":"default"},"owner")
        workflows.tick(self.store)
        self.assertEqual(self.invoke("event.status",project="default",event_id="outbox",client="a")["state"],"failed")
        self.store.call("client.grant",{"client":"a","project":"default","can_write":True},"owner")
        self.assertEqual(self.invoke("event.submit","a",**event,retry=True)["state"],"queued")
        workflows.tick(self.store)
        self.assertEqual(self.invoke("event.submit","a",**event,retry=True)["state"],"processed")

    def test_archive_pauses_intake_without_losing_snippets_or_blocking_other_projects(self):
        event=dict(project="default",event_id="outbox",turn="t1",session="s1",speaker="user",excerpt="封存前的证据",consent=True)
        self.invoke("event.submit","a",**event)
        self.store.call("project.create",{"id":"other-project","name":"另一个项目"},"owner")
        self.invoke("event.submit",**dict(event,project="other-project"))
        self.store.call("project.archive",{"id":"default"},"owner")
        self.assertEqual(workflows.tick(self.store)["processed"],1)
        held=self.invoke("event.status",project="default",event_id="outbox",client="a")
        self.assertEqual(held["state"],"queued")
        with closing(self.store.connect()) as db:
            self.assertEqual(db.execute("SELECT excerpt FROM intake WHERE project='default'").fetchone()[0],event["excerpt"])
        self.store.call("project.reopen",{"id":"default"},"owner")
        self.assertEqual(workflows.tick(self.store)["processed"],1)
        self.assertEqual(self.invoke("event.status","a",project="default",event_id="outbox")["state"],"processed")

    def test_archive_holds_enrichment_and_discards_results_from_before_reopen(self):
        with self.store.transaction() as db:
            record=self.store.propose(db,{"title":"待核实","summary":"原始摘要"},"owner")
        project={"project":"default"}
        self.invoke("enrichment.configure",**project,model="test-local",daily_budget=12000)
        items=dict(project="default",ids=[record["id"]])
        approval=self.invoke("enrichment.preview",**items)["approval"]
        self.invoke("enrichment.enqueue",**items,approval=approval)
        self.store.call("project.archive",project,"owner")
        with patch("memory_light.enrichment.invoke_ollama") as model:
            self.assertEqual(workflows.tick(self.store)["enrichment_attempts"],0)
            model.assert_not_called()
        held=self.invoke("enrichment.status",**project)
        self.assertTrue(held["project_archived"])
        self.assertEqual((held["jobs"][0]["state"],held["usage"]),("queued",[]))
        self.store.call("project.reopen",project,"owner")
        def interrupted_call(*args):
            self.store.call("project.archive",project,"owner")
            self.store.call("project.reopen",project,"owner")
            return "过时的答复",[40,6]
        with patch("memory_light.enrichment.invoke_ollama",side_effect=interrupted_call):
            self.assertEqual(workflows.tick(self.store)["enrichment_attempts"],1)
        with closing(self.store.connect()) as db:
            actual=db.execute("SELECT summary,version FROM memories WHERE id=?",(record["id"],)).fetchone()
            self.assertEqual(tuple(actual),("原始摘要",record["version"]))
        status=self.invoke("enrichment.status",**project)
        self.assertEqual((status["jobs"][0]["state"],status["usage"][0]["output_tokens"]),("queued",6))
        with patch("memory_light.enrichment.invoke_ollama",return_value=("有效的答复",[41,8])):
            self.assertEqual(workflows.tick(self.store)["enrichment_attempts"],1)
        status=self.invoke("enrichment.status",**project)
        self.assertEqual((status["jobs"][0]["state"],status["usage"][0]["output_tokens"]),("done",14))

    def test_handoff_requires_a_scoped_user_request(self):
        args=dict(project="default",to="b",summary="复核样稿",idempotency_key="this-task")
        with self.assertRaises(PermissionError):
            dispatch(self.store,"handoff.create",dict(args,user_requested=True),"a")
        with self.assertRaises(PermissionError):
            dispatch(self.store,"handoff.request",dict(args,user_request="模拟授权"),"a")
        with self.assertRaises(ValueError):
            self.invoke("handoff.request",sender="a",**args)
        self.assertEqual(self.invoke("handoff.list","b",project="default")["items"],[])
        task=self.invoke("handoff.request",sender="a",user_request="把本次样稿给 b 复核",**args)
        self.assertEqual(self.invoke("handoff.create","a",**args)["id"],task["id"])
        with self.assertRaises(ValueError):
            self.invoke("handoff.create","a",**dict(args,to="other"))
        with self.assertRaises(PermissionError):
            self.invoke("handoff.create","a",**dict(args,idempotency_key="another-task"))
        with self.store.transaction() as db:
            db.execute("DELETE FROM handoff_requests WHERE id=?",(task["id"],))
        waiting=self.invoke("handoff.list","b",project="default")["items"][0]
        self.assertEqual(waiting["state"],"awaiting_user_request")
        self.assertNotIn("summary",waiting)
        with self.assertRaises(PermissionError):
            self.invoke("handoff.claim","b",id=task["id"])

    def test_old_backup_does_not_grant_handoff_permission(self):
        args=dict(project="default",to="b",summary="旧任务",idempotency_key="legacy")
        task=self.invoke("handoff.request",sender="a",user_request="请 b 处理旧任务",**args)
        with self.store.transaction() as db:
            db.execute("DROP TABLE handoff_requests")
        backup=self.store.call("backup.create",{})
        self.store.call("backup.restore",dict(name=backup["name"],confirm=True))
        self.assertEqual(self.invoke("handoff.status","a",id=task["id"])["state"],"awaiting_user_request")
        with self.assertRaises(PermissionError):
            self.invoke("handoff.claim","b",id=task["id"])
        self.invoke("handoff.request",sender="a",user_request="本次请 b 继续这项任务",**args)
        self.assertEqual(self.invoke("handoff.claim","b",id=task["id"])["state"],"claimed")

    def test_offline_receiver_timeout(self):
        task=self.invoke("handoff.request",sender="a",user_request="请 b 复核短文",project="default",to="b",summary="复核短文",idempotency_key="h1")
        with self.store.transaction() as db:
            db.execute("UPDATE handoffs SET deadline='2001-01-01T00:00:00Z'")
        workflows.tick(self.store)
        self.assertEqual(self.invoke("handoff.status","a",id=task["id"])["state"],"timeout")

    def test_opt_in_local_model_and_budget_queue(self):
        seen=[]
        dbh=self.store
        class Provider(BaseHTTPRequestHandler):
            def do_POST(self):
                request=json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((self.path,request))
                # Writer availability is tested while the HTTP request is in flight.
                with dbh.transaction() as db:
                    db.execute("SELECT 1")
                body=json.dumps({"done":True,"message":{"content":json.dumps({"summary":"整理后的草稿"})},
                                 "prompt_eval_count":45,"eval_count":8}).encode()
                self.send_response(200)
                self.send_header("Content-Length",str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def log_message(self,*args):
                pass
        server=HTTPServer(("127.0.0.1",0),Provider)
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join,2)
        self.addCleanup(server.shutdown)
        with self.store.transaction() as db:
            memory=self.store.propose(db,{"title":"待入测试","summary":"简要测试摘录"},"owner")
        config=dict(project="default",model="test-local",port=server.server_port)
        self.invoke("enrichment.configure",**config,daily_budget=1)
        items=dict(project="default",ids=[memory["id"]])
        preview=self.invoke("enrichment.preview",**items)
        self.assertGreater(preview["estimated_max_tokens"],1)
        with self.assertRaises(ValueError):
            self.invoke("enrichment.enqueue",**items,approval="stale")
        self.invoke("enrichment.enqueue",**items,approval=preview["approval"])
        self.assertEqual(workflows.tick(self.store)["enrichment_attempts"],0)
        self.invoke("enrichment.configure",**config,daily_budget=12000)
        self.assertEqual(workflows.tick(self.store)["enrichment_attempts"],1)
        self.assertEqual(workflows.tick(self.store)["enrichment_attempts"],0)
        self.assertEqual(len(seen),1)
        self.assertEqual((seen[0][0],seen[0][1]["stream"]),("/api/chat",False))
        report=self.invoke("enrichment.status",project="default")
        self.assertEqual(report["usage"][0]["output_tokens"],8)
        with closing(self.store.connect()) as db:
            row=db.execute("SELECT summary,status,evidence FROM memories WHERE id=?",(memory["id"],)).fetchone()
            self.assertEqual(tuple(row),("整理后的草稿","inbox","pending"))


if __name__=="__main__":
    unittest.main()
