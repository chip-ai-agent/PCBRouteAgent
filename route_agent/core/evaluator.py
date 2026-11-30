"""Scoring a saved board.

An :class:`Evaluator` turns a routed board file into the result dict the CLI tabulates. Every
engine may ship its own (the KiCad engine ships PCBWorld's benchmark evaluator); engines without
one get :class:`SessionEvaluator`, which re-opens the saved board in a fresh driver and measures
it through the driver interface alone, so the numbers mean the same thing on every engine.

Result keys every evaluator returns (others are free): ``source``, ``board``, ``project``,
``success``, ``clean_pass``, ``routability``, ``edges_total``, ``edges_routed``,
``edges_remaining``, ``pad_groups_remaining``, ``drv_errors_only``, ``drv_unconnected``,
``drv_rule_errors``, ``wirelength_mm``, ``via_count``, ``track_count``.
"""
from __future__ import annotations

import math
from typing import Protocol, runtime_checkable

COMMON_KEYS = ("source", "board", "project", "success", "clean_pass", "routability", "edges_total",
               "edges_routed", "edges_remaining", "pad_groups_remaining", "drv_errors_only",
               "drv_unconnected", "drv_rule_errors", "wirelength_mm", "via_count", "track_count")


@runtime_checkable
class Evaluator(Protocol):
    def score(self, board_path: str, project_path: str | None = None, *, baseline: dict | None = None,
              **options) -> dict:
        """Score a saved board. ``baseline`` carries facts about the unrouted board the saved file
        no longer shows (``edges_total``: connections that were missing before routing). Options an
        evaluator does not know are ignored. An evaluator may also define ``headline(score) -> str``
        (one log line); the default is ``core.evaluator.headline``."""


def measure_session(session, *, baseline: dict | None = None, source: str = "session") -> dict:
    """Engine-neutral measurement of the board a session has open."""
    d = session.driver
    d.refresh_connectivity()
    groups = d.pad_groups()
    routable = set(d.routable_nets())
    remaining = sum(max(0, int(groups.get(n, 1)) - 1) for n in routable)
    total = int((baseline or {}).get("edges_total") or 0) or None
    tracks, vias = d.tracks(), d.vias()
    drc = session.run_drc(None)
    wl = sum(math.hypot(t.x2_mm - t.x1_mm, t.y2_mm - t.y1_mm) for t in tracks)
    by_type: dict[str, int] = {}
    for v in drc["violations"]:
        if v["severity"] == "error" and not v["unconnected"]:
            by_type[v["error_type"]] = by_type.get(v["error_type"], 0) + 1
    connected = remaining == 0
    return {
        "source": source, "success": connected, "clean_pass": connected and drc["errors"] == 0,
        "routability": (round((total - min(remaining, total)) / total, 6) if total else (1.0 if connected else None)),
        "potential_gain": None,
        "edges_total": total, "edges_routed": (total - min(remaining, total)) if total else None,
        "edges_remaining": remaining,
        "pad_groups_remaining": sum(int(groups.get(n, 1)) for n in routable),
        "drv_errors_only": drc["errors"] + remaining, "drv_unconnected": remaining, "drv_rule_errors": drc["errors"],
        "track_angle_drv": None, "wirelength_mm": round(wl, 3), "via_count": len(vias), "track_count": len(tracks),
        "errors_by_type": [{"error_type": k, "count": n} for k, n in sorted(by_type.items())],
    }


class SessionEvaluator:
    """Default evaluator: re-open the saved board with the engine's own driver and measure
    connectivity, DRC, wirelength and vias through the driver interface."""

    def __init__(self, engine: str, **open_options) -> None:
        self.engine = engine
        self.open_options = open_options

    def score(self, board_path: str, project_path: str | None = None, *, baseline: dict | None = None,
              **options) -> dict:
        from route_agent.core.registry import open_session
        session = open_session(board_path, project_path, engine=self.engine, **self.open_options)
        try:
            out = measure_session(session, baseline=baseline, source=f"session:{self.engine}")
        finally:
            session.close()
        out["board"], out["project"] = str(board_path), str(project_path) if project_path else None
        return out


def headline(o: dict) -> str:
    """One line for logs."""
    return (f"{o.get('source')}: edges {o.get('edges_routed')}/{o.get('edges_total')}, "
            f"DRV errors {o.get('drv_errors_only')} (unconnected {o.get('drv_unconnected')}, rule {o.get('drv_rule_errors')}), "
            f"wirelength {o.get('wirelength_mm')} mm, vias {o.get('via_count')}, routability {o.get('routability')}, "
            f"success={o.get('success')}, clean_pass={o.get('clean_pass')}")
