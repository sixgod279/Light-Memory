import argparse
import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from memory_light.obsidian import _vault_tools
from memory_light.paths import ROOT


class VaultGitTest(unittest.TestCase):
    def setUp(self):
        base = ROOT / ".local" / "tests"
        base.mkdir(parents=True,exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=base)
        self.addCleanup(tmp.cleanup)
        self.vault = Path(tmp.name) / "Vault"
        self.vault.mkdir()
        self.remote = self.vault.parent / "test.git"
        self.tool = _vault_tools()
        self.settings = dict(self.tool.DEFAULT_CONFIG,git_sync_enabled=True,git_private_repository="example/private")
        self.args = argparse.Namespace(vault=str(self.vault),settings=self.settings,owner="test-user",
                                       manual=True,remote="origin",branch=None,date=None,resume=False)

    def git(self, folder, *args):
        result = subprocess.run(["git","-C",str(folder),*args],capture_output=True,encoding="utf-8")
        self.assertEqual(result.returncode,0,result.stderr)
        return result.stdout.strip()

    def init_repo(self):
        self.git(self.vault,"init","-b","main")
        self.git(self.vault,"config","user.name","Test")
        self.git(self.vault,"config","user.email","test@example.invalid")
        self.git(self.vault,"config","commit.gpgSign","false")
        self.git(self.vault,"remote","add","origin","https://github.com/example/private.git")
        self.remote.mkdir()
        self.git(self.remote,"init","--bare")
        (self.vault / "笔记.md").write_text("原文",encoding="utf-8")

    def sync(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.tool.command_git_sync(self.args)
        return json.loads(out.getvalue())

    def test_only_confirmed_vault_root_and_single_private_push_target(self):
        self.assertIn("vault-must-be-repository-root",self.sync()["missing"])
        self.init_repo()
        self.git(self.vault,"remote","set-url","--push","origin","https://github.com/other/different")
        self.assertIn("confirmed-private-push-url",self.sync()["missing"])
        self.assertEqual(self.git(self.vault,"diff","--cached","--name-only"),"")
        self.git(self.vault,"remote","set-url","--add","--push","origin","https://github.com/example/private.git")
        self.assertIn("confirmed-private-push-url",self.sync()["missing"])
        self.settings["git_sync_enabled"] = False
        self.assertEqual(self.sync()["status"],"needs_configuration")

    def test_archive_then_pinned_retry_and_no_empty_commit(self):
        self.init_repo()
        note = self.vault / "90-待入层" / "work" / "2026-01-01" / "note.md"
        note.parent.mkdir(parents=True)
        note.write_text("待归档",encoding="utf-8")
        self.assertEqual(self.sync()["status"],"pending_inbox_requires_archive")
        loose = self.vault / "90-待入层" / "散放的笔记.md"
        note.rename(loose)
        self.assertIn("unfiled",self.sync())
        loose.rename(self.vault / "已归档.md")
        with self.tool.vault_lease(self.vault,"reading-view","reader"):
            self.assertEqual(self.sync()["status"],"lock_conflict_retry_next_interaction")
        original_run = self.tool.git_run
        sent = []
        def local_transport(vault,*args):
            if args[0] != "push":
                return original_run(vault,*args)
            sent.append(args[-1])
            if len(sent) == 1:
                return subprocess.CompletedProcess(args,1,"","offline")
            return original_run(vault,"push","--no-follow-tags",str(self.remote),args[-1])
        with patch.object(self.tool,"git_run",side_effect=local_transport):
            first = self.sync()
            self.assertEqual(first["status"],"pending_push")
            note.write_text("重试期间的新草稿",encoding="utf-8")
            self.assertEqual(self.sync()["status"],"pushed")
            self.assertEqual(sent,[first["commit"]+":refs/heads/main"]*2)
            self.assertEqual(self.git(self.remote,"rev-parse","refs/heads/main"),first["commit"])
            note.unlink()
            self.assertEqual(self.sync()["status"],"no_changes")
            self.assertEqual(self.git(self.vault,"rev-list","--count","HEAD"),"1")
        (self.vault / "修改.md").write_text("新内容",encoding="utf-8")
        denied = []
        def auth_failure(vault,*args):
            if args[0] == "push":
                denied.append(args[-1])
                return subprocess.CompletedProcess(args,1,"","authentication failed")
            return original_run(vault,*args)
        with patch.object(self.tool,"git_run",side_effect=auth_failure):
            self.assertEqual(self.sync()["status"],"pending_push")
            self.assertEqual(self.sync()["status"],"manual_intervention")
            self.assertEqual(self.sync()["status"],"manual_intervention")
        self.assertEqual(len(denied),2)
        self.assertEqual(denied[0],denied[1])

    def test_weekly_cutoff_catchup_and_manual_intervention(self):
        v = self.tool
        v.ensure_runtime(self.vault)
        path = v.runtime_paths(self.vault)["git"]
        state = {"initialized_at":"2026-01-01T00:00:00+08:00","last_successful_week":"2026-W47"}
        v.save_json(path,state)
        def schedule(day,hour,minute=0):
            return v.git_schedule(self.vault,self.settings,datetime(2026,11,day,hour,minute,tzinfo=v.BEIJING))
        self.assertFalse(schedule(27,17,29)["due"])
        self.assertTrue(schedule(27,17,30)["due"])
        self.assertTrue(schedule(30,9)["catch_up"])
        v.save_json(path,dict(state,pending_push={"target_week":"2026-W48","category":"manual_intervention"}))
        self.assertEqual(schedule(30,9)["next_action"],"manual-intervention")
        self.assertFalse(schedule(30,9)["catch_up"])
        v.save_json(path,{"last_successful_week":"2026-W45"})
        self.assertFalse(schedule(27,16)["due"])
