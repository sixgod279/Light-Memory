# 使用和维护 Obsidian 库

以下命令在 `.agents/skills/light-memory` 目录运行。也可以从任意工作目录指定脚本的绝对路径。脚本可独立运行，模板、检索、锁和归档都在本 Skill 内。安装 Obsidian 的用户可以在软件里选择「打开文件夹作为仓库」，选中 `show-config` 返回的 `vault`，从 `00-检索层/知识库入口.md` 或专题索引阅读原件和旁注。

## 选择知识库

- 新库运行 `python scripts/setup.py`。默认创建当前记忆之光项目里的 `.local/obsidian/Vault`，配置为同级 `config.json`。隔离数据区可给 setup 与 vault_tool 同时传 `--data .local/试验库`。初次使用已有 Vault，可运行 `python scripts/setup.py --vault "已有的目录"`，它会补齐三层和模板。
- 接续已安装的旧版时，先查看旧配置的有效路径并确认正在进行的会话。下列命令只把旧路径和偏好登记到记忆之光，在相同 Vault 上继续使用原有锁、快照、隔离区和归档记录。迁移后让 light-memory 负责后续捕获与归档。遇到未完成事务先用原 owner 继续或按清单回滚。

```powershell
python scripts/setup.py --from-config "$env:USERPROFILE/.config/obsidian-knowledge-companion/config.json"
python scripts/vault_tool.py show-config
python scripts/vault_tool.py health
```

已有其他项目配置时，接续命令会保留它。此时可以在原配置上直接操作，例如 `python scripts/vault_tool.py --config "<旧配置路径>" search-index --query "关键词"`。也可给 setup 加 `--config "<新的配置文件>" --from-config "<旧配置路径>"`，随后为这套库指定相同的 `--config`。原 Vault 的相邻目录 `.<Vault名>-runtime` 保存进行中的事务、锁和历史快照。搬迁整个旧库前先处理进行中的事务。配置优先级和时区细节见 [本地配置](configuration.md)。

## 检索与日常记录

进入 Vault 工作流时先用 `show-config`、`health`、`check-archive` 读取当前配置、恢复状态和归档清单。显式要求跳过本轮知识库时跳过自动检索、记录和归档。已连接项目还需遵守该项目的自动收录开关。用户可以明确指定本轮只执行其中一项。

1. `auto_retrieve` 开启时，先运行 `search-index --query "项目、版本、现象" --limit 8`。核对命中的范围、状态、哈希，只展开路由指向的资料。无直接记录时说明缺口。代码、日志和当前实测优先。用户要求或 `show_sources` 开启时说明实际采用的证据。
2. 读完资料后可用 `propose-index-update --index <索引> --source <资料> --reason <修订理由> --owner <会话UUID>` 在待入层提出目录修订。归档时重检索引和来源哈希。
3. `auto_capture` 开启时记录有长期价值的工程问题和决策；自动记录个人偏好还须 `capture_preferences` 开启。用 `new-note --title "问题标题" --kind experience --project "项目" --owner <会话UUID>` 创建或复用同一天的同题笔记和附件锁，以 `safe-write` 和返回的哈希提交改动，`heartbeat` 续租，写完 `release-lock`。删除走 `safe-delete` 隔离。
4. 经验和待入文档每一知识性段落保留状态、日期及适用证据，使用事实、未验证、错误、过时四种状态。把代码审查、编译、自动测试和实机验证分清。PDF、图纸、图片和日志按原件保留，用同目录旁注登记来源、版本、哈希、范围和解析结果。只对可靠解析过的内容形成结论。

[三层目录和索引](vault-layout.md) · [状态块和迁移](status-schema.md) · [锁、并发与恢复](concurrency-transactions.md)

## 归档

在配置时区超过截止时间、自动归档开启且有积压的交互中，按 `check-archive` 返回的清单启动归档。用户主动要求时运行 `check-archive --manual`。归档时冻结待入清单，锁定清单及上两层，在 Vault 外建立事务快照。用 `candidate-search` 的排序收窄查重范围，再阅读全文和证据，区分完全重复、语义重复、适用版本并存、冲突和无关。发生冲突保留双方。更新正式资料及对应索引，运行 `scan` 验证，依次确认 `VALIDATED` 和 `COMMITTED`，再 `mark-archived`。清单外新增内容留到下次。用 `cleanup-runtime` 清理超过七天的已完成恢复数据。具体参数与处理顺序见 [归档工作流](archive-workflow.md)。

桌面个人版的周五 GitHub 上传、错过后的补归档、固定提交重试和异常处理见 [私有 GitHub 同步](git-workflow.md)。

浏览用的 `20-记忆之光` 来自工作台记忆；更正其中的数据应在工作台进行。旧库的三层仍可在 Obsidian 中直接编辑，事务会检查被其他编辑器更改的哈希。

Vault 工具、三层规范、证据规则与模板源于 sixgod279 的 [obsidian-knowledge-companion，d930449](https://github.com/sixgod279/obsidian-knowledge-companion/tree/d930449e844a3237cb81cd913c47f5a1478e3fae)。本项目调整了数据目录、迁移入口以及与工作台的协作方式。
