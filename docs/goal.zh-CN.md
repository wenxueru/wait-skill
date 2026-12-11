# `$wait goal`：保存任务图，分轮推进

[English](goal.md) | 简体中文

Goal 适合有依赖关系、需要逐项验收的任务。主 Agent 保存任务图，换一轮也能接着做。用户明确要求使用 Goal 或继续已有 Goal 时，用 `$wait goal <目标>`。支持斜杠命令的客户端用 `/wait goal`。用 `status <状态文件>` 查看进度，按用户要求暂停或取消。

## 流程

1. 执行 `init`，记下返回的 `state_file`。给每个节点写清任务范围、依赖、输入、可写路径、必需产物和验收条件。先创建依赖，再创建使用它的节点，确保依赖关系没有环。
2. 启动、恢复和派发前，运行 `show`、`check` 和 `ready`，按用户最新的编辑、暂停或取消继续操作。状态保存成功后，再把节点 ID 和最终验收情况同步到客户端的 Todo（如有）。保留核实结果时用到的证据。[任务看板](dashboard.zh-CN.md)
3. `local` 和 `external` 节点先执行 `start`，再动手。对于 `agent` 节点，先用 `prepare-agent` 取得 token，把它带进任务说明。派发一次，再用 `start --dispatch-token ... --agent-id ...` 记录子 Agent 的 ID。能分别验收、写入路径互不冲突的任务可以并行。彼此紧密依赖的工作交给同一个 Agent。
4. 核对结果后调用 `complete`，失败时用 `fail`，发现新任务时用 `add --reason`。任务图和共享 Todo 由主 Agent 修改。子 Agent 只向主 Agent 汇报证据、产物、改动和问题，沟通与进一步的派发也由主 Agent 负责。
5. 还有任务可做、结果可验收或目标待核实时，就继续推进。等待子 Agent 时，使用能把完成或异常事件送回当前会话的运行时等待功能。等待外部任务时，按下文准备并激活等待。任务尚未完成就要结束当前轮次时，先确认怎样才能唤醒会话，或记下具体阻塞、暂停或取消情况。
6. 各节点全部完成后，再对照原始请求检查一遍。遗漏的工作补成节点。达到目标后，用 `verify` 保存证据，再执行 `finish` 并完成最后的 Todo。

用户可能不在线。任务应尽量自行推进，在已有授权范围内自行处理可逆的选择。缺少必要信息或权限时，记下卡住的原因和状态文件路径。先做完其他已获准的工作，再把进度留给用户接续。收到 watcher 事件后，按原始请求确认能做哪些操作。

## 状态模型

默认把状态保存到 `/tmp/.wait-goal/<项目名>-<路径哈希>/goal-<ID>.json`。项目取自最近的 Git 根目录，同名仓库的不同副本用路径哈希区分。记下返回的 `state_file`。在 macOS 上，路径可能以 `/private/tmp` 开头。需要另存时可用 `--state` 指定路径。

| 状态 | 取值／规则 |
| --- | --- |
| Goal 状态 | `open`、`paused`、`completed`、`cancelled`。后两种是终态。 |
| 节点类型 | `local` 由主 Agent 执行，`agent` 交给子 Agent，`external` 用来跟踪外部任务 |
| 节点状态 | `pending`、`dispatching`、`running`、`waiting`、`completed`、`failed`、`cancelled` |
| 当前进度 | `idle`、`ready`、`dispatching`、`running`、`waiting`、`orphaned_wait`、`blocked`、`awaiting_verification`、`verified` |

```mermaid
flowchart LR
    pending -->|start local/external| running
    pending -->|prepare-agent| dispatching
    dispatching -->|关联子 Agent ID| running
    running -->|准备并激活外部等待| waiting
    waiting -->|wake| running
    running -->|验收| completed
    running -->|fail| failed
    failed -->|retry| pending
```

`ready` 列出依赖都已完成、可以执行的节点。没有明确写入范围的任务要和其他写入任务错开。比较路径时忽略大小写，只读节点可以和其他工作并行。有节点还处于 `dispatching` 时，先查清派发结果再分派新的工作，以免重复创建子 Agent。

修改状态时，先锁定文件，再校验改动、追加事件并原子替换文件。执行失败时保留原状态。重复处理同一个 `wake` 事件时，`updated_at` 保持原值。恢复工作以当前状态为准，`events` 用来查历史。

## 命令

在用户的项目目录下运行示例，把 `/path/to/wait` 换成 Skill 的安装路径。

```bash
python /path/to/wait/src/waitctl.py goal -- init \
  --objective "发布 API，并通过测试与健康检查" --session "$AGENT_SESSION_ID"
# GOAL_STATE 使用返回的 state_file。
python /path/to/wait/src/waitctl.py goal -- add --state "$GOAL_STATE" \
  --id test --title "运行测试" --kind local --write-path tests \
  --acceptance "测试通过" --expects-artifact test-report
python /path/to/wait/src/waitctl.py goal -- add --state "$GOAL_STATE" \
  --id deploy --title "等待部署就绪" --kind external --read-only \
  --depends-on test --input test-result=test --acceptance "部署为 Ready"
python /path/to/wait/src/waitctl.py goal -- start --state "$GOAL_STATE" --id test
# 执行并验收节点后，再记录结果。
python /path/to/wait/src/waitctl.py goal -- complete --state "$GOAL_STATE" \
  --id test --summary "全部测试通过" --artifact test-report
```

用 `--input NAME=DEPENDENCY_ID` 给直接依赖提供的输入命名。只读任务声明 `--read-only`，需要写文件时每条路径单独传一个 `--write-path`。两者都省略时，写入范围视为未知。用 `--expects-artifact` 声明的产物都要在执行 `complete` 时用 `--artifact` 提供。发现某个待执行节点需要先补一项工作时，用 `add --before PENDING_ID --reason TEXT` 插入。

| 命令 | 用途 |
| --- | --- |
| `show`、`check`、`ready`、`events` | 分别查看状态和进度、调度问题、可执行节点、事件历史 |
| `edit --id ID --title TEXT --depends-on ID --acceptance TEXT` | 修改待执行节点的标题、依赖和验收条件。后两项可以重复传入，省略会清空原列表。 |
| `prepare-agent --id ID` | 预留派发，保留返回的 token |
| `start --id ID --dispatch-token TOKEN --agent-id AGENT` | 关联该 token 已创建的子 Agent |
| `abort-agent --id ID --dispatch-token TOKEN` | 仅在确认没有存活子 Agent 或已终止后释放预留 |
| `fail --id ID --summary TEXT` | 记录失败并清除等待 |
| `retry --id ID` | 归档失败尝试，将原节点重置为 pending |
| `pause`、`resume`、`cancel` | 按用户要求暂停、恢复或取消。已启动的外部任务和子 Agent 有各自的停止方式。 |

上述命令都要传入 `--state FILE`。取消时，未完成节点标为 `cancelled`，已完成或已失败的节点以及尚待核对的派发 token 会保留。`retry` 只重置图里的节点。要重试外部操作或部署，先核对用户的原有授权。

## 外部等待

先启动 `external` 节点，准备一个只读程序来观察外部状态。用 `event_note` 写清唤醒后要做什么，再提交并激活等待。[等待程序](wait.zh-CN.md)

```bash
python /path/to/wait/src/waitctl.py goal -- wait --state "$GOAL_STATE" \
  --id deploy --label "deployment api" --event-note "唤醒节点后检查部署健康状态，若失败则定位原因" \
  --timeout 3500 -- env PYTHONPATH=/path/to/wait/src python /tmp/check_deployment.py
# WATCH_ID 使用响应返回值。
python /path/to/wait/src/waitctl.py goal -- activate-wait \
  --state "$GOAL_STATE" --id deploy --watch-id "$WATCH_ID"
```

`wait` 会生成 watch ID 和日志、锁文件的路径，然后提交 watcher 并核对启动回执。返回结果里有 `watch_id`、`log_file` 和 `activation_deadline`。此时节点仍是 `running`，等待处于 `prepared` 阶段。服务先持锁，直到调用 `activate-wait` 才启动程序，节点随之进入 `waiting`。如果没附程序，可以用返回的 `start_argv` 手动提交。

结束当前轮次前，确认客户端能收到下面这样的消息。[客户端设置](clients.zh-CN.md)

```text
$wait goal resume {短ID} — {任务标签}
```

收到消息后，用短 ID 查到完整 ID 和保存的结果，再用 `wake` 记录实际的事件。[收到唤醒后怎么做](../SKILL.zh-CN.md#唤醒消息)

```bash
python /path/to/wait/src/waitctl.py goal -- wake --state "$GOAL_STATE" \
  --id deploy --event-id "$WATCH_ID" --event exited
```

`wake` 记录事件并让节点回到 `running`。如果事件是 `watcher_failed`，查完整记录，看看等待程序有没有留下可用的结果。已获授权但超出原节点范围的改动，要另建修复节点。

- 验收通过后调用 `complete`。
- 仍有外部条件未满足时登记下一次等待。
- 用 `fail` 记录未解决的失败。

watcher 会一直持锁，直到事件被确认或确认期限到了。用 `wake --help` 查看支持的事件类型。

长等待需要定期检查健康状态时，可以用 `loop init --goal-state FILE --goal-node ID` 关联一个循环。[Loop](loop.zh-CN.md)

## 恢复

- **`dispatching`** 用保存的 token 找到已经派发的子 Agent，把它关联回节点。如果确认没有正在运行的子 Agent，或已将它停止，可以用带 token 的 `abort-agent` 解除占用。
- **`running`** 根据任务类型，继续本地工作、激活准备好的外部等待，或等待子 Agent 的下一条事件。
- **`waiting`** 确认 watcher 仍属于该节点，且会话能收到唤醒，再结束当前轮次。
- **`orphaned_wait`** 记录里的锁已没有 watcher 持有。查原先的等待记录，运行 `abort-wait --state FILE --id ID --watch-id CURRENT_ID`，再在原节点准备下一次等待。准备失败或中断也可按这个流程处理。核对 watch ID 可以避免误取消更新的等待。
- **`blocked`** 记下卡在哪项依赖，以及需要做什么决定。获准重试外部操作后，沿用原来的失败节点，后续任务仍会依赖它。
- **`awaiting_verification` 或 `verified`** 前者要核对原始目标，后者可以结束 Goal。

如果某次等待失效或 Goal 被取消，watcher 会在下次检查归属或重试投递前退出。接续任务时保留节点 ID、派发 token、watch ID 和证据，并按原始请求核对授权。

## 完成

```bash
python /path/to/wait/src/waitctl.py goal -- verify --state "$GOAL_STATE" \
  --summary "原始请求已满足" --check "测试通过" --check "健康状态为 Ready"
python /path/to/wait/src/waitctl.py goal -- finish --state "$GOAL_STATE" \
  --summary "发布完成，测试与健康检查通过"
```

执行 `verify` 前，图里至少要有一个节点，并且所有节点都已完成。先用 `verify` 保存验收结果，才能执行 `finish`。完成的节点和目标会保留结果及完成时间，之后仍可查阅状态文件和证据。
