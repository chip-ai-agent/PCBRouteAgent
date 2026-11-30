"""``SimDriver``: the raw-copper kit over a plain dict. The six primitives are a few lines each,
which makes this file the template for a new engine.

Board file (``*.simboard.json``), canonical frame (mm, y down)::

    {"name": "demo", "layers": ["TOP", "BOTTOM"], "bbox": [0, 0, 20, 20],
     "rules": {"profiles": {"Default": {"track_width_mm": 0.2, "clearance_mm": 0.2,
                                        "via_diameter_mm": 0.6, "via_drill_mm": 0.3}},
               "net_profiles": {"VCC": "Power"}},
     "pads": [{"ref": "U1", "pad": "1", "x": 2, "y": 2, "net": "N1", "w": 1, "h": 1,
               "layers": ["TOP"]}],            # no "layers": a through-hole pad on every layer
     "tracks": [{"net": "N1", "layer": "TOP", "x1": 0, "y1": 0, "x2": 1, "y2": 0, "width": 0.2}],
     "vias": [{"net": "N1", "x": 1, "y": 0, "diameter": 0.6, "drill": 0.3}]}

``"autoroute": true`` makes the board's engine declare the ``autoroute`` capability, served by the
kit's reference autorouter — a stand-in for a tool that has a real one.
"""
from __future__ import annotations

import json
from pathlib import Path

from route_agent.core.types import DEFAULT_PROFILE, DesignRules, EngineInfo, PadRec, TrackRec, ViaRec, profile_dims
from route_agent.engines.kit import AddResult, BoardModel, CopperDbDriver


class SimDriver(CopperDbDriver):
    engine_name = "sim"

    def __init__(self, board: dict, board_path: str = "") -> None:
        super().__init__()
        self._board = board
        self._board_path = board_path
        self._serial = 0

    @classmethod
    def from_file(cls, path: str) -> SimDriver:
        return cls(json.loads(Path(path).read_text()), board_path=str(path))

    def capabilities(self) -> frozenset[str]:
        caps = set(self.CAPABILITIES)
        if self._board.get("autoroute"):
            caps.add("autoroute")
        return frozenset(caps)

    def autoroute(self, request):
        return self.kit_autoroute(request)

    # -- the six primitives ----------------------------------------------------
    def _load(self) -> BoardModel:
        b = self._board
        layers = list(b.get("layers") or ["TOP", "BOTTOM"])
        names = sorted({p["net"] for p in b["pads"] if p.get("net")})
        code = {n: i + 1 for i, n in enumerate(names)}
        pads = []
        for p in b["pads"]:
            lay = list(p.get("layers") or layers)
            thru = len(lay) == len(layers)
            pads.append(PadRec(id=f"{p['ref']}:{p['pad']}", footprint_ref=p["ref"], pad_name=str(p["pad"]),
                               x_mm=float(p["x"]), y_mm=float(p["y"]), width_mm=float(p.get("w", 1.0)),
                               height_mm=float(p.get("h", 1.0)), layers=lay, net_code=code.get(p.get("net"), 0),
                               net_name=p.get("net") or "", pad_type=p.get("type") or ("thru_hole" if thru else "smd"),
                               shape=p.get("shape", "rect")))
        r = b.get("rules") or {}
        profiles = {k: profile_dims(**{kk: v.get(kk) for kk in DEFAULT_PROFILE}) for k, v in (r.get("profiles") or {}).items()}
        rules = DesignRules(min_track_width_mm=float(r.get("min_track_width_mm", 0.0)),
                            min_clearance_mm=float(r.get("min_clearance_mm", 0.0)),
                            min_via_diameter_mm=float(r.get("min_via_diameter_mm", 0.0)),
                            copper_edge_clearance_mm=float(r.get("copper_edge_clearance_mm", 0.0)),
                            profiles=profiles or {"Default": dict(DEFAULT_PROFILE)},
                            checker_coverage=["kit:clearance", "kit:unconnected"])
        tracks = [TrackRec(float(t["x1"]), float(t["y1"]), float(t["x2"]), float(t["y2"]), float(t.get("width", 0.2)),
                           t["layer"], code[t["net"]], self._new_handle()) for t in b.get("tracks", [])]
        vias = [ViaRec(float(v["x"]), float(v["y"]), float(v.get("diameter", 0.6)), float(v.get("drill", 0.3)),
                       list(v.get("layers") or [layers[0], layers[-1]]), code[v["net"]], self._new_handle())
                for v in b.get("vias", [])]
        return BoardModel(layer_names=layers, bbox=[float(v) for v in b.get("bbox", [0, 0, 100, 100])],
                          nets={c: n for n, c in code.items()}, pads=pads, tracks=tracks, vias=vias, rules=rules,
                          net_profiles={code[n]: prof for n, prof in (r.get("net_profiles") or {}).items() if n in code})

    def _new_handle(self) -> str:
        self._serial += 1
        return f"sim{self._serial}"

    def _add_track(self, net_code, layer, x1, y1, x2, y2, width_mm) -> AddResult:
        return AddResult(self._new_handle())

    def _add_via(self, net_code, x, y, diameter_mm, drill_mm, layers) -> AddResult:
        return AddResult(self._new_handle())

    def _delete(self, handles: list[str]) -> None:
        pass                                    # the mirror kept by the kit is the board

    def _save(self, output_path: str) -> dict:
        m = self.model
        out = dict(self._board)
        out["layers"] = list(m.layer_names)
        out["tracks"] = [{"net": m.nets[t.net_code], "layer": t.layer, "x1": t.x1_mm, "y1": t.y1_mm, "x2": t.x2_mm,
                          "y2": t.y2_mm, "width": t.width_mm} for t in m.tracks]
        out["vias"] = [{"net": m.nets[v.net_code], "x": v.x_mm, "y": v.y_mm, "diameter": v.diameter_mm,
                        "drill": v.drill_mm, "layers": list(v.layers)} for v in m.vias]
        Path(output_path).write_text(json.dumps(out, indent=1) + "\n")
        return {"board": str(output_path), "project": ""}

    def _info(self) -> EngineInfo:
        return EngineInfo(engine=self.engine_name, version="1", board_path=self._board_path, rules_source="board_file")
