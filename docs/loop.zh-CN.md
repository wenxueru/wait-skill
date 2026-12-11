# `$wait loop`：定时重复任务

[English](loop.md) | 简体中文

想每隔一段时间重复一项任务时，用 `$wait loop <间隔>: <任务>`。支持斜杠命令的客户端用 `/wait loop`。主 Agent 先做第一轮，之后由 Wait 等到下一轮再唤醒。每次只跑一轮。用 `status <状态文件>` 查看进度，用 `cancel <状态文件>` 停止循环。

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

一轮做完后，用 `complete` 记录结果。如果还有下一轮，Wait 会为下次计时生成一个 `watch_id`。收到唤醒后先用 `begin` 确认这个 ID，再开始新一轮，这样收到同一个事件也只会执行一次。

用户在计时结束时可能不在线。对任务和授权范围内可以反悔的选择，采用合理的默认值，让本轮可以自行完成。

## 完整示例

下面的例子每十分钟检查一次当前分支的 CI，最多四轮，总时长不超过一小时。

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

# 用 init 返回的 state_file 替换下面的路径。
LOOP_STATE=/tmp/.wait-loop/PROJECT/LOOP.json

# 做完第一轮后记录结果。
python /path/to/wait/src/waitctl.py loop -- complete \
  --state "$LOOP_STATE" \
  --summary "CI 仍在运行"

# 用 complete 返回的 watch_id 替换占位符。
WATCH_ID=WATCH_ID_FROM_COMPLETE

# complete 已经安排好下一轮计时。
```

每次安排好计时后，记下 watch ID，确认客户端能接收这次唤醒，再结束当前轮次。[客户端设置](clients.zh-CN.md)

计时结束时会收到 `$wait loop resume {短ID} — {任务标签}`。先用短 ID 查到完整 ID 和结果。事件为 `exited`、退出码为 `0`，且 stdout 是 `Ready` 时，先调用 `begin` 确认，再执行任务。[收到唤醒后怎么做](../SKILL.zh-CN.md#唤醒消息)

```bash
python /path/to/wait/src/waitctl.py loop -- begin \
  --state "$LOOP_STATE" \
  --event-id "$WATCH_ID"
```

`begin` 返回 `duplicate: true` 表示这一轮已经确认过。返回 `completed` 表示循环已到期。确认开始新一轮后，默认委派任务，主 Agent 验收结果后调用 `complete`。

如果计时的 stdout 是 `Expired`，用 `expire` 结束循环。

```bash
python /path/to/wait/src/waitctl.py loop -- expire \
  --state "$LOOP_STATE" \
  --event-id "$WATCH_ID"
```

## 状态与上限

省略 `--state` 时，`init` 会根据最近的 Git 根目录创建 `/tmp/.wait-loop/<项目名>-<路径哈希>/loop-<ID>.json`。以后用返回的完整路径。在 macOS 上，该路径可能以 `/private/tmp` 开头。

通常用 `waitctl loop` 通过 `waitd` 管理循环。要直接操作状态文件，用 `worker.py loop`。文件在服务重启后仍然保留，记录任务、客户端和会话、远程端点、时间安排、当前阶段、watch ID 和历次执行结果。投递方式和停止条件在 `init` 时设定。

- `--label` 设置唤醒摘要，默认显示 `loop timer`。完整的 `--task` 保存在循环状态里。
- `--duration` 限制整个循环，默认 24 小时。
- `--max-iterations` 可选，用于限制成功完成的轮数。
- `--remote` 给 Codex 的每次计时指定端点，省略时使用默认的 app-server 控制 socket。

`complete` 后，服务用 `worker.py loop due --wait` 等到下一轮。计时器的截止时间是 `next_run_at` 加 60 秒。服务先保存状态路径和远程端点，再注册计时器，因此重启后可以补上遗漏的计时，无需重跑上一轮。每次计时都和普通等待一样检查投递条件。日志放在状态文件旁，文件名包含 watch ID。

## 恢复与取消

- 用 `show --state FILE` 查看当前状态。
- 用 `cancel --state FILE` 停止后续轮次。计时器在运行中或重试投递前会检查自己是否还属于这个循环，发现已取消就退出。
- 本轮失败或中断时，重试前先核对状态和证据，在本轮执行并验证授权内的修复。阻塞期间保持 `running`，没有下一轮计时器。报告具体原因和状态文件路径，便于从本轮接续。
- 用 `waitctl loop -- show --state FILE` 核对计时安排。如果注册记录缺失，服务会用保存的 watch ID 补上。已经中断的程序需先检查再决定是否重跑。遇到超时、启动失败、中断或投递失败时，先看 `waitctl show WATCH_ID` 和对应日志，再运行一次 `due --state FILE --watch-id ID` 核对计时。结果是 `Ready` 就调用 `begin`，是 `Expired` 就调用 `expire`。
- 要让循环监控 Goal 节点，在 `init` 时传入 `--goal-state FILE --goal-node ID`。Goal 的响应会列出这项关联。Goal 不再是 `open` 或对应节点结束时，服务会取消监控。计时器和 `begin` 也会核对这个关联。

每轮动手前都要核对外部任务的最新状态，确认要做的修改仍在原有授权范围内。
