"""Sim engine: a pure-Python in-memory board. No EDA tool needed.

Uses: unit tests, trying the agent loop on a laptop, and as the smallest complete example of an
engine built on ``engines.kit.CopperDbDriver``. Boards are JSON files (``*.simboard.json``, see
``driver.SimDriver``); saving writes the same format with the routed copper, so a saved board can
be re-opened and scored.
"""
from route_agent.core.registry import EnginePlugin
from route_agent.engines.sim.driver import SimDriver


def _open_driver(board_path: str, project_path: str | None = None, **options):
    return SimDriver.from_file(board_path)


PLUGIN = EnginePlugin(
    name="sim", suffixes=(".simboard.json",),
    description="pure-Python in-memory board (tests, demos, driver development)",
    open_driver=_open_driver, status=lambda: {"available": True},
)
