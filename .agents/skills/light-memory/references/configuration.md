# 本地配置

公开分享时只携带 `assets/config.example.json`，不要附带填写过的本地配置、Vault、运行状态、凭据或个人日志。无需修改安装目录里的文件。

在 Skill 目录运行 `python scripts/setup.py`，可在当前项目的 `.local/obsidian/config.json` 创建本地配置并初始化知识库。接续旧配置见 [Obsidian 工作流](Obsidian工作流.md)。已有单独配置可按以下方式使用。

```powershell
python scripts/vault_tool.py --config "<CONFIG_PATH>" show-config
python scripts/vault_tool.py --config "<CONFIG_PATH>" init
python scripts/vault_tool.py --config "<CONFIG_PATH>" check-archive
```

`show-config` 校验并显示合并后的配置，不创建 Vault。其输出含实际路径，不要原样公开。

配置选择优先级从高到低为 `--config`、环境变量 `OBSIDIAN_COMPANION_CONFIG`、当前数据区的配置文件、随包默认配置 `assets/config.example.json`。指定项目内其他 `--data` 时，使用该数据目录下的 `obsidian/config.json`。显式指定的配置不存在或无效时返回错误。未填写的字段继承随包默认值。

Vault 路径优先采用 `--vault`，其次是 `OBSIDIAN_VAULT`，最后是所选配置中的 `vault`。配置中的相对路径以保存该配置的目录为基准，命令行或环境变量中的相对路径以当前工作目录为基准。

| 配置项 | 默认值 | 含义 |
|---|---|---|
| `vault` | `Vault` | 默认位于当前项目的 .local/obsidian/Vault |
| `timezone` | Asia/Shanghai | IANA 时区名；Windows 缺少数据库时安装 `tzdata` |
| `auto_archive` | true | 自动检查达到时间后的归档；手动 `check-archive --manual` 不受此开关限制 |
| `archive_time` | 17:30 | 每日归档时间，24 小时 HH:MM |
| `show_sources` | false | 默认展示实际采用的笔记、状态和日期 |
| `auto_retrieve` | true | 对相关工程问题、决策、故障和偏好自动检索 |
| `auto_capture` | true | 自动记录工程工作和决策 |
| `capture_preferences` | true | 配合自动记录，允许保存个人偏好 |
| `git_sync_enabled` | false | 开启 Vault 的私有 GitHub 周同步 |
| `git_private_repository` | 空字符串 | 由本人确认私有并允许上传此 Vault 的目标，格式为 `所有者/仓库名` |

本机保存两项 Git 配置后才启用上传。个人版使用北京时间周五 17:30，旧的 `sync_weekday`、`sync_time`、`allow_sensitive_sync` 不能替代对具体私有仓库的授权。启用后从当前 Vault 的相邻运行目录读取既有 `git-state.json`，按原提交续推。凭据由系统 Git 管理。[Git 同步](git-workflow.md)

时间仅用于会话触发检查，不启动后台任务。更换时区或迁移资料之前先处理未完成事务。
