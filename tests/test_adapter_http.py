"""Exercise the local HTTP boundary and durable event delivery across clients."""
from contextlib import closing
from http.client import HTTPConnection
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from memory_light import adapter
from memory_light.server import Service


class AdapterHTTPTest(unittest.TestCase):
    def setUp(self):
        scratch=Path(__file__).resolve().parents[1]/".local"
        scratch.mkdir(exist_ok=True)
        self.temp=tempfile.TemporaryDirectory(dir=scratch)
        self.addCleanup(self.temp.cleanup)
        self.directory=Path(self.temp.name)
        self.service=Service(self.directory,0)
        worker=threading.Thread(target=self.service.serve_forever,kwargs={"poll_interval":.03},daemon=True)
        worker.start()
        self.addCleanup(self.service.server_close)
        self.addCleanup(worker.join,2)
        self.addCleanup(self.service.shutdown)
        self.clients={}
        for identity in ("first","second","reader"):
            result=self.service.store.call("client.create",{"id":identity,"projects":["default"],"can_write":identity!="reader"})
            self.clients[identity]={**result,"url":self.service.url}
        self.event={"project":"default","event_id":"approved-1","session":"s","turn":"t","speaker":"user",
                    "excerpt":"给这次导出保留样例。","consent":True}

    def identities(self):
        with closing(adapter.pending_db(self.directory)) as db:
            return db.execute("SELECT client,id FROM pending ORDER BY client").fetchall()

    def test_consent_and_offline_replay_are_bound_to_client(self):
        with self.assertRaises(ValueError):
            adapter.send(self.directory,"first",self.clients["first"],"event.submit",{**self.event,"consent":False})
        self.assertFalse((self.directory/"outbox.sqlite3").exists())
        with patch.object(adapter,"remote",side_effect=ConnectionError("service offline")):
            for identity in ("first","second"):
                receipt=adapter.send(self.directory,identity,self.clients[identity],"event.submit",self.event)
                self.assertEqual("pending_sync",receipt["status"])
        with self.assertRaises(ValueError):
            adapter.replay(self.directory,"first",self.clients["second"])
        self.assertEqual([("first","approved-1"),("second","approved-1")],self.identities())
        self.assertEqual("queued",adapter.replay(self.directory,"first",self.clients["first"])[0]["state"])
        self.assertEqual([("second","approved-1")],self.identities())
        with self.service.store.transaction() as db:
            self.assertEqual(["first"],[r[0] for r in db.execute("SELECT client FROM intake")])

    def test_lost_ack_replays_once_and_server_failure_preserves_event(self):
        deliver=adapter.remote
        def lose_ack(profile,action,args):
            deliver(profile,action,args)
            raise ConnectionError("reply interrupted after commit")
        with patch.object(adapter,"remote",side_effect=lose_ack):
            self.assertEqual("pending_sync",adapter.send(self.directory,"first",self.clients["first"],"event.submit",self.event)["status"])
        with self.assertLogs(level="ERROR"),patch.object(self.service,"operate",side_effect=RuntimeError("temporary database error")):
            result=adapter.replay(self.directory,"first",self.clients["first"])
            self.assertEqual("pending_sync",result[0]["status"])
        self.assertEqual([("first","approved-1")],self.identities())
        adapter.replay(self.directory,"first",self.clients["first"])
        self.assertEqual([],self.identities())
        with self.service.store.transaction() as db:
            self.assertEqual(1,db.execute("SELECT COUNT(*) FROM intake").fetchone()[0])

    def test_read_grant_and_browser_session_origin(self):
        with self.assertRaises(adapter.ServiceError):
            adapter.send(self.directory,"reader",self.clients["reader"],"event.submit",self.event)
        self.assertEqual([],self.identities())
        address=self.service.server_address
        with closing(HTTPConnection(*address,timeout=3)) as http:
            ticket=self.service.ticket().removeprefix(self.service.url)
            http.request("GET",ticket)
            response=http.getresponse()
            self.assertEqual(303,response.status)
            cookie=response.getheader("Set-Cookie").split(";",1)[0]
            response.read()
            request=json.dumps({"action":"project.list","args":{}})
            for origin,expected in ((None,403),("http://other.test",403),(self.service.url,200)):
                headers={"Cookie":cookie,"Content-Type":"application/json"}
                if origin:
                    headers["Origin"]=origin
                http.request("POST","/api",request,headers)
                response=http.getresponse()
                self.assertEqual(expected,response.status)
                response.read()
