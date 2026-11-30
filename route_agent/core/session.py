"""``BoardSession``: the engine-neutral facade the agent drives.

One session wraps one :class:`~route_agent.core.driver.EngineDriver` and owns everything that is
identical for every engine:

* the board *revision* (every mutation bumps it; stale tool requests are refused upstream);
* the facade call log the budget is charged from;
* capability checks — a tool the engine lacks answers ``{"ok": False, "unsupported": True}``;
* guards that must not depend on the engine (profile whitelist, via-size floor, frozen nets);
* aggregate queries built from driver primitives (``inspect_net``, ``inspect_region``).

Every public tool method returns a JSON-serialisable dict with at least ``ok``. The method names
are the tool names of ``exec/gateway.py``.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

from route_agent.core.driver import EngineDriver
from route_agent.core.types import (
    MODE_SHOVE,
    MODE_WALKAROUND,
    SEVERITY_ERROR,
    AutorouteRequest,
    AutorouteResult,
    EngineInfo,
    LayerStack,
    NetResult,
    PadRec,
    TrackRec,
    ViaRec,
)
from route_agent.exec.waypoints import segment_hits_rect
from route_agent.guide.geometry import normalize
from route_agent.schema.snapshot import NetRule


@dataclass
class StateRef:
    """Monotonic revision of the live board; every mutation bumps it. Tool requests carry
    the StateRef they were planned against so a stale request is refused, not executed."""
    revision: int = 0
    checkpoint: int | None = None


@dataclass
class CallLog:
    calls: int = 0
    by_name: dict = field(default_factory=dict)

    def tick(self, name: str) -> None:
        self.calls += 1
        self.by_name[name] = self.by_name.get(name, 0) + 1


class BoardSession:
    """Facade over an :class:`EngineDriver`. Every tool method is one "facade call" for budget
    purposes; aggregate getters may fan out into several driver calls underneath."""

    def __init__(self, driver: EngineDriver) -> None:
        self.driver = driver
        self.state = StateRef()
        self.log = CallLog()
        self.current_net: int | None = None
        self.routing_mode = MODE_WALKAROUND
        self._layers: LayerStack | None = None
        self._caps: frozenset[str] | None = None

    # -- plumbing ------------------------------------------------------------
    @property
    def layers(self) -> LayerStack:
        if self._layers is None:
            self._layers = LayerStack(self.driver.layer_names())
        return self._layers

    @property
    def engine_name(self) -> str:
        return self.driver.engine_name

    def info(self) -> EngineInfo:
        return self.driver.info()

    def capabilities(self) -> list[str]:
        if self._caps is None:
            self._caps = frozenset(self.driver.capabilities())
        return sorted(self._caps)

    def supports(self, capability: str) -> bool:
        self.capabilities()
        return capability in self._caps

    def _refuse(self, capability: str) -> dict:
        return {"ok": False, "unsupported": True,
                "reason": f"engine {self.engine_name!r} does not support {capability}"}

    def _mutated(self) -> None:
        self.state.revision += 1

    def is_routing(self) -> bool:
        return bool(self.driver.is_routing())

    def close(self) -> None:
        self.driver.close()

    # -- raw board model (not charged: used by snapshot building and repair passes) ----------
    def pads(self) -> list[PadRec]:
        return self.driver.pads()

    def tracks(self, net_code: int | None = None) -> list[TrackRec]:
        ts = self.driver.tracks()
        return ts if net_code is None else [t for t in ts if int(t.net_code) == int(net_code)]

    def vias(self, net_code: int | None = None) -> list[ViaRec]:
        vs = self.driver.vias()
        return vs if net_code is None else [v for v in vs if int(v.net_code) == int(net_code)]

    def set_work_set(self, net_codes: list[int]) -> None:
        self.driver.set_work_set([int(c) for c in net_codes])

    # -- observe -------------------------------------------------------------
    def routing_state(self) -> dict:
        self.log.tick("routing_state")
        s = self.driver.session_state()
        return {
            "is_routing": bool(s.is_routing), "is_dragging": bool(s.is_dragging),
            "is_placing_via": bool(s.is_placing_via),
            "current_layer": s.layer if s.is_routing else None,
            "head": [float(s.head[0]), float(s.head[1])] if s.is_routing and s.head is not None else None,
            "current_net": self.current_net, "revision": self.state.revision,
            "mode": self.routing_mode,
        }

    def pad_groups(self, net_codes) -> dict[int, int]:
        """Pad groups of several nets from ONE connectivity refresh (``inspect_net`` refreshes the
        whole board for every net it is asked about). A guard read, not a tool call: not logged."""
        d = self.driver
        d.refresh_connectivity()
        groups = d.pad_groups()
        return {int(n): int(groups.get(int(n), 0)) for n in net_codes}

    def inspect_net(self, net_code: int) -> dict:
        """Aggregate getter: ratsnest + pad groups + copper of one net."""
        self.log.tick("inspect_net")
        d = self.driver
        d.refresh_connectivity()
        edges = [[r.x1_mm, r.y1_mm, r.x2_mm, r.y2_mm] for r in d.ratsnest() if r.net_code == net_code]
        groups = d.pad_groups().get(net_code, 0)
        tracks = [[t.x1_mm, t.y1_mm, t.x2_mm, t.y2_mm, t.layer] for t in d.tracks() if t.net_code == net_code]
        vias = [[v.x_mm, v.y_mm] for v in d.vias() if v.net_code == net_code]
        return {"net_code": net_code, "remaining_edges": edges, "pad_groups": groups,
                "tracks": tracks, "vias": vias, "revision": self.state.revision}

    def inspect_region(self, bbox: list[float], layer: str | None = None) -> dict:
        """Copper + pads inside a bbox (optionally one layer). Pure query."""
        self.log.tick("inspect_region")
        x1, y1, x2, y2 = normalize(bbox)       # the validator accepts reversed corners; so do we
        d = self.driver

        def inside(x, y):
            return x1 <= x <= x2 and y1 <= y <= y2
        pads, tracks, vias = [], [], []
        for p in d.pads():
            if inside(p.x_mm, p.y_mm) and (layer is None or layer in p.layers):
                pads.append({"id": p.id, "net_code": p.net_code, "x_mm": p.x_mm, "y_mm": p.y_mm,
                             "pad_type": p.pad_type, "w_mm": float(p.width_mm), "h_mm": float(p.height_mm),
                             "layers": list(p.layers)})
        for t in d.tracks():
            if (layer is None or t.layer == layer) and segment_hits_rect(t.x1_mm, t.y1_mm, t.x2_mm, t.y2_mm, [x1, y1, x2, y2]):
                tracks.append({"net_code": t.net_code, "layer": t.layer,
                               "seg": [t.x1_mm, t.y1_mm, t.x2_mm, t.y2_mm], "width_mm": t.width_mm})
        for v in d.vias():
            if inside(v.x_mm, v.y_mm):
                vias.append({"net_code": v.net_code, "x_mm": v.x_mm, "y_mm": v.y_mm, "diameter_mm": v.diameter_mm})
        return {"bbox": list(bbox), "layer": layer, "pads": pads, "tracks": tracks, "vias": vias}

    def connected_points(self, x: float, y: float, layer: str) -> list[list]:
        self.log.tick("connected_points")
        self.layers.index(layer)                                  # unknown layer -> KeyError
        return [[px, py, pl] for px, py, pl in self.driver.connected_points(float(x), float(y), layer)]

    def get_rules(self, net_code: int | None = None) -> dict:
        self.log.tick("get_rules")
        r = self.driver.design_rules()
        out = {"min_track_width_mm": r.min_track_width_mm, "min_clearance_mm": r.min_clearance_mm,
               "min_via_diameter_mm": r.min_via_diameter_mm,
               "copper_edge_clearance_mm": r.copper_edge_clearance_mm,
               "profiles": {k: dict(v) for k, v in r.profiles.items()}}
        if net_code is not None:
            name, dims = self.driver.net_profile(int(net_code))
            out["net_class"] = {"name": name, **dims}
        return out

    def net_rule(self, net_code: int, net_name: str) -> NetRule:
        name, d = self.driver.net_profile(int(net_code))
        return NetRule(net_code=net_code, net_name=net_name, class_name=name,
                       track_width_mm=d["track_width_mm"], clearance_mm=d["clearance_mm"],
                       via_diameter_mm=d["via_diameter_mm"], via_drill_mm=d["via_drill_mm"],
                       layers=list(self.layers.names), source=self.driver.info().rules_source)

    # -- route ---------------------------------------------------------------
    def select_net(self, net_code: int) -> dict:
        self.log.tick("select_net")
        out = self.driver.select_net(int(net_code))
        if out.get("ok"):
            self.current_net = int(net_code)
        return out

    def start_route(self, x: float, y: float, layer: str) -> dict:
        self.log.tick("start_route")
        if self.current_net is None:
            return {"ok": False, "reason": "no net selected"}
        self.layers.index(layer)
        out = self.driver.start_route(float(x), float(y), layer)
        if out.get("ok"):
            self._mutated()
        out["layer"] = layer
        return out

    def route_to(self, x: float, y: float, mode: int | None = None) -> dict:
        """Commit a segment to (x, y) on the current layer; the session ends either way."""
        self.log.tick("route_to")
        if not self.driver.is_routing():
            return {"ok": False, "reason": "no active routing session"}
        out = self.driver.route_to(float(x), float(y), self._mode(mode))
        self._mutated()
        out.setdefault("native_reason", "" if out.get("ok") else "stuck")
        return out

    def route_via(self, x: float, y: float, mode: int | None = None) -> dict:
        """Segment to (x, y) + via there, all-or-nothing; the next hop starts on the other layer."""
        self.log.tick("route_via")
        if not self.supports("route_via"):
            return self._refuse("route_via")
        if not self.driver.is_routing():
            return {"ok": False, "reason": "no active routing session"}
        out = self.driver.route_via(float(x), float(y), self._mode(mode))
        self._mutated()
        out.setdefault("native_reason", "" if out.get("ok") else "stuck")
        return out

    def finish(self, mode: int | None = None, max_attempts: int = 5) -> dict:
        self.log.tick("finish")
        if not self.supports("finish"):
            return self._refuse("finish")
        if not self.driver.is_routing():
            return {"ok": False, "reason": "no active routing session"}
        out = self.driver.finish(self._mode(mode), int(max_attempts))
        if self.driver.is_routing():
            self.driver.cancel_route()
        self._mutated()
        return out

    def cancel(self) -> dict:
        self.log.tick("cancel")
        if self.driver.is_routing():
            self.driver.cancel_route()
        return {"ok": True}

    def undo_last(self) -> dict:
        self.log.tick("undo_last")
        if not self.supports("undo_last"):
            return self._refuse("undo_last")
        ok = bool(self.driver.undo_last_segment())
        if ok:
            self._mutated()
        return {"ok": ok}

    def flip_posture(self) -> dict:
        self.log.tick("flip_posture")
        if not self.supports("flip_posture"):
            return self._refuse("flip_posture")
        self.driver.flip_posture()
        return {"ok": True}

    def end_net(self) -> dict:
        self.log.tick("end_net")
        if self.current_net is None:
            return {"ok": False, "reason": "no active net"}
        out = self.driver.deselect_net(self.current_net)
        self.current_net = None
        return out

    def _mode(self, mode: int | None) -> int:
        if mode is not None:
            m = int(mode)
            if m == MODE_SHOVE and not self.supports("shove"):
                m = MODE_WALKAROUND                      # engines without shove route every hop walkaround
            self.routing_mode = m
        return self.routing_mode

    # -- configure -----------------------------------------------------------
    def apply_profile(self, profile: dict, allowed: dict[str, dict] | None = None) -> dict:
        """Set track width / via dims from a *task-allowed* profile. ``allowed`` is the set
        the task exposes (profile name -> dims); a profile outside it is refused so a policy
        cannot shrink widths to make DRC disappear."""
        self.log.tick("apply_profile")
        name = profile.get("name", "")
        if allowed is not None and name not in allowed:
            return {"ok": False, "reason": f"profile {name!r} not allowed", "allowed": sorted(allowed)}
        dims = allowed[name] if allowed is not None else profile
        self.driver.set_track_width(float(dims["track_width_mm"]))
        self.driver.set_via_size(float(dims["via_diameter_mm"]), float(dims["via_drill_mm"]))
        return {"ok": True, "applied": {"name": name, **{k: dims[k] for k in ("track_width_mm", "via_diameter_mm", "via_drill_mm")}}}

    def set_via_dims(self, diameter_mm: float, drill_mm: float, allowed: dict[str, dict] | None = None) -> dict:
        """Explicit via dims, guarded like ``apply_profile``: with ``allowed`` profiles given the via
        may be larger than an allowed profile's via but never smaller in diameter, drill or annular
        ring, so a policy cannot shrink vias below the task's rule set to make DRC disappear."""
        self.log.tick("set_via_dims")
        d, h = float(diameter_mm), float(drill_mm)
        if not (0 < h < d):
            return {"ok": False, "reason": "need 0 < drill_mm < diameter_mm"}
        if allowed is not None:
            floors = [(float(pr.get("via_diameter_mm", 0)), float(pr.get("via_drill_mm", 0))) for pr in allowed.values()]
            if not any(d >= pd and h >= ph and (d - h) >= (pd - ph) for pd, ph in floors):
                return {"ok": False, "reason": "via dims below every allowed profile",
                        "allowed": {k: {"via_diameter_mm": pr.get("via_diameter_mm"), "via_drill_mm": pr.get("via_drill_mm")}
                                    for k, pr in allowed.items()}}
        self.driver.set_via_size(d, h)
        return {"ok": True, "applied": {"via_diameter_mm": d, "via_drill_mm": h}}

    def set_corner_mode(self, mode: int) -> dict:
        """Corner style: 0 mitered 45 (default), 1 rounded 45, 2 mitered 90, 3 rounded 90."""
        self.log.tick("set_corner_mode")
        if not self.supports("set_corner_mode"):
            return self._refuse("set_corner_mode")
        m = int(mode)
        if m not in (0, 1, 2, 3):
            return {"ok": False, "reason": "corner mode must be 0..3"}
        self.driver.set_corner_mode(m)
        return {"ok": True, "applied": {"corner_mode": m}}

    # -- edit / repair -------------------------------------------------------
    def delete_net_routing(self, net_codes: list[int], frozen: list[int] | None = None) -> dict:
        self.log.tick("delete_net_routing")
        bad = sorted(set(net_codes) & set(frozen or []))
        if bad:
            return {"ok": False, "reason": "frozen scope", "nets": bad}
        n = self.driver.delete_net_routing([int(c) for c in net_codes])
        self.driver.refresh_connectivity()
        self._mutated()
        return {"ok": True, "removed": int(n)}

    def delete_segment(self, track: TrackRec) -> dict:
        """Remove one committed track segment (repair passes; not an agent tool)."""
        self.log.tick("delete_segment")
        if not self.supports("delete_segment"):
            return self._refuse("delete_segment")
        ok = bool(self.driver.delete_segment(track))
        if ok:
            self._mutated()
        return {"ok": ok}

    def lock_net(self, net_code: int, locked: bool = True) -> dict:
        self.log.tick("lock_net")
        if not self.supports("lock_net"):
            return self._refuse("lock_net")
        n = self.driver.lock_net(int(net_code), bool(locked))
        return {"ok": True, "changed": int(n)}

    def cleanup(self, net_codes: list[int] | None = None, dry_run: bool = True, finalize: bool = False) -> dict:
        """The engine's track cleaner. Topology-preserving merge by default; ``finalize`` adds the
        dangling passes and is only legal when no session is open."""
        self.log.tick("cleanup")
        if not self.supports("cleanup"):
            return self._refuse("cleanup")
        if self.driver.is_routing():
            return {"ok": False, "reason": "session open"}
        r = self.driver.cleanup(net_codes=net_codes, dry_run=dry_run, finalize=finalize)
        if not dry_run and r.changed:
            self._mutated()
        return {"ok": bool(r.ran), "reject_reason": r.reject_reason, "removed": int(r.removed), "modified": int(r.modified)}

    # -- net-level routing ----------------------------------------------------
    def _copper_signature(self, net_codes) -> dict:
        """Copper of some nets as comparable values (rounded segments and vias, order-free)."""
        want = {int(c) for c in net_codes}
        sig: dict[int, list] = {c: [] for c in want}
        for t in self.driver.tracks():
            if t.net_code in want:
                a, b = (round(t.x1_mm, 3), round(t.y1_mm, 3)), (round(t.x2_mm, 3), round(t.y2_mm, 3))
                sig[t.net_code].append(("t", t.layer, min(a, b), max(a, b)))
        for v in self.driver.vias():
            if v.net_code in want:
                sig[v.net_code].append(("v", round(v.x_mm, 3), round(v.y_mm, 3)))
        return {c: sorted(items) for c, items in sig.items()}

    def autoroute(self, request: AutorouteRequest) -> AutorouteResult:
        """One autorouter call as a transaction (not an agent tool; the loop's net-level stage
        calls it). The outcome per net is measured here, from connectivity and copper counts
        before and after. The whole call is rolled back when the engine reports a failure, a
        protected net's copper changed, or a requested net has more copper groups than before.
        ``rolled_back`` is True only when the board really is back; a restore that failed is said
        in ``reason`` and leaves ``rolled_back`` False."""
        self.log.tick("autoroute")
        if not self.supports("autoroute"):
            return AutorouteResult(ok=False, reason=f"unsupported: engine {self.engine_name!r} has no autorouter")
        d = self.driver
        if d.is_routing():
            return AutorouteResult(ok=False, reason="session open; cancel or finish first")
        nets = [int(n.net_code) for n in request.nets]
        d.refresh_connectivity()
        groups0 = d.pad_groups()
        prot0 = self._copper_signature(request.protected)
        own0 = self._copper_signature(nets)
        handle = d.checkpoint()
        t0 = time.time()
        why, log_path, rollback_ok = "", "", True
        try:
            try:
                res = d.autoroute(request)
            except Exception as ex:  # noqa: BLE001 - an engine failure is a failed transaction, not a crash
                res = AutorouteResult(ok=False, reason=f"{type(ex).__name__}: {ex}")
            log_path = res.log_path
            if d.is_routing():
                d.cancel_route()
            d.refresh_connectivity()
            groups1 = d.pad_groups()
            if not res.ok:
                why = res.reason or "the autorouter reported a failure"
            else:
                changed = sorted(c for c, sig in self._copper_signature(request.protected).items() if sig != prot0[c])
                worse = sorted(n for n in nets if groups1.get(n, 0) > groups0.get(n, 0))
                if changed:
                    why = f"protected nets changed: {changed}"
                elif worse:
                    why = f"nets worse connected than before: {worse}"
            if why:
                try:
                    rollback_ok = bool(d.restore(handle))
                except Exception as ex:  # noqa: BLE001 - reported below, never swallowed
                    rollback_ok = False
                    why += f"; restoring the board failed ({type(ex).__name__}: {ex})"
                if not rollback_ok and "restoring the board failed" not in why:
                    why += "; restoring the board failed"
                d.refresh_connectivity()
        finally:
            try:
                d.release_checkpoint(handle)
            except Exception:  # noqa: BLE001 - bookkeeping must not mask the result
                pass
            self.current_net = None
            self._mutated()
        groups1 = d.pad_groups()
        own1 = self._copper_signature(nets)
        out = []
        for n in nets:
            g0, g1 = int(groups0.get(n, 0)), int(groups1.get(n, 0))
            added = lambda kind, n=n: (sum(1 for it in own1[n] if it[0] == kind) - sum(1 for it in own0[n] if it[0] == kind))
            out.append(NetResult(net_code=n, status="routed" if g1 <= 1 else ("partial" if g1 < g0 else "failed"),
                                 groups_before=g0, groups_after=g1, tracks_added=added("t"), vias_added=added("v")))
        return AutorouteResult(ok=not why, nets=out, wall_s=round(time.time() - t0, 3), reason=why,
                               log_path=log_path, rolled_back=bool(why) and rollback_ok)

    # -- transaction ---------------------------------------------------------
    def checkpoint(self) -> dict:
        """IDLE-only: a pending route is not a complete restorable snapshot."""
        self.log.tick("checkpoint")
        s = self.driver.session_state()
        if s.is_routing or s.is_dragging:
            return {"ok": False, "reason": "session open; cancel or finish first"}
        h = int(self.driver.checkpoint())
        self.state.checkpoint = h
        return {"ok": True, "handle": h, "revision": self.state.revision}

    def rollback(self, handle: int) -> dict:
        """Restore board + session state (net selection, open route) together."""
        self.log.tick("rollback")
        d = self.driver
        if d.is_routing():
            d.cancel_route()
        ok = bool(d.restore(int(handle)))
        if ok:
            d.refresh_connectivity()
            self.current_net = None
            self._mutated()
        return {"ok": ok, "handle": int(handle), "revision": self.state.revision}

    def release_checkpoint(self, handle: int) -> None:
        self.driver.release_checkpoint(int(handle))

    def run_drc(self, target_net_names: list[str] | None = None) -> dict:
        """Scoped DRC: only violations touching a target net are returned. ``errors`` counts
        error-severity rule violations; missing connections are counted apart in ``unconnected``."""
        self.log.tick("run_drc")
        recs = []
        for v in self.driver.run_drc(target_net_names):
            recs.append({"error_type": v.kind, "message": v.message, "x_mm": v.x_mm, "y_mm": v.y_mm,
                         "layer": v.layer, "net_names": list(v.net_names), "severity": v.severity,
                         "unconnected": bool(v.unconnected), **{k: val for k, val in v.native.items() if k not in ("severity",)}})
        unconnected = [r for r in recs if r["unconnected"]]
        errors = [r for r in recs if r["severity"] == SEVERITY_ERROR and not r["unconnected"]]
        return {"ok": True, "count": len(recs), "errors": len(errors), "unconnected": len(unconnected), "violations": recs}

    def save(self, output_path: str) -> dict:
        self.log.tick("save")
        if self.driver.is_routing():
            return {"ok": False, "reason": "session open"}
        out = self.driver.save(str(output_path))
        return {"ok": True, "board": out.get("board", str(output_path)), "project": out.get("project", "")}

