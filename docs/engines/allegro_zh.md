[English](allegro.md) | **简体中文**

# Allegro 引擎

在 Allegro PCB Editor 里给 Cadence Allegro 的 `.brd` 布线。你需要自己有 license 的安装；
本仓库不包含任何来自 Cadence 的东西。

## 状态

**实验性。** SKILL 桥 `route_agent/engines/allegro/skill/ra_bridge.il` 的各条命令已在 OrCAD X 26.1（Windows）上
手工核对过。欢迎把你那边的运行结果以 issue 的形式反馈。

注意：Allegro 的 API 经常不稳定。如果运行超时，可能需要重试；这是 Allegro 一侧的问题，我们这边无法优化。

## 工作方式

Allegro 运行桥脚本；Python 每次发一行请求、读一行应答，通过两个命名管道（Linux）或 spool 目录里的文件（Windows，见“通信方式”）。请求是 SKILL 列表，
应答是 JSON。桥使用设计自己的坐标系（用户单位、y 向上、网络名）；驱动负责换算到统一坐标系。

两种布线方式，用 `--routing` 选择：

| 方式 | 谁来布线 | 需要 |
|---|---|---|
| hops（逐跳） | PCBRouteAgent 计算 45 度路径、检查间距，通过 SKILL 数据库接口放 cline 和过孔；Allegro 的 DRC 逐个确认，被标记的对象会被撤回 | Allegro PCB Editor |
| router（自动布线器） | Allegro PCB Router（SPECCTRA 自动布线器）按生成的 do 文件布整条网络：网络顺序、每个网络的围栏和允许的层、受保护的网络 | 另外需要 PCB Router 的 license；低档 license 限制布线层数 |

`--routing auto`（默认）在桥找到自动布线器的可执行文件时先用它，剩下没布通的连接用逐跳方式。
如果运行时自动布线器启动不了（没有 license 席位），`auto` 会继续用逐跳方式并在报告里记录原因；
`--routing router` 则报错停止。`--routing hops` 从不启动自动布线器。一次自动布线调用是一个事务：
受保护的网络被改动，或某个网络的连通性变差，板子会被恢复原状。

## 启动

Linux：

```bash
export ROUTEAGENT_ALLEGRO=/path/to/allegro            # 不在 PATH 里时
python -m route_agent.cli.pipeline status --engine allegro
python -m route_agent.cli.pipeline bench board.brd --out runs/brd
```

Windows（命令提示符；要用传统编辑器 `allegro.exe`，不是新的 Layout 编辑器）：

```bat
set ROUTEAGENT_ALLEGRO=C:\Cadence\OrCADX_26.1\tools\bin\allegro.exe
python -m route_agent.cli.pipeline status --engine allegro
python -m route_agent.cli.pipeline bench board.brd --out runs\brd --routing hops
```

这会启动 `allegro -nograph -s <script> board.brd`；脚本加载桥并一直服务到运行结束。
要给这条命令行加参数，写在 `ROUTEAGENT_ALLEGRO_ARGS` 里。

**挂到你自己打开的编辑器上**（Windows 上最稳妥的方式，因为你平时的启动方式已经带着正确的 license 设置）：
在 Allegro 里打开板子，设置 `ROUTEAGENT_ALLEGRO_LAUNCH=0`，再执行同一条命令。它会打印两行，把它们输入到 Allegro 的命令行：

```
skill load "<repo>/route_agent/engines/allegro/skill/ra_bridge.il"
skill RAServeFiles("<workdir>/spool_xxxx")
```

运行期间 Allegro 不响应鼠标，运行结束后恢复。布好的板子保存在 `--out` 目录下的 `routed.brd`；你打开的那块板不会被保存。

### 通信方式

| 方式 | Python 和 Allegro 怎么通信 | 适用 |
|---|---|---|
| `fifo` | 两个命名管道 | Linux（那里的默认值） |
| `file` | 每条命令一个请求文件、一个应答文件，放在工作目录下的 spool 目录里 | 所有平台；Windows 上的默认值 |
| `fake` | 不需要 Allegro：进程内的替身，读 JSON 板子 | 测试 |

用 `ROUTEAGENT_ALLEGRO_TRANSPORT` 或 `transport` 选项选择。

## 选项

传给 `open_session(..., engine="allegro", ...)`：

| 选项 | 含义 |
|---|---|
| `transport` | `"fifo"`、`"file"`、`"fake"`，或你自己的 `BridgeTransport`（默认：Windows 上是 `file`，其他平台是 `fifo`） |
| `executable`、`launch`、`workdir` | 启动哪个 Allegro、是否启动、管道和日志放哪里 |
| `via_padstack` | 新过孔用的 padstack（默认：约束集里的第一个过孔，否则板上用得最多的那个）。没有的话引擎不提供换层。在 Allegro 里过孔的尺寸和跨层由 padstack 决定；`via_diameter_mm` / `via_drill_mm` 只是告诉间距预检它有多大 |
| `track_width_mm`、`clearance_mm`、`via_diameter_mm`、`via_drill_mm` | 覆盖桥从约束集里读到的值 |
| `routing_tool` | `True` / `False`：PCB Router 可用 / 不可用（默认：问桥） |

环境变量：`ROUTEAGENT_ALLEGRO`（编辑器可执行文件）、`ROUTEAGENT_ALLEGRO_ROUTER`（自动布线器可执行文件）、
`ROUTEAGENT_ALLEGRO_TRANSPORT`（`fifo` / `file` / `fake`）、`ROUTEAGENT_ALLEGRO_LAUNCH`（`0`：挂到已打开的 Allegro，而不是启动一个）、
`ROUTEAGENT_ALLEGRO_ARGS`（额外的命令行参数）、`ROUTEAGENT_WORKDIR`（管道或 spool、日志、自动布线器文件所在的目录）。

## 在你的安装上检查桥脚本

在 Allegro 里打开一块小板子的**副本**，加载桥（`skill load "…/ra_bridge.il"`），然后在 Allegro 命令行里
以 `skill <表达式>` 的形式逐条输入并对照。桥脚本里标了 VERIFY 的行是最可能需要改的调用。

| # | 表达式 | 预期 |
|---|---|---|
| 1 | `RACmdHello()` | `(1 "<版本>" "<设计名>" "mils" 2 (x1 y1 x2 y2))`，单位和范围是你的板子的 |
| 2 | `RACmdLayers()` | 从顶到底的 etch 层：`("TOP" … "BOTTOM")` |
| 3 | `length(RACmdNets())` | 网络数量 |
| 4 | `car(RACmdPins())` | `(refdes pin x y net w h "smd"\|"thru"\|"npth" (layers…))`；检查底面的 SMD 引脚报告的是底层 |
| 5 | `car(RACmdClines())` | 一条已有走线：`(handle net layer x1 y1 x2 y2 width)` |
| 6 | `car(RACmdVias())` | `(handle net x y padstack diameter 0.0 top bottom)` |
| 7 | `RACmdRules()` | `(line_width spacing ((padstack 0 0) …))`；出现 0 表示读约束失败，请用上面的选项传入 |
| 8 | 在某网络的两点之间 `RACmdAddCline("<net>" "TOP" 6.0 x1 y1 x2 y2)` | `("hN" 0)`，走线出现；路径压到别的网络的铜时：`("hN" 1)` |
| 9 | `RACmdDelete("hN")` | `nil`（没有找不到的）且走线消失 |
| 10 | `RACmdAddVia("<net>" "<padstack>" x y)`，再 `RACmdDelete` | 过孔出现 / 消失 |
| 11 | 对第 8 步放的走线 `RACmdDeleteSeg("<net>" "TOP" x1 y1 x2 y2)` | `(1)` |
| 12 | `RACmdDrc()` | 每个 DRC 标记一行：`(constraint x y layer (nets…) text)` |
| 13 | `RACmdSave("/tmp/ra_test.brd")` | 文件被写出 |
| 14 | `RACmdRouterProbe()` | 装了 PCB Router 时为 `(1 "<路径>")` |
| 15 | `RACmdRouterRun(list("unit mil" "select net <net>" "route 5" "unselect all nets") 120)` | `(0 "<log>" "")` 且该网络被布通；没布通时查看日志和 `ra_router_*.do`（与日志同目录） |

然后跑完整流程：`python -m route_agent.cli.pipeline bench copy.brd --out runs/t --routing hops`，
第 15 步通过后再试 `--routing auto`。

如果第 15 步的 do 文件命令在你的自动布线器版本里写法不同，它们只在一个地方生成：
`route_agent/engines/allegro/router.py`。

## License 说明

- 逐跳方式只需要能打开板子并运行 SKILL。
- 自动布线器方式每次运行签出一个 PCB Router license；并行运行需要同样数量的席位。
- 发布用 Allegro 得到的数字之前，请核对你与 Cadence 的协议条款。
