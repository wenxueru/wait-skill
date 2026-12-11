# 客户端投递

[English](clients.md)

Wait 把事件发给提交等待时指定的会话。唤醒消息里有事件短 ID 和任务摘要。用 `waitctl show SHORT_ID --brief` 查看完整 ID、日志路径和关联的 Goal 或 Loop 状态。需要看原始记录和交接说明时，运行 `waitctl show SHORT_ID`。

| 客户端 | 投递方式 | 调用 |
| --- | --- | --- |
| Codex | 直接调用 app-server `turn/start` | `$wait`、`$wait loop`、`$wait goal` |
| Claude Code | 在后台 Bash 任务中运行 `waitctl.py follow` | `/wait`、`/wait loop`、`/wait goal` |

提交时用 `--session ID` 指定会话，也可以用别名 `--thread`。用了 `--no-notify`，任务仍会出现在看板上，可用 `follow --brief` 手动取结果。

## Codex

### 配置端点

使用 `--client codex --session ID` 提交。Wait 会在等待记录中保存所选 app-server 端点。

| `--remote` | 端点 | 提交时检查 |
| --- | --- | --- |
| 省略或使用 `unix://` | `$CODEX_HOME/app-server-control/app-server-control.sock`（`CODEX_HOME` 默认为 `~/.codex`） | 等待程序启动前完成 WebSocket 升级 |
| `unix:///绝对路径` | 指定路径上的 app-server 控制套接字 | 等待程序启动前完成 WebSocket 升级 |
| `ws://host:port` 或 `wss://host:port` | 指定 WebSocket 服务 | 提交时标记为已配置，投递时检查 |

Unix 套接字连接检查未通过时，提交命令会报 `notification_unavailable`，日志会记下 `query_status: not_started`。本机投递要连 app-server 的控制套接字。`~/.codex/ipc/ipc.sock` 是 Desktop 内部通信地址。

如果端点需要 token，把 token 放在 `waitd` 的环境变量里，提交时用 `--resume-arg=--remote-auth-token-env=变量名` 指定变量名。

### 投递与恢复

`waitd` 对同一会话逐条发送事件，不同会话可以同时收到事件。投递前先检查会话状态，必要时加载会话，再沿用原来的模型、工作区和审批设置开启一轮。

| 投递状态 | 如何处理 |
| --- | --- |
| 调用 `turn/start` 前遇到会话忙或连接离线 | 保存结果和下次重试时间。即使 `waitd` 重启，也用同一个事件 ID 继续投递。 |
| `started` | app-server 已返回轮次 ID。主 Agent 仍要核对事件并验收结果。 |
| `unconfirmed` | 回执丢失、超时、投递进程异常退出或发送中断时，先检查原会话，再决定是否唤醒。 |
| 旧版 `queued` | 旧适配器已接收待投递事件。到原会话确认是否已处理。 |

重试间隔会延长，最长五分钟。默认收到 12 次明确拒绝后就停止重试。会话忙或端点离线时，事件继续排队，不计入这 12 次。每次向 Codex 投递默认限时 60 秒。发送前会检查任务是否已取消，以及关联的 Goal 或 Loop 是否还在等这个事件。

收到事件后，主 Agent 用 Goal 的 `wake` 确认事件，或用 Loop 的 `begin` 开始已就绪的一轮。Goal 在等待确认期间会持有锁，到确认或超时才释放。传输细节见 [app-server 生命周期](https://learn.chatgpt.com/docs/app-server)。

### 桌面关闭与远程运行

在哪台机器运行等待程序，就在哪台机器运行 `waitd`，让它连到该会话的 app-server。只要两个服务还在运行，关闭 Desktop 也能投递。如果关闭 Desktop 时 app-server 也停了，Wait 会把待投递的事件留在磁盘上，等原地址可用后再发。需要审批或使用桌面工具时，可能还得打开 Desktop。

## Claude Code

1. 使用 `--client claude --session ID` 提交，保留等待 ID。
2. 在同一会话里，把下面的命令作为 Bash 后台任务运行。

   ```bash
   python /绝对路径/src/waitctl.py follow WATCH_ID --timeout 3600 --brief
   ```

3. 给后台命令设一个能等到截止时间的超时。记下后台任务 ID，然后结束这一轮对话。
4. 命令返回后，用结果里的 `watch_id` 接着处理。[唤醒处理流程](../SKILL.zh-CN.md#唤醒消息)

重新打开会话后，用原来的等待 ID 再运行这条命令。如果任务已经结束、记录还在，命令会立即返回。

`native_pending` 表示事件已保存，可通过 `follow` 领取。Goal 的等待锁保留到 `wake` 确认或通知期限到期。超时时，Wait 记录 `unconfirmed` 并保留事件供恢复。
