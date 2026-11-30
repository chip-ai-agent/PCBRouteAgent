"""Engine registry: how a board path becomes a :class:`BoardSession`.

An engine is described by an :class:`EnginePlugin`. Built-in engines are listed in ``_BUILTIN`` as
``"module:attribute"`` strings and imported only when used, so an engine's native libraries are
never loaded for a board of another engine. Third-party engines register themselves either by
calling :func:`register_engine` or by exposing an ``EnginePlugin`` under the Python entry-point
group ``route_agent.engines``::

    [project.entry-points."route_agent.engines"]
    mytool = "my_package.plugin:PLUGIN"

Engine selection for a board, first match wins: the explicit ``engine`` argument (CLI
``--engine``), ``$ROUTEAGENT_ENGINE``, the board file suffix.
"""
from __future__ import annotations

import importlib
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from route_agent.core.driver import EngineDriver
from route_agent.core.evaluator import Evaluator, SessionEvaluator
from route_agent.core.session import BoardSession

ENTRY_POINT_GROUP = "route_agent.engines"


@dataclass
class EnginePlugin:
    """Everything the framework needs to know about one routing engine."""
    name: str
    #: ``open_driver(board_path, project_path=None, **options) -> EngineDriver``
    open_driver: Callable[..., EngineDriver]
    #: board file suffixes this engine claims, lower case with the dot (``.kicad_pcb``)
    suffixes: tuple[str, ...] = ()
    description: str = ""
    #: ``evaluator() -> Evaluator`` scoring a saved board; default: the engine-neutral one
    evaluator: Callable[[], Evaluator] | None = None
    #: ``status() -> dict`` installation facts for ``pipeline status`` (never raises)
    status: Callable[[], dict] | None = None
    #: ``expand_board(path) -> (board_id, board_path, project_path | None)`` for board lists
    expand_board: Callable[[str], tuple[str, str, str | None]] | None = None
    #: ``native_views(board_path, out_dir, layer_names) -> [{"layer", "svg", "png"}]``: the tool's own
    #: plot of each copper layer, as extra views for the Global planner
    native_views: Callable[..., list] | None = None
    #: ``prepare() -> None`` one-time process setup (sys.path, environment) before any use
    prepare: Callable[[], None] | None = None
    options: dict = field(default_factory=dict)       # documented open_driver keyword options

    def make_evaluator(self) -> Evaluator:
        return self.evaluator() if self.evaluator else SessionEvaluator(self.name)


_BUILTIN: dict[str, str] = {
    "kicad": "route_agent.engines.kicad:PLUGIN",
    "allegro": "route_agent.engines.allegro:PLUGIN",
    "sim": "route_agent.engines.sim:PLUGIN",
}
_SUFFIX_HINTS: dict[str, str] = {".kicad_pcb": "kicad", ".brd": "allegro", ".simboard.json": "sim"}
_REGISTERED: dict[str, EnginePlugin] = {}
_entry_points_loaded = False


def register_engine(plugin: EnginePlugin, *, replace: bool = False) -> EnginePlugin:
    if plugin.name in _REGISTERED and not replace:
        raise ValueError(f"engine {plugin.name!r} is already registered")
    _REGISTERED[plugin.name] = plugin
    for s in plugin.suffixes:
        _SUFFIX_HINTS.setdefault(s.lower(), plugin.name)
    return plugin


def _load_entry_points() -> None:
    global _entry_points_loaded
    if _entry_points_loaded:
        return
    _entry_points_loaded = True
    try:
        from importlib.metadata import entry_points
        for ep in entry_points(group=ENTRY_POINT_GROUP):
            if ep.name not in _REGISTERED:
                try:
                    register_engine(ep.load())
                except Exception:  # noqa: BLE001 - a broken third-party plugin must not break the others
                    continue
    except Exception:  # noqa: BLE001
        pass


def available_engines() -> list[str]:
    _load_entry_points()
    return sorted(set(_BUILTIN) | set(_REGISTERED))


def get_engine(name: str) -> EnginePlugin:
    _load_entry_points()
    if name not in _REGISTERED:
        if name not in _BUILTIN:
            raise KeyError(f"unknown engine {name!r}; available: {available_engines()}")
        mod, attr = _BUILTIN[name].split(":")
        plugin = getattr(importlib.import_module(mod), attr)
        _REGISTERED.setdefault(name, plugin)
    plugin = _REGISTERED[name]
    if plugin.prepare is not None:
        plugin.prepare()
    return plugin


def resolve_engine(board_path: str | None = None, engine: str | None = None) -> str:
    """Engine name for a board: explicit argument, ``$ROUTEAGENT_ENGINE``, then the suffix."""
    if engine:
        return engine
    env = os.environ.get("ROUTEAGENT_ENGINE")
    if env:
        return env
    _load_entry_points()
    low = str(board_path or "").lower()
    for suffix, name in sorted(_SUFFIX_HINTS.items(), key=lambda kv: -len(kv[0])):
        if low.endswith(suffix):
            return name
    raise ValueError(f"cannot tell the routing engine of {board_path!r}; pass --engine "
                     f"(available: {available_engines()})")


def open_session(board_path: str, project_path: str | None = None, *, engine: str | None = None,
                 **options) -> BoardSession:
    """Open a board in its engine and return the session the agent drives. The caller closes it
    (``session.close()``); drivers load their engine lazily, on first real use."""
    plugin = get_engine(resolve_engine(board_path, engine))
    return BoardSession(plugin.open_driver(str(board_path), project_path, **options))


def board_id_of(path: str | Path) -> str:
    return Path(path).name.split(".")[0]
