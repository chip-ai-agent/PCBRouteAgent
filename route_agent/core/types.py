"""Engine-neutral value types shared by every routing engine.

Conventions every driver must honour (the *canonical frame*):

* lengths and coordinates are millimetres;
* the y axis points down (KiCad convention) — a driver for a y-up tool negates y at its boundary;
* a copper layer is addressed by its *name* as the tool shows it (``F.Cu``, ``TOP``, ``L2`` …);
  the ordered list of names, top to bottom, is the :class:`LayerStack`;
* a net is addressed by an integer ``net_code`` that is stable for the lifetime of one opened
  board. Tools that only know net names (Allegro) number them once, in sorted name order.

Board geometry travels as the ``schema.snapshot`` records (``PadRec``, ``TrackRec``, ``ViaRec`` …),
which are already expressed in this frame, so a driver's query result can go straight into a
``Snapshot``.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from route_agent.schema.snapshot import FootprintRec, PadRec, TrackRec, ViaRec, ZoneRec  # noqa: F401 (re-export)

# routing modes of a hop: how the engine may treat other nets' copper
MODE_SHOVE = 1          # may push foreign tracks aside (needs capability ``shove``)
MODE_WALKAROUND = 2     # goes around foreign copper, never moves it

SEVERITY_ERROR = "error"
SEVERITY_WARNING = "warning"


class LayerStack:
    """Ordered copper layer names, top to bottom. ``index`` is 1-based (1 = top … N = bottom)."""

    def __init__(self, names: list[str]) -> None:
        names = [str(n) for n in names]
        if len(names) < 1 or len(set(names)) != len(names):
            raise ValueError(f"copper layer names must be unique and non-empty, got {names}")
        self.names = names

    def __len__(self) -> int:
        return len(self.names)

    def __contains__(self, name: object) -> bool:
        return name in self.names

    @property
    def top(self) -> str:
        return self.names[0]

    @property
    def bottom(self) -> str:
        return self.names[-1]

    def index(self, name: str) -> int:
        try:
            return self.names.index(name) + 1
        except ValueError:
            raise KeyError(f"unknown copper layer {name!r}; have {self.names}") from None

    def name(self, index: int) -> str:
        if index < 1 or index > len(self.names):
            raise KeyError(f"layer index {index} out of range 1..{len(self.names)}")
        return self.names[index - 1]

    def span(self, first: str, last: str) -> list[str]:
        """Every layer between two layers, inclusive, in stack order (what a via occupies)."""
        a, b = sorted((self.index(first), self.index(last)))
        return self.names[a - 1:b]

    def opposite(self, name: str) -> str:
        """The outer layer to change to from ``name``: bottom from the top, otherwise the top."""
        return self.bottom if name == self.top else self.top


@dataclass
class EngineInfo:
    """Identity of an opened board in an engine (recorded in snapshots and reports)."""
    engine: str                       # registry name: kicad | allegro | sim | …
    version: str = "unknown"          # tool / binding version
    board_path: str = ""
    project_path: str = ""            # rules / project file next to the board, if the tool has one
    rules_source: str = "engine_default"   # where the design rules came from
    extra: dict = field(default_factory=dict)


@dataclass
class DesignRules:
    """Board minimums plus the named width / via profiles (net classes, constraint sets)."""
    min_track_width_mm: float = 0.0
    min_clearance_mm: float = 0.0
    min_via_diameter_mm: float = 0.0
    copper_edge_clearance_mm: float = 0.0
    profiles: dict[str, dict] = field(default_factory=dict)   # name -> profile dims (see PROFILE_KEYS)
    checker_coverage: list[str] = field(default_factory=list)  # what the engine's DRC really checks


PROFILE_KEYS = ("track_width_mm", "clearance_mm", "via_diameter_mm", "via_drill_mm")
DEFAULT_PROFILE = {"track_width_mm": 0.2, "clearance_mm": 0.2, "via_diameter_mm": 0.6, "via_drill_mm": 0.4}


def profile_dims(track_width_mm=None, clearance_mm=None, via_diameter_mm=None, via_drill_mm=None) -> dict:
    """Profile dict with non-positive / missing values replaced by ``DEFAULT_PROFILE``."""
    raw = dict(track_width_mm=track_width_mm, clearance_mm=clearance_mm,
               via_diameter_mm=via_diameter_mm, via_drill_mm=via_drill_mm)
    out = {}
    for k in PROFILE_KEYS:
        v = raw[k]
        v = float(v) if v is not None else -1.0
        out[k] = v if v > 0 else DEFAULT_PROFILE[k]
    return out


@dataclass
class RatsEdge:
    """One missing connection of a net (ratsnest line between two of its copper groups)."""
    net_code: int
    x1_mm: float
    y1_mm: float
    x2_mm: float
    y2_mm: float


@dataclass
class SessionState:
    """The engine's interactive routing session."""
    is_routing: bool = False
    is_dragging: bool = False
    is_placing_via: bool = False
    layer: str | None = None                  # layer of the open route, None when idle
    head: tuple[float, float] | None = None   # where the open route currently ends


@dataclass
class Violation:
    """One DRC marker, normalised. ``unconnected`` marks a missing connection (the ratsnest),
    which is reported apart from rule violations. ``native`` keeps the tool's own codes."""
    kind: str
    message: str = ""
    x_mm: float = 0.0
    y_mm: float = 0.0
    layer: str | None = None
    net_names: list[str] = field(default_factory=list)
    severity: str = SEVERITY_ERROR
    unconnected: bool = False
    native: dict = field(default_factory=dict)


@dataclass
class NetRequest:
    """One net of an autoroute request. ``fence``: ``[x1, y1, x2, y2]`` the route must stay in;
    ``layers``: the copper layers it may use. None means unrestricted."""
    net_code: int
    fence: list[float] | None = None
    layers: list[str] | None = None


@dataclass
class AutorouteRequest:
    """A net-level routing job for an engine with its own autorouter (capability ``autoroute``).
    Nets are routed in the given order; the nets of one request may be ripped up and re-routed
    among themselves, ``protected`` nets must come back unchanged."""
    nets: list[NetRequest]
    protected: list[int] = field(default_factory=list)
    passes: int = 25
    clean_passes: int = 2
    timeout_s: float = 600.0


@dataclass
class NetResult:
    net_code: int
    status: str                    # routed | partial | failed
    groups_before: int
    groups_after: int
    tracks_added: int = 0
    vias_added: int = 0


@dataclass
class AutorouteResult:
    ok: bool
    nets: list[NetResult] = field(default_factory=list)
    wall_s: float = 0.0
    reason: str = ""
    log_path: str = ""
    rolled_back: bool = False


@dataclass
class CleanupResult:
    ran: bool
    reject_reason: str = ""
    removed: int = 0
    modified: int = 0
    changed: bool = False
