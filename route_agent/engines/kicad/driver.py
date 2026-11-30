"""KiCad driver: KiCad's push-and-shove router (PNS) through PCBWorld's headless engine.

The only module that touches ``pcb_world`` engine objects.

* ``LayerMap`` — KiCad layer names <-> the engine's human ids (1 = F.Cu … N = B.Cu). The raw
  PCB_LAYER_ID enum (0 / 2 / 4 …) is a third domain and is only translated here.
* ``LazyEngine`` — constructs ``KiCadEngine`` on first use so contract tests, schema tooling and
  prompt building never load the GPL shared library.
* ``KiCadDriver`` — the :class:`EngineDriver` implementation.

Routing primitives reuse ``pcb_world.core.action`` verbatim: PCBWorld's contract is that
``make_line`` / ``make_via`` commit the segment and *end* the session (force_finish), which is
exactly the hop contract of ``core/driver.py``.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from pcb_world.core import action as _act
from pcb_world.engine.drc import DRC_SEVERITY_ERROR
from pcb_world.engine.layer_mapping import LayerMapping

from route_agent.core.driver import REQUIRED_CAPABILITIES, EngineDriver
from route_agent.core.types import (
    SEVERITY_ERROR,
    SEVERITY_WARNING,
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
    profile_dims,
)


# --------------------------------------------------------------------------- layers
class LayerMap:
    """KiCad copper-layer *names* on top of PCBWorld's ``LayerMapping``.

    ``LayerMapping`` (``pcb_world.engine.layer_mapping``; every KiCadEngine exposes its own as
    ``engine.layer_map``) owns the board PCB_LAYER_ID <-> human id (1 = top .. N = bottom)
    mapping. This class only adds the names (F.Cu, In1.Cu .., B.Cu), so the KiCad enum encoding
    lives in exactly one place.
    """

    def __init__(self, copper_layer_count: int, mapping: Any | None = None) -> None:
        n = int(copper_layer_count)
        if n < 2:
            raise ValueError("copper_layer_count must be >= 2")
        self.mapping = mapping if mapping is not None else LayerMapping(n)
        if int(self.mapping.max_layer) != n:
            raise ValueError(f"layer mapping has {self.mapping.max_layer} layers, board reports {n}")
        self.names = ["F.Cu"] + [f"In{i}.Cu" for i in range(1, n - 1)] + ["B.Cu"]
        self._board_to_name = {int(bl): self.names[self.mapping.board_to_human(bl) - 1]
                               for bl in self.mapping.board_layer_order}

    def human(self, name: str) -> int:
        try:
            return self.names.index(name) + 1
        except ValueError:
            raise KeyError(f"unknown copper layer {name!r}; have {self.names}") from None

    def name(self, human: int) -> str:
        if human < 1 or human > len(self.names):
            raise KeyError(f"human layer {human} out of range 1..{len(self.names)}")
        return self.names[human - 1]

    def board(self, name: str) -> int:
        """Name -> KiCad PCB_LAYER_ID through PCBWorld's mapping."""
        return int(self.mapping.human_to_board(self.human(name)))

    def name_from_board(self, board_layer: int) -> str | None:
        """KiCad PCB_LAYER_ID -> name; None for a layer that is not copper on this board."""
        return self._board_to_name.get(int(board_layer))

    def pad_layers(self, board_layer: int) -> list[str]:
        """Pad layer field: -2 marks a pad spanning every copper layer (thru-hole)."""
        if board_layer == -2:
            return list(self.names)
        n = self.name_from_board(board_layer)
        return [n] if n else []


# --------------------------------------------------------------------------- engine
def file_sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve_project_path(board_path: str, project_path: str | None = None) -> str:
    """Explicit path, else ``<stem>.kicad_pro``, else the one ``.kicad_pro`` in the folder
    (PCBWorld prepared boards ship ``processed_v9_guide_v3_unrouted.kicad_pcb`` next to
    ``processed_v9_guide_v3.kicad_pro``)."""
    if project_path:
        return str(project_path)
    bp = Path(board_path)
    sib = bp.with_suffix(".kicad_pro")
    if sib.exists():
        return str(sib)
    stem = bp.stem.replace("_unrouted", "")
    cand = bp.parent / f"{stem}.kicad_pro"
    if cand.exists():
        return str(cand)
    pros = sorted(bp.parent.glob("*.kicad_pro"))
    if len(pros) == 1:
        return str(pros[0])
    return ""


class LazyEngine:
    """Holds the board identity; builds the ``KiCadEngine`` on first ``.engine`` access."""

    def __init__(self, board_path: str, project_path: str | None = None, **engine_kwargs) -> None:
        self.board_path = str(board_path)
        self.project_path = resolve_project_path(self.board_path, project_path)
        self.engine_kwargs = engine_kwargs
        self._engine = None

    @property
    def loaded(self) -> bool:
        return self._engine is not None

    @property
    def engine(self):
        if self._engine is None:
            from pcb_world.engine.kicad_engine import KiCadEngine
            self._engine = KiCadEngine(self.board_path, project_path=self.project_path or None,
                                       **self.engine_kwargs)
        return self._engine

    def close(self) -> None:
        if self._engine is not None:
            self._engine.close()
            self._engine = None


def _is_unconnected(error_code: int, error_type: str) -> bool:
    """DRCE_UNCONNECTED_ITEMS (KiCad code 1) or its message / PCBWorld 'unconnected' keyword."""
    et = str(error_type).lower()
    return int(error_code) == 1 or "unconnected" in et or "missing connection" in et


# --------------------------------------------------------------------------- driver
class KiCadDriver(EngineDriver):
    """:class:`EngineDriver` over a (lazy) ``KiCadEngine`` or a test double with its surface."""

    engine_name = "kicad"
    # everything PNS offers; KiCad has no net-level autorouter of its own
    CAPABILITIES = REQUIRED_CAPABILITIES | {"route_via", "finish", "shove", "undo_last", "flip_posture",
                                            "set_corner_mode", "lock_net", "cleanup", "delete_segment"}

    def __init__(self, engine: Any, layer_map: LayerMap | None = None, *, board_path: str = "",
                 project_path: str = "") -> None:
        self._eng = engine                      # LazyEngine, KiCadEngine or a test double
        self._lm = layer_map
        self._board_path = board_path or getattr(engine, "board_path", "")
        self._project_path = project_path or getattr(engine, "project_path", "")
        self._net: int | None = None            # the selected net (route_via reads its vias back)

    # -- plumbing ------------------------------------------------------------
    @property
    def e(self):
        return self._eng.engine if isinstance(self._eng, LazyEngine) else self._eng

    @property
    def lm(self) -> LayerMap:
        if self._lm is None:
            e = self.e
            self._lm = LayerMap(e.get_copper_layer_count(), mapping=getattr(e, "layer_map", None))
        return self._lm

    def info(self) -> EngineInfo:
        from route_agent.engines.kicad.paths import engine_version
        return EngineInfo(engine=self.engine_name, version=engine_version(),
                          board_path=str(self._board_path), project_path=str(self._project_path),
                          rules_source="kicad_pro" if self.e.was_project_loaded_from_file() else "engine_default")

    def capabilities(self) -> frozenset[str]:
        return self.CAPABILITIES

    def close(self) -> None:
        if hasattr(self._eng, "close"):
            self._eng.close()

    # -- board model ---------------------------------------------------------
    def layer_names(self) -> list[str]:
        return list(self.lm.names)

    def board_bbox(self) -> list[float]:
        bb = self.e.get_board_bbox()
        return [bb.x_mm, bb.y_mm, bb.x_mm + bb.width_mm, bb.y_mm + bb.height_mm]

    def board_outline(self) -> list[list[float]]:
        return [[s.x1_mm, s.y1_mm, s.x2_mm, s.y2_mm] for s in self.e.get_board_outline()]

    def nets(self) -> dict[int, str]:
        return {int(k): str(v) for k, v in self.e.get_net_names().items()}

    def routable_nets(self) -> set[int]:
        return {int(n) for n in self.e.get_routable_nets()}

    def pads(self) -> list[PadRec]:
        lm = self.lm
        return [PadRec(id=f"{p.footprint_ref}:{p.pad_name}", footprint_ref=p.footprint_ref, pad_name=p.pad_name,
                       x_mm=p.x_mm, y_mm=p.y_mm, width_mm=p.width_mm, height_mm=p.height_mm,
                       layers=lm.pad_layers(p.layer), net_code=p.net_code, net_name=p.net_name,
                       pad_type=p.pad_type, shape=p.shape) for p in self.e.get_pads()]

    def tracks(self) -> list[TrackRec]:
        lm = self.lm
        return [TrackRec(t.x1_mm, t.y1_mm, t.x2_mm, t.y2_mm, t.width_mm, lm.name_from_board(t.layer) or "?",
                         t.net_code, getattr(t, "uuid", "")) for t in self.e.get_tracks()]

    def vias(self) -> list[ViaRec]:
        lm = self.lm
        return [ViaRec(v.x_mm, v.y_mm, v.diameter_mm, v.drill_mm,
                       [lm.name_from_board(v.top_layer) or lm.names[0], lm.name_from_board(v.bottom_layer) or lm.names[-1]],
                       v.net_code, getattr(v, "uuid", "")) for v in self.e.get_vias()]

    def keepouts(self) -> list[ZoneRec]:
        lm = self.lm
        return [ZoneRec(z.name, lm.name_from_board(z.layer) or "?", [list(pt) for pt in z.pts],
                        z.keepout_tracks, z.keepout_vias) for z in self.e.get_keepouts()]

    def footprints(self) -> list[FootprintRec]:
        out = []
        for f in self.e.get_footprints():
            cb = None
            pts = [pt for contour in (f.courtyard or []) for pt in contour]
            if pts:
                xs, ys = [p[0] for p in pts], [p[1] for p in pts]
                cb = [min(xs), min(ys), max(xs), max(ys)]
            out.append(FootprintRec(f.ref, f.value, f.x_mm, f.y_mm, f.orientation_deg,
                                    self.lm.name_from_board(f.layer) or self.lm.names[0], cb))
        return out

    @staticmethod
    def _nc_dims(nc) -> dict:
        return profile_dims(nc.track_width_mm, nc.clearance_mm, nc.via_diameter_mm, nc.via_drill_mm)

    def design_rules(self) -> DesignRules:
        r = self.e.get_design_rules()
        return DesignRules(min_track_width_mm=r.min_track_width_mm, min_clearance_mm=r.min_clearance_mm,
                           min_via_diameter_mm=r.min_via_diameter_mm, copper_edge_clearance_mm=r.copper_edge_clearance_mm,
                           profiles={nc.name: self._nc_dims(nc) for nc in [r.default_netclass, *r.netclasses]},
                           checker_coverage=["kicad_drc:clearance", "kicad_drc:track_width", "kicad_drc:via",
                                             "kicad_drc:unconnected", "connectivity:pad_groups"])

    def net_profile(self, net_code: int) -> tuple[str, dict]:
        nc = self.e.get_netclass_for_net(net_code)
        return nc.name, self._nc_dims(nc)

    # -- connectivity --------------------------------------------------------
    def refresh_connectivity(self) -> None:
        self.e.build_connectivity()

    def ratsnest(self) -> list[RatsEdge]:
        return [RatsEdge(int(r.net_code), r.x1_mm, r.y1_mm, r.x2_mm, r.y2_mm) for r in self.e.get_ratsnest()]

    def pad_groups(self) -> dict[int, int]:
        return {int(k): int(v) for k, v in self.e.get_pad_groups().items()}

    def connected_points(self, x: float, y: float, layer: str) -> list[tuple[float, float, str]]:
        return [(px, py, self.lm.name(int(pl))) for px, py, pl in
                self.e.get_connected_points(x, y, self.lm.human(layer))]

    def set_work_set(self, net_codes: list[int]) -> None:
        if hasattr(self.e, "set_target_nets"):
            self.e.set_target_nets(list(net_codes))

    # -- session -------------------------------------------------------------
    def session_state(self) -> SessionState:
        s = self.e.get_routing_session_state()
        head = list(s.route_head)
        lay = int(s.current_layer)
        return SessionState(is_routing=bool(s.is_routing), is_dragging=bool(s.is_dragging),
                            is_placing_via=bool(s.is_placing_via),
                            layer=self.lm.name(lay) if lay >= 1 else None,
                            head=(float(head[0]), float(head[1])) if s.is_routing else None)

    def is_routing(self) -> bool:
        return bool(self.e.is_routing())

    def select_net(self, net_code: int) -> dict:
        ok, info = _act.net_select(self.e, int(net_code))
        if ok:
            self._net = int(net_code)
        return {"ok": ok, **info}

    def deselect_net(self, net_code: int) -> dict:
        ok, info = _act.net_end(self.e, int(net_code))
        self._net = None
        return {"ok": ok, **info}

    def start_route(self, x: float, y: float, layer: str) -> dict:
        ok, info = _act.start_route(self.e, float(x), float(y), self.lm.human(layer))
        return {"ok": ok, **info}

    def route_to(self, x: float, y: float, mode: int) -> dict:
        """make_line: commit a walkaround/shove segment to (x, y) on the current layer; the
        session ends on success (force_finish) and is cancelled on failure."""
        e = self.e
        ok, info = _act.make_line(e, float(x), float(y), int(mode))
        if not ok and e.is_routing():
            e.cancel_route()
        # make_line fails for exactly two reasons: the pre-check rejected the target (reported in
        # ``rejected``) or PNS could not reach it and committed nothing (``stuck``)
        return {"ok": ok, "native_reason": info.get("rejected") or ("" if ok else "stuck"), **info}

    def route_via(self, x: float, y: float, mode: int) -> dict:
        """make_via: segment to (x, y) + via there, all-or-nothing; the session ends."""
        e = self.e
        ok, info = _act.make_via(e, float(x), float(y), int(mode))
        if not ok and e.is_routing():
            e.cancel_route()
        reason = info.get("rejected") or ("" if ok else
                                         ("via_not_placed" if info.get("routed") and not info.get("via_placed") else "stuck"))
        out = {"ok": ok, "native_reason": reason, **info}
        if ok:
            # PNS commits an arrival within the via radius: report where the via really landed
            mine = [v for v in e.get_vias() if self._net is None or int(v.net_code) == self._net]
            if mine:
                v = min(mine, key=lambda v: (v.x_mm - float(x)) ** 2 + (v.y_mm - float(y)) ** 2)
                out["via_xy"] = [float(v.x_mm), float(v.y_mm)]
        return out

    def finish(self, mode: int, max_attempts: int = 5) -> dict:
        ok, info = _act.finish(self.e, int(mode), int(max_attempts))
        return {"ok": ok, **info}

    def cancel_route(self) -> None:
        if self.e.is_routing():
            self.e.cancel_route()

    def undo_last_segment(self) -> bool:
        return bool(self.e.undo_last_segment())

    def flip_posture(self) -> None:
        self.e.flip_posture()

    # -- configure -----------------------------------------------------------
    def set_track_width(self, width_mm: float) -> None:
        self.e.set_track_width(float(width_mm))

    def set_via_size(self, diameter_mm: float, drill_mm: float) -> None:
        self.e.set_via_diameter(float(diameter_mm))
        self.e.set_via_drill(float(drill_mm))

    def set_corner_mode(self, mode: int) -> None:
        self.e.set_corner_mode(int(mode))

    # -- edit ----------------------------------------------------------------
    def delete_net_routing(self, net_codes: list[int]) -> int:
        return int(self.e.delete_routing_of_nets([int(c) for c in net_codes]))

    def delete_segment(self, track: TrackRec) -> bool:
        return bool(self.e.delete_track_near(float(track.x1_mm), float(track.y1_mm), float(track.x2_mm), float(track.y2_mm),
                                             self.lm.human(track.layer), int(track.net_code)))

    def lock_net(self, net_code: int, locked: bool = True) -> int:
        return int(self.e.lock_net(int(net_code), bool(locked)))

    def cleanup(self, *, net_codes: list[int] | None, dry_run: bool, finalize: bool) -> CleanupResult:
        r = self.e.cleanup_tracks(dry_run=dry_run, merge_segments=True, clean_vias=finalize, tracks_in_pads=finalize,
                                  dangling_tracks=finalize, dangling_vias=finalize, net_codes=net_codes)
        return CleanupResult(ran=bool(r.ran), reject_reason=r.reject_reason, removed=len(r.removed),
                             modified=len(r.modified), changed=bool(getattr(r, "changed", False)))

    # -- transactions --------------------------------------------------------
    def checkpoint(self) -> int:
        return int(self.e.checkpoint())

    def restore(self, handle: int) -> bool:
        return bool(self.e.restore(int(handle)))

    def release_checkpoint(self, handle: int) -> None:
        self.e.release_checkpoint(int(handle))

    # -- verify / persist ----------------------------------------------------
    def run_drc(self, target_net_names: list[str] | None = None) -> list[Violation]:
        """Scoped DRC: only violations touching a target net are returned (the C++ cache stays
        complete). KiCad RPT_SEVERITY_ERROR = 0x20 (warnings 0x10)."""
        e = self.e
        helper = getattr(e, "drc_helper", None)
        if helper is not None:
            helper.set_target_net_names(target_net_names)
        viol = e.run_drc()
        if helper is not None:
            viol = helper.get_violations()
        out = []
        for v in viol:
            out.append(Violation(
                kind=str(v.error_type), message=str(v.message), x_mm=v.x_mm, y_mm=v.y_mm,
                layer=self.lm.name_from_board(int(v.layer)) if int(v.layer) >= 0 else None,
                net_names=list(v.net_names),
                severity=SEVERITY_ERROR if int(v.severity) == DRC_SEVERITY_ERROR else SEVERITY_WARNING,
                unconnected=_is_unconnected(v.error_code, v.error_type),
                native={"error_code": int(v.error_code), "severity_code": int(v.severity)}))
        return out

    def save(self, output_path: str) -> dict:
        self.e.save(str(output_path))
        pro = os.path.splitext(str(output_path))[0] + ".kicad_pro"
        return {"board": str(output_path), "project": pro if os.path.exists(pro) else ""}
