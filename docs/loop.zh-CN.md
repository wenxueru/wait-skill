# `$wait loop`：事件驱动 Loop 模式

[English](loop.md) | 简体中文

通过 `$wait loop <间隔>: <任务>` 启动，`status|cancel <状态文件>` 查看或控制；斜杠客户端用 `/wait loop`。根 Agent 做完一轮任务，再由 `wait` 计时等待下一轮。同一时间只运行一轮，两轮之间模型不用轮询。

## 生命周期

```mermaid
flowchart LR
    start((调用)) --> running[执行一轮]
    running -->|complete 且仍需继续| waiting[wait 接管计时]
    waiting -->|计时返回 Ready + begin| running
    running -->|达到轮数或时限| completed((完成))
    waiting -->|总时限到达| completed
    running -->|cancel| cancelled((取消))
    waiting -->|cancel| cancelled
```

第一轮立即执行。成功执行 `complete` 后，要么结束循环，要么只生成一个供下一次计时使用的 `watch_id`。下一轮执行前，`begin` 会先消费该 ID，因此重复唤醒不会重复执行任务。

每轮执行时，用户都可能不在场。避免主动提问和交互式提问工具；已保存任务与授权范围内的可逆选择采用合理默认值。

## 完整示例

每十分钟检查一次当前分支的 CI，最多四轮，总时长不超过一小时：

```bash
python /path/to/wait/src/waitctl.py loop -- init \
  --label "检查当前分支的 CI" \
  --task "检查 CI。定位失败原因，在当前工作区修复已确认的问题，运行受影响的测试。" \
  --event-note "读取计时日志。Ready 则开始下一轮 CI 检查，Expired 则结束循环。" \
  --interval 600 \
  --duration 3600 \
  --max-iterations 4 \
  --client codex \
  --session "$AGENT_SESSION_ID" \
  --remote "unix:///path/to/app-server-control.sock"

# 设置为 init 返回的值。
LOOP_STATE=/tmp/.wait-loop/PROJECT/LOOP.json

# 完成第一轮任务后：
python /path/to/wait/src/waitctl.py loop -- complete \
  --state "$LOOP_STATE" \
  --summary "CI 仍在运行"

# 设置为 complete 返回的值。
WATCH_ID=WATCH_ID_FROM_COMPLETE

# complete 已由服务注册下一轮计时器。
```

每次注册计时器后，使用保存的 watch ID，按[客户端适配](clients.zh-CN.md)接好事件投递通道，再结束轮次。

每次计时结束，服务发送 `$wait loop resume {短ID} — {任务标签}`。按[唤醒恢复协议](../SKILL.zh-CN.md#唤醒消息)解析短 ID。结果为 `event: exited`、`exit_code: 0`，且 stdout 为 `Ready` 时，先确认事件，再执行任务。

```bash
python /path/to/wait/src/waitctl.py loop -- begin \
  --state "$LOOP_STATE" \
  --event-id "$WATCH_ID"
```

`begin` 返回 `duplicate: true` 时跳过重复事件，返回 `completed` 时到期停止。其他情况默认委派本轮任务，主 Agent 验收结果后调用 `complete`。简要结果的 stdout 为 `Expired` 时运行：

```bash
python /path/to/wait/src/waitctl.py loop -- expire \
  --state "$LOOP_STATE" \
  --event-id "$WATCH_ID"
```

## 状态与上限

不传 `--state` 时，`init` 会创建 `/tmp/.wait-loop/<项目名>-<路径哈希>/loop-<ID>.json` 并返回规范化路径。最近的 Git 根目录用于识别项目；macOS 返回值可能使用 `/private/tmp`。

用 `waitctl loop` 通过 `waitd` 管理循环；`worker.py loop` 也可独立处理状态。状态文件在服务重启后仍有效，记录任务、客户端与会话、远程端点、时间安排、阶段、watch ID、执行摘要和操作历史。投递和停止条件都在 `init` 时确定：

- `--label` 设置唤醒摘要，默认显示 `loop timer`。完整的 `--task` 保存在循环状态里。
- `--duration` 限制整个循环，默认 24 小时。
- `--max-iterations` 可选，用于限制成功完成的轮数。
- `--remote` 可选，只用于 Codex；显式值会传给之后的每个计时 watcher，省略时使用默认 app-server 控制 socket。

服务在 `complete` 后注册 `worker.py loop due --wait`，截止时间为 `next_run_at` 加 60 秒。Loop 状态会在注册前保存路径和远程端点，因此服务重启后可以补齐遗漏的计时器而不重复本轮任务。每个计时器都执行与普通 wait 相同的通知预检；日志保存在 loop 状态文件旁，并以 watch ID 命名。

## 恢复与取消

- `show --state FILE`：读取当前状态。
- `cancel --state FILE`：阻止后续迭代；所有权校验会在执行期间或通知重试前停止活动计时器。
- 本轮失败或中断时，重试前先核对状态和证据，在本轮执行并验证授权内的修复。阻塞期间保持 `running`，没有下一轮计时器。报告具体原因和状态文件路径，便于从本轮接续。
- 运行 `waitctl loop -- show --state FILE` 核对计时器注册。服务会用已保存的 watch ID 补齐缺失的注册记录。已经启动但中断的程序不自动重跑。遇到 `timeout`、`start_failed`、`interrupted` 或投递失败时，先查看 `waitctl show WATCH_ID` 及日志，再恢复。可运行一次 `due --state FILE --watch-id ID` 复查计时；只有 `Ready` 才执行 `begin`，`Expired` 则执行 `expire`。
- Goal 监控在 `init` 时传入 `--goal-state FILE --goal-node ID`。服务在 goal 响应中列出关联，并在目标离开 open 状态或节点结束时取消监控。计时器所有权检查和 `begin` 也会检查该关联。

定时事件不会扩大重复任务执行外部修改的权限。每一轮都必须重新确认当前状态和已有授权。
