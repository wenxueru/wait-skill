# `$wait`：等待一个外部条件

[English](wait.md) | 简体中文

先用只读程序观察外部任务。`waitd` 保存结果并唤醒发起等待的会话，Agent 再根据结果继续处理。

## 流程

1. 先写好并验证等待程序，确认它能区分成功、失败和停滞。程序可以阻塞等待、订阅事件或自行轮询，期间 Agent 可以结束当前轮次。
2. 给程序设定超时，写一行 `event_note` 说明唤醒后要做什么，然后提交。

   ```bash
   python /path/to/wait/src/waitctl.py start -- \
     --label "deployment api" --event-note "就绪后检查 API 健康。失败时查日志，修复本仓库已确认的问题并运行检查" \
     --client codex --session "$AGENT_SESSION_ID" --timeout 3600 \
     -- env PYTHONPATH=/path/to/wait/src python /tmp/check_deployment.py
   ```

   第一个 `--` 后是等待参数，第二个 `--` 后是程序及其参数，由 `waitd` 直接执行，无需经过 shell。日志路径、锁路径和事件 ID 默认自动生成，也可以自行指定。
3. 确认返回结果里有 `query: verified` 和明确的 `delivery` 状态，并记下 `watch_id`、`log_file`、`lock_file` 和 `deadline`。仍在运行的 watcher 必须持锁。有些程序在命令返回时就已经结束了。五秒内无法确认启动时，客户端取消这次等待并返回非零退出码。
4. 先确认客户端能接收唤醒，再结束当前轮次。项目、客户端、会话、端点、标签和程序都相同时，锁会防止重复提交。[客户端设置](clients.zh-CN.md)
5. 收到 `$wait resume {短ID} — {任务标签}` 后，核对证据再继续处理。客户端有 Todo 时，验收结果后更新。[收到唤醒后怎么做](../SKILL.zh-CN.md#唤醒消息)

省略 `--session` 时，可以手动查询保存的结果。挂在 Goal 节点上的等待还需要激活。[Goal 外部等待](goal.zh-CN.md#外部等待)

## 等待程序约定

如果部署程序会写入成功或失败标记，可以把这个例子保存为 `/tmp/check_deployment.py`。

```python
import json
from pathlib import Path
from polling import poll

def query():
    return {
        "failed": Path("/tmp/deploy.failed").exists(),
        "done": Path("/tmp/deploy.done").exists(),
    }

def evaluate(data):
    if data["failed"]:
        return {"ok": False, "reason": "检测到部署失败标记"}
    if data["done"]:
        return {"ok": True, "next": "检查服务健康"}
    return None

print(json.dumps(poll(query, evaluate, interval=5, timeout=3500)))
```

`evaluate` 返回非 `None` 的值时，`poll(query, evaluate, ...)` 就结束，并返回这个值。`False` 和空列表也会结束等待。两个函数在同一进程里运行，可以记录前几次查询结果来判断任务有没有停滞。预期内的任务失败也可以作为结果返回，如示例所示。

| 参数 | 默认值 | 行为 |
| --- | --- | --- |
| `interval` | 300 秒 | 两次查询间隔 |
| `timeout` | 3600 秒 | 总时限，到期抛出 `TimeoutError` |
| `query_timeout` | 30 秒 | 限制单次查询，判断过程使用总时限里剩下的时间 |
| `max_consecutive_failures` | 12 | 查询遇到 `OSError` 或子进程错误时重试，达到上限后抛出 `QueryFailed` |

查询成功一次就清零失败次数。解析或判断时出错会直接抛出异常。需要执行命令时，可用 `polling` 的 `run_command(["deployctl", "status", "api", "--json"])`，再解析 stdout。它直接执行命令，默认超时 30 秒，沿用父进程的 stderr，遇到错误或中断时终止并回收查询进程。

`poll` 独占 Unix 的 `SIGALRM/ITIMER_REAL` 定时器。请在主线程调用，把定时器和信号处理器留给 `poll`。如果 Python 信号无法打断原生代码，`waitd` 的外层超时仍然生效。控制程序的输出量，让子进程留在同一进程组中。

## 等待时限

`--timeout` 默认一小时。只有等待程序能识别外部任务的失败和停滞时，才适合延长。需要 Agent 定期回来检查时，用带时限的循环。[Loop](loop.zh-CN.md)

超时或取消时，服务会终止整个进程组。超时前收集到的输出会保留下来并投递，投递另有时限。[投递规则](clients.zh-CN.md)

## 结果

| 事件 | 含义 | 下一步 |
| --- | --- | --- |
| `exited` | 程序退出，结果保留原 `exit_code` | 查看输出，确认外部任务实际处于什么状态 |
| `timeout` | 超过服务截止时间 | 检查任务与停止条件 |
| `start_failed` | 程序无法启动 | 检查路径、权限和环境 |
| `interrupted` | 重启后无法确认已启动程序的结果 | 重试前检查执行情况 |
| `watcher_failed` | watcher 保存结果或收尾时出错 | 核对记录和已有日志，找出最后一份可靠结果 |

结果里有事件 ID、退出码、stdout、stderr 和投递状态。stdout 和 stderr 各保留最多 64 KiB。输出被截断时标记 `output_truncated`，无效的 UTF-8 会被替换。`watcher_failed` 还会记录异常类型、异常文本和堆栈。能从磁盘找回先前结果时，会把结果放在 `durable_result` 字段里。

`show` 返回 `state: completed` 时，仍要看程序结果才能判断外部任务是否通过验收。投递失败时，程序输出仍可查询。取消时不会发送任务完成事件。如果程序可能已经启动，Wait 重启后会沿用已保存的结果，找不到结果则标记为 `interrupted`。重试前先核对这条记录。[服务恢复](waitd.zh-CN.md#持久化与恢复)

## 安全

凭据放在环境变量或配置中，别写进参数、状态文件、输出或备注。敏感信息会和普通输出一样保存下来。收到事件后，回到原始请求确认哪些重试、重启、部署或其他修改已经获准。要开始新的等待，也先核对原事件。
