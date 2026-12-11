# `waitd`：服务操作

[English](waitd.md)

`waitctl` 把命令交给本机的 `waitd`。守护进程负责运行等待程序、管理超时、锁和日志，并发送事件。Goal 和 Loop 的命令也由它执行，同一种模式每次只处理一条命令，每条限时 30 秒。要查什么、结果是否达标，由 Agent 判断。

## 服务生命周期

运行 `start`、`goal`、`loop` 时，服务会按需启动。下面这些命令可用来管理服务，也可以查看或取消某个等待。

```bash
python /path/to/wait/src/waitctl.py daemon start
python /path/to/wait/src/waitctl.py daemon status
python /path/to/wait/src/waitctl.py list
python /path/to/wait/src/waitctl.py show WATCH_ID
python /path/to/wait/src/waitctl.py cancel WATCH_ID
python /path/to/wait/src/waitctl.py daemon stop
```

Unix 套接字位于 `/tmp/wait-skill-<uid>/waitd.sock`，目录权限是 `0700`，登记文件权限是 `0600`。

升级后，只要协议版本匹配，`show` 和 `list` 就能读取仍在运行的 daemon。启动或修改任务还要求源码版本一致。等活动 watcher 结束后，再停止旧 daemon 切换版本。

登记文件保留活动 watcher、等待确认的 Loop 计时器和最近 256 个其他终态记录。

## 提交 watcher

```text
waitctl.py start -- <watcher 参数> -- <等待程序及参数>
```

返回成功前，`waitctl` 会确认等待记录可查、程序已启动，并检查仍在运行的 watcher 是否持有锁。返回结果也会带上投递状态和截止时间。如果五秒内无法确认程序已启动，`waitctl` 会取消这次等待。程序运行时间很短时，可能在收到响应前就结束了。程序启动失败时，守护进程会记录失败原因、保存日志并释放锁。完整示例见 [Wait 流程](wait.zh-CN.md#流程)。

| 响应字段 | 含义 |
| --- | --- |
| `watch_id`、`log_file`、`lock_file` | 等待 ID、日志路径和锁文件路径。普通等待可由系统自动生成。 |
| `watcher` | 当前等待状态 |
| `query: verified` | 等待程序已启动 |
| `delivery` | 会话能否接收事件。[客户端投递说明](clients.zh-CN.md) |
| `session`、`deadline` | 接收事件的会话和等待截止时间 |

状态文件、日志和锁的相对路径以提交命令时所在的目录为准。第二个 `--` 后面的参数会直接交给等待程序，不经过 shell。超时或取消时，整个进程组都会停止。曾用 `--ready` 或 `--terminal` 判断的状态，改在[等待程序](wait.zh-CN.md#等待程序约定)里判断。

## 持久化与恢复

Wait 先写结果日志，再更新登记文件。等待任务失败时，`durable_result` 可能还留有之前写下的结果。事件有哪些字段、输出保留多少，见[结果约定](wait.zh-CN.md#结果)。

重启后，未结束的等待会从上次保存的阶段接着处理。记录中会加上 `recovered_at` 和 `recovery_action`。

| 保存的状态 | 恢复方式 |
| --- | --- |
| 程序未启动 | 在原截止时间内启动。 |
| 程序已启动，日志里有本次等待的结果 | 用保存的结果结束等待或继续投递原事件。 |
| 程序已启动，日志里没有结果 | 标记为 `interrupted`，留待核对。 |
| 事件待投递、会话忙或端点离线 | 按保存的结果和重试时间继续投递。 |
| 投递处于 `attempting` | 记录 `unconfirmed`。再次唤醒前先核对原会话。 |
| 客户端已接收事件 | 结束等待，或等 Goal 确认事件。 |
| Loop 保存了下一轮，但计时器缺失 | 使用保存的等待 ID 恢复计时器。 |

已结束的等待会释放锁。Goal 的 `check` 若报告 `orphaned_wait`，请恢复[原节点](goal.zh-CN.md#恢复)。

## 等待任务故障

`watcher_failed` 和其他结果一样走客户端投递流程。投递前要先写下投递记录。如果写入失败，Wait 会把错误记到服务日志，并在内存中留住结果。已经在运行的 Claude Code `follow` 仍能读到这条结果。[客户端投递说明](clients.zh-CN.md)

先用 `show SHORT_ID` 查结果，再到原会话确认事件是否送达。[唤醒恢复步骤](../SKILL.zh-CN.md#唤醒消息)
