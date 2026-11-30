"""KiCad engine: KiCad's push-and-shove router (PNS) driven through PCBWorld's headless build.

Needs a PCBWorld checkout with the engine built (``$PCBWORLD_ROOT`` or ``third_party/PCBWorld``).
Open options: any ``KiCadEngine`` keyword argument.
"""
from __future__ import annotations

import os
from pathlib import Path

from route_agent.core.registry import EnginePlugin
from route_agent.engines.kicad.paths import (
    data_root,
    engine_build_dir,
    engine_version,
    ensure_pcbworld_on_path,
    pcbworld_root,
)

ensure_pcbworld_on_path()          # importing this package means the KiCad engine is wanted


def _open_driver(board_path: str, project_path: str | None = None, **options):
    from route_agent.engines.kicad.driver import KiCadDriver, LazyEngine
    lazy = LazyEngine(board_path, project_path, **options)
    return KiCadDriver(lazy, board_path=lazy.board_path, project_path=lazy.project_path)


def _evaluator():
    from route_agent.engines.kicad.evaluator import PCBWorldEvaluator
    return PCBWorldEvaluator()


def _status() -> dict:
    from route_agent.engines.kicad.native import find_kicad_cli
    root = pcbworld_root()
    try:
        __import__("pcb_world")
        sources = True
    except Exception:  # noqa: BLE001
        sources = False
    return {"pcbworld_root": str(root), "pcbworld_sources": sources,
            "engine_built": (engine_build_dir() / "kicad_rl_router.so").exists(), "engine_version": engine_version(),
            "data_root": str(data_root()), "data_root_exists": data_root().is_dir(), "kicad_cli": find_kicad_cli(root)}


def _expand_board(line: str) -> tuple[str, str, str | None]:
    """A PCBWorld board-list line -> (board_id, unrouted .kicad_pcb, .kicad_pro).
    ``${PCBWORLD_DATA_ROOT}`` is the dataset directory. D3 boards live in a per-board directory;
    synthetic D2 boards are flat files named ``board_NNNNN.kicad_pcb`` in one directory."""
    p = Path(os.path.expandvars(line.replace("${PCBWORLD_DATA_ROOT}", str(data_root()))))
    stem = p.name[:-len(".kicad_pcb")] if p.name.endswith(".kicad_pcb") else p.stem
    unrouted = p.with_name(stem + "_unrouted.kicad_pcb")
    board_id = stem if stem.startswith("board_") else p.parent.name
    pro = p.with_name(stem + ".kicad_pro")
    return board_id, str(unrouted if unrouted.exists() else p), str(pro)


def _native_views(board_path: str, out_dir, layer_names: list[str]) -> list[dict]:
    from route_agent.engines.kicad.native import export_native_layer_svgs
    return export_native_layer_svgs(board_path, out_dir, layer_names)


PLUGIN = EnginePlugin(
    name="kicad", suffixes=(".kicad_pcb",),
    description="KiCad push-and-shove router (PNS) via PCBWorld's headless engine",
    open_driver=_open_driver, evaluator=_evaluator, status=_status, expand_board=_expand_board,
    prepare=ensure_pcbworld_on_path, native_views=_native_views,
)
