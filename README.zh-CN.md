<p align="center">
  <img src="assets/brand/logo.svg" alt="Wait">
</p>

<p align="center">
  任务跑完、服务就绪或定时器到点后，让 Agent 接着做。
</p>

<p align="center">
  <a href="#安装">安装</a> · <a href="#用法">用法</a> · <a href="docs/dashboard.zh-CN.md">看板文档</a> · <a href="README.md">English</a>
</p>

![模型发布看板示例，评测任务在训练检查点就绪后开始](assets/dashboard-demo.png)

## 安装

在实际运行检查的机器上安装 Wait。需要 Python 3.11 或更新版本，以及 pip。

如果是升级正在运行的版本，先等这批等待结束，停掉旧版 `waitd` 再换文件。[服务启停](docs/waitd.zh-CN.md#服务生命周期)

### 从 skills.sh 安装

这个安装命令需要 Node.js。

```sh
npx skills add wenxueru/wait-skill --skill wait
```

安装后开一个新会话，请 Agent 配好 Wait。也可以自己[准备 Python 环境](#python-设置)。

### 从 GitHub 安装

```sh
git clone https://github.com/wenxueru/wait-skill.git /path/to/wait-skill
python /path/to/wait-skill/src/install_skill.py
```

- 安装和运行 Wait 请用同一个 Python。安装脚本会把指定版本的依赖装进 Skill 目录。
- 默认装到 `${CODEX_HOME:-~/.codex}/skills/wait`。给其他客户端安装时，用 `--destination /path/to/client/skills/wait` 指定目录。
- 安装脚本会直接替换 Skill 文件，并清理旧的内嵌 Skill 及指向它们的 `wait-goal`、`wait-loop` 链接。装好后重新加载客户端。

### Python 设置

在 macOS 或 Linux 上，通过 Skill 管理器或插件安装后，可以单独建一个 Python 环境。把 `WAIT_SKILL_DIR` 改成装好后包含 `SKILL.md` 的目录。

```sh
WAIT_SKILL_DIR=/path/to/installed/wait
python3 -m venv "$HOME/.cache/wait-skill/venv"
"$HOME/.cache/wait-skill/venv/bin/python" -m pip install -r "$WAIT_SKILL_DIR/src/requirements.txt"
```

之后用这个虚拟环境里的 Python 跑 `src/waitctl.py`。想让 Codex 自动接续，还要确认会话的 [app-server 能连通](docs/clients.zh-CN.md#codex)。

## 用法

| 模式 | 适用场景 |
| --- | --- |
| [Wait](docs/wait.zh-CN.md) | 等某个条件满足后继续 |
| [Loop](docs/loop.zh-CN.md) | 每隔一段时间检查或执行一次，到上限就停 |
| [Goal](docs/goal.zh-CN.md) | 按任务依赖推进，跨轮次保留进度和验收条件 |

```text
$wait 等 deployment/api 就绪。如果部署失败就停止。

$wait loop 每 10 分钟检查 deployment/api，持续 2 小时，只报告变化。

$wait goal 发布 API。把实现和测试拆成两项，测试和健康检查都通过后收尾。
```

等待期间由 `waitd` 跑检查。收到结果后，主 Agent 先核对事件，再把后续工作交给可用的子 Agent。[收到唤醒后怎么做](SKILL.zh-CN.md#唤醒消息)

## 看板

看板默认显示当前会话的任务。如果装在 `~/.codex/skills/wait`，在该会话里运行下面的命令。自行指定过安装目录或 Python 环境的话，换成实际使用的路径。

```sh
python ~/.codex/skills/wait/src/waitctl.py dashboard --session "$CODEX_THREAD_ID"
```

- 从会话摘要打开待处理任务。已完成和已取消的任务可以在「历史」中找到。
- 按状态筛选、按耗时排序，或打开依赖图和循环记录。
- 语言和主题在「设置」里切换。默认是英文和浅色主题。

任务命令也会返回该会话的看板地址 `dashboard_url`。[看板操作和远程访问](docs/dashboard.zh-CN.md)

## 事件投递

- **Codex** 在原会话里接收事件。Wait 会把待发事件合并成消息，每批事件数不超过会话的子 Agent 并发上限。app-server 离线时，事件会保存在磁盘上，恢复连接后接着发。[Codex 投递与恢复](docs/clients.zh-CN.md#投递与恢复)
- **Claude Code** 在原会话里用后台任务运行 `follow --brief`，收到事件后继续。[Claude Code 配置](docs/clients.zh-CN.md#claude-code)

等待程序只读取状态，并且要设超时。凭据放在环境变量里。

## 开发

`aiohttp` 提供看板服务，`websockets` 负责 Codex RPC 传输。浏览器加载[随仓库打包的模块](assets/vendor/README.md)。开发前端需要 Node.js。

| 位置 | 职责 |
| --- | --- |
| `src/` | CLI、子进程入口、安装脚本与轮询 API |
| `src/wait/tasks/` | Goal 图模型与命令，Loop 状态与命令 |
| `src/wait/service/` | 等待任务生命周期、子进程执行与唤醒投递 |
| `src/wait/clients/` | 客户端投递适配器 |
| `src/wait/dashboard/` | 看板 HTTP API、任务视图、布局和交互控件 |
| `src/wait/` 下的 `runtime.py`、`protocol.py`、`storage.py` | 等待配置、Unix socket 通信与状态持久化 |
| `tests/` | 按组件组织。看板的 HTTP 和前端测试共用 `dashboard/`，服务、安装和文档校验归入 `integration/`。 |

```mermaid
classDiagram
  WaitDaemon *-- StateCommandRunner
  WaitDaemon *-- WakeDelivery
  Dashboard --> WaitDaemon : 查询与操作
  GoalStore --> GoalGraph : 读取
  LoopStore --> LoopState : 读取
```

下面的命令在仓库根目录运行。先准备好 Python 开发环境。

```sh
python -m pip install -r src/requirements.txt
python -m unittest discover -s tests -t . -v
npm test
python /path/to/skill-creator/scripts/quick_validate.py .
```

### 桌面插件打包

在仓库根目录运行 `python -m scripts.package_plugin`，桌面插件 ZIP 会生成在 `dist/` 下。

## 相关工作

`$wait goal` 独立实现，设计上参考了以下工作。

- MACU 的做法包括集中调度、动态调整任务依赖、限制并发数，以及保存任务图的历史。[论文](https://arxiv.org/abs/2606.01533) · [代码](https://github.com/kohjingyu/multi-agent-computer-use)
- DynTaskMAS 在依赖满足后派发任务，只传递相关的上下文。在 `$wait goal` 中，这些消息由主 Agent 转发。[论文](https://arxiv.org/abs/2503.07675)
- Atomic Task Graph 明确每个节点的输入和产物，追加记录事件，并保留每次重试的记录。[论文](https://arxiv.org/abs/2607.01942)

## 许可证

[Apache License 2.0](LICENSE) · [版权署名](NOTICE) · [依赖许可](assets/vendor/README.md)
