"""Build the structured ``Snapshot`` from a live board (through a ``BoardSession``).

Cluster ids are deterministic: within a net, clusters are ordered by their lexicographically
smallest pad id (``RF1:6`` < ``U1:20``), so ``cluster:24:0`` is stable across rebuilds of the
same board state and both roles can refer to it.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from route_agent.core.registry import open_session
from route_agent.core.session import BoardSession
from route_agent.schema.snapshot import (
    Anchor, BoardRef, Cluster, ExecutionContext, Geometry, NetConnectivity, PadRec, RuleContext, Snapshot,
)


def file_sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _rules_hash(rules: dict) -> str:
    return hashlib.sha256(json.dumps(rules, sort_keys=True).encode()).hexdigest()[:16]


def _cluster_pads(session: BoardSession, pads: list[PadRec]) -> list[list[PadRec]]:
    """Union pads of one net by the engine's committed connectivity (``get_connected_points``)."""
    parent = list(range(len(pads)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    key_to_pad: dict[tuple[float, float], int] = {}
    for i, p in enumerate(pads):
        key_to_pad[(round(p.x_mm, 4), round(p.y_mm, 4))] = i
    for i, p in enumerate(pads):
        layer = p.layers[0] if p.layers else session.layers.top
        for x, y, _l in session.connected_points(p.x_mm, p.y_mm, layer):
            j = key_to_pad.get((round(x, 4), round(y, 4)))
            if j is not None:
                union(i, j)
    groups: dict[int, list[PadRec]] = {}
    for i, p in enumerate(pads):
        groups.setdefault(find(i), []).append(p)
    clusters = [sorted(g, key=lambda p: p.id) for g in groups.values()]
    clusters.sort(key=lambda g: g[0].id)
    return clusters


def build_snapshot(session: BoardSession, *, board_id: str, board_path: str, project_path: str,
                   work_set_names: list[str] | None = None, work_set_codes: list[int] | None = None,
                   preparation: str = "", frozen_scope: list[int] | None = None) -> Snapshot:
    d = session.driver
    d.refresh_connectivity()
    names = d.nets()                                # net_code -> name
    pads = d.pads()
    tracks, vias = d.tracks(), d.vias()
    geometry = Geometry(layer_names=list(session.layers.names), outline_bbox=d.board_bbox(),
                        outline=d.board_outline(), footprints=d.footprints(), pads=pads, tracks=tracks, vias=vias,
                        keepouts=d.keepouts(), protected=[])

    # work set
    work: set[int] = set(work_set_codes or [])
    if work_set_names:
        inv = {v: k for k, v in names.items()}
        for n in work_set_names:
            if n not in inv:
                raise KeyError(f"net {n!r} not on board")
            work.add(inv[n])

    routable = set(d.routable_nets())
    ratsnest = d.ratsnest()
    groups = d.pad_groups()
    conn: list[NetConnectivity] = []
    for code in sorted(routable | work):
        npads = [p for p in pads if p.net_code == code and p.pad_type != "np_thru_hole"]
        clusters = []
        for k, grp in enumerate(_cluster_pads(session, npads)):
            clusters.append(Cluster(id=f"cluster:{code}:{k}", net_code=code,
                                    anchors=[Anchor(p.id, p.x_mm, p.y_mm, list(p.layers)) for p in grp]))
        edges = [[r.x1_mm, r.y1_mm, r.x2_mm, r.y2_mm] for r in ratsnest if r.net_code == code]
        conn.append(NetConnectivity(net_code=code, net_name=names.get(code, ""), clusters=clusters,
                                    remaining_edges=edges, pad_groups=int(groups.get(code, len(clusters))),
                                    in_work_set=code in work))

    info = d.info()
    dr = d.design_rules()
    net_rules = [session.net_rule(c.net_code, c.net_name) for c in conn]
    rules = RuleContext(net_rules=net_rules, min_track_width_mm=dr.min_track_width_mm,
                        min_clearance_mm=dr.min_clearance_mm, min_via_diameter_mm=dr.min_via_diameter_mm,
                        copper_edge_clearance_mm=dr.copper_edge_clearance_mm,
                        profiles={k: dict(v) for k, v in dr.profiles.items()},
                        checker_coverage=list(dr.checker_coverage), source=info.rules_source)
    rules_hash = _rules_hash({"profiles": rules.profiles, "min": [rules.min_track_width_mm, rules.min_clearance_mm]})
    input_hash = file_sha256(board_path) if Path(board_path).is_file() else ""
    snap_id = hashlib.sha256(f"{input_hash}:{rules_hash}:{len(tracks)}:{len(vias)}:{session.state.revision}".encode()).hexdigest()[:12]
    board = BoardRef(board_id=board_id, board_path=str(board_path), project_path=str(project_path or ""),
                     snapshot_id=snap_id, revision=session.state.revision, input_hash=input_hash,
                     rules_hash=rules_hash, engine_version=info.version, preparation=preparation,
                     extra={"built_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "copper_layers": len(session.layers),
                            "engine": info.engine})
    execution = ExecutionContext(capabilities=session.capabilities(), frozen_scope=sorted(frozen_scope or []),
                                 budget_remaining={})
    return Snapshot(board=board, geometry=geometry, connectivity=conn, rules=rules, views=[],
                    execution=execution, work_set=sorted(work))


def open_board(board_path: str, project_path: str | None = None, *, engine: str | None = None, **options) -> BoardSession:
    """Open a board in its routing engine (see ``core.registry.resolve_engine``)."""
    return open_session(board_path, project_path, engine=engine, **options)
