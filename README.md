# Codex 会话历史修复工具

用于诊断、备份和修复 Codex 历史会话不可见的问题，常见于切换以下登录方式或 API Provider 之后：

- ChatGPT / Codex OAuth；
- OpenAI API Key；
- 第三方 OpenAI 兼容 API。

工具不会删除会话正文。修复和恢复前会自动备份，并检查 SQLite 数据库完整性。

## 环境要求

- 目前主要适用于 Linux；
- 已对 VS Code 的 Codex 插件场景做过完整实验；
- Python 3.11 或更高版本；
- 无需安装第三方依赖；
- 默认使用当前用户的 Codex 数据目录，可通过 `CODEX_HOME` 指定其他目录。

## 快速开始

进入本目录，先执行只读诊断：

```bash
cd <工具所在目录>
python codex_session_repair.py status
```

如果历史会话存在但不可见：

1. 完全退出所有 VS Code 窗口和 Codex 进程；
2. 执行修复；
3. 重新启动 VS Code 检查历史列表。

```bash
python codex_session_repair.py repair --yes
```

标准修复会补全会话预览和时间索引，同时保留每个会话原来的 Provider。

## 常用命令

### 查看状态

```bash
python codex_session_repair.py status
```

只读操作。输出当前 Provider、认证方式、活动状态库、数据库完整性以及会话数量。不会显示 API Key 或 OAuth Token。

### 创建备份

```bash
python codex_session_repair.py backup
```

默认保存到：

```text
<Codex 数据目录>/backups/codex-session-时间戳/
```

备份包含活动与归档会话正文、相关 SQLite 数据库、配置和索引文件。

> 备份中的 `auth.json` 可能包含密钥或 Token，请勿分享或提交备份目录。

如果 `CODEX_HOME` 指向不存在的目录，或目录中没有可识别的 Codex 会话/状态文件，工具会停止并报错，不会生成空备份。

### 修复历史索引

```bash
python codex_session_repair.py repair --yes
```

该命令会先自动备份，再修复版本号最高的 `state_*.sqlite`。

只有标准修复无效，并且确认 Codex 按 Provider 过滤历史时，才考虑普通 Provider 迁移：

```bash
python codex_session_repair.py repair --migrate-provider --yes
```

此操作只修改状态库中的 Provider 关联。它可能暂时让历史会话显示出来，但 VS Code/Codex 退出后可能根据 rollout 元数据重建索引，使修改失效。

如果确认要把旧会话持久迁移到当前 Provider，可以使用深层迁移：

```bash
python codex_session_repair.py repair --deep-migrate-provider --yes
```

深层迁移会在自动备份后，同时更新状态库和每个待迁移 rollout JSONL 首条 `session_meta` 中的 Provider。活动会话和已归档会话（分别位于 `sessions/` 与 `archived_sessions/`）都会纳入备份和迁移。所有文件和数据库校验通过后才提交；遇到缺失 rollout、路径不在这两个会话目录或格式异常时会停止。该操作可能使旧会话改用不兼容的后端，只应在确认目标 Provider 能够继续该会话时使用。

`--migrate-provider` 与 `--deep-migrate-provider` 互斥；两种迁移都要求先完全退出 VS Code/Codex，并且都会创建恢复前备份。

### 从备份恢复

默认使用安全合并模式：

```bash
python codex_session_repair.py restore \
  <备份目录> \
  --yes
```

合并模式会：

- 补回缺失的会话和 Goal；
- 保留当前会话中较新的回复；
- 遇到无法合并的会话分支时保留两份，不静默覆盖。

如需精确回滚到备份时间点：

```bash
python codex_session_repair.py restore \
  <备份目录> \
  --mode exact \
  --yes
```

`exact` 会整体替换会话和数据库。备份之后产生的内容可能不再出现在活动数据中，因此通常应优先使用默认合并模式。

## 使用其他数据目录

```bash
CODEX_HOME=<Codex 数据目录> python codex_session_repair.py status
```

`repair`、`backup` 和 `restore` 同样支持 `CODEX_HOME`。操作前请先用 `status` 确认目录正确。

## 恢复后打开会话

继续原会话：

```bash
codex resume <SESSION_ID>
```

从原会话创建独立分支：

```bash
codex fork <SESSION_ID>
```

不知道会话 ID 时：

```bash
codex resume --all
```

本工具只修复会话数据，不会自动切换聊天窗口。CLI、VS Code 和其他 Codex 界面可以共享文件与会话记录，但一个界面中正在运行的线程不会自动接管到另一个界面。

## 安全提示

- `status` 是只读操作，可以随时运行；
- `backup` 不修改源数据；
- `backup` 会校验源目录，避免误生成空备份；
- 执行 `repair` 或 `restore` 前，必须完全退出 VS Code 和 Codex；
- 不要同时运行多个修复工具实例；
- `restore` 默认使用合并模式，`--mode exact` 仅用于确实需要完整回滚时；
- 不要删除 SQLite 数据库来尝试重建历史，这可能丢失标题、索引、归档状态和 Provider 关联。

## 常见问题

### 修复后仍看不到历史

检查以下项目：

1. 是否完全退出并重新启动了 VS Code；
2. `status` 中的 `codex_home` 是否正确；
3. `threads_count` 和 `visible_threads` 是否大于零；
4. `sessions/` 或 `archived_sessions/` 中是否存在 `.jsonl` 会话文件；
5. 使用远程开发、容器或 SSH 时，是否在扩展实际运行的环境中执行了工具。

### `repair`、`restore`、`resume` 和 `fork` 有什么区别？

- `repair`：修复会话索引；
- `restore`：从备份恢复数据；
- `resume`：继续原会话；
- `fork`：复制上下文并创建新会话分支。

## 查看帮助

```bash
python codex_session_repair.py --help
python codex_session_repair.py repair --help
python codex_session_repair.py restore --help
```
