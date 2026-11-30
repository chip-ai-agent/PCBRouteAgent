"""Allegro engine: Cadence Allegro PCB Editor through a SKILL bridge (see ``driver.py``).

Status: experimental, see docs/engines/allegro.md.
"""
from __future__ import annotations

import os

from route_agent.core.registry import EnginePlugin
from route_agent.engines.allegro.transport import BRIDGE_IL, BridgeTransport, default_launch, default_transport, find_allegro


def _open_driver(board_path: str, project_path: str | None = None, *, transport=None, executable: str | None = None,
                 launch: bool | None = None, workdir: str | None = None, **options):
    from route_agent.engines.allegro.driver import AllegroDriver
    kind = transport or default_transport()
    launch = default_launch() if launch is None else launch
    workdir = workdir or os.environ.get("ROUTEAGENT_WORKDIR")
    if isinstance(kind, BridgeTransport):
        tr = kind
    elif kind == "fake":
        from route_agent.engines.allegro.fake import FakeAllegro
        from route_agent.engines.allegro.transport import InProcessTransport
        tr = InProcessTransport(FakeAllegro.from_file(board_path))
    elif kind == "fifo":
        from route_agent.engines.allegro.transport import FifoTransport
        tr = FifoTransport(board_path, executable=executable, launch=launch, workdir=workdir)
    elif kind == "file":
        from route_agent.engines.allegro.transport import FileTransport
        tr = FileTransport(board_path, executable=executable, launch=launch, workdir=workdir)
    else:
        raise ValueError(f"unknown Allegro transport {kind!r} (expected fifo, file, fake or a BridgeTransport)")
    return AllegroDriver(tr, board_path, **options)


def _status() -> dict:
    exe = find_allegro()
    import shutil
    return {"allegro_executable": exe, "available": bool(exe), "bridge": str(BRIDGE_IL),
            "router_executable": os.environ.get("ROUTEAGENT_ALLEGRO_ROUTER") or shutil.which("specctra"),
            "transport": default_transport(), "launch": default_launch()}


PLUGIN = EnginePlugin(
    name="allegro", suffixes=(".brd",),
    description="Cadence Allegro PCB Editor via a SKILL bridge (experimental)",
    open_driver=_open_driver, status=_status,
    options={"transport": "fifo | file | fake | BridgeTransport (default: file on Windows, fifo elsewhere)",
             "executable": "allegro binary", "launch": "start Allegro (default True; False: attach to a running one)",
             "workdir": "pipes / spool + log directory", "via_padstack": "padstack for new vias",
             "routing_tool": "True / False: PCB Router available (default: probe)",
             "track_width_mm": "override", "clearance_mm": "override", "via_diameter_mm": "override", "via_drill_mm": "override"},
)
