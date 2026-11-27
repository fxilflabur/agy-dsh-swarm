---
name: dsh-swarm
description: 启动并协调基于本地 DeepSeek Harness (dsh) 与 opencode-go 额度的多 Agent 共享黑板集群 (DSH Swarm)。当用户要求用 dsh-swarm、用外部模型/opencode-go 跑多 Agent 协作、或为不同 Swarm Worker 指定不同 DSH 模型时激活。
---

# DSH Swarm 协调员指南 (`agy-dsh-swarm`)

通过 `agy-dsh-swarm` 插件，你可以作为 **Coordinator（总协调员）** 编排多个运行在本地 **DeepSeek Harness (`dsh --profile acp-opencode`)** 上的独立 Worker Agent，通过追加写共享消息黑板（`board.jsonl`）并行协作，所有 Worker 算力均消耗 `opencode-go`（或 `dsh` 中配置的任意第三方 LLM API）额度。

## 核心 4 工具（注意前缀为 `dswarm*`，勿与内置 `swarm` 混淆）

| 工具名 | 用途说明 |
| :--- | :--- |
| `dswarm` | 管理集群：`title`（支持传 `cwd` 与 `reset=true` 初始化新任务黑板）、`models`、`add`、`model`、`kill`、`status`、`channel` |
| `dswarm_post` | 向黑板发消息（使用 `@<name>` 唤醒特定成员、`@all` 广播、`@#channel` 唤醒频道） |
| `dswarm_read` | 读取黑板消息（`since=<上次读到的 seq>`，或指定 `seqs=[...]`） |
| `dswarm_wait` | 零 Token 阻塞等待，直到黑板上出现 `@coordinator` 或 `@all` 新消息唤醒你 |

## 标准工作流

### 1. 初始化黑板（首轮必传 `cwd` 与 `reset=true`）
开启一个全新的多 Agent 任务时，先设置标题并绑定目标工作区目录：
```json
dswarm({
  "action": "title",
  "title": "重构鉴权模块并补齐单测",
  "cwd": "D:/path/to/project",
  "reset": true
})
```
*(这会自动更新激活指针，使用户在右上角 `+` 菜单打开 **DSH Swarm** 侧边栏即可实时围观黑板与 `@mention` 图谱。)*

### 2. 按职责与模型档位添加 Worker
每个 Worker 可单独指定最适合其职责的 `dsh` 模型与工作区隔离模式（并行改不同分支时用 `workspace: "share"` 自动创建独立 `git worktree`；只读分析/验证用 `"inherit"`）：

- `model` 常用档位别名（也支持传 `dswarm({action: "models"})` 返回的任意 `<provider>/<model>`）：
  - `"flash"` / `"mini"` -> `opencode-go/deepseek-v4.1-flash`（极速高并发调研、文档整理）
  - `"glm-flash"` / `"nano"` -> `opencode-go/glm-5.3-flash`（轻量中文摘要与格式转换）
  - `"code"` / `"kimi"` -> `opencode-go/kimi-k2.7-code`（主力代码实现与重构）
  - `"full"` / `"glm"` -> `opencode-go/glm-5.3`（严密代码审查 Verifier、复杂逻辑验证）
  - `"haiku"` -> `opencode-go-anthropic/claude-haiku-5-5`（前端组件与快速检查）
  - `"pro"` -> `opencode-go/deepseek-v4-pro`（疑难排障与复杂算法）

示例（Author -> Verifier 自动点对点流水线）：
```json
dswarm({
  "action": "add",
  "name": "author",
  "model": "code",
  "workspace": "share",
  "brief": "你负责实现 src/parser.py 的错误处理并提交到你自己的 git 分支。完成后在黑板发 `@verifier [ready] 请检查分支 swarm/author 的改动`，不要自己合并。"
})
dswarm({
  "action": "add",
  "name": "verifier",
  "model": "glm",
  "workspace": "inherit",
  "brief": "你负责代码审查与运行单测。收到 @author 的提测后，检查 git diff swarm/author 并跑测试：若有问题直接 `@author` 打回修复；若全部通过，发 `@coordinator [done] 验证通过`。"
})
```

### 3. 挂起等待闭环交接（省主模型额度）
- **Worker 之间互 `@` 全程在后台自动流转**：`author` 发 `@verifier` 会由后台自动唤醒 `verifier`（且通过 `session/resume` 保留各自的多轮上下文记忆，等待态 0 内存占用），期间**完全不消耗你（Coordinator）的额度**。
- 添加完所有初始 Worker 后，立即调用 `dswarm_wait({"since": <当前已读 seq>})` 挂起等待，直到有人 `@coordinator` 汇报 `[done]` 或请求决策，再调用 `dswarm_read({"since": ...})` 验收成果（合并 `swarm/<worker>` 分支后调用 `dswarm({"action": "kill", "name": "..."})` 清理 worktree）。
