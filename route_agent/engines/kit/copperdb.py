"""``CopperDbDriver``: a complete :class:`EngineDriver` for tools that only place raw copper.

Many layout tools expose their database (read pins, add a trace, add a via, delete, run DRC) but
not an interactive router. This base class supplies everything else, so such an engine is a
subclass with six primitives:

    _load()        -> BoardModel          read the board once
    _add_track()   -> AddResult           place one straight segment
    _add_via()     -> AddResult           place one via
    _delete()                             remove placed items by engine handle
    _drc()         -> list[Violation] | None   the tool's DRC (None: use the geometric check)
    _save()        -> dict                write the board

What the kit provides on top:

* a mirror of the board (``BoardModel``) kept in step with every edit;
* connectivity from geometry (pads, track ends, vias on shared layers), ratsnest, pad groups;
* the hop contract of ``core/driver.py``: ``route_to`` tries the octilinear paths from the head to
  the target (45-degree doglegs, then L shapes), keeps the first that clears every foreign pad,
  track and via by the net's clearance, places it, and takes it back if the tool's own DRC
  objects; ``route_via`` adds a through via; ``finish`` aims at the nearest unconnected pad;
* checkpoints as copper snapshots, restored by deleting / re-adding the difference.

It never moves foreign copper, so there is no ``shove``; the executor's own search (waypoints,
backtracking, same-layer maze, Global replans) does the detouring.
"""
from __future__ import annotations

import math
from abc import abstractmethod
from dataclasses import dataclass, field, replace
from itertools import pairwise

from route_agent.core.driver import REQUIRED_CAPABILITIES, EngineDriver
from route_agent.core.types import (
    DEFAULT_PROFILE,
    MODE_WALKAROUND,
    AutorouteRequest,
    AutorouteResult,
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
from route_agent.engines.kit.geometry import octilinear_paths, pad_rect, pt_rect_dist, pt_seg_dist, seg_rect_dist, seg_seg_dist

TOL = 1e-3            # mm: two points closer than this are the same point


@dataclass
class BoardModel:
    """The board as the kit sees it, in the canonical frame (mm, y down, layer names)."""
    layer_names: list[str]
    bbox: list[float]
    nets: dict[int, str]                                  # net_code -> name
    pads: list[PadRec]
    tracks: list[TrackRec] = field(default_factory=list)  # ``uuid`` = the engine's handle of the item
    vias: list[ViaRec] = field(default_factory=list)      # ``uuid`` = the engine's handle of the item
    outline: list[list[float]] = field(default_factory=list)
    rules: DesignRules = field(default_factory=DesignRules)
    net_profiles: dict[int, str] = field(default_factory=dict)   # net_code -> profile name (default: first)
    keepouts: list[ZoneRec] = field(default_factory=list)
    footprints: list[FootprintRec] = field(default_factory=list)


@dataclass
class AddResult:
    handle: str               # the engine's id of the new item (anything ``_delete`` accepts)
    drc: bool = False         # True: the tool reported a violation caused by this item


class CopperDbDriver(EngineDriver):
    CAPABILITIES = REQUIRED_CAPABILITIES | {"route_via", "finish", "flip_posture", "lock_net", "delete_segment"}

    def __init__(self) -> None:
        self._model: BoardModel | None = None
        self._handles: dict[str, str] = {}        # stable item id -> current engine handle
        self._next_id = 1
        self._rev = 0                             # bumped on every copper change (connectivity cache key)
        self._conn_cache: dict[int, tuple[int, list]] = {}
        self._net: int | None = None
        self._routing = False
        self._head: tuple[float, float] = (0.0, 0.0)
        self._layer: str | None = None
        self._flipped = False
        self._width: float | None = None
        self._via: tuple[float, float] | None = None
        self._ckpts: dict[int, tuple[list, list]] = {}
        self._next_ckpt = 1
        self._locked: set[int] = set()
        self._closed = False
        self._fence: list[float] | None = None    # kit_autoroute: where the current net may go
        self._allowed: list[str] | None = None    # kit_autoroute: layers the current net may use

    # ------------------------------------------------------------------ primitives (engine side)
    @abstractmethod
    def _load(self) -> BoardModel: ...

    @abstractmethod
    def _add_track(self, net_code: int, layer: str, x1: float, y1: float, x2: float, y2: float, width_mm: float) -> AddResult: ...

    @abstractmethod
    def _add_via(self, net_code: int, x: float, y: float, diameter_mm: float, drill_mm: float, layers: list[str]) -> AddResult: ...

    @abstractmethod
    def _delete(self, handles: list[str]) -> None: ...

    def _drc(self) -> list[Violation] | None:
        """The tool's own DRC over the whole board, or None to use the kit's clearance check."""
        return None

    @abstractmethod
    def _save(self, output_path: str) -> dict: ...

    @abstractmethod
    def _info(self) -> EngineInfo: ...

    def _close(self) -> None:
        """Release engine resources."""

    def _snap(self, x: float, y: float) -> tuple[float, float]:
        """Where the engine will really store a point (its grid / accuracy). Copper is placed and
        mirrored at snapped coordinates, so what the kit remembers equals what the tool holds."""
        return float(x), float(y)

    # ------------------------------------------------------------------ model
    @property
    def model(self) -> BoardModel:
        if self._model is None:
            m = self._load()
            m.tracks = [self._adopt(t) for t in m.tracks]
            m.vias = [self._adopt(v) for v in m.vias]
            self._model = m
        return self._model

    def _adopt(self, item):
        """Give an item a stable id; remember the engine handle it currently has."""
        sid = f"i{self._next_id}"
        self._next_id += 1
        self._handles[sid] = str(item.uuid)
        return replace(item, uuid=sid)

    def _changed(self) -> None:
        self._rev += 1

    @staticmethod
    def _geometry_key(item) -> tuple:
        if isinstance(item, TrackRec):
            a, b = (round(item.x1_mm, 3), round(item.y1_mm, 3)), (round(item.x2_mm, 3), round(item.y2_mm, 3))
            return ("t", item.net_code, item.layer, min(a, b), max(a, b))
        return ("v", item.net_code, round(item.x_mm, 3), round(item.y_mm, 3))

    def reload(self) -> None:
        """Re-read the copper from the engine after something outside the kit changed it (an
        autorouter run that re-imports the design). Copper that is still where it was keeps its
        stable id, so checkpoints taken before stay valid; engine handles are all taken afresh."""
        old = self.model
        ids: dict[tuple, list[str]] = {}
        for it in old.tracks + old.vias:
            ids.setdefault(self._geometry_key(it), []).append(it.uuid)
        new = self._load()
        handles: dict[str, str] = {}

        def keep(item):
            known = ids.get(self._geometry_key(item))
            if known:
                sid = known.pop()
            else:
                sid = f"i{self._next_id}"
                self._next_id += 1
            handles[sid] = str(item.uuid)
            return replace(item, uuid=sid)
        old.tracks = [keep(t) for t in new.tracks]
        old.vias = [keep(v) for v in new.vias]
        self._handles = handles
        self._routing = False
        self._changed()

    def info(self) -> EngineInfo:
        return self._info()

    def capabilities(self) -> frozenset[str]:
        return frozenset(self.CAPABILITIES)

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._close()

    def layer_names(self) -> list[str]:
        return list(self.model.layer_names)

    def board_bbox(self) -> list[float]:
        return list(self.model.bbox)

    def board_outline(self) -> list[list[float]]:
        if self.model.outline:
            return [list(s) for s in self.model.outline]
        x1, y1, x2, y2 = self.model.bbox
        return [[x1, y1, x2, y1], [x2, y1, x2, y2], [x2, y2, x1, y2], [x1, y2, x1, y1]]

    def nets(self) -> dict[int, str]:
        return dict(self.model.nets)

    def routable_nets(self) -> set[int]:
        count: dict[int, int] = {}
        for p in self.model.pads:
            if p.pad_type != "np_thru_hole":
                count[p.net_code] = count.get(p.net_code, 0) + 1
        return {n for n, k in count.items() if k >= 2 and n > 0}

    def pads(self) -> list[PadRec]:
        return list(self.model.pads)

    def tracks(self) -> list[TrackRec]:
        return list(self.model.tracks)

    def vias(self) -> list[ViaRec]:
        return list(self.model.vias)

    def keepouts(self) -> list[ZoneRec]:
        return list(self.model.keepouts)

    def footprints(self) -> list[FootprintRec]:
        return list(self.model.footprints)

    def design_rules(self) -> DesignRules:
        r = self.model.rules
        if not r.profiles:
            r.profiles = {"Default": dict(DEFAULT_PROFILE)}
        return r

    def net_profile(self, net_code: int) -> tuple[str, dict]:
        profiles = self.design_rules().profiles
        name = self.model.net_profiles.get(int(net_code))
        if name not in profiles:
            name = next(iter(profiles))
        return name, dict(profiles[name])

    # ------------------------------------------------------------------ connectivity
    def _items(self, net_code: int) -> list[dict]:
        """Copper of one net as nodes: ``{kind, pts, layers, ref}``."""
        m = self.model
        span = self._span
        out = []
        for p in m.pads:
            if p.net_code == net_code and p.pad_type != "np_thru_hole":
                out.append({"kind": "pad", "pts": [(p.x_mm, p.y_mm)], "layers": set(p.layers), "ref": p})
        for t in m.tracks:
            if t.net_code == net_code:
                out.append({"kind": "track", "pts": [(t.x1_mm, t.y1_mm), (t.x2_mm, t.y2_mm)], "layers": {t.layer}, "ref": t})
        for v in m.vias:
            if v.net_code == net_code:
                out.append({"kind": "via", "pts": [(v.x_mm, v.y_mm)], "layers": set(span(v)), "ref": v})
        return out

    def _span(self, via: ViaRec) -> list[str]:
        names = self.model.layer_names
        try:
            a, b = sorted((names.index(via.layers[0]), names.index(via.layers[-1])))
        except ValueError:
            return list(names)
        return names[a:b + 1]

    @staticmethod
    def _touch(a: dict, b: dict) -> bool:
        if not (a["layers"] & b["layers"]):
            return False
        ka, kb = a["kind"], b["kind"]
        if ka == "track" and kb == "track":
            (p1, p2), (q1, q2) = a["pts"], b["pts"]
            return any(pt_seg_dist(p, q1, q2) <= TOL for p in (p1, p2)) or any(pt_seg_dist(q, p1, p2) <= TOL for q in (q1, q2))
        if ka == "track" or kb == "track":
            # a track is joined to a pad / via it ends on OR passes over (same net, shared layer)
            trk, other = (a, b) if ka == "track" else (b, a)
            p1, p2 = trk["pts"]
            if other["kind"] == "pad":
                return seg_rect_dist(p1, p2, pad_rect(other["ref"], TOL)) == 0.0
            return pt_seg_dist(other["pts"][0], p1, p2) <= float(other["ref"].diameter_mm) / 2 + TOL
        # pad / via pairs: one centre inside the other's body
        pa, pb = a["pts"][0], b["pts"][0]
        for x, y in ((a, pb), (b, pa)):
            if x["kind"] == "pad" and pt_rect_dist(y, pad_rect(x["ref"], TOL)) == 0.0:
                return True
        return math.hypot(pa[0] - pb[0], pa[1] - pb[1]) <= TOL if ka == kb == "via" else False

    def _groups(self, net_code: int) -> list[list[dict]]:
        """Connected copper groups of one net (cached per copper revision)."""
        hit = self._conn_cache.get(net_code)
        if hit and hit[0] == self._rev:
            return hit[1]
        items = self._items(net_code)
        parent = list(range(len(items)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i
        for i in range(len(items)):
            for j in range(i + 1, len(items)):
                if find(i) != find(j) and self._touch(items[i], items[j]):
                    parent[find(j)] = find(i)
        groups: dict[int, list[dict]] = {}
        for i, it in enumerate(items):
            groups.setdefault(find(i), []).append(it)
        out = list(groups.values())
        self._conn_cache[net_code] = (self._rev, out)
        return out

    def _pad_groups_of(self, net_code: int) -> list[list[dict]]:
        return [g for g in self._groups(net_code) if any(it["kind"] == "pad" for it in g)]

    def pad_groups(self) -> dict[int, int]:
        return {n: len(self._pad_groups_of(n)) for n in sorted({p.net_code for p in self.model.pads})}

    def ratsnest(self) -> list[RatsEdge]:
        edges = []
        for net in sorted(self.routable_nets()):
            groups = [[it["pts"][0] for it in g if it["kind"] == "pad"] for g in self._pad_groups_of(net)]
            done, rest = groups[:1], groups[1:]
            while rest:                                    # Prim over groups, nearest pad pair first
                best = None
                for k, g in enumerate(rest):
                    for q in g:
                        for dg in done:
                            for p in dg:
                                d = (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2
                                if best is None or d < best[0]:
                                    best = (d, k, p, q)
                _d, k, p, q = best
                edges.append(RatsEdge(net, p[0], p[1], q[0], q[1]))
                done.append(rest.pop(k))
        return edges

    def _group_at(self, x: float, y: float, layer: str, net_code: int | None = None) -> tuple[int, list[dict]] | None:
        """(net, group) of the copper at a point on a layer: a pad containing it, a via or a track end."""
        nets = [net_code] if net_code is not None else sorted({p.net_code for p in self.model.pads} |
                                                              {t.net_code for t in self.model.tracks})
        for net in nets:
            for g in self._groups(net):
                for it in g:
                    if layer not in it["layers"]:
                        continue
                    if it["kind"] == "pad":
                        hit = pt_rect_dist((x, y), pad_rect(it["ref"], TOL)) == 0.0
                    else:
                        hit = any(math.hypot(x - p[0], y - p[1]) <= TOL for p in it["pts"])
                    if hit:
                        return net, g
        return None

    def connected_points(self, x: float, y: float, layer: str) -> list[tuple[float, float, str]]:
        found = self._group_at(x, y, layer)
        if found is None:
            return []
        names = self.model.layer_names
        out = []
        for it in found[1]:
            for p in it["pts"]:
                out.extend((p[0], p[1], ly) for ly in names if ly in it["layers"])
        return out

    # ------------------------------------------------------------------ clearance
    def _dims(self) -> dict:
        _name, d = self.net_profile(self._net if self._net is not None else -1)
        if self._width is not None:
            d["track_width_mm"] = self._width
        if self._via is not None:
            d["via_diameter_mm"], d["via_drill_mm"] = self._via
        return d

    def _inside_board(self, p, margin: float) -> bool:
        x1, y1, x2, y2 = self.model.bbox
        return x1 + margin - TOL <= p[0] <= x2 - margin + TOL and y1 + margin - TOL <= p[1] <= y2 - margin + TOL

    def _segment_clear(self, net: int, layer: str, a, b, half_w: float, clr: float) -> bool:
        """No foreign pad, track or via on ``layer`` closer than the clearance to segment a-b."""
        m = self.model
        edge = max(0.0, m.rules.copper_edge_clearance_mm) + half_w
        if not (self._inside_board(a, edge) and self._inside_board(b, edge)):
            return False
        if self._allowed is not None and layer not in self._allowed:
            return False
        if self._fence is not None:
            fx1, fy1, fx2, fy2 = self._fence
            if not all(fx1 - TOL <= p[0] <= fx2 + TOL and fy1 - TOL <= p[1] <= fy2 + TOL for p in (a, b)):
                return False
        for p in m.pads:
            if p.net_code != net and (layer in p.layers or p.pad_type == "np_thru_hole") and \
                    seg_rect_dist(a, b, pad_rect(p)) < half_w + clr - TOL:
                return False
        for t in m.tracks:
            if t.net_code != net and t.layer == layer and \
                    seg_seg_dist(a, b, (t.x1_mm, t.y1_mm), (t.x2_mm, t.y2_mm)) < half_w + t.width_mm / 2 + clr - TOL:
                return False
        for v in m.vias:
            if v.net_code != net and layer in self._span(v) and \
                    pt_seg_dist((v.x_mm, v.y_mm), a, b) < half_w + v.diameter_mm / 2 + clr - TOL:
                return False
        for z in m.keepouts:
            if z.keepout_tracks and z.layer == layer and z.pts:
                xs, ys = [q[0] for q in z.pts], [q[1] for q in z.pts]
                if seg_rect_dist(a, b, [min(xs), min(ys), max(xs), max(ys)]) == 0.0:
                    return False
        return True

    def _via_reason(self, net: int, p, radius: float, clr: float) -> str:
        """'' when a through via fits at ``p``, else why not."""
        m = self.model
        for pad in m.pads:
            if pad.net_code == net:
                if len(pad.layers) >= len(m.layer_names) and pt_rect_dist(p, pad_rect(pad)) == 0.0:
                    return "via_on_thru_pad"
            elif pt_rect_dist(p, pad_rect(pad)) < radius + clr - TOL:
                return "via_not_placed"
        for t in m.tracks:
            if t.net_code != net and pt_seg_dist(p, (t.x1_mm, t.y1_mm), (t.x2_mm, t.y2_mm)) < radius + t.width_mm / 2 + clr - TOL:
                return "via_not_placed"
        for v in m.vias:
            if v.net_code != net and math.hypot(v.x_mm - p[0], v.y_mm - p[1]) < radius + v.diameter_mm / 2 + clr - TOL:
                return "via_not_placed"
        if not self._inside_board(p, radius + max(0.0, m.rules.copper_edge_clearance_mm)):
            return "via_not_placed"
        return ""

    # ------------------------------------------------------------------ placing copper
    def _place_track(self, net: int, layer: str, a, b, width: float) -> tuple[TrackRec | None, bool]:
        a, b = self._snap(*a), self._snap(*b)
        res = self._add_track(net, layer, a[0], a[1], b[0], b[1], width)
        rec = self._adopt(TrackRec(a[0], a[1], b[0], b[1], width, layer, net, res.handle))
        self.model.tracks.append(rec)
        self._changed()
        return rec, bool(res.drc)

    def _remove(self, items: list) -> int:
        ids = {it.uuid for it in items}
        if not ids:
            return 0
        self._delete([self._handles[i] for i in ids if i in self._handles])   # raises: nothing forgotten
        for i in ids:
            self._handles.pop(i, None)
        m = self.model
        m.tracks = [t for t in m.tracks if t.uuid not in ids]
        m.vias = [v for v in m.vias if v.uuid not in ids]
        self._changed()
        return len(ids)

    def _commit_path(self, target, with_via: bool) -> dict:
        """Place the first clear octilinear path from the head to ``target`` (plus a via)."""
        net, layer = self._net, self._layer
        d = self._dims()
        half_w, clr = d["track_width_mm"] / 2, d["clearance_mm"]
        if with_via:
            why = self._via_reason(net, target, d["via_diameter_mm"] / 2, clr)
            if why:
                return {"ok": False, "native_reason": why}
        tried = 0
        # both ends on the engine's grid, so two points that line up still line up once stored
        head, target = self._snap(*self._head), self._snap(float(target[0]), float(target[1]))
        paths = octilinear_paths(head, target, self._flipped)
        if len(paths[0]) < 2 and not with_via:
            return {"ok": False, "native_reason": "zero_length"}      # the head is already there: nothing to commit
        for path in paths:
            segs = list(pairwise(path))
            if not all(self._segment_clear(net, layer, a, b, half_w, clr) for a, b in segs):
                continue
            tried += 1
            placed, bad = [], False
            try:
                for a, b in segs:
                    rec, drc = self._place_track(net, layer, a, b, d["track_width_mm"])
                    placed.append(rec)
                    if drc:
                        bad = True
                        break
                if not bad and with_via:
                    names = self.model.layer_names
                    res = self._add_via(net, target[0], target[1], d["via_diameter_mm"], d["via_drill_mm"], [names[0], names[-1]])
                    via = self._adopt(ViaRec(target[0], target[1], d["via_diameter_mm"], d["via_drill_mm"],
                                             [names[0], names[-1]], net, res.handle))
                    self.model.vias.append(via)
                    self._changed()
                    placed.append(via)
                    bad = bool(res.drc)
            except Exception:
                # the engine failed mid-hop: a commit is all or nothing, take back what is placed
                try:
                    self._remove(placed)
                finally:
                    self._routing = False
                raise
            if not bad:
                out = {"ok": True, "native_reason": "", "segments": len(segs)}
                if with_via:
                    out.update(via_placed=True, via_xy=[float(target[0]), float(target[1])])
                return out
            self._remove(placed)                           # the tool's DRC objected: take it back
        return {"ok": False, "native_reason": "stuck", "paths_tried": tried}

    # ------------------------------------------------------------------ session
    def session_state(self) -> SessionState:
        return SessionState(is_routing=self._routing, layer=self._layer if self._routing else None,
                            head=self._head if self._routing else None)

    def is_routing(self) -> bool:
        return self._routing

    def select_net(self, net_code: int) -> dict:
        net_code = int(net_code)
        if net_code not in self.model.nets or len(self._pad_groups_of(net_code)) < 2:
            return {"ok": False, "net_id": net_code, "error": "net not selectable",
                    "reason": "no ratsnest edges for this net (already routed or invalid)"}
        self._net = net_code
        return {"ok": True, "net_id": net_code}

    def deselect_net(self, net_code: int) -> dict:
        self._net = None
        self._routing = False
        return {"ok": True, "remaining": max(0, len(self._pad_groups_of(int(net_code))) - 1)}

    def start_route(self, x: float, y: float, layer: str) -> dict:
        if self._routing:
            return {"ok": False, "reason": "a route is already open"}
        if self._net is None:
            return {"ok": False, "reason": "no net selected"}
        if self._group_at(x, y, layer, self._net) is None:
            return {"ok": False, "reason": f"no copper of net {self._net} at ({x:.3f}, {y:.3f}) on {layer}"}
        self._routing, self._head, self._layer = True, (float(x), float(y)), layer
        return {"ok": True}

    def route_to(self, x: float, y: float, mode: int) -> dict:
        try:
            return self._commit_path((float(x), float(y)), with_via=False)
        finally:
            self._routing = False                          # a commit always leaves the session idle

    def route_via(self, x: float, y: float, mode: int) -> dict:
        try:
            return self._commit_path((float(x), float(y)), with_via=True)
        finally:
            self._routing = False

    def finish(self, mode: int, max_attempts: int = 5) -> dict:
        """Aim at the nearest pads of the net that the head is not joined to yet."""
        here = self._group_at(self._head[0], self._head[1], self._layer, self._net)
        joined = {id(it["ref"]) for it in (here[1] if here else [])}
        targets = [p for p in self.model.pads if p.net_code == self._net and id(p) not in joined
                   and self._layer in p.layers and p.pad_type != "np_thru_hole"]
        targets.sort(key=lambda p: (p.x_mm - self._head[0]) ** 2 + (p.y_mm - self._head[1]) ** 2)
        out = {"ok": False}
        try:
            for p in targets[:max(1, int(max_attempts))]:
                r = self._commit_path((p.x_mm, p.y_mm), with_via=False)
                if r["ok"]:
                    out = {"ok": True, "target": p.id}
                    break
        finally:
            self._routing = False
        return out

    def cancel_route(self) -> None:
        self._routing = False

    def flip_posture(self) -> None:
        self._flipped = not self._flipped

    def set_track_width(self, width_mm: float) -> None:
        self._width = float(width_mm)

    def set_via_size(self, diameter_mm: float, drill_mm: float) -> None:
        self._via = (float(diameter_mm), float(drill_mm))

    # ------------------------------------------------------------------ edit
    def delete_net_routing(self, net_codes: list[int]) -> int:
        nets = {int(c) for c in net_codes}
        return self._remove([t for t in self.model.tracks if t.net_code in nets] +
                            [v for v in self.model.vias if v.net_code in nets])

    def delete_segment(self, track: TrackRec) -> bool:
        def same(t):
            ends = ((t.x1_mm, t.y1_mm), (t.x2_mm, t.y2_mm))
            want = ((track.x1_mm, track.y1_mm), (track.x2_mm, track.y2_mm))
            near = lambda p, q: math.hypot(p[0] - q[0], p[1] - q[1]) <= 0.1
            return (near(ends[0], want[0]) and near(ends[1], want[1])) or (near(ends[0], want[1]) and near(ends[1], want[0]))
        for t in self.model.tracks:
            if t.net_code == track.net_code and t.layer == track.layer and same(t):
                self._remove([t])
                return True
        return False

    def lock_net(self, net_code: int, locked: bool = True) -> int:
        """Nothing here ever moves foreign copper, so a lock only has to be remembered."""
        (self._locked.add if locked else self._locked.discard)(int(net_code))
        return sum(1 for t in self.model.tracks if t.net_code == int(net_code))

    # ------------------------------------------------------------------ net-level routing
    def kit_autoroute(self, request: AutorouteRequest) -> AutorouteResult:
        """Reference autorouter built from the kit's own hops: per net, in request order, close
        the route from a pad of the smallest copper group with ``finish`` until the net is one
        group or a pass adds nothing. Same layer only, inside the net's fence. A subclass exposes
        it as ``autoroute`` (and adds the capability) when it has nothing better."""
        saved = (self._width, self._via, self._net)
        try:
            for req in request.nets:
                net = int(req.net_code)
                self._fence = [min(req.fence[0], req.fence[2]), min(req.fence[1], req.fence[3]),
                               max(req.fence[0], req.fence[2]), max(req.fence[1], req.fence[3])] if req.fence else None
                self._allowed = list(req.layers) if req.layers else None
                self._width = self._via = None
                progress = True
                while progress and len(self._pad_groups_of(net)) > 1:
                    progress = False
                    for group in sorted(self._pad_groups_of(net), key=len):
                        for it in group:
                            if it["kind"] != "pad" or progress:
                                continue
                            for layer in [ly for ly in self.model.layer_names if ly in it["layers"]]:
                                if not self.select_net(net)["ok"] or not self.start_route(*it["pts"][0], layer)["ok"]:
                                    continue
                                if self.finish(MODE_WALKAROUND, 5)["ok"]:
                                    progress = True
                                    break
                        if progress:
                            break
                self.deselect_net(net)
        finally:
            self._fence = self._allowed = None
            self._width, self._via, self._net = saved      # the caller's width / via settings survive
            self._routing = False
        return AutorouteResult(ok=True)

    # ------------------------------------------------------------------ transactions
    def checkpoint(self) -> int:
        h = self._next_ckpt
        self._next_ckpt += 1
        self._ckpts[h] = (list(self.model.tracks), list(self.model.vias))
        return h

    def restore(self, handle: int) -> bool:
        if handle not in self._ckpts:
            return False
        tracks, vias = self._ckpts[handle]
        keep = {it.uuid for it in tracks} | {it.uuid for it in vias}
        m = self.model
        self._remove([it for it in m.tracks + m.vias if it.uuid not in keep])
        have = {it.uuid for it in m.tracks} | {it.uuid for it in m.vias}
        for t in tracks:                                   # copper deleted since the checkpoint comes back
            if t.uuid not in have:
                self._handles[t.uuid] = self._add_track(t.net_code, t.layer, t.x1_mm, t.y1_mm, t.x2_mm, t.y2_mm, t.width_mm).handle
        for v in vias:
            if v.uuid not in have:
                self._handles[v.uuid] = self._add_via(v.net_code, v.x_mm, v.y_mm, v.diameter_mm, v.drill_mm, list(v.layers)).handle
        m.tracks, m.vias = list(tracks), list(vias)
        self._routing = False
        self._net = None
        self._changed()
        return True

    def release_checkpoint(self, handle: int) -> None:
        self._ckpts.pop(int(handle), None)

    # ------------------------------------------------------------------ verify / persist
    def geometric_drc(self) -> list[Violation]:
        """Clearance between copper of different nets on a shared layer (the kit's own check)."""
        m = self.model
        out = []
        clr_of = {n: self.net_profile(n)[1]["clearance_mm"] for n in m.nets}

        def mark(kind, x, y, layer, a, b):
            out.append(Violation(kind=kind, message=f"{kind} between {m.nets.get(a)} and {m.nets.get(b)}", x_mm=x, y_mm=y,
                                 layer=layer, net_names=[m.nets.get(a, ""), m.nets.get(b, "")]))
        for i, t in enumerate(m.tracks):
            a, b = (t.x1_mm, t.y1_mm), (t.x2_mm, t.y2_mm)
            clr = clr_of.get(t.net_code, DEFAULT_PROFILE["clearance_mm"])
            for p in m.pads:
                if p.net_code != t.net_code and t.layer in p.layers and seg_rect_dist(a, b, pad_rect(p)) < t.width_mm / 2 + clr - TOL:
                    mark("clearance", p.x_mm, p.y_mm, t.layer, t.net_code, p.net_code)
            for u in m.tracks[i + 1:]:
                if u.net_code != t.net_code and u.layer == t.layer and \
                        seg_seg_dist(a, b, (u.x1_mm, u.y1_mm), (u.x2_mm, u.y2_mm)) < (t.width_mm + u.width_mm) / 2 + clr - TOL:
                    mark("clearance", (t.x1_mm + t.x2_mm) / 2, (t.y1_mm + t.y2_mm) / 2, t.layer, t.net_code, u.net_code)
            for v in m.vias:
                if v.net_code != t.net_code and t.layer in self._span(v) and \
                        pt_seg_dist((v.x_mm, v.y_mm), a, b) < t.width_mm / 2 + v.diameter_mm / 2 + clr - TOL:
                    mark("clearance", v.x_mm, v.y_mm, t.layer, t.net_code, v.net_code)
        for v in m.vias:
            clr = clr_of.get(v.net_code, DEFAULT_PROFILE["clearance_mm"])
            for p in m.pads:
                if p.net_code != v.net_code and pt_rect_dist((v.x_mm, v.y_mm), pad_rect(p)) < v.diameter_mm / 2 + clr - TOL:
                    mark("clearance", v.x_mm, v.y_mm, None, v.net_code, p.net_code)
        return out

    def run_drc(self, target_net_names: list[str] | None = None) -> list[Violation]:
        viol = self._drc()
        if viol is None:
            viol = self.geometric_drc()
        viol = [v for v in viol if not v.unconnected]      # missing connections come from our own ratsnest
        names = self.model.nets
        for e in self.ratsnest():
            viol.append(Violation(kind="unconnected", message=f"missing connection on {names.get(e.net_code)}",
                                  x_mm=e.x1_mm, y_mm=e.y1_mm, net_names=[names.get(e.net_code, "")], unconnected=True))
        if target_net_names is not None:
            want = set(target_net_names)
            viol = [v for v in viol if want & set(v.net_names)]
        return viol

    def save(self, output_path: str) -> dict:
        return self._save(str(output_path))
