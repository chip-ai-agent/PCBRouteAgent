"""Driver conformance suite: what every routing engine must do, as a reusable test mixin.

    class MyEngineConformance(DriverConformance, unittest.TestCase):
        def make_session(self):
            return BoardSession(MyDriver(<the standard conformance board in my tool's format>))

The standard conformance board (describe it in your tool's own format): 20 x 20 mm, two copper
layers, every pad a 1 x 1 mm through-hole pad, default profile track 0.2 / clearance 0.2 mm::

    N1   (2, 2)   (18, 2)
    N2   (2, 10)  (18, 10)
    N3   (2, 18)  (10, 18)  (18, 18)

Coordinates are in the canonical frame (mm, y down). ``standard_sim_board`` and
``standard_allegro_board`` are that board for the two built-in raw-copper engines.
"""
from __future__ import annotations

import os
import tempfile

from route_agent.core.driver import ALL_CAPABILITIES, OPTIONAL_CAPABILITIES, REQUIRED_CAPABILITIES
from route_agent.core.types import AutorouteRequest, NetRequest, TrackRec

STANDARD_PADS = [("A", "1", 2.0, 2.0, "N1"), ("B", "1", 18.0, 2.0, "N1"),
                 ("C", "1", 2.0, 10.0, "N2"), ("D", "1", 18.0, 10.0, "N2"),
                 ("E", "1", 2.0, 18.0, "N3"), ("F", "1", 10.0, 18.0, "N3"), ("G", "1", 18.0, 18.0, "N3")]
SIZE_MM = 20.0
MIL = 0.0254


def standard_sim_board(**extra) -> dict:
    return {"name": "conformance", "layers": ["TOP", "BOTTOM"], "bbox": [0, 0, SIZE_MM, SIZE_MM],
            "rules": {"profiles": {"Default": {"track_width_mm": 0.2, "clearance_mm": 0.2,
                                               "via_diameter_mm": 0.6, "via_drill_mm": 0.3}}},
            "pads": [{"ref": r, "pad": p, "x": x, "y": y, "net": n, "w": 1.0, "h": 1.0} for r, p, x, y, n in STANDARD_PADS],
            **extra}


def standard_allegro_board(**extra) -> dict:
    """The same board the way Allegro holds it: mils, y up (so canonical y = -y_user)."""
    side = SIZE_MM / MIL
    return {"design": "conformance", "units": "mils", "layers": ["TOP", "BOTTOM"], "extents": [0.0, -side, side, 0.0],
            "line_width": 0.2 / MIL, "spacing": 0.2 / MIL, "padstacks": [["VIA24", 0.6 / MIL, 0.3 / MIL]],
            "pins": [[r, p, x / MIL, -y / MIL, n, 1.0 / MIL, 1.0 / MIL, "thru", ["TOP", "BOTTOM"]] for r, p, x, y, n in STANDARD_PADS],
            "clines": [], "vias": [], "drc_zones": [], **extra}


class DriverConformance:
    """Mix into a ``unittest.TestCase`` and implement ``make_session``."""

    #: False for a test double whose DRC does not report missing connections
    drc_reports_unconnected = True

    def make_session(self):
        raise NotImplementedError

    def setUp(self):
        self.s = self.make_session()
        self.addCleanup(self.s.close)
        self.code = {name: code for code, name in self.s.driver.nets().items()}
        self.top, self.bottom = self.s.layers.top, self.s.layers.bottom

    def _route(self, net: str, a, b, layer=None) -> dict:
        self.assertTrue(self.s.select_net(self.code[net])["ok"])
        self.assertTrue(self.s.start_route(a[0], a[1], layer or self.top)["ok"])
        out = self.s.route_to(b[0], b[1])
        self.s.end_net()
        return out

    def _groups(self, net: str) -> int:
        return self.s.inspect_net(self.code[net])["pad_groups"]

    # -- declaration -----------------------------------------------------------
    def test_capabilities_are_declared_and_known(self):
        caps = set(self.s.capabilities())
        self.assertFalse(REQUIRED_CAPABILITIES - caps, "required capabilities missing")
        self.assertFalse(caps - ALL_CAPABILITIES, "unknown capability names")

    def test_undeclared_optional_tools_are_refused(self):
        s = self.s
        calls = {"route_via": lambda: s.route_via(1, 1), "finish": lambda: s.finish(), "undo_last": s.undo_last,
                 "flip_posture": s.flip_posture, "set_corner_mode": lambda: s.set_corner_mode(0),
                 "lock_net": lambda: s.lock_net(self.code["N1"]), "cleanup": s.cleanup,
                 "delete_segment": lambda: s.delete_segment(TrackRec(0, 0, 1, 1, 0.2, self.top, self.code["N1"])),
                 "autoroute": lambda: s.autoroute(AutorouteRequest(nets=[NetRequest(self.code["N1"])])).__dict__}
        for cap in sorted(OPTIONAL_CAPABILITIES - set(s.capabilities())):
            if cap in calls:
                out = calls[cap]()
                self.assertFalse(out["ok"], cap)
                self.assertTrue(out.get("unsupported") or "unsupported" in str(out.get("reason", "")), cap)

    def test_declared_optional_tools_are_served(self):
        """A capability that is declared must not be answered with "unsupported"."""
        s, n1 = self.s, self.code["N1"]
        s.select_net(n1)
        self.assertTrue(s.start_route(2.0, 2.0, self.top)["ok"])
        in_session = {"flip_posture": s.flip_posture, "undo_last": s.undo_last}
        idle = {"set_corner_mode": lambda: s.set_corner_mode(0), "lock_net": lambda: s.lock_net(n1),
                "cleanup": lambda: s.cleanup(dry_run=True)}
        for cap, call in in_session.items():
            if s.supports(cap):
                self.assertFalse(call().get("unsupported"), cap)
        s.cancel()
        for cap, call in idle.items():
            if s.supports(cap):
                out = call()
                self.assertFalse(out.get("unsupported"), cap)
                self.assertTrue(out["ok"], (cap, out))

    # -- board model -----------------------------------------------------------
    def test_board_model_is_in_the_canonical_frame(self):
        d = self.s.driver
        self.assertEqual(len(self.s.layers), 2)
        self.assertEqual(sorted(d.nets().values()), ["N1", "N2", "N3"])
        self.assertEqual(d.routable_nets(), set(self.code.values()))
        got = sorted((round(p.x_mm, 3), round(p.y_mm, 3), p.net_name) for p in d.pads())
        self.assertEqual(got, sorted((x, y, n) for _r, _p, x, y, n in STANDARD_PADS))
        for p in d.pads():
            self.assertEqual(list(p.layers), list(self.s.layers.names))
        self.assertEqual([round(v, 2) for v in d.board_bbox()], [0.0, 0.0, SIZE_MM, SIZE_MM])
        d.refresh_connectivity()
        groups = d.pad_groups()
        self.assertEqual({n: groups[c] for n, c in self.code.items()}, {"N1": 2, "N2": 2, "N3": 3})
        self.assertEqual(len(d.ratsnest()), 4)
        name, dims = d.net_profile(self.code["N1"])
        self.assertTrue(name)
        self.assertEqual((dims["track_width_mm"], dims["clearance_mm"]), (0.2, 0.2))

    # -- the hop contract ------------------------------------------------------
    def test_hop_commits_and_leaves_the_session_idle(self):
        rev = self.s.state.revision
        out = self._route("N1", (2, 2), (18, 2))
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["native_reason"], "")
        self.assertFalse(self.s.is_routing())
        self.assertEqual(self._groups("N1"), 1)
        self.assertGreater(self.s.state.revision, rev)
        self.assertTrue(all(t.layer == self.top and t.net_code == self.code["N1"] for t in self.s.tracks()))

    def test_failed_start_adds_nothing(self):
        self.assertTrue(self.s.select_net(self.code["N1"])["ok"])
        self.assertFalse(self.s.start_route(5.0, 5.0, self.top)["ok"])
        self.assertFalse(self.s.is_routing())
        self.assertEqual(self.s.tracks(), [])

    def test_route_to_without_a_session_is_refused(self):
        self.assertFalse(self.s.route_to(5.0, 5.0)["ok"])

    def test_select_net_refuses_a_routed_net(self):
        self.assertTrue(self._route("N1", (2, 2), (18, 2))["ok"])
        self.assertFalse(self.s.select_net(self.code["N1"])["ok"])

    def test_connected_points_follow_the_copper(self):
        pts = lambda: {(round(x, 3), round(y, 3)) for x, y, _l in self.s.connected_points(2.0, 2.0, self.top)}
        self.assertNotIn((18.0, 2.0), pts())
        self.assertTrue(self._route("N1", (2, 2), (18, 2))["ok"])
        self.assertIn((18.0, 2.0), pts())
        self.assertEqual(self.s.connected_points(5.0, 5.0, self.top), [])

    # -- transactions ----------------------------------------------------------
    def test_checkpoints_restore_in_any_order(self):
        ck1 = self.s.checkpoint()["handle"]
        self.assertTrue(self._route("N1", (2, 2), (18, 2))["ok"])
        ck2 = self.s.checkpoint()["handle"]
        self.assertTrue(self._route("N2", (2, 10), (18, 10))["ok"])
        self.assertTrue(self.s.rollback(ck1)["ok"])
        self.assertEqual((len(self.s.tracks()), self._groups("N1"), self._groups("N2")), (0, 2, 2))
        self.assertTrue(self.s.rollback(ck2)["ok"])
        self.assertEqual((self._groups("N1"), self._groups("N2")), (1, 2))
        self.assertIsNone(self.s.current_net)
        self.s.release_checkpoint(ck1)
        self.s.release_checkpoint(ck2)

    def test_checkpoint_needs_an_idle_session(self):
        self.s.select_net(self.code["N1"])
        self.s.start_route(2.0, 2.0, self.top)
        self.assertFalse(self.s.checkpoint()["ok"])
        self.s.cancel()
        self.assertTrue(self.s.checkpoint()["ok"])

    def test_delete_net_routing_respects_frozen_scope(self):
        self.assertTrue(self._route("N1", (2, 2), (18, 2))["ok"])
        n1 = self.code["N1"]
        self.assertFalse(self.s.delete_net_routing([n1], frozen=[n1])["ok"])
        self.assertEqual(self._groups("N1"), 1)
        out = self.s.delete_net_routing([n1])
        self.assertTrue(out["ok"])
        self.assertGreaterEqual(out["removed"], 1)
        self.assertEqual((self._groups("N1"), self.s.tracks()), (2, []))

    # -- optional capabilities ---------------------------------------------------
    def test_route_via_changes_layer(self):
        if not self.s.supports("route_via"):
            self.skipTest("engine has no route_via")
        n3 = self.code["N3"]
        self.s.select_net(n3)
        self.assertTrue(self.s.start_route(2.0, 18.0, self.top)["ok"])
        out = self.s.route_via(6.0, 18.0)
        self.assertTrue(out["ok"], out)
        self.assertFalse(self.s.is_routing())
        vx, vy = out.get("via_xy") or (6.0, 18.0)
        self.assertEqual(len(self.s.vias(n3)), 1)
        self.assertTrue(self.s.start_route(vx, vy, self.bottom)["ok"])
        self.assertTrue(self.s.route_to(10.0, 18.0)["ok"])
        self.assertEqual(self._groups("N3"), 2)
        self.assertEqual({t.layer for t in self.s.tracks(n3)}, {self.top, self.bottom})

    def test_finish_reaches_the_nearest_unconnected_pad(self):
        if not self.s.supports("finish"):
            self.skipTest("engine has no finish")
        self.s.select_net(self.code["N2"])
        self.assertTrue(self.s.start_route(2.0, 10.0, self.top)["ok"])
        self.assertTrue(self.s.finish()["ok"])
        self.assertFalse(self.s.is_routing())
        self.assertEqual(self._groups("N2"), 1)

    def test_delete_segment_removes_exactly_one_track(self):
        if not self.s.supports("delete_segment"):
            self.skipTest("engine has no delete_segment")
        self.assertTrue(self._route("N1", (2, 2), (18, 2))["ok"])
        self.assertTrue(self._route("N2", (2, 10), (18, 10))["ok"])
        n = len(self.s.tracks())
        self.assertTrue(self.s.delete_segment(self.s.tracks(self.code["N1"])[0])["ok"])
        self.assertEqual(len(self.s.tracks()), n - 1)
        self.assertEqual(self._groups("N2"), 1)

    def test_autoroute_is_one_transaction(self):
        if not self.s.supports("autoroute"):
            self.skipTest("engine has no autoroute")
        calls = self.s.log.by_name.get("autoroute", 0)
        rev = self.s.state.revision
        res = self.s.autoroute(AutorouteRequest(nets=[NetRequest(self.code["N1"])], protected=[self.code["N2"], self.code["N3"]]))
        self.assertTrue(res.ok, res.reason)
        self.assertEqual([(r.net_code, r.status, r.groups_after) for r in res.nets], [(self.code["N1"], "routed", 1)])
        self.assertEqual((self._groups("N2"), self._groups("N3")), (2, 3))
        self.assertEqual((self.s.log.by_name["autoroute"], self.s.state.revision), (calls + 1, rev + 1))
        self.assertFalse(self.s.is_routing())

    # -- verify / persist --------------------------------------------------------
    def test_drc_counts_missing_connections_apart(self):
        out = self.s.run_drc()
        self.assertEqual(out["errors"], 0)
        if self.drc_reports_unconnected:
            self.assertEqual(out["unconnected"], 4)
            self.assertEqual(self.s.run_drc(["N1"])["unconnected"], 1)

    def test_save_writes_a_file(self):
        self.assertTrue(self._route("N1", (2, 2), (18, 2))["ok"])
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "saved.board")
            out = self.s.save(path)
            self.assertTrue(out["ok"])
            self.assertTrue(os.path.getsize(out["board"]) > 0)
