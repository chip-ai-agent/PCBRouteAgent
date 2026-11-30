"""Raw-copper kit (engines/kit): behaviours every engine built on it inherits. On the sim engine."""
from __future__ import annotations

import unittest

from route_agent.core.session import BoardSession
from route_agent.core.types import AutorouteRequest, NetRequest
from route_agent.engines.kit import AddResult
from route_agent.engines.sim.driver import SimDriver
from route_agent.testing.conformance import standard_sim_board


def session(board=None, cls=SimDriver):
    s = BoardSession(cls(board or standard_sim_board()))
    return s, {n: c for c, n in s.driver.nets().items()}


class TestKit(unittest.TestCase):
    def test_a_track_passing_over_a_pad_connects_it(self):
        board = standard_sim_board(tracks=[{"net": "N3", "layer": "TOP", "x1": 2, "y1": 18, "x2": 18, "y2": 18, "width": 0.2}])
        s, code = session(board)
        self.assertEqual(s.inspect_net(code["N3"])["pad_groups"], 1)            # the middle pad at (10, 18) is on the track
        board["tracks"][0]["layer"] = "BOTTOM"
        board["pads"][5]["layers"] = ["TOP"]                                    # ... unless it is not on that layer
        s, code = session(board)
        self.assertEqual(s.inspect_net(code["N3"])["pad_groups"], 2)

    def test_a_track_passing_over_a_via_connects_it(self):
        board = standard_sim_board(
            tracks=[{"net": "N1", "layer": "TOP", "x1": 2, "y1": 2, "x2": 10, "y2": 2, "width": 0.2},
                    {"net": "N1", "layer": "BOTTOM", "x1": 6, "y1": 2, "x2": 18, "y2": 2, "width": 0.2}],
            vias=[{"net": "N1", "x": 6, "y": 2, "diameter": 0.6, "drill": 0.3}])
        s, code = session(board)
        self.assertEqual(s.inspect_net(code["N1"])["pad_groups"], 1)

    def test_zero_length_hop_commits_nothing(self):
        s, code = session()
        s.select_net(code["N1"])
        s.start_route(2.0, 2.0, "TOP")
        out = s.route_to(2.0, 2.0)
        self.assertEqual((out["ok"], out["native_reason"], s.tracks(), s.is_routing()), (False, "zero_length", [], False))

    def test_engine_failure_mid_hop_leaves_nothing_behind(self):
        class Flaky(SimDriver):
            calls = 0

            def _add_track(self, *a):
                Flaky.calls += 1
                if Flaky.calls == 2:
                    raise RuntimeError("engine went away")
                return AddResult(self._new_handle())
        s, code = session(cls=Flaky)
        s.select_net(code["N1"])
        s.start_route(2.0, 2.0, "TOP")
        with self.assertRaisesRegex(RuntimeError, "went away"):
            s.driver.route_to(18.0, 6.0, 2)                                     # a dogleg: two segments
        self.assertEqual((s.tracks(), s.is_routing()), ([], False))            # all or nothing, session idle

    def test_failed_delete_keeps_the_handles(self):
        class NoDelete(SimDriver):
            broken = True

            def _delete(self, handles):
                if NoDelete.broken:
                    raise RuntimeError("cannot delete")
        s, code = session(cls=NoDelete)
        s.select_net(code["N1"]); s.start_route(2.0, 2.0, "TOP"); s.route_to(18.0, 2.0); s.end_net()
        with self.assertRaises(RuntimeError):
            s.driver.delete_net_routing([code["N1"]])
        self.assertEqual((len(s.tracks()), len(s.driver._handles)), (1, 1))     # still known: a later delete can work
        NoDelete.broken = False
        self.assertEqual((s.delete_net_routing([code["N1"]])["removed"], s.tracks(), s.driver._handles), (1, [], {}))

    def test_kit_autoroute_keeps_the_callers_settings(self):
        s, code = session(standard_sim_board(autoroute=True))
        s.apply_profile({"name": "x", "track_width_mm": 0.5, "via_diameter_mm": 0.8, "via_drill_mm": 0.4})
        self.assertTrue(s.autoroute(AutorouteRequest(nets=[NetRequest(code["N2"])])).ok)
        s.select_net(code["N1"]); s.start_route(2.0, 2.0, "TOP"); s.route_to(18.0, 2.0)
        self.assertEqual([t.width_mm for t in s.tracks(code["N1"])], [0.5])

    def test_failed_restore_is_not_reported_as_rolled_back(self):
        class Broken(SimDriver):
            def capabilities(self):
                return frozenset(set(self.CAPABILITIES) | {"autoroute"})

            def autoroute(self, request):
                raise RuntimeError("router crashed")

            def restore(self, handle):
                raise RuntimeError("cannot restore")
        s, code = session(cls=Broken)
        res = s.autoroute(AutorouteRequest(nets=[NetRequest(code["N1"])]))
        self.assertEqual((res.ok, res.rolled_back), (False, False))
        self.assertIn("restoring the board failed", res.reason)
        self.assertEqual(s.driver._ckpts, {})                                   # the checkpoint is released anyway


if __name__ == "__main__":
    unittest.main()
