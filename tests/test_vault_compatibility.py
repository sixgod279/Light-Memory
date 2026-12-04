import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / ".agents" / "skills" / "light-memory" / "scripts"


class VaultCompatibilityTest(unittest.TestCase):
    def setUp(self):
        local = ROOT / ".local"
        local.mkdir(exist_ok=True)
        area = tempfile.TemporaryDirectory(dir=local)
        self.addCleanup(area.cleanup)
        self.area = Path(area.name)
        self.environment = dict(os.environ, PYTHONUTF8="1")
        for name in ("OBSIDIAN_COMPANION_CONFIG", "OBSIDIAN_VAULT"):
            self.environment.pop(name, None)
        self.owner = str(uuid.uuid4())

    def run_script(self, script, *arguments, expected_code=0):
        result = subprocess.run([sys.executable, "-B", SCRIPTS / script, *arguments],
                                capture_output=True, text=True, encoding="utf-8", env=self.environment)
        self.assertEqual(result.returncode, expected_code, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def vault(self, *arguments, **kwargs):
        return self.run_script("vault_tool.py", "--data", self.area, *arguments, **kwargs)

    def test_archive_then_retrieve_with_evidence_and_unchanged_attachment(self):
        self.run_script("setup.py", "--data", self.area)
        vault = self.area / "obsidian" / "Vault"
        self.assertEqual(Path(self.vault("show-config")["vault"]), vault)
        note = self.vault("new-note", "--owner", self.owner, "--date", "2020-01-01", "--title", "导出列名乱码")
        source_note = Path(note["path"])
        draft = self.area / "结果.md"
        draft.write_text(source_note.read_text(encoding="utf-8").replace(
            "在此填写当前已知现象、条件或用户陈述；核验后再变更状态。", "含中文列名时需比较三个列名。"), encoding="utf-8")
        self.vault("safe-write", "--owner", self.owner, "--path", source_note,
                   "--expected-sha256", note["expected_sha256"], "--input", draft)
        self.assertFalse(self.vault("safe-write", "--owner", self.owner, "--path", source_note,
                         "--expected-sha256", note["expected_sha256"], "--input", draft, expected_code=3)["ok"])
        self.vault("new-note", "--owner", str(uuid.uuid4()), "--date", "2020-01-01", "--title", "导出列名乱码", expected_code=2)
        evidence = self.area / "复测.bin"
        evidence.write_bytes(bytes(range(256)))
        attachment = Path(note["attachment_directory"]) / evidence.name
        self.vault("safe-write", "--owner", self.owner, "--path", attachment,
                   "--expected-sha256", "NONE", "--input", evidence)
        self.vault("release-lock", "--owner", self.owner)
        inventory = self.vault("check-archive", "--manual")
        self.assertCountEqual(inventory["manifest"], [p.relative_to(vault).as_posix() for p in (source_note, attachment)])

        source = "10-资料层/02-经验知识/项目/导出列名乱码.md"
        archive_file = "10-资料层/01-原始资料/日志与测试数据/复测.bin"
        index = "00-检索层/故障目录.md"
        proposal = self.area / "目录.md"
        digest = hashlib.sha256(draft.read_bytes()).hexdigest()
        proposal.write_text((vault / index).read_text(encoding="utf-8")
                            + f"\n## 导出列名乱码\n\n- 来源哈希: `sha256:{digest}`\n- 资料: [[{source[:-3]}]]\n",
                            encoding="utf-8")
        transaction = self.vault("begin-transaction", "--mode", "archive", "--owner", self.owner,
                                 "--path", source_note, "--path", attachment)
        token = ("--transaction-id", transaction["transaction_id"], "--owner", self.owner)
        self.vault("extend-transaction", *token, "--path", index, "--path", source, "--path", archive_file)
        for path, content in ((source, draft), (archive_file, evidence), (index, proposal)):
            self.vault("atomic-write", *token, "--path", path, "--input", content)
        for file in (source_note, attachment):
            self.vault("quarantine", *token, "--path", file)
        scan = self.vault("scan")
        for category in ("stale_index_entries", "broken_wiki_links", "orphan_source_documents"):
            self.assertEqual(scan["issue_counts"][category], 0)
        for stage in ("VALIDATED", "COMMITTED"):
            self.vault("advance-transaction", *token, "--stage", stage)
        self.vault("mark-archived", "--transaction-id", transaction["transaction_id"],
                   "--date", inventory["pending_dates"][0], "--auto")
        self.assertEqual((vault / archive_file).read_bytes(), evidence.read_bytes())
        self.assertIn(str(vault / index), [row["path"] for row in self.vault("search-index", "--query", "导出列名乱码")["results"]])
        self.assertTrue(self.vault("candidate-search", "--query", "导出列名乱码")["results"])
        self.assertTrue(self.vault("health")["ok"])
        self.assertFalse(self.vault("check-archive", "--manual")["due"])
        self.vault("new-note", "--owner", self.owner, "--date", "2020-01-02", "--title", "稍后补录的问题")
        self.assertEqual(self.vault("check-archive")["reason"], "today-already-auto-archived-new-content-waits")
        self.assertTrue(self.vault("check-archive", "--manual")["due"])

    def test_adoption_preserves_relative_legacy_vault_settings_and_open_transaction(self):
        legacy = self.area / "旧配置"
        legacy.mkdir()
        source_config = legacy / "config.json"
        source_config.write_text(json.dumps({"vault":"旧库", "timezone":"UTC", "archive_time":"18:08",
                                              "capture_preferences":False, "auto_capture":False}), encoding="utf-8")
        self.run_script("setup.py", "--config", source_config)
        old_vault = legacy / "旧库"
        note = old_vault / "00-检索层" / "知识库入口.md"
        previous = note.read_bytes()
        transaction = self.run_script("vault_tool.py", "--config", source_config, "begin-transaction",
                                      "--mode", "archive", "--owner", self.owner, "--path", note)
        token = ("--transaction-id", transaction["transaction_id"], "--owner", self.owner)
        self.run_script("vault_tool.py", "--config", source_config, "atomic-write", *token, "--path", note,
                        "--input", source_config)
        result = self.run_script("setup.py", "--data", self.area, "--from-config", source_config)
        self.assertEqual(Path(result["vault"]), old_vault)
        self.assertFalse(self.run_script("setup.py", "--data", self.area, "--from-config", source_config)["config_created"])
        self.assertFalse(self.vault("health", expected_code=3)["ok"])
        settings = self.vault("show-config")
        self.assertFalse(settings["auto_capture"])
        self.assertFalse(settings["capture_preferences"])
        self.assertEqual(settings["archive_time"], "18:08")
        self.vault("rollback-transaction", *token)
        self.assertTrue(self.vault("health")["ok"])
        self.assertEqual(note.read_bytes(), previous)


if __name__ == "__main__":
    unittest.main()
