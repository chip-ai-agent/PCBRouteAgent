**English** | [简体中文](ADDING_AN_ENGINE_zh.md)

# Adding a routing engine

You write one driver class and one plug-in object. Nothing in the agent changes.

## Which base class

| Your tool… | Subclass | You implement |
|---|---|---|
| can read / write its database (add a trace, add a via, delete, DRC) but has no scriptable interactive router | `route_agent.engines.kit.CopperDbDriver` | six primitives |
| has its own interactive router you can drive hop by hop (like KiCad's push-and-shove) | `route_agent.core.driver.EngineDriver` | the whole interface |

`engines/sim/driver.py` is the smallest complete example of the first kind (about 100 lines);
`engines/kicad/driver.py` is the example of the second.

## The six primitives (CopperDbDriver)

```python
from route_agent.core.types import EngineInfo
from route_agent.engines.kit import AddResult, BoardModel, CopperDbDriver

class MyDriver(CopperDbDriver):
    engine_name = "mytool"

    def _load(self) -> BoardModel: ...            # read the board once, in the canonical frame
    def _add_track(self, net_code, layer, x1, y1, x2, y2, width_mm) -> AddResult: ...
    def _add_via(self, net_code, x, y, diameter_mm, drill_mm, layers) -> AddResult: ...
    def _delete(self, handles: list[str]) -> None: ...
    def _save(self, output_path: str) -> dict: ...   # {"board": path, "project": path or ""}
    def _info(self) -> EngineInfo: ...
    def _drc(self): return None                   # optional: your tool's DRC as [Violation]; None = kit clearance check
```

Rules of the canonical frame: millimetres, y down, layer names top to bottom, integer net codes that do
not change while the board is open. `AddResult(handle, drc)`: `handle` is whatever your `_delete`
accepts; set `drc=True` when the tool objects to the new item, and the kit takes it back.

The kit then provides connectivity, ratsnest, the hop contract, `finish`, checkpoints and an unconnected
count. If your tool has a net-level autorouter, implement `autoroute(request)` and add `"autoroute"` in
`capabilities()`; call `self.reload()` afterwards if the tool replaced the copper behind your back.

## Register it

```python
# my_package/plugin.py
from route_agent.core.registry import EnginePlugin

def _open(board_path, project_path=None, **options):
    return MyDriver(board_path, **options)

PLUGIN = EnginePlugin(name="mytool", suffixes=(".myboard",), description="My tool", open_driver=_open)
```

```toml
# your pyproject.toml
[project.entry-points."route_agent.engines"]
mytool = "my_package.plugin:PLUGIN"
```

After `pip install`, `python -m route_agent.cli.pipeline engines` lists it and any `*.myboard` file
opens in it. Optional plug-in hooks: `evaluator` (your own scoring), `status` (installation facts for
`pipeline status`), `expand_board` (board-list lines to files), `prepare` (process setup).

## Prove it

```python
import unittest
from route_agent.core.session import BoardSession
from route_agent.testing.conformance import DriverConformance

class MyToolConformance(DriverConformance, unittest.TestCase):
    def make_session(self):
        return BoardSession(MyDriver("<the standard conformance board in my tool's format>"))
```

The standard board is described at the top of `route_agent/testing/conformance.py`. The suite checks
the declared capabilities against behaviour, the canonical frame, the hop contract, checkpoints restored
in any order, and (when declared) vias, `finish`, segment deletion and `autoroute` transactions.

## Capabilities you may declare

`route_via`, `finish`, `shove`, `undo_last`, `flip_posture`, `set_corner_mode`, `lock_net`, `cleanup`,
`delete_segment`, `autoroute`. Declare only what you implement: the agent adapts to what is missing, and
the conformance suite fails when a declared capability is refused or an undeclared one is served.
