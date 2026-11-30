[English](ADDING_AN_ENGINE.md) | **简体中文**

# 接入一个布线引擎

你只需要写一个 driver 类和一个插件对象，智能体侧不用改任何东西。

## 选哪个基类

| 你的工具…… | 继承 | 你要实现 |
|---|---|---|
| 能读写数据库（加线、加孔、删除、DRC），但没有可编程的交互式布线器 | `route_agent.engines.kit.CopperDbDriver` | 六个原语 |
| 自带可以一跳一跳驱动的交互式布线器（像 KiCad 的推挤布线） | `route_agent.core.driver.EngineDriver` | 整套接口 |

`engines/sim/driver.py` 是第一类最小的完整例子（约 100 行）；`engines/kicad/driver.py` 是第二类的例子。

## 六个原语（CopperDbDriver）

```python
from route_agent.core.types import EngineInfo
from route_agent.engines.kit import AddResult, BoardModel, CopperDbDriver

class MyDriver(CopperDbDriver):
    engine_name = "mytool"

    def _load(self) -> BoardModel: ...            # 读一次板子，用统一坐标系
    def _add_track(self, net_code, layer, x1, y1, x2, y2, width_mm) -> AddResult: ...
    def _add_via(self, net_code, x, y, diameter_mm, drill_mm, layers) -> AddResult: ...
    def _delete(self, handles: list[str]) -> None: ...
    def _save(self, output_path: str) -> dict: ...   # {"board": 路径, "project": 路径或 ""}
    def _info(self) -> EngineInfo: ...
    def _drc(self): return None                   # 可选：工具自己的 DRC，返回 [Violation]；None 表示用套件的间距检查
```

统一坐标系的规则：毫米、y 向下、层名从顶到底、板子打开期间不变的整数 net code。
`AddResult(handle, drc)`：`handle` 是你的 `_delete` 能接受的任何标识；工具对新对象报违规时置 `drc=True`，
套件会把它撤回。

套件随后提供连通性、飞线、逐跳契约、`finish`、checkpoint 和未连接计数。如果你的工具有 net 级自动布线器，
实现 `autoroute(request)` 并在 `capabilities()` 里加上 `"autoroute"`；如果工具在背后替换了铜，之后调用
`self.reload()`。

## 注册

```python
# my_package/plugin.py
from route_agent.core.registry import EnginePlugin

def _open(board_path, project_path=None, **options):
    return MyDriver(board_path, **options)

PLUGIN = EnginePlugin(name="mytool", suffixes=(".myboard",), description="My tool", open_driver=_open)
```

```toml
# 你的 pyproject.toml
[project.entry-points."route_agent.engines"]
mytool = "my_package.plugin:PLUGIN"
```

`pip install` 之后，`python -m route_agent.cli.pipeline engines` 会列出它，任何 `*.myboard` 文件都会用它打开。
可选的插件钩子：`evaluator`（你自己的评分）、`status`（供 `pipeline status` 显示的安装信息）、
`expand_board`（把 board list 的一行展开成文件）、`prepare`（进程级准备）。

## 验证

```python
import unittest
from route_agent.core.session import BoardSession
from route_agent.testing.conformance import DriverConformance

class MyToolConformance(DriverConformance, unittest.TestCase):
    def make_session(self):
        return BoardSession(MyDriver("<用我的工具格式描述的标准合规板>"))
```

标准板的描述在 `route_agent/testing/conformance.py` 开头。套件检查：声明的能力与行为一致、统一坐标系、
逐跳契约、checkpoint 可按任意顺序恢复，以及（声明了的话）过孔、`finish`、删除线段和 `autoroute` 事务。

## 可以声明的能力

`route_via`、`finish`、`shove`、`undo_last`、`flip_posture`、`set_corner_mode`、`lock_net`、`cleanup`、
`delete_segment`、`autoroute`。只声明你实现了的：缺什么智能体会自己适应，声明了的能力被拒绝，或没声明的能力却能用，都会让合规套件失败。
