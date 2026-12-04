import os
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from memory_light.obsidian import sync_vault
from memory_light.paths import ROOT
from memory_light.store import Store


class ObsidianReadingTest(unittest.TestCase):
    def setUp(self):
        work = ROOT / ".local" / "tests"
        work.mkdir(parents=True, exist_ok=True)
        scratch = tempfile.TemporaryDirectory(dir=work)
        self.addCleanup(scratch.cleanup)
        self.base = Path(scratch.name)
        previous = os.environ.get("OBSIDIAN_VAULT")
        if previous is None:
            self.addCleanup(os.environ.pop,"OBSIDIAN_VAULT",None)
        else:
            self.addCleanup(os.environ.__setitem__,"OBSIDIAN_VAULT",previous)
        os.environ["OBSIDIAN_VAULT"] = str(self.base / "含 空格的库")
        self.store = Store(self.base / "memory.sqlite3")
        self.store.initialize()

    def test_view_preserves_originals_notes_links_and_excludes_forgotten(self):
        vault = self.base / "含 空格的库"
        original = vault / "10-资料层" / "原始#文件.md"
        original.parent.mkdir(parents=True)
        original.write_text("# 原文", encoding="utf-8")
        args = {"project": "default", "kind": "fact", "summary": "来自导入资料", "content": "详细正文",
                "source": {"client": "wiki-import", "speaker": "document", "excerpt": "引文证据"},
                "payload": {"import_path": str(original)}}
        first = self.store.call("memory.propose", dict(args, title="结论 [甲]"))
        second = self.store.call("memory.propose", dict(args, title="本地复测",
                                 relations=[{"type": "依据", "id": first["id"]}]))
        info = sync_vault(self.store, "default")
        index = Path(info["index_path"])
        self.assertEqual(parse_qs(urlsplit(info["uri"]).query)["path"], [str(index)])
        self.assertEqual(info["notes"], 2)
        note = index.parent / "记忆" / (second["id"] + ".md")
        body = note.read_text(encoding="utf-8")
        for token in ("详细正文", "wiki-import", "引文证据", first["id"], "%23", "aliases:"):
            self.assertIn(token, body)
        self.assertTrue(body.startswith("---\n"))
        changed = note.stat().st_mtime_ns
        sync_vault(self.store, "default")
        self.assertEqual(note.stat().st_mtime_ns, changed)
        self.store.call("memory.archive", {"id": second["id"], "expected_version": second["version"]})
        sync_vault(self.store, "default")
        self.assertFalse(note.exists())
        self.assertNotIn(second["id"], index.read_text(encoding="utf-8"))
        self.assertEqual(original.read_text(encoding="utf-8"), "# 原文")

    def test_preserves_local_edits_and_keeps_projects_separate(self):
        self.store.call("project.create", {"id": "scope/a", "name": "另一个项目"})
        item = self.store.call("memory.propose", {"title": "个人记录", "summary": "本地",
                                                   "project": "default", "kind": "fact"})
        info = sync_vault(self.store, "default")
        other = sync_vault(self.store, "scope/a")
        self.assertEqual(other["notes"], 0)
        self.assertNotEqual(info["index_path"], other["index_path"])
        note = Path(info["index_path"]).parent / "记忆" / (item["id"] + ".md")
        note.write_text("我的补充", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "手工内容"):
            sync_vault(self.store, "default")
        self.assertEqual(note.read_text(encoding="utf-8"), "我的补充")
