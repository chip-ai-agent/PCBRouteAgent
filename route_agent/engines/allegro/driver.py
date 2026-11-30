"""``AllegroDriver``: Cadence Allegro PCB Editor as a routing engine.

Allegro's SKILL database API can read the design and place clines and vias, so this driver is the
raw-copper kit (``engines.kit.CopperDbDriver``) with its six primitives sent to the SKILL bridge
(``skill/ra_bridge.il``) over a ``BridgeTransport``. Legality is decided twice: the kit's
clearance check before placing, and Allegro's own online DRC on the placed object (a cline or via
that raises a DRC marker is removed again and the hop reports ``stuck``).

Frame conversion happens only here: design user units -> mm, y up -> y down, net names -> codes
(sorted names, from 1), etch subclass names used as layer names unchanged (``TOP``, ``BOTTOM`` …).

Open options (``open_session(board, engine="allegro", ...)``):

    transport        "fifo" | "file" | "fake" | a BridgeTransport instance (default: file on Windows, fifo elsewhere)
    executable       path of the allegro binary (default: $ROUTEAGENT_ALLEGRO, then PATH)
    launch           False: attach to a bridge started by hand in a running session
    workdir          directory for the pipes and the Allegro log
    routing_tool     True / False: PCB Router is / is not available (default: ask the bridge);
                     when it is, the engine declares ``autoroute`` (see ``router.py``)
    via_padstack     padstack name for new vias (default: first via of the constraint set,
                     else the padstack most used on the board)
    track_width_mm, clearance_mm, via_diameter_mm, via_drill_mm
                     override what the bridge reads from the constraint set
"""
from __future__ import annotations

from collections import Counter

from route_agent.core.types import DEFAULT_PROFILE, AutorouteRequest, AutorouteResult, DesignRules, EngineInfo, PadRec, TrackRec, ViaRec, Violation
from route_agent.engines.allegro.protocol import PROTOCOL_VERSION, UNIT_TO_MM, BridgeError
from route_agent.engines.allegro.transport import BridgeTransport
from route_agent.engines.kit import AddResult, BoardModel, CopperDbDriver


class AllegroDriver(CopperDbDriver):
    engine_name = "allegro"

    def __init__(self, transport: BridgeTransport, board_path: str = "", *, via_padstack: str | None = None,
                 track_width_mm: float | None = None, clearance_mm: float | None = None,
                 via_diameter_mm: float | None = None, via_drill_mm: float | None = None,
                 routing_tool: bool | None = None) -> None:
        super().__init__()
        self.t = transport
        self._board_path = str(board_path)
        self._opts = {"track_width_mm": track_width_mm, "clearance_mm": clearance_mm,
                      "via_diameter_mm": via_diameter_mm, "via_drill_mm": via_drill_mm}
        self._via_padstack = via_padstack
        self._scale = 1.0                         # user units -> mm
        self._version = "unknown"
        self._geom: dict[str, tuple] = {}         # track handle -> (net name, layer, x1, y1, x2, y2) in user units
        self._rules_source = "options"
        self._router = routing_tool               # None: ask the bridge on first use
        self._router_detail = ""
        self._unit = "mils"
        self._acc = 2                             # decimals Allegro keeps in user units (design accuracy)
        self._via_stack: dict[tuple, str] = {}    # (net name, x, y in user units) -> padstack of that via

    # -- frame ---------------------------------------------------------------
    def _mm(self, x: float, y: float) -> tuple[float, float]:
        return float(x) * self._scale, -float(y) * self._scale

    def _user(self, x: float, y: float) -> tuple[float, float]:
        """mm -> user units, rounded to the design accuracy (what Allegro will store)."""
        return round(float(x) / self._scale, self._acc) + 0.0, round(-float(y) / self._scale, self._acc) + 0.0

    def _snap(self, x: float, y: float) -> tuple[float, float]:
        return self._mm(*self._user(x, y))

    def _via_key(self, net: str, ux: float, uy: float) -> tuple:
        return (net, round(float(ux), self._acc) + 0.0, round(float(uy), self._acc) + 0.0)

    # -- primitives ----------------------------------------------------------
    def _load(self) -> BoardModel:
        t = self.t
        proto, version, _design, units, acc, ext = t.request("hello")
        if int(proto) != PROTOCOL_VERSION:
            raise BridgeError(f"bridge speaks protocol {proto}, this driver speaks {PROTOCOL_VERSION}")
        if str(units).lower() not in UNIT_TO_MM:
            raise BridgeError(f"unknown design units {units!r}")
        self._scale, self._version, self._unit = UNIT_TO_MM[str(units).lower()], str(version), str(units).lower()
        self._geom = {}
        self._acc = max(0, min(6, int(acc))) if isinstance(acc, (int, float)) else 2
        s = self._scale
        layers = [str(n) for n in t.request("layers")]
        names = sorted({str(n) for n in t.request("nets") if n})
        code = {n: i + 1 for i, n in enumerate(names)}
        self._names = {c: n for n, c in code.items()}

        pads = []
        for ref, pin, x, y, net, w, h, kind, pad_layers in t.request("pins"):
            px, py = self._mm(x, y)
            lay = [str(n) for n in (pad_layers or [])] or list(layers)
            pads.append(PadRec(id=f"{ref}:{pin}", footprint_ref=str(ref), pad_name=str(pin), x_mm=px, y_mm=py,
                               width_mm=float(w) * s, height_mm=float(h) * s, layers=lay, net_code=code.get(net, 0),
                               net_name=str(net or ""),
                               pad_type={"smd": "smd", "thru": "thru_hole", "npth": "np_thru_hole"}.get(kind, "smd"),
                               shape="rect"))
        tracks = []
        for handle, net, layer, x1, y1, x2, y2, width in t.request("clines"):
            a, b = self._mm(x1, y1), self._mm(x2, y2)
            tracks.append(TrackRec(a[0], a[1], b[0], b[1], float(width) * s, str(layer), code.get(net, 0), str(handle)))
            self._geom[str(handle)] = ("cline", str(net or ""), str(layer), x1, y1, x2, y2)
        vias, used = [], Counter()
        for handle, net, x, y, padstack, dia, drill, top, bottom in t.request("vias"):
            p = self._mm(x, y)
            used[str(padstack)] += 1
            self._via_stack[self._via_key(str(net or ""), x, y)] = str(padstack)
            self._geom[str(handle)] = ("via", str(net or ""), x, y)
            vias.append(ViaRec(p[0], p[1], float(dia) * s or DEFAULT_PROFILE["via_diameter_mm"],
                               float(drill) * s or DEFAULT_PROFILE["via_drill_mm"],
                               [str(top or layers[0]), str(bottom or layers[-1])], code.get(net, 0), str(handle)))

        line_width, spacing, padstacks = t.request("rules")
        if line_width or spacing or padstacks:
            self._rules_source = "allegro_constraints"
        stacks = {str(r[0]): (float(r[1]) * s, float(r[2]) * s) for r in (padstacks or [])}
        if self._via_padstack is None:
            self._via_padstack = next(iter(stacks), None) or (used.most_common(1)[0][0] if used else None)
        dia, drill = stacks.get(self._via_padstack or "", (0.0, 0.0))
        o = self._opts
        profile = {
            "track_width_mm": o["track_width_mm"] or float(line_width) * s or DEFAULT_PROFILE["track_width_mm"],
            "clearance_mm": o["clearance_mm"] or float(spacing) * s or DEFAULT_PROFILE["clearance_mm"],
            "via_diameter_mm": o["via_diameter_mm"] or dia or DEFAULT_PROFILE["via_diameter_mm"],
            "via_drill_mm": o["via_drill_mm"] or drill or DEFAULT_PROFILE["via_drill_mm"],
        }
        rules = DesignRules(min_track_width_mm=float(line_width) * s, min_clearance_mm=float(spacing) * s,
                            profiles={"DEFAULT": profile},
                            checker_coverage=["allegro_drc:online", "kit:clearance", "kit:unconnected"])
        x1, y1, x2, y2 = ext
        outline = []
        for ax, ay, bx, by in t.request("outline") or []:
            a, b = self._mm(ax, ay), self._mm(bx, by)
            outline.append([a[0], a[1], b[0], b[1]])
        return BoardModel(layer_names=layers, bbox=[x1 * s, -y2 * s, x2 * s, -y1 * s], nets=dict(self._names),
                          pads=pads, tracks=tracks, vias=vias, outline=outline, rules=rules)

    def capabilities(self) -> frozenset[str]:
        caps = set(self.CAPABILITIES)
        self.model                                    # the via padstack is known after loading
        if not self._via_padstack:
            caps.discard("route_via")                 # no padstack to place: no layer changes
        if self.router_available():
            caps.add("autoroute")
        return frozenset(caps)

    # -- autorouter ----------------------------------------------------------
    def router_available(self) -> bool:
        """Whether Allegro PCB Router can be started (asked once; no license is checked out)."""
        if self._router is None:
            try:
                ok, detail = self.t.request("router_probe")
                self._router, self._router_detail = bool(ok), str(detail or "")
            except BridgeError as ex:
                self._router, self._router_detail = False, str(ex)
        return bool(self._router)

    def autoroute(self, request: AutorouteRequest) -> AutorouteResult:
        from route_agent.engines.allegro.router import build_do
        self.model
        do = build_do(request, net_names=self._names, layer_names=self.model.layer_names, to_user=self._user, unit=self._unit)
        try:
            # the Python side waits longer than the router may run (export and import come on top)
            code, log_path, message = self.t.request("router_run", do, float(request.timeout_s),
                                                     timeout_s=float(request.timeout_s) + 300.0)
        finally:
            # whatever happened, the etch in Allegro may differ from the mirror now: read it again,
            # so a rollback compares against what is really there (every handle is new after an import)
            try:
                self.reload()
            except BridgeError:
                pass                                  # the bridge is gone; the original error tells the story
        if int(code) == -1:
            self._router = False                      # e.g. no license seat: do not offer it again
            return AutorouteResult(ok=False, reason=f"unavailable: {message or 'PCB Router could not start'}", log_path=str(log_path or ""))
        if int(code) != 0:
            return AutorouteResult(ok=False, reason=f"PCB Router exited with {code}: {message}", log_path=str(log_path or ""))
        return AutorouteResult(ok=True, log_path=str(log_path or ""))

    def _add_track(self, net_code, layer, x1, y1, x2, y2, width_mm) -> AddResult:
        a, b = self._user(x1, y1), self._user(x2, y2)
        net = self._names[int(net_code)]
        handle, drc = self.t.request("add_cline", net, layer, width_mm / self._scale, a[0], a[1], b[0], b[1])
        self._geom[str(handle)] = ("cline", net, layer, a[0], a[1], b[0], b[1])
        return AddResult(str(handle), bool(drc))

    def _add_via(self, net_code, x, y, diameter_mm, drill_mm, layers) -> AddResult:
        # the padstack fixes a via's size and span in Allegro: a via that is put back (rollback)
        # gets the padstack it had, a new one the engine's default
        p = self._user(x, y)
        net = self._names[int(net_code)]
        key = self._via_key(net, p[0], p[1])
        padstack = self._via_stack.get(key) or self._via_padstack
        if not padstack:
            raise BridgeError("no via padstack known: pass via_padstack=...")
        handle, drc = self.t.request("add_via", net, padstack, p[0], p[1])
        self._via_stack[key] = padstack
        self._geom[str(handle)] = ("via", net, p[0], p[1])
        return AddResult(str(handle), bool(drc))

    def _delete(self, handles: list[str]) -> None:
        if not handles:
            return
        for h in self.t.request("delete", *handles) or []:
            # Allegro may merge a cline into its neighbour or renumber items, which retires the
            # handle: delete by geometry instead
            g = self._geom.get(str(h))
            n = 0 if g is None else int(self.t.request("delete_seg" if g[0] == "cline" else "delete_via", *g[1:])[0])
            if n < 1:
                raise BridgeError(f"Allegro could not delete item {h}")
        for h in handles:
            self._geom.pop(str(h), None)

    def _drc(self) -> list[Violation]:
        out = []
        for name, x, y, layer, nets, text in self.t.request("drc") or []:
            p = self._mm(x, y)
            out.append(Violation(kind=str(name), message=str(text or name), x_mm=p[0], y_mm=p[1],
                                 layer=str(layer) if layer else None, net_names=[str(n) for n in (nets or [])],
                                 native={"constraint": str(name)}))
        return out

    def _save(self, output_path: str) -> dict:
        self.t.request("save", str(output_path))
        return {"board": str(output_path), "project": ""}

    def _info(self) -> EngineInfo:
        self.model
        return EngineInfo(engine=self.engine_name, version=self._version, board_path=self._board_path,
                          rules_source=self._rules_source, extra={"via_padstack": self._via_padstack})

    def _close(self) -> None:
        self.t.close()
