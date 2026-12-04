import json
import tempfile
import unittest
from pathlib import Path

from memory_light.api import dispatch, PROVIDERS
from memory_light.atlas import import_snapshot
from memory_light.paths import ROOT
from memory_light.store import Store


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        directory=ROOT/".local"/"tests"
        directory.mkdir(parents=True,exist_ok=True)
        self.scratch=tempfile.TemporaryDirectory(dir=directory)
        self.addCleanup(self.scratch.cleanup)
        self.store=Store(Path(self.scratch.name)/"memory.sqlite3")
        self.store.initialize()

    def test_manual_targets_return_same_reviewed_decision_and_hide_forgotten(self):
        record=self.store.call("memory.propose",{"project":"default","kind":"decision","confirmed":True,
                               "title":"火鸟交付时间","summary":"火鸟交付时间已定在周二"})
        def packet(target):
            return json.loads(dispatch(self.store,"packet.preview",{"target":target,"project":"default","task_type":"lookup","query":"火鸟交付时间"},"owner")["text"])
        for target in PROVIDERS:
            self.assertIn(record["id"],[item["id"] for item in packet(target)["items"]])
        self.store.call("memory.archive",{"id":record["id"],"expected_version":record["version"]})
        self.assertTrue(all(not packet(target)["items"] for target in PROVIDERS))

    def test_provider_receipt_is_separate_and_idempotent(self):
        self.store.call("client.create",{"id":"api","projects":["default"]})
        usage={"project":"default","provider":"fixture","request_id":"one","input_tokens":120,"output_tokens":37}
        for _ in range(2): dispatch(self.store,"usage.record",usage,"api")
        counted=dispatch(self.store,"usage.report",{"project":"default"},"owner")
        self.assertEqual(counted["provider_reported"],[{"provider":"fixture","requests":1,"input_tokens":120,"output_tokens":37}])
        with self.assertRaises(ValueError):dispatch(self.store,"usage.record",dict(usage,output_tokens=38),"api")
        with self.assertRaises(PermissionError):dispatch(self.store,"usage.report",{"project":"default"},"api")

    def test_personal_voice_is_only_used_for_imitation(self):
        record=self.store.call("memory.propose",{"project":"default","kind":"rule","confirmed":True,
            "title":"我的书信语气","summary":"开头常用问候","payload":{"attribute":"opening","behavior":"问候","expression_target":"user_voice"}})
        self.store.call("client.create",{"id":"writer","projects":["default"]})
        for task,wanted in (("write",False),("imitate_voice",True)):
            packet=dispatch(self.store,"memory.query",{"project":"default","task_type":task},"writer")
            self.assertEqual(record["id"] in [i["id"] for i in packet["items"]],wanted)

    def test_bundled_snapshot_repeat_preserves_sources_and_counts(self):
        imported=import_snapshot(self.store,"default")
        self.assertGreater(imported["records"],0)
        def counts():
            with self.store.transaction() as db:
                return [db.execute("SELECT COUNT(*) FROM "+t).fetchone()[0] for t in ("memories","sources","relations","memory_terms")]
        first=counts()
        self.assertEqual(first[:2],[imported["records"]]*2)
        self.assertGreater(first[2],0)
        self.assertEqual(first[3],0)
        import_snapshot(self.store,"default")
        self.assertEqual(counts(),first)
