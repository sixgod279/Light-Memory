# 私有 GitHub 同步

同步范围是配置中的整个 Obsidian Vault，含原件、附件及其中的 SQLite 阅读副本。Git 忽略规则照常生效。运行状态、SQLite 主库和凭据位于 Vault 外。先由本人确认目标仓库是私有仓库且允许保存这些资料，在本地配置填写 `git_private_repository`（所有者/仓库名），并设 `git_sync_enabled: true`。

Vault 目录本身须为独立 Git 工作树根目录。准备好已签出的目标分支、`user.name`、`user.email`，以及能通过系统凭据管理器或 SSH agent 访问的 GitHub 远端。脚本核对实际 push URL，拒绝不匹配的地址、多个推送目标和镜像远端。桌面版的示例库是 `D:\llm-wiki-lab`；记忆之光使用当前配置的 Vault。更换仓库需重新核对授权。

## 每次使用 Vault 时

1. 运行 `python scripts/vault_tool.py health`。查看 `git.configuration`、`git.next_action` 和未完成的归档事务。缺少配置时报告缺项。普通检索和自动收录可继续。
2. 已授权的周同步在北京时间周五 17:30 后首次符合条件的交互中执行。错过周五，下次交互补做。执行 `check-archive`，按返回清单完成归档；遇到积压时先处理待入层。若已存在待推送的提交，直接重试原 SHA。
3. 当 `next_action` 为 `archive-then-sync` 或 `retry-push-once`，本轮只执行一次 `python scripts/vault_tool.py git-sync --owner <本轮UUID>`。支持 `--remote`（默认 origin）、`--branch`（默认当前分支）及实际执行日的 `--date YYYY-MM-DD`。用户主动要求立即同步时可使用 `--manual`。
4. 同步持有全 Vault 写冻结锁，检查待入文件和未完成事务，比较暂存前后的文件哈希。有变化才以北京时间的执行日期为提交消息进行提交，然后向已核对的分支普通推送该 SHA。没有变更时登记本周已检查。

## 重试与人工处理

- `sync_required` 表示还欠一次同步。锁冲突、待入层未归档、暂存或提交失败后保留状态，下次交互再次检查。
- `pending_push` 持久保存已提交的 SHA、仓库、远端、分支和目标周次。网络故障后续推这个提交，无需重复归档或提交。新写入的草稿留待之后处理。
- 非快进、远端拒收、大文件限制或连续认证失败，进入 `manual_intervention`。先解决分支、文件大小或凭据问题，核对原提交和目标后，手动使用 `--resume`。禁止强推或自动拉取、合并、变基来覆盖远端。

所有时间检查由使用 Skill 的交互触发。Git 同步不会创建 AI 任务交接。
