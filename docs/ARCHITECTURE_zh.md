[English](ARCHITECTURE.md) | **简体中文**

# 架构

## 分层

```
全局规划器 / 详细执行器 / 闭环 / CLI               引擎无关的智能体代码
        ToolGateway        exec/gateway.py           工具规格、前置条件、预算
        BoardSession       core/session.py           revision、调用日志、守卫、聚合查询
        EngineDriver       core/driver.py            每个布线引擎一个类
   kicad | allegro | sim | 第三方插件                engines/<name>/
```

智能体侧的代码从不 import 引擎，也从不按引擎名字分支。一个引擎能做什么、不能做什么，全部用"能力"表达。

## 两个接口

- **`EngineDriver`** 由引擎作者实现：读板、连通性、逐跳布线会话、编辑、checkpoint、DRC、保存，
  以及可选的 net 级自动布线。
- **`BoardSession`** 由智能体使用。它包住一个 driver，负责所有引擎都一样的事：板子的 revision
  （过期的工具请求会被拒绝）、预算据以扣减的调用日志、能力检查、不该依赖具体工具的守卫
  （profile 白名单、过孔尺寸下限、冻结网络），以及由 driver 原语拼出的聚合查询。它的方法名就是工具名。

## 统一坐标系

毫米；y 轴向下；铜层用工具自己的层名寻址，按从顶到底排成 `LayerStack`；网络用整数 `net_code` 寻址，
在板子打开期间保持稳定。driver 只在自己的边界上做换算。板子几何以 `schema.snapshot` 的记录
（`PadRec`、`TrackRec`、`ViaRec` 等）传递。

## 能力

必选能力是每个引擎都有的接口。可选能力由各 driver 声明：

| 能力 | 含义 | 没有它时 |
|---|---|---|
| `route_via` | 一次提交完成线段加过孔 | 含换层的计划在该引擎上标记为不支持 |
| `finish` | 工具自己把未完成的走线接到最近的未连接焊盘 | 执行器只用显式的逐跳 |
| `shove` | 一跳可以推开别的网络的走线 | 只绕行，不做推挤重试 |
| `cleanup` | 工具自带的走线清理 | 跳过最后的清理 |
| `delete_segment` | 删除单条线段 | 跳过拐角修复 |
| `lock_net`、`set_corner_mode`、`undo_last`、`flip_posture` | 工具的附加功能 | 不提供对应的工具 |
| `autoroute` | 工具自己的 net 级自动布线器 | 跳过 net 级阶段 |

引擎不具备的工具返回 `{"ok": false, "unsupported": true}`；`tools_schema(capabilities=…)` 只导出引擎能执行的工具。

## 逐跳契约

一跳是 `start_route(x, y, layer)` 加恰好一次提交：`route_to`、`route_via` 或 `finish`。
提交要么全部成功要么什么都不留，并且总是让会话回到空闲。失败原因是 `native_reason` 里的短字符串；
`"stuck"` 专指"工具找不到合法路径"。

## 两级布线

1. **net 级**（仅在有 `autoroute` 时，由 `--routing` 选择）：闭环把整条网络交给工具的自动布线器，
   围栏和允许的层由计划里的走廊推出。一次调用是一个事务：受保护的网络被改动，或某个网络的连通性变差，
   就整次回滚。
2. **逐跳级**（总是可用）：详细执行器让每条剩余的连接沿走廊前进，在本地重试，走不通时为全局规划器
   生成证据。

计划在两级之间始终以"边"为单位：一次自动布线之后，两端 cluster 已经连通的边算完成，其余的带着原计划的
走廊进入逐跳级。自动布线调用不计入执行器的调用预算；它有自己的次数上限和超时，并在报告里单独列出。

## 引擎与插件

`core/registry.py` 决定一块板用哪个引擎：先看 `--engine`，再看 `$ROUTEAGENT_ENGINE`，最后看文件后缀。
`EnginePlugin` 给出引擎名、负责打开 driver，还可以提供评估器、安装状态和 board list 钩子。
内置引擎只在用到时才 import；第三方引擎通过 entry point 组 `route_agent.engines` 注册。

`engines/kit` 面向能读写数据库但没有可编程布线器的工具：`CopperDbDriver` 把六个原语变成一个完整的 driver
（由几何推出连通性；八方向的逐跳，先按间距预检、再由工具自己的 DRC 复核；快照式 checkpoint）。
Allegro 和 sim 两个引擎都建在它上面。

## 评分

`Evaluator` 给保存的板子评分。KiCad 引擎自带 PCBWorld 官方评估器，这是论文数字的唯一来源。
其他引擎默认使用 `SessionEvaluator`：用同一引擎重新打开保存的板子，通过 driver 接口量连通性、DRC、
线长和过孔。评分里的 `source` 字段标明由谁产生；两类数字不可直接比较。

## 测试

`route_agent/testing/conformance.py` 是可执行形式的契约：一个 mixin，对每个内置 driver 各跑一遍
（KiCad 用测试替身、sim、Allegro 用协议级假桥，分别带和不带自动布线器）。新引擎只需加一个子类。
