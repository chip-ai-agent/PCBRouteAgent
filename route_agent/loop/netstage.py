"""Net-level stage: hand whole nets to the engine's own autorouter before the hop loop.

Runs only on engines with the ``autoroute`` capability (``--routing`` decides whether it is used).
The plan stays edge-based: after a router call an edge is *done* when its two clusters share
copper, whatever topology the router chose; every other edge goes to the hop-level executor with
its planned corridors, and what the router left on the board is kept.

    first pass   one request with every net of the plan, in plan order; the nets of the request
                 may be ripped up among themselves, every other net of the board is protected
    retry        after a Global replan: one request per re-planned net (new fence and layers),
                 all other nets protected

Budget: router calls are not facade calls of the executor budget. They have their own limits:
the first pass, then at most one retry per net (``retries_per_net``), an optional cap on the total
number of calls (``rounds``), and a per-call timeout.
"""
from __future__ import annotations

from route_agent.core.types import AutorouteRequest, NetRequest
from route_agent.exec.waypoints import expand

FENCE_MARGIN_MM = 2.0
ROUTING_MODES = ("auto", "router", "hops")
UNAVAILABLE = "unavailable"          # an AutorouteResult.reason starting with this: the router cannot run at all


class RoutingUnavailable(RuntimeError):
    """``--routing router`` was asked for and the engine has no usable autorouter."""


def net_requests(tasks: list, margin_mm: float = FENCE_MARGIN_MM) -> list[NetRequest]:
    """One request per net, in first-appearance order: the fence is the bounding box of all its
    stages grown by the margin, the layers are the ones its stages use (first use first)."""
    by_net: dict[int, dict] = {}
    for t in tasks:
        d = by_net.setdefault(int(t.net_code), {"boxes": [], "layers": []})
        for s in t.stages:
            x1, y1, x2, y2 = s.bbox
            d["boxes"].append([min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)])
            if s.layer not in d["layers"]:
                d["layers"].append(s.layer)
    out = []
    for net, d in by_net.items():
        if not d["boxes"]:
            out.append(NetRequest(net))
            continue
        box = [min(b[0] for b in d["boxes"]), min(b[1] for b in d["boxes"]),
               max(b[2] for b in d["boxes"]), max(b[3] for b in d["boxes"])]
        out.append(NetRequest(net, fence=expand(box, margin_mm), layers=list(d["layers"])))
    return out


def edge_joined(session, task, tol: float = 1e-3) -> bool:
    """A source anchor and a target anchor of the edge sit in one copper group."""
    targets = [(float(a["x_mm"]), float(a["y_mm"])) for a in task.target_anchors]
    for a in task.source_anchors:
        layer = a["layers"][0] if a.get("layers") else task.stages[0].layer
        for x, y, _l in session.driver.connected_points(float(a["x_mm"]), float(a["y_mm"]), layer):
            if any(abs(x - tx) <= tol and abs(y - ty) <= tol for tx, ty in targets):
                return True
    return False


def resolve_routing(session, routing: str) -> bool:
    """Whether the net-level stage runs: ``hops`` never, ``auto`` when the engine can,
    ``router`` always — and an engine that cannot is an error, not a silent downgrade."""
    if routing not in ROUTING_MODES:
        raise ValueError(f"routing must be one of {ROUTING_MODES}, got {routing!r}")
    if routing == "hops":
        return False
    if session.supports("autoroute"):
        return True
    if routing == "router":
        raise RoutingUnavailable(f"--routing router: engine {session.engine_name!r} has no autorouter available "
                                 f"on this board (use --routing auto or hops)")
    return False


class NetStage:
    def __init__(self, session, *, frozen: list[int], work_set: list[int], rounds: int | None = None,
                 retries_per_net: int = 1, timeout_s: float = 600.0, strict: bool = False,
                 margin_mm: float = FENCE_MARGIN_MM) -> None:
        self.session = session
        self.frozen = [int(c) for c in frozen]
        self.work_set = [int(c) for c in work_set]
        self.rounds = rounds                       # total router calls at most (None: no total cap)
        self.retries_per_net = int(retries_per_net)
        self._retried: dict[int, int] = {}
        self.timeout_s = float(timeout_s)
        self.strict = bool(strict)                 # --routing router: an unavailable router ends the run
        self.margin_mm = float(margin_mm)
        self.disabled = ""                         # why the stage stopped calling the router ("" = still on)
        self.report: dict = {"calls": 0, "wall_s": 0.0, "passes": []}

    def _protected(self, requested: list[int]) -> list[int]:
        want = set(requested)
        return sorted(set(self.frozen) | {int(c) for c in self.session.driver.nets() if int(c) not in want and int(c) > 0})

    def _call(self, kind: str, nets: list[NetRequest], tasks: list) -> dict:
        req = AutorouteRequest(nets=nets, protected=self._protected([n.net_code for n in nets]), timeout_s=self.timeout_s)
        res = self.session.autoroute(req)
        self.report["calls"] += 1
        self.report["wall_s"] = round(self.report["wall_s"] + res.wall_s, 3)
        if not res.ok and res.reason.startswith(UNAVAILABLE):
            if self.strict:
                raise RoutingUnavailable(f"--routing router: {res.reason}")
            self.disabled = res.reason                 # auto mode: go on with hops, say so in the report
        want = {n.net_code for n in nets}
        out = {"kind": kind, "ok": res.ok, "rolled_back": res.rolled_back, "reason": res.reason, "wall_s": res.wall_s,
               "log_path": res.log_path, "nets": [r.__dict__ for r in res.nets],
               "edges_joined": [t.task_id for t in tasks if int(t.net_code) in want and edge_joined(self.session, t)]}
        self.report["passes"].append(out)
        return out

    def _budget_left(self) -> bool:
        return not self.disabled and (self.rounds is None or self.report["calls"] < self.rounds)

    def run(self, tasks: list) -> dict | None:
        """First pass: every net of the plan in one request (frozen nets left out)."""
        nets = [n for n in net_requests(tasks, self.margin_mm) if n.net_code not in set(self.frozen)]
        if not nets or not self._budget_left():
            return None
        return self._call("first", nets, tasks)

    def retry(self, tasks: list) -> list[dict]:
        """After a replan: the re-planned edges' nets, one request each."""
        out = []
        for n in net_requests(tasks, self.margin_mm):
            if n.net_code in set(self.frozen) or not self._budget_left():
                continue
            if self._retried.get(n.net_code, 0) >= self.retries_per_net:
                continue                               # this net had its retry: the hops take it from here
            mine = [t for t in tasks if int(t.net_code) == n.net_code]
            if all(edge_joined(self.session, t) for t in mine):
                continue
            self._retried[n.net_code] = self._retried.get(n.net_code, 0) + 1
            out.append(self._call("retry", [n], mine))
        return out
