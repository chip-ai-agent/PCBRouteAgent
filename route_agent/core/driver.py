"""``EngineDriver``: the service-provider interface a routing engine implements.

Layering::

    Global planner / Detailed executor / CLI          engine-neutral agent code
                    |
              ToolGateway                             tool specs, preconditions, budget
                    |
              BoardSession        (core/session.py)   revision, call log, guards, aggregates
                    |
              EngineDriver        (this file)         ONE class per routing engine
                    |
        KiCad PNS | Allegro | in-memory sim | …

Agent code never imports an engine. It talks to a :class:`~route_agent.core.session.BoardSession`,
which owns everything that is the same for all engines and delegates the rest to the driver.

Writing a driver
----------------
* Implement the abstract methods (the *required* surface). They cover reading the board,
  connectivity, a hop-level routing session, transactions, DRC and saving.
* Override the *optional* methods you can support and list their capability names in
  :meth:`capabilities`. The session refuses a tool whose capability is missing, and the executor
  adapts (no ``finish`` -> explicit hops only; no ``shove`` -> walkaround only; …).
* Engines that only place raw copper (no interactive router of their own) should subclass
  ``route_agent.engines.kit.CopperDbDriver``, which implements this whole interface on top of six
  primitives (load board, add track, add via, delete, DRC, save).
* Run ``route_agent.testing.conformance`` against the driver.

Two levels of routing
---------------------
Every engine routes *hops* (below). An engine with its own autorouter also declares
``autoroute``: the loop then first hands whole nets to it (``AutorouteRequest``: order, fences,
layers) and uses hops only for the connections it left open.

The hop contract
----------------
A *hop* is ``start_route(x, y, layer)`` followed by exactly one commit — ``route_to``,
``route_via`` or ``finish``. A commit is all-or-nothing and always leaves the session idle:
on success the copper is on the board, on failure nothing was added. Failure reasons are short
machine-readable strings in ``native_reason``; ``"stuck"`` is reserved for "the engine found no
legal path", the one reason a retry in another mode may fix.
"""
from __future__ import annotations

from abc import ABC, abstractmethod

from route_agent.core.types import (
    AutorouteRequest,
    AutorouteResult,
    CleanupResult,
    DesignRules,
    EngineInfo,
    FootprintRec,
    PadRec,
    RatsEdge,
    SessionState,
    TrackRec,
    ViaRec,
    Violation,
    ZoneRec,
)

# --------------------------------------------------------------------------- capabilities
# Required surface: every driver has these (they are advertised so plans can rely on them).
REQUIRED_CAPABILITIES = frozenset({
    "select_net", "start_route", "route_to", "cancel", "end_net",
    "inspect_net", "inspect_region", "routing_state", "get_rules", "connected_points",
    "apply_profile", "set_via_dims", "delete_net_routing",
    "checkpoint", "rollback", "run_drc", "save",
})
# Optional surface: a driver lists the ones it implements.
OPTIONAL_CAPABILITIES = frozenset({
    "route_via",          # layer change: segment + via in one commit
    "finish",             # the engine closes the open route to the nearest unconnected pad itself
    "shove",              # MODE_SHOVE hops may push foreign tracks aside
    "undo_last",          # undo the last committed segment of an open route
    "flip_posture",       # flip the corner posture of the pending segment
    "set_corner_mode",    # corner style of committed hops
    "lock_net",           # protect a net's copper from shove
    "cleanup",            # the tool's own track cleaner
    "delete_segment",     # remove one track segment (needed by the joint repair pass)
    "autoroute",          # the tool's own net-level autorouter (runs before the hop loop)
})
ALL_CAPABILITIES = REQUIRED_CAPABILITIES | OPTIONAL_CAPABILITIES
# Known routing features no driver offers yet; exported so prompts can say so explicitly.
UNSUPPORTED_FEATURES = ("diff_pair", "length_tune", "skew_tune", "drag_preview", "polygon_corridor")


class Unsupported(NotImplementedError):
    """Raised by the default implementation of an optional driver method."""

    def __init__(self, capability: str) -> None:
        super().__init__(f"engine does not support {capability!r}")
        self.capability = capability


class EngineDriver(ABC):
    """One opened board in one routing engine. Not thread-safe; one driver per board."""

    #: registry name of the engine (``kicad``, ``allegro`` …)
    engine_name: str = "engine"

    # ------------------------------------------------------------------ identity / lifecycle
    @abstractmethod
    def info(self) -> EngineInfo: ...

    @abstractmethod
    def capabilities(self) -> frozenset[str]:
        """``REQUIRED_CAPABILITIES`` plus the optional ones this driver implements."""

    @abstractmethod
    def close(self) -> None:
        """Release the board and every engine resource. Idempotent."""

    # ------------------------------------------------------------------ board model (read)
    @abstractmethod
    def layer_names(self) -> list[str]:
        """Copper layer names, top to bottom."""

    @abstractmethod
    def board_bbox(self) -> list[float]:
        """``[x1, y1, x2, y2]`` of the board outline."""

    @abstractmethod
    def board_outline(self) -> list[list[float]]:
        """Outline as segments ``[[x1, y1, x2, y2], …]``."""

    @abstractmethod
    def nets(self) -> dict[int, str]:
        """``net_code -> net name`` for every net of the board."""

    @abstractmethod
    def routable_nets(self) -> set[int]:
        """Nets with at least two pads (the ones that can need routing)."""

    @abstractmethod
    def pads(self) -> list[PadRec]: ...

    @abstractmethod
    def tracks(self) -> list[TrackRec]: ...

    @abstractmethod
    def vias(self) -> list[ViaRec]: ...

    def keepouts(self) -> list[ZoneRec]:
        return []

    def footprints(self) -> list[FootprintRec]:
        return []

    @abstractmethod
    def design_rules(self) -> DesignRules: ...

    @abstractmethod
    def net_profile(self, net_code: int) -> tuple[str, dict]:
        """``(profile name, dims)`` that applies to a net; dims carry ``types.PROFILE_KEYS``."""

    # ------------------------------------------------------------------ connectivity
    def refresh_connectivity(self) -> None:
        """Bring the connectivity queries below up to date with the copper (no-op when live)."""

    @abstractmethod
    def ratsnest(self) -> list[RatsEdge]:
        """Missing connections of the whole board."""

    @abstractmethod
    def pad_groups(self) -> dict[int, int]:
        """``net_code -> number of separate copper groups holding its pads`` (1 = fully routed)."""

    @abstractmethod
    def connected_points(self, x: float, y: float, layer: str) -> list[tuple[float, float, str]]:
        """Pad / via centres and track ends of the copper group at a point: ``(x, y, layer)``,
        one entry per layer an item occupies. Empty when there is no copper at the point."""

    def set_work_set(self, net_codes: list[int]) -> None:
        """Tell the engine which nets this run routes (lets it scope DRC / ratsnest). Optional."""

    # ------------------------------------------------------------------ routing session
    @abstractmethod
    def session_state(self) -> SessionState: ...

    def is_routing(self) -> bool:
        return bool(self.session_state().is_routing)

    @abstractmethod
    def select_net(self, net_code: int) -> dict:
        """Make ``net_code`` the net being routed. ``{"ok": bool, "reason"?: str, …}``."""

    @abstractmethod
    def deselect_net(self, net_code: int) -> dict:
        """End work on the net. ``{"ok": bool, "remaining"?: int, …}``."""

    @abstractmethod
    def start_route(self, x: float, y: float, layer: str) -> dict:
        """Open a route on copper of the selected net at ``(x, y)``. ``{"ok": bool, …}``."""

    @abstractmethod
    def route_to(self, x: float, y: float, mode: int) -> dict:
        """Commit the open route to ``(x, y)`` on its layer (see *The hop contract*).
        ``{"ok": bool, "native_reason": str, …}``."""

    def route_via(self, x: float, y: float, mode: int) -> dict:
        """Commit the open route to ``(x, y)`` and place a via there, all or nothing.
        ``{"ok": bool, "native_reason": str, "via_xy"?: [x, y], …}`` — ``via_xy`` is where the via
        really landed when the engine may move it."""
        raise Unsupported("route_via")

    def finish(self, mode: int, max_attempts: int = 5) -> dict:
        """Let the engine close the open route to the nearest unconnected pad. ``{"ok": bool}``."""
        raise Unsupported("finish")

    @abstractmethod
    def cancel_route(self) -> None:
        """Drop the open route without committing. No-op when idle."""

    def undo_last_segment(self) -> bool:
        raise Unsupported("undo_last")

    def flip_posture(self) -> None:
        raise Unsupported("flip_posture")

    # ------------------------------------------------------------------ configure
    @abstractmethod
    def set_track_width(self, width_mm: float) -> None: ...

    @abstractmethod
    def set_via_size(self, diameter_mm: float, drill_mm: float) -> None: ...

    def set_corner_mode(self, mode: int) -> None:
        """0 mitered 45, 1 rounded 45, 2 mitered 90, 3 rounded 90."""
        raise Unsupported("set_corner_mode")

    # ------------------------------------------------------------------ edit
    @abstractmethod
    def delete_net_routing(self, net_codes: list[int]) -> int:
        """Remove every track and via of the nets; returns the number of removed items."""

    def delete_segment(self, track: TrackRec) -> bool:
        raise Unsupported("delete_segment")

    def lock_net(self, net_code: int, locked: bool = True) -> int:
        raise Unsupported("lock_net")

    def cleanup(self, *, net_codes: list[int] | None, dry_run: bool, finalize: bool) -> CleanupResult:
        """The tool's track cleaner: merge collinear segments; ``finalize`` also drops dangling
        stubs and vias."""
        raise Unsupported("cleanup")

    # ------------------------------------------------------------------ net-level routing
    def autoroute(self, request: AutorouteRequest) -> AutorouteResult:
        """Route whole nets with the tool's autorouter, in ``request.nets`` order, each inside its
        fence and on its allowed layers. Only called while idle. The driver reports ``ok`` (the
        router ran) and may leave ``nets`` empty: the session measures the per-net outcome itself
        and rolls the call back when a protected net changed or a net ended up worse connected."""
        raise Unsupported("autoroute")

    # ------------------------------------------------------------------ transactions
    @abstractmethod
    def checkpoint(self) -> int:
        """Snapshot the committed copper; returns a handle. Only called while idle. Several
        checkpoints may be alive at once and are restored / released in any order."""

    @abstractmethod
    def restore(self, handle: int) -> bool:
        """Put the board back to a checkpoint (the handle stays valid until released)."""

    @abstractmethod
    def release_checkpoint(self, handle: int) -> None: ...

    # ------------------------------------------------------------------ verify / persist
    @abstractmethod
    def run_drc(self, target_net_names: list[str] | None = None) -> list[Violation]:
        """Run the engine's DRC. With ``target_net_names`` only violations touching one of those
        nets are returned."""

    @abstractmethod
    def save(self, output_path: str) -> dict:
        """Write the board. ``{"board": path, "project": path or ""}``."""
