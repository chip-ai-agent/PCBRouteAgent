"""Net-level stage (loop/netstage.py) and ``--routing``, on the sim engine."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from route_agent.core.session import BoardSession
from route_agent.core.types import AutorouteRequest, AutorouteResult, NetRequest
from route_agent.engines.sim.driver import SimDriver
from route_agent.loop.netstage import FENCE_MARGIN_MM, NetStage, RoutingUnavailable, net_requests, resolve_routing
from route_agent.schema.tasks import DetailedSubtask, StageSpec
from route_agent.testing.conformance import standard_sim_board


def task(tid, net, stages, src=(2, 2), dst=(18, 2)):
    anchors = lambda p: [{"pad_id": "x", "x_mm": float(p[0]), "y_mm": float(p[1]), "layers": ["TOP", "BOTTOM"]}]  # noqa: E731
    return DetailedSubtask(task_id=tid, net_code=net, net_name=f"N{net}", source_cluster="a", target_cluster="b",
                           source_anchors=anchors(src), target_anchors=anchors(dst),
                           stages=[StageSpec(f"{tid}_c{i}", layer, box) for i, (layer, box) in enumerate(stages)],
                           transitions=[], profile={}, dependencies={}, budget={})


def run_bench(board: dict, *argv) -> tuple[int, dict, str]:
    """``pipeline bench`` on a sim board; returns (exit code, bench_report or {}, stderr)."""
    from route_agent.cli.pipeline import main
    with tempfile.TemporaryDirectory() as d:
        path = Path(d, "b.simboard.json")
        path.write_text(json.dumps(board))
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            rc = main(["bench", str(path), "--out", str(Path(d, "out")), *argv])
        rep = Path(d, "out", "bench_report.json")
        return rc, (json.loads(rep.read_text()) if rep.exists() else {}), err.getvalue()


class TestNetRequests(unittest.TestCase):
    def test_net_requests_fence_and_layers(self):
        tasks = [task("e0", 1, [("TOP", [1, 1, 6, 3]), ("BOTTOM", [5, 3, 19, 1])]),
                 task("e1", 2, [("BOTTOM", [1, 9, 19, 11])]),
                 task("e2", 1, [("TOP", [10, 0, 12, 8])])]
        reqs = net_requests(tasks)
        self.assertEqual([r.net_code for r in reqs], [1, 2])
        m = FENCE_MARGIN_MM
        self.assertEqual(reqs[0].fence, [1 - m, 0 - m, 19 + m, 8 + m])
        self.assertEqual((reqs[0].layers, reqs[1].layers), (["TOP", "BOTTOM"], ["BOTTOM"]))
        self.assertEqual(net_requests(tasks, margin_mm=0.0)[1].fence, [1, 9, 19, 11])

    def test_resolve_routing_table(self):
        plain = BoardSession(SimDriver(standard_sim_board()))
        router = BoardSession(SimDriver(standard_sim_board(autoroute=True)))
        self.assertEqual([resolve_routing(plain, m) for m in ("hops", "auto")], [False, False])
        self.assertEqual([resolve_routing(router, m) for m in ("hops", "auto", "router")], [False, True, True])
        with self.assertRaisesRegex(RoutingUnavailable, "no autorouter"):
            resolve_routing(plain, "router")
        with self.assertRaises(ValueError):
            resolve_routing(plain, "fast")


class TestSessionAutoroute(unittest.TestCase):
    def setUp(self):
        self.s = BoardSession(SimDriver(standard_sim_board(autoroute=True)))
        self.code = {n: c for c, n in self.s.driver.nets().items()}

    def test_session_refuses_without_capability(self):
        s = BoardSession(SimDriver(standard_sim_board()))
        res = s.autoroute(AutorouteRequest(nets=[NetRequest(1)]))
        self.assertEqual((res.ok, res.reason.startswith("unsupported")), (False, True))
        self.assertEqual(s.tracks(), [])

    def test_autoroute_routes_and_reports_per_net(self):
        rev = self.s.state.revision
        res = self.s.autoroute(AutorouteRequest(nets=[NetRequest(c) for c in sorted(self.code.values())]))
        self.assertTrue(res.ok, res.reason)
        self.assertEqual([(r.status, r.groups_after) for r in res.nets], [("routed", 1)] * 3)
        self.assertEqual([r.groups_before for r in res.nets], [2, 2, 3])
        self.assertTrue(all(r.tracks_added >= 1 for r in res.nets))
        self.assertEqual((self.s.state.revision, self.s.log.by_name["autoroute"]), (rev + 1, 1))

    def test_fence_and_layers_are_respected(self):
        n1 = self.code["N1"]
        res = self.s.autoroute(AutorouteRequest(nets=[NetRequest(n1, fence=[0, 0, 20, 4], layers=["BOTTOM"])]))
        self.assertEqual(res.nets[0].status, "routed")
        for t in self.s.tracks(n1):
            self.assertEqual(t.layer, "BOTTOM")
            self.assertTrue(max(t.y1_mm, t.y2_mm) <= 4.0)
        # a fence the route cannot fit in: nothing is routed, nothing is left behind
        n2 = self.code["N2"]
        res = self.s.autoroute(AutorouteRequest(nets=[NetRequest(n2, fence=[0, 9, 10, 11])]))
        self.assertEqual((res.ok, res.nets[0].status, self.s.tracks(n2)), (True, "failed", []))

    def _session_with(self, autoroute):
        class Driver(SimDriver):
            def capabilities(self):
                return frozenset(set(self.CAPABILITIES) | {"autoroute"})
        Driver.autoroute = autoroute
        s = BoardSession(Driver(standard_sim_board()))
        code = {n: c for c, n in s.driver.nets().items()}
        for net, a, b in (("N1", (2, 2), (18, 2)), ("N2", (2, 10), (18, 10))):
            s.select_net(code[net]); s.start_route(*a, "TOP"); s.route_to(*b); s.end_net()
        return s, code

    def test_protected_net_change_rolls_back(self):
        def autoroute(drv, request):
            drv.delete_net_routing([request.protected[0]])            # a router that moves what it must not
            return drv.kit_autoroute(request)
        s, code = self._session_with(autoroute)
        before = s._copper_signature(code.values())
        res = s.autoroute(AutorouteRequest(nets=[NetRequest(code["N3"])], protected=[code["N1"], code["N2"]]))
        self.assertEqual((res.ok, res.rolled_back), (False, True))
        self.assertIn("protected nets changed", res.reason)
        self.assertEqual(s._copper_signature(code.values()), before)
        self.assertEqual(res.nets[0].status, "failed")

    def test_worse_connectivity_rolls_back(self):
        def autoroute(drv, request):
            drv.delete_net_routing([request.nets[0].net_code])        # rips the net up and adds nothing
            return AutorouteResult(ok=True)
        s, code = self._session_with(autoroute)
        before = s._copper_signature(code.values())
        res = s.autoroute(AutorouteRequest(nets=[NetRequest(code["N1"])]))
        self.assertEqual((res.ok, res.rolled_back), (False, True))
        self.assertIn("worse connected", res.reason)
        self.assertEqual(s._copper_signature(code.values()), before)

    def test_engine_exception_is_a_failed_transaction(self):
        def autoroute(drv, request):
            drv.delete_net_routing([request.nets[0].net_code])
            raise RuntimeError("router crashed")
        s, code = self._session_with(autoroute)
        before = s._copper_signature(code.values())
        res = s.autoroute(AutorouteRequest(nets=[NetRequest(code["N1"])]))
        self.assertEqual((res.ok, res.rolled_back, "router crashed" in res.reason), (False, True, True))
        self.assertEqual(s._copper_signature(code.values()), before)


class TestStageInTheLoop(unittest.TestCase):
    def test_stage_then_hops_on_sim(self):
        rc, rep, _err = run_bench(standard_sim_board(autoroute=True))
        ex = rep["execution"]
        self.assertEqual((rc, ex["routing"]["mode"], ex["routing"]["autoroute"], ex["routing"]["downgraded"]), (0, "auto", True, ""))
        self.assertEqual((len(ex["final"]["done"]), ex["final"]["failed"]), (4, []))
        self.assertEqual(ex["adapter_calls"].get("route_to", 0) + ex["adapter_calls"].get("finish", 0), 0)   # the router did it all
        self.assertEqual(ex["routing"]["stage"]["calls"], 1)
        self.assertEqual(len(ex["routing"]["stage"]["passes"][0]["edges_joined"]), 4)
        self.assertEqual((rep["summary"]["routing"]["calls"], rep["summary"]["score"]["clean_pass"]), (1, True))

    def test_hops_mode_ignores_the_router(self):
        rc, rep, _err = run_bench(standard_sim_board(autoroute=True), "--routing", "hops")
        ex = rep["execution"]
        self.assertEqual((rc, ex["routing"]["autoroute"], ex["routing"]["stage"]), (0, False, None))
        self.assertEqual(len(ex["final"]["done"]), 4)
        self.assertGreater(ex["adapter_calls"].get("finish", 0), 0)
        self.assertNotIn("autoroute", ex["adapter_calls"])

    def test_engines_without_autoroute_behave_as_before(self):
        _rc, auto, _ = run_bench(standard_sim_board())
        _rc, hops, _ = run_bench(standard_sim_board(), "--routing", "hops")
        for key in ("final", "budget", "adapter_calls"):
            self.assertEqual(auto["execution"][key], hops["execution"][key], key)
        self.assertEqual([t["outcome"] for t in auto["execution"]["tasks"]], [t["outcome"] for t in hops["execution"]["tasks"]])
        self.assertFalse(auto["execution"]["routing"]["autoroute"])

    def test_router_mode_without_capability_exits_2(self):
        rc, rep, err = run_bench(standard_sim_board(), "--routing", "router")
        self.assertEqual((rc, rep), (2, {}))
        self.assertIn("no autorouter", err)
        self.assertNotIn("Traceback", err)

    def test_rounds_cap_stops_retries(self):
        s = BoardSession(SimDriver(standard_sim_board(autoroute=True)))
        code = {n: c for c, n in s.driver.nets().items()}
        t1 = task("e0", code["N1"], [("TOP", [9, 1, 10, 3])])            # a fence nothing fits in: stays open
        stage = NetStage(s, frozen=[], work_set=list(code.values()), rounds=2)
        self.assertEqual(stage.run([t1])["edges_joined"], [])
        self.assertEqual(len(stage.retry([t1])), 1)
        self.assertEqual(stage.retry([t1]), [])                          # cap of 2 calls reached
        self.assertEqual(stage.report["calls"], 2)

    def test_one_retry_per_net_and_other_nets_keep_theirs(self):
        s = BoardSession(SimDriver(standard_sim_board(autoroute=True)))
        code = {n: c for c, n in s.driver.nets().items()}
        t1 = task("e0", code["N1"], [("TOP", [9, 1, 10, 3])])            # stays open whatever the router does
        t2 = task("e1", code["N2"], [("TOP", [9, 9, 10, 11])], (2, 10), (18, 10))
        stage = NetStage(s, frozen=[], work_set=list(code.values()))
        stage.run([t1, t2])
        self.assertEqual([len(stage.retry([t1])) for _ in range(4)], [1, 0, 0, 0])   # N1: one retry, then hops
        self.assertEqual(len(stage.retry([t2])), 1)                                   # N2 still has its own
        self.assertEqual([p["kind"] for p in stage.report["passes"]], ["first", "retry", "retry"])

    def test_retry_skips_joined_edges_and_protects_the_rest(self):
        s = BoardSession(SimDriver(standard_sim_board(autoroute=True)))
        code = {n: c for c, n in s.driver.nets().items()}
        t1 = task("e0", code["N1"], [("TOP", [1, 1, 19, 3])])
        stage = NetStage(s, frozen=[code["N2"]], work_set=list(code.values()))
        first = stage.run([t1, task("e1", code["N2"], [("TOP", [1, 9, 19, 11])], (2, 10), (18, 10))])
        self.assertEqual(first["edges_joined"], ["e0"])                   # the frozen net was left out
        self.assertEqual([r["net_code"] for r in first["nets"]], [code["N1"]])
        self.assertEqual(stage.retry([t1]), [])                          # already joined: no call

    def test_unavailable_router_downgrades_or_fails(self):
        class Driver(SimDriver):
            def capabilities(self):
                return frozenset(set(self.CAPABILITIES) | {"autoroute"})

            def autoroute(self, request):
                return AutorouteResult(ok=False, reason="unavailable: no router license")
        t1 = task("e0", 1, [("TOP", [1, 1, 19, 3])])
        stage = NetStage(BoardSession(Driver(standard_sim_board())), frozen=[], work_set=[1])
        stage.run([t1])
        self.assertEqual((stage.disabled, stage.retry([t1])), ("unavailable: no router license", []))
        strict = NetStage(BoardSession(Driver(standard_sim_board())), frozen=[], work_set=[1], strict=True)
        with self.assertRaisesRegex(RoutingUnavailable, "no router license"):
            strict.run([t1])


if __name__ == "__main__":
    unittest.main()
