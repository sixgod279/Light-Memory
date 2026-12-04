#!/usr/bin/env python3
"""Create machine-local configuration and initialize a Vault without overwriting user data."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

# The bundled Windows interpreter isolates sys.path from the launched script.
if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from vault_tool import default_config_path, effective_settings, runtime_root, write_new_text


def adopt_config(source: Path, destination: Path) -> dict:
    legacy = json.loads(source.read_text(encoding="utf-8-sig"))
    if not isinstance(legacy, dict):
        raise ValueError("旧配置应为 JSON 对象")
    original = legacy.get("vault", "~/ObsidianKnowledge")
    if not isinstance(original, str) or not original.strip():
        raise ValueError("旧 vault 路径无效")
    vault = (source.parent / Path(original).expanduser()).resolve()
    if not vault.is_dir():
        raise ValueError(f"找不到旧 Vault，请核对路径: {vault}")
    if destination == source:
        raise ValueError("迁移目标配置应与旧配置使用不同路径")
    settings = effective_settings(config=source, vault=vault)
    if destination.exists():
        if json.loads(destination.read_text(encoding="utf-8-sig")) != settings:
            raise ValueError("目标配置已存在且内容不同；请用 --config 指定新的配置文件，或直接使用旧配置")
        created = False
    else:
        created = write_new_text(destination, json.dumps(settings, ensure_ascii=False, indent=2) + "\n")
        if not created:
            raise ValueError("另一进程刚创建了目标配置，请重新运行迁移")
    return {"ok": True, "config": str(destination), "config_created": created,
            "vault": str(vault), "runtime": str(runtime_root(vault))}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", default=os.environ.get("OBSIDIAN_COMPANION_CONFIG"))
    parser.add_argument("--data", help="记忆之光项目内的数据目录，与 memory.py --data 共用")
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--vault", help="初始化 Vault 路径，保留已有设置")
    choice.add_argument("--from-config", help="接续旧版配置、资料与事务记录，仅写新的配置文件")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent.parent
    try:
        config_path = Path(args.config).expanduser().resolve() if args.config else default_config_path(args.data)
        if args.from_config:
            result = adopt_config(Path(args.from_config).expanduser().resolve(), config_path)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        defaults = json.loads((root / "assets" / "config.example.json").read_text(encoding="utf-8"))
        if config_path.exists():
            if args.vault:
                raise ValueError("已有配置不会覆盖；请先查看 show-config，再明确编辑现有配置中的 vault")
            created = False
        else:
            target = args.vault or os.environ.get("OBSIDIAN_VAULT")
            if target:
                defaults["vault"] = str(Path(target).expanduser().resolve())
            config_path.parent.mkdir(parents=True, exist_ok=True)
            with config_path.open("x", encoding="utf-8") as handle:
                json.dump(defaults, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            created = True
        command = [sys.executable, str(root / "scripts" / "vault_tool.py"), "--config", str(config_path)]
        results = {}
        for operation in ("show-config", "init", "health", "check-archive"):
            run = subprocess.run(command + [operation], capture_output=True, text=True, encoding="utf-8")
            if run.returncode:
                raise RuntimeError(f"{operation} failed: {run.stdout} {run.stderr}")
            results[operation] = json.loads(run.stdout)
            if operation == "health" and not results[operation].get("ok"):
                raise RuntimeError("存在未完成事务；已保留配置和资料，请按 health 报告恢复后继续")
        print(json.dumps({"ok": True, "config": str(config_path), "config_created": created,
                          "checks": results}, ensure_ascii=False, indent=2))
        return 0
    except (OSError, ValueError, RuntimeError) as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
