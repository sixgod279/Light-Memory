<div align="center">

# ✨ 记忆之光 · The Light of Memory

**一台电脑保存一份记忆库 — 面向多 AI 协作的本地优先、可验证长期记忆引擎**

让桌面端、浏览器与多个 AI 共享同一份本地 SQLite 记忆库；以证据驱动沉淀经验，以分层召回将 10 万级记忆压缩至 **96 估算 Token**。

[![Platform](https://img.shields.io/badge/Platform-Windows%20x64%20%7C%20Web-0078D6?style=flat-square)](#快速开始)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](#快速开始)
[![Storage](https://img.shields.io/badge/Storage-Local%20SQLite-0F80CC?style=flat-square&logo=sqlite&logoColor=white)](#核心架构与分层检索)
[![Protocol](https://img.shields.io/badge/Protocol-MCP%20stdio%20%7C%20HTTP-6B4FBB?style=flat-square)](#让-ai-接入记忆库)
[![Vault](https://img.shields.io/badge/Obsidian-3--Layer%20Vault-7C3AED?style=flat-square)](#与-obsidian-联动)
[![License: MIT](https://img.shields.io/badge/License-MIT-2EA44F?style=flat-square)](LICENSE)

[核心特性](#为什么选择记忆之光) · [界面预览](#界面预览) · [架构与检索](#核心架构与分层检索) · [基准测试](#实测基准) · [快速开始](#快速开始) · [AI 接入](#让-ai-接入记忆库) · [Obsidian 联动](#与-obsidian-联动) · [迁移与验收](#进阶指南) · [License & Disclaimer](#license)

</div>

---

> [!IMPORTANT]
> **全面替代声明**：本项目内置的 `light-memory` Skill 已**全面替代并完整涵盖**原项目 [sixgod279/obsidian-knowledge-companion](https://github.com/sixgod279/obsidian-knowledge-companion) 的全部功能（包括分层检索、经验收录、证据状态管理、无需安装 Obsidian 即可使用的 Markdown 三层知识库与事务归档恢复），并进一步升级为支持本地 SQLite 记忆引擎、多 AI MCP 协同与 3D 记忆图谱的完整方案。
>
> ⭐ 如果你喜欢这个 Skill，欢迎点一个 **Star** 支持一下！

## 界面预览

> 桌面版与网页版均支持在「常规列表」与「记忆之光 3D 图谱」之间一键切换。

<table>
  <tr>
    <td width="50%" align="center">
      <img src="docs/assets/atlas-preview.png" alt="记忆之光 3D 神经图谱预览（已脱敏）" />
      <br />
      <sub><b>记忆脑 · 3D 神经图谱</b>：按六大脑区与分类索引浏览活跃记忆与关联节点</sub>
    </td>
    <td width="50%" align="center">
      <img src="docs/assets/forgotten-sky-preview.png" alt="遗忘星空预览（已脱敏）" />
      <br />
      <sub><b>遗忘星空 · 归档与重拾</b>：闲置记忆转入独立遗忘层，支持模糊检索与一键重拾</sub>
    </td>
  </tr>
</table>

---

## 为什么选择记忆之光？

日常同时使用多个 AI（Codex、GPT、Claude、Gemini、DeepSeek 等）时，常见痛点并不是「模型不够强」，而是**记忆断层**：同一条规则反复重申、踩过的坑下次继续踩、全量塞进 Prompt 又贵又容易稀释注意力。

**记忆之光** 提供一套完整的本地记忆基础设施：

- **🔒 本地优先，一库多端**：所有数据保存在本机 `.local/runtime/memory.sqlite3`，不上传云端、不自动抓取第三方聊天记录；桌面应用、浏览器工作台与各 AI 客户端共同读写同一份数据库。
- **✅ 证据驱动，先验后用**：AI 提议或日常记录的问题先进入「待入层」，经人工确认或实测验证后才进入「生效层」参与召回，避免未验证猜测污染后续上下文。
- **⚡ L0 / L1 / L2 分层按需召回**：在 1,000 / 10,000 / 100,000 张活跃问题卡实测中，唯一答案 Top-3 命中率均为 **100%**，记忆载荷 P95 稳定在 **96 估算 Token**，彻底告别全量 Prompt 注入。
- **🤖 独立身份与多 AI 协同**：为每个 AI 客户端签发独立凭据与项目级权限（读写 / 只读，可随时撤回）；原生支持 **MCP (stdio)**、本机 HTTP API，以及面向网页端 AI 的一键「记忆包」与显式任务交接。
- **🌌 双向生命周期与遗忘星空**：支持活跃记忆与独立遗忘层的双向转场；闲置或过期记忆自动沉淀至遗忘星空，需要时可通过模糊词搜索并一键重拾，依据变化时自动回归复核队列。
- **📚 Obsidian 三层阅读库联动**：按需将 SQLite 项目记忆同步为可检索的 Markdown 阅读库，保留原资料层、逐段证据规则、并发写锁与可选私有 GitHub 归档同步。

---

## 核心架构与分层检索

```mermaid
flowchart LR
    subgraph Clients["AI 客户端与入口"]
        direction TB
        C1["Codex / MCP 宿主<br/>(MCP stdio 独立凭据)"]
        C2["网页端 AI<br/>(GPT / Claude / Gemini / DeepSeek)"]
        C3["桌面端 & 浏览器工作台<br/>(常规列表 / 3D 记忆脑)"]
    end

    subgraph Core["本地记忆服务 (127.0.0.1:8765)"]
        direction TB
        API["身份鉴权 · 项目隔离 · 审计日志"]
        Recall["分层检索引擎<br/>L0 规则/断点 → L1 活跃索引 → L2 按需详情"]
        WF["工作流引擎<br/>待入审阅 · 问题验证 · 显式交接 · 周维护"]
    end

    subgraph Storage["本地持久化"]
        direction TB
        DB[("SQLite 数据库<br/>.local/runtime/memory.sqlite3")]
        Vault["Obsidian 三层 Vault<br/>(按需同步 Markdown / 可选私有 Git)"]
    end

    C1 <--> API
    C2 -. "记忆包 / 手动导入" .-> C3
    C3 <--> API
    API --> Recall
    API --> WF
    Recall <--> DB
    WF <--> DB
    DB -. "同步阅读库" .-> Vault
```

| 召回层级 | 载入时机 | 内容与作用 |
| :--- | :--- | :--- |
| **L0 · 规则与断点** | 会话 / 任务入口 | 注入当前项目生效的明示规则、表达偏好与任务断点，保证风格与约束不漂移。 |
| **L1 · 中文活跃索引** | 遇到具体问题时 | 基于词条索引快速定位相关记忆候选与摘要，控制单轮上下文预算并输出结构化回执。 |
| **L2 · 指定详情展开** | 命中候选后按需拉取 | 按主键精确展开完整步骤、验证记录与来源原话，避免无关正文占用 Token。 |

---

## 实测基准

基于固定 20 题合成任务（含 12 道唯一答案症状/别名/自然语言检索，以及同名不同平台、规则覆盖、冲突、低预算、断点续接等场景），在冷 L1 缓存下对 3 个规模的活跃已验证问题卡进行本机实测：

| 活跃问题卡规模 | 唯一答案 Top-3 命中率 | 全量注入基线（估算 Token / 题） | 分层检索 P95（估算 Token / 题） | 本机检索 P95 耗时 |
| :---: | :---: | :---: | :---: | :---: |
| **1,000 张** | **100%** (12 / 12) | 166,688 | **96** | 105.23 ms |
| **10,000 张** | **100%** (12 / 12) | 1,651,688 | **96** | 62.21 ms |
| **100,000 张** | **100%** (12 / 12) | 16,501,688 | **96** | 189.79 ms |

> 估算口径为紧凑 JSON 的 UTF-8 字节数除以 3 向上取整；完整机型、逐题结果、SQLite 查询计划与基线详见 [benchmarks/results.json](benchmarks/results.json)。运行 `python benchmarks/run.py` 可在本机复现全部测试。

---

## 快速开始

### 方式一：Windows 桌面版（推荐）

1. 双击根目录的 **`记忆之光.exe`** 即可打开本地记忆库（默认开启暗色「常规」列表，点击顶部「记忆之光」切换 3D 记忆脑与遗忘星空，应用会自动记住偏好）。
2. 左上角「管理」进入工作台，右上角齿轮进入「项目设置」。关闭窗口后，后台记忆服务仍持续为已授权 AI 提供检索。
3. 请将 `记忆之光.exe` 与项目目录一起保留，数据库位于 `.local/runtime/memory.sqlite3`。

> **运行环境与源码构建**：Windows x64、.NET Framework 4.6.2+、Microsoft Edge WebView2 Runtime（项目内附带桌面服务所需 Python）。源码检出后可执行 `python desktop/build.py` 生成 EXE 与运行文件；首次构建需联网校验依赖，构建完成后即可离线运行。

### 方式二：命令行 / 浏览器入口

需要 **Python 3.11+**。双击根目录 **`启动记忆库.cmd`**，或在终端运行：

```powershell
python memory.py launch
```

- 浏览器会自动打开本机工作台（默认监听 `127.0.0.1:8765`）；关闭页面不影响后台服务，再次运行即可重开。
- 前台调试可使用 `python memory.py serve --open`（`Ctrl+C` 停止）。
- 想先免部署体验界面？直接双击打开根目录的 **`神经图谱样例.html`** 即可离线预览 3D 图谱与遗忘星空；如需将样例导入真实库，可在工作台「导入 → 导入本地快照」一键收录。

### 4 步体验核心闭环

1. **记录问题**：在「项目管理」新建项目（或使用 `default`），在「记忆库」添加一条工作问题（如「Windows Excel 双击打开导出 CSV 时中文乱码」），填写组件、环境、短答案、步骤与原话。
2. **验证生效**：打开该待入记录，填写验证人、方法、验收标准与实际观察；确认后自动进入生效列表与 3D 图谱。
3. **跨 AI 复盘与召回**：在「记忆包」选择目标 AI 并输入症状，一键预览并复制；通过 MCP 接入的客户端可直接检索并按 ID 展开验证出处。
4. **遗忘与重拾**：在图谱将不再活跃的记忆移入遗忘层，进入「遗忘星空」模糊搜索并一键重拾；依据或有效期已变化的记录会自动回到复核队列。

---

## 让 AI 接入记忆库

仓库内置配套 Skill：[`.agents/skills/light-memory/SKILL.md`](.agents/skills/light-memory/SKILL.md)。在本地服务运行时，另开终端为指定客户端注册独立身份并导出 MCP 配置：

```powershell
# 1. 为客户端授权指定项目（只读权限可追加 --read-only）
python memory.py connect codex default

# 2. 打印该电脑对应的 MCP 配置（JSON 宿主省略 --format codex）
python memory.py config --profile codex --format codex
```

> 传输层遵循 [MCP stdio 规范](https://modelcontextprotocol.io/specification/2025-06-18/basic/transports)（UTF-8，每行一条 JSON-RPC 消息）。每个客户端请使用独立名称，权限可在工作台「项目管理」随时撤回。详细接口与字段见 [开发接口.md](开发接口.md) 和 [连接规则](.agents/skills/light-memory/references/连接.md)。

### 已验证的接入与协作方式

| 接入方式 | 能力与实测范围 |
| :--- | :--- |
| **Codex CLI（项目 stdio MCP）** | 已在真实 app-server 宿主中完成工具发现、提议、确认、换代查询与展开原话全流程验证。 |
| **网页端 AI（GPT / Gemini / DeepSeek / Claude）** | 通过工作台「记忆包」生成针对性上下文并复制使用，网页端产出的新结论可手动导入待入层；本应用不会自动读取第三方聊天记录。 |
| **自建 API 应用与其他 MCP 宿主** | 提供独立凭据、本机 HTTP 工具接口、JSON Schema 与标准 stdio 配置。 |
| **多 AI 显式任务交接** | 仅在用户明确指定任务与接收方时由工作台或 `handoff.request` 发起；支持由独立授权客户端按任务领取、执行并返回结构化回执。 |
| **可选本机 Ollama 后台整理** | 支持自定义本机端口、模型与每日预算，预估用量后入队；已通过受控本机服务验证协议、预算与重试机制。 |

> **自动收录与隐私边界**：「项目设置 → 自动收录工作问题」默认开启（可按项目关闭），仅在实测通过或用户确认高价值时送入待入层，经复核才参与检索；「记录对话情绪」默认关闭，由用户按需开启。

---

## 与 Obsidian 联动

进入工作台或图谱右上角「⚙️ 项目设置 → Obsidian 知识库」，点击 **「更新阅读库」**。首次使用在 Obsidian 中选择「打开文件夹作为仓库」并选中页面提示的目录，此后点击「在 Obsidian 中打开」即可通过 [Obsidian URI](https://help.obsidian.md/Extending+Obsidian/Obsidian+URI) 直达当前项目索引（未安装 Obsidian 时也可用任意 Markdown 编辑器直接阅读）。

| Vault 目录 | 用途 |
| :--- | :--- |
| `00-检索层/知识库入口.md` | 检索原资料索引、证据状态与适用范围。 |
| `10-资料层`、`90-待入层` | 维护原件、附件旁注与待归档问题，保留逐段证据规则、并发写锁与事务归档/恢复。 |
| `20-记忆之光/<项目>/记忆索引.md` | 按状态浏览 SQLite 在库记忆、按标题搜索、展开来源与沿关联跳转；手工修改过的阅读副本在刷新时会提示冲突并保留。 |

- 新机器默认目录为 `.local/obsidian/Vault`；旧库迁移与接续命令见 [Obsidian 工作流](.agents/skills/light-memory/references/Obsidian工作流.md)。
- 支持已配置确认的私有 GitHub 仓库归档同步（Vault 需拥有独立 Git 根目录），详见 [Git 同步说明](.agents/skills/light-memory/references/git-workflow.md)。

---

## 进阶指南

<details>
<summary><b>📦 把现有记忆迁移到另一台 Windows x64 电脑</b></summary>

1. 在旧机工作台「项目管理 → 备份与维护」创建一致性备份；关闭桌面窗口，停止后台服务与正在写入 Vault 的任务后，复制完整项目目录（保留 `.local`、`.agents`、`desktop/runtime` 和 `记忆之光.exe`）。Git 仓库已默认忽略本机数据与编译产物。
2. 在新机将文件夹放到任意可写路径（支持更换盘符），双击 `记忆之光.exe` 核对项目与活跃记忆数。
3. 在新机 AI 客户端启用 `.agents/skills/light-memory`（全局 Skill 目录可用 Junction 指向该项目目录），并在新项目根目录重新生成 MCP 配置后调用一次 `memory_query` 验证：

```powershell
.\desktop\runtime\python\python.exe memory.py connect codex default
.\desktop\runtime\python\python.exe memory.py config --profile codex --format codex
```

> 迁移后两台设备各自独立维护 SQLite 数据库；项目目录外的原始附件、私有 Git 凭据或 DSH 登录环境需在新机单独配置。

</details>

<details>
<summary><b>🗂️ 项目结构与数据目录</b></summary>

| 路径 | 说明 |
| :--- | :--- |
| `memory.py`、`memory_light/server.py`、`adapter.py` | 命令行入口、回环 HTTP 服务、浏览器会话、MCP stdio 与离线补送 |
| `memory_light/store.py` | SQLite 事务、证据关系、版本历史、项目授权、独立遗忘表、周维护与备份恢复 |
| `memory_light/recall.py`、`policy.json` | L0 规则与断点、L1 中文活跃索引、L2 指定详情、预算与结构化回执 |
| `memory_light/workflows.py`、`enrichment.py` | 逐轮事件、习惯、问题卡、显式交接与本机后台整理队列 |
| `memory_light/atlas.py`、`web/`、`神经图谱样例.html` | SQLite 图谱桥接、本机管理工作台、常规/3D 双模式与双向星空转场 |
| `desktop/` | Windows 桌面壳（WebView2）构建脚本与运行时 |
| `.agents/skills/light-memory/` | 三层原库维护 Skill、脚本、模板与工作流参考 |
| `.local/runtime/` | 正式 SQLite 数据库、启动凭据、客户端独立配置、待同步队列、导出与备份（已加入 `.gitignore`） |
| `tests/`、`benchmarks/` | 单元测试、真实宿主冒烟测试与 20 题分层检索基准 |

</details>

<details>
<summary><b>🧪 测试验收、基准复跑与独立试验库</b></summary>

```powershell
# 全量单元测试
python -m unittest discover -s tests -v

# 真实 Codex CLI 宿主冒烟测试（需本机已安装 Codex CLI）
python tests/codex_host_smoke.py

# 1K / 10K / 100K 分层检索基准复跑
python benchmarks/run.py
```

如需隔离启动一份独立试验库，可通过 `--data` 指定目录（`connect`、`config`、`call` 均支持相同参数）：

```powershell
python memory.py --data .local/试验库 serve --port 8766
```

</details>

---

## 更多文档

- [开发接口与字段说明](开发接口.md)
- [Light-Memory Skill 使用指南](.agents/skills/light-memory/SKILL.md)
- [分层检索实测报告 (JSON)](benchmarks/results.json)

---

## License

This project is open-sourced under the [MIT License](LICENSE) (Copyright (c) 2026 `sixgod279`). Anyone is free to use, copy, modify, merge, publish, distribute, sublicense, create derivative works, and build upon this software for personal or commercial purposes, subject to the terms in the [LICENSE](LICENSE) file.

## Disclaimer & Legal Notice

By downloading, installing, running, modifying, or integrating this Software, you acknowledge and agree to the following terms:

1. **No Warranty & Limitation of Liability**: This Software is provided on an **"AS IS"** and **"AS AVAILABLE"** basis without warranties of any kind, whether express, implied, or statutory. In no event shall the author (`sixgod279`) or contributors be liable for any direct, indirect, incidental, special, exemplary, or consequential damages — including but not limited to loss of data, database corruption, business interruption, loss of profits, or system malfunction — arising out of or in connection with the use or inability to use this Software.
2. **Data Ownership, Privacy & Backups**: This Software operates as a local-first tool. You retain full control and sole responsibility for all data, notes, credentials, API tokens, and attachments stored in your local database, Obsidian Vault, or synced to external repositories (such as private GitHub repositories). You are solely responsible for maintaining regular backups, safeguarding credentials, and ensuring that no confidential, personal, or regulated data is inadvertently exposed or shared.
3. **AI Outputs & User Verification**: Memory entries, summaries, moods, or drafts generated or assisted by third-party AI models may contain inaccuracies, omissions, or hallucinations. You are solely responsible for reviewing, verifying, and validating all retrieved or generated content before relying on it in production, engineering, or decision-making workflows. Nothing in this Software constitutes professional legal, medical, financial, or safety-critical advice.
4. **Compliance with Laws & Third-Party Terms**: You are solely responsible for ensuring that your use of this Software, including any integration with third-party AI services, MCP hosts, local models, or version control platforms, complies with all applicable laws, regulations, and third-party Terms of Service.
5. **Trademarks & Non-Affiliation**: All third-party product names, logos, and trademarks mentioned in this repository (including but not limited to Obsidian, Windows, GitHub, SQLite, Codex, OpenAI, GPT, Claude, Gemini, DeepSeek, and Ollama) are the property of their respective owners. Their mention does not imply any affiliation with, endorsement by, or sponsorship from those entities.

---

<div align="center">
  <sub>页面设计灵感参考抖音 <b>c1203d</b></sub><br />
  <sub>如果这个项目与 Skill 对你的日常工作有帮助，欢迎点亮右上角的 ⭐ <b>Star</b>！</sub>
</div>
