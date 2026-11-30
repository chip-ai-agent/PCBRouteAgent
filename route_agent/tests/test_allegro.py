"""Allegro engine against ``FakeAllegro``: the driver, the wire protocol and the frame conversion.
No Allegro installation is involved; the SKILL bridge itself is not exercised here."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from route_agent.core.session import BoardSession
from route_agent.engines.allegro.driver import AllegroDriver
from route_agent.engines.allegro.fake import FakeAllegro, parse_sexpr
from route_agent.engines.allegro.protocol import BridgeError, encode_request
from route_agent.engines.allegro.transport import InProcessTransport
from route_agent.testing.conformance import MIL, DriverConformance, standard_allegro_board


def make(board=None, **options):
    fake = FakeAllegro(board or standard_allegro_board())
    session = BoardSession(AllegroDriver(InProcessTransport(fake), "fake.brd", **options))
    return fake, session


class AllegroFakeConformance(DriverConformance, unittest.TestCase):
    def make_session(self):
        return make()[1]


class TestProtocol(unittest.TestCase):
    def test_request_encoding(self):
        line = encode_request(3, "add_cline", ('A"B', "TOP", 6.0, 1, True, None))
        self.assertEqual(line, '(3 "add_cline" "A\\"B" "TOP" 6.000000 1 t nil)')
        self.assertEqual(parse_sexpr(line), [3, "add_cline", 'A"B', "TOP", 6.0, 1, True, None])
        self.assertEqual(parse_sexpr(encode_request(1, "x", (["a", [1.5, "b\\c"]],))), [1, "x", ["a", [1.5, "b\\c"]]])
        with self.assertRaises(ValueError):
            encode_request(1, "save", ("two\nlines",))

    def test_bridge_error_is_raised_with_the_bridge_text(self):
        fake, _s = make()
        with self.assertRaisesRegex(BridgeError, "unknown command"):
            InProcessTransport(fake).request("no_such_command")

    def test_protocol_version_mismatch_is_refused(self):
        fake, s = make()
        with patch.object(FakeAllegro, "cmd_hello", lambda self: [99, "x", "d", "mils", 2, [0, 0, 1, 1]]):
            with self.assertRaisesRegex(BridgeError, "protocol 99"):
                s.pads()

    def test_reply_to_the_wrong_request_is_refused(self):
        class Confused:
            def handle_line(self, line):
                return json.dumps({"id": 999, "ok": True, "result": []})
        with self.assertRaisesRegex(BridgeError, "999"):
            InProcessTransport(Confused()).request("hello")


class TestAllegroDriver(unittest.TestCase):
    def test_frame_conversion(self):
        board = standard_allegro_board()
        board["pins"].append(["X", "1", 100.0, -700.0, "N1", 40.0, 30.0, "smd", ["TOP"]])
        fake, s = make(board)
        p = next(p for p in s.pads() if p.id == "X:1")
        self.assertEqual((round(p.x_mm, 4), round(p.y_mm, 4), p.layers, p.pad_type), (2.54, 17.78, ["TOP"], "smd"))
        self.assertEqual((round(p.width_mm, 3), round(p.height_mm, 3)), (1.016, 0.762))
        n1 = next(c for c, n in s.driver.nets().items() if n == "N1")
        s.select_net(n1)
        self.assertTrue(s.start_route(2.0, 2.0, "TOP")["ok"])
        self.assertTrue(s.route_to(18.0, 2.0)["ok"])
        (kind, row), = fake.items.values()
        self.assertEqual((kind, row[0], row[1]), ("cline", "N1", "TOP"))
        self.assertAlmostEqual(row[2], 2.0 / MIL, places=3)        # x in mils
        self.assertAlmostEqual(row[3], -2.0 / MIL, places=3)       # y up: canonical y = -y_user
        self.assertAlmostEqual(row[6], 0.2 / MIL, places=3)        # width in mils

    def test_existing_copper_is_read_and_counts_for_connectivity(self):
        board = standard_allegro_board()
        board["clines"] = [["N1", "TOP", 2.0 / MIL, -2.0 / MIL, 18.0 / MIL, -2.0 / MIL, 8.0]]
        _fake, s = make(board)
        n1 = next(c for c, n in s.driver.nets().items() if n == "N1")
        self.assertEqual((len(s.tracks()), s.inspect_net(n1)["pad_groups"]), (1, 1))

    def test_stale_handle_falls_back_to_geometry(self):
        fake, s = make()
        fake.merge_next_cline = True                              # Allegro merges the new cline: handle retired
        n1 = next(c for c, n in s.driver.nets().items() if n == "N1")
        s.select_net(n1)
        s.start_route(2.0, 2.0, "TOP")
        self.assertTrue(s.route_to(18.0, 2.0)["ok"])
        s.end_net()
        self.assertEqual(len(fake.items), 1)
        self.assertTrue(s.delete_net_routing([n1])["ok"])
        self.assertEqual((fake.items, "delete_seg" in fake.log), ({}, True))

    def test_engine_drc_takes_the_copper_back(self):
        board = standard_allegro_board(drc_zones=[[9.0 / MIL, -3.0 / MIL, 11.0 / MIL, -1.0 / MIL]])   # across N1's straight path
        fake, s = make(board)
        n1 = next(c for c, n in s.driver.nets().items() if n == "N1")
        s.select_net(n1)
        s.start_route(2.0, 2.0, "TOP")
        out = s.route_to(18.0, 2.0)
        self.assertEqual((out["ok"], out["native_reason"]), (False, "stuck"))
        self.assertEqual((fake.items, s.tracks()), ({}, []))      # placed, flagged by Allegro, removed again
        self.assertIn("delete", fake.log)
        self.assertEqual(s.run_drc()["errors"], 0)

    def test_no_via_padstack_means_no_route_via(self):
        board = standard_allegro_board()
        board["padstacks"] = []
        _fake, s = make(board)
        self.assertNotIn("route_via", s.capabilities())
        self.assertTrue(s.route_via(1, 1)["unsupported"])
        _fake, s2 = make(board, via_padstack="VIA24")             # the user names one
        self.assertIn("route_via", s2.capabilities())

    def test_options_override_the_constraint_set(self):
        _fake, s = make(track_width_mm=0.3, clearance_mm=0.25)
        d = s.get_rules()["profiles"]["DEFAULT"]
        self.assertEqual((d["track_width_mm"], d["clearance_mm"]), (0.3, 0.25))

    def test_unknown_units_are_refused(self):
        board = standard_allegro_board(units="furlongs")
        _fake, s = make(board)
        with self.assertRaisesRegex(BridgeError, "furlongs"):
            s.pads()

    def test_bench_runs_end_to_end_on_the_fake(self):
        from route_agent.cli.pipeline import main
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, {"ROUTEAGENT_ALLEGRO_TRANSPORT": "fake"}):
            board = os.path.join(d, "t.brd")
            with open(board, "w") as f:
                json.dump(standard_allegro_board(), f)
            import io
            from contextlib import redirect_stdout
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["bench", board, "--out", os.path.join(d, "out")]), 0)
            rep = json.loads(Path(d, "out", "bench_report.json").read_text())
            sc = rep["summary"]["score"]
            self.assertEqual((rep["summary"]["engine"], sc["source"], sc["edges_remaining"], sc["clean_pass"]),
                             ("allegro", "session:allegro", 0, True))
            self.assertEqual((sc["edges_total"], sc["edges_routed"]), (4, 4))
            self.assertNotIn("official", rep["summary"])
            saved = json.loads(Path(d, "out", "routed.brd").read_text())
            self.assertGreaterEqual(len(saved["clines"]), 4)


ROUTER = {"available": True, "fail_nets": [], "license_error": False, "disturb_fixed": False}


class AllegroRouterConformance(DriverConformance, unittest.TestCase):
    """The same contract with Allegro PCB Router available (capability ``autoroute``)."""

    def make_session(self):
        return make(standard_allegro_board(router=dict(ROUTER)))[1]


class TestAllegroRouter(unittest.TestCase):
    def _codes(self, s):
        return {n: c for c, n in s.driver.nets().items()}

    def test_build_do_text(self):
        from route_agent.core.types import AutorouteRequest, NetRequest
        from route_agent.engines.allegro.router import build_do
        req = AutorouteRequest(nets=[NetRequest(1, fence=[0.0, 0.0, 20.0, 4.0], layers=["TOP"]), NetRequest(3)],
                               protected=[2, 99], passes=10, clean_passes=1)
        lines = build_do(req, net_names={1: "N1", 2: "N2", 3: "N3"}, layer_names=["TOP", "BOTTOM"],
                         to_user=lambda x, y: (x / MIL, -y / MIL), unit="mils")
        self.assertEqual(lines, [
            "unit mil", "fix net N2",
            "select net N1", "fence 0.000 -157.480 787.402 0.000", "unselect layer BOTTOM", "route 10", "clean 1",
            "select layer BOTTOM", "unselect all nets",
            "select net N3", "route 10", "clean 1", "unselect all nets"])
        self.assertTrue(all("\n" not in ln for ln in lines))

    def test_probe_decides_the_capability(self):
        self.assertNotIn("autoroute", make()[1].capabilities())
        self.assertIn("autoroute", make(standard_allegro_board(router=dict(ROUTER)))[1].capabilities())
        self.assertNotIn("autoroute", make(standard_allegro_board(router=dict(ROUTER)), routing_tool=False)[1].capabilities())
        fake, s = make(routing_tool=True)                          # the user says it is there; it is not
        from route_agent.core.types import AutorouteRequest, NetRequest
        res = s.autoroute(AutorouteRequest(nets=[NetRequest(1)]))
        self.assertEqual((res.ok, res.reason.startswith("unavailable")), (False, True))

    def test_autoroute_via_router_and_reload(self):
        from route_agent.core.types import AutorouteRequest, NetRequest
        fake, s = make(standard_allegro_board(router=dict(ROUTER)))
        code = self._codes(s)
        s.select_net(code["N2"]); s.start_route(2.0, 10.0, "TOP"); self.assertTrue(s.route_to(18.0, 10.0)["ok"]); s.end_net()
        old_handles = set(fake.items)
        res = s.autoroute(AutorouteRequest(nets=[NetRequest(code["N1"], fence=[0, 0, 20, 4], layers=["BOTTOM"]), NetRequest(code["N3"])],
                                           protected=[code["N2"]]))
        self.assertTrue(res.ok, res.reason)
        self.assertEqual([(r.status, r.groups_after) for r in res.nets], [("routed", 1), ("routed", 1)])
        self.assertEqual(res.log_path, "/fake/router.log")
        self.assertFalse(old_handles & set(fake.items))            # the import renumbered everything
        self.assertEqual({t.layer for t in s.tracks(code["N1"])}, {"BOTTOM"})
        self.assertIn("fix net N2", fake.do_lines)
        # copper routed before the router run can still be removed (its handle was refreshed)
        self.assertTrue(s.delete_net_routing([code["N2"]])["ok"])
        self.assertEqual(sorted({row[0] for _k, row in fake.items.values()}), ["N1", "N3"])
        self.assertTrue(s.delete_net_routing([code["N1"], code["N3"]])["ok"])
        self.assertEqual(fake.items, {})

    def test_checkpoint_restore_after_router_run(self):
        from route_agent.core.types import AutorouteRequest, NetRequest
        fake, s = make(standard_allegro_board(router=dict(ROUTER)))
        code = self._codes(s)
        s.select_net(code["N2"]); s.start_route(2.0, 10.0, "TOP"); s.route_to(18.0, 10.0); s.end_net()
        ck = s.checkpoint()["handle"]
        self.assertTrue(s.autoroute(AutorouteRequest(nets=[NetRequest(code["N1"])])).ok)
        self.assertEqual(len(fake.items), 2)
        self.assertTrue(s.rollback(ck)["ok"])
        self.assertEqual([row[0] for _k, row in fake.items.values()], ["N2"])       # only what the checkpoint held
        self.assertEqual((s.inspect_net(code["N1"])["pad_groups"], s.inspect_net(code["N2"])["pad_groups"]), (2, 1))

    def test_router_that_disturbs_a_protected_net_is_rolled_back(self):
        from route_agent.core.types import AutorouteRequest, NetRequest
        fake, s = make(standard_allegro_board(router=dict(ROUTER, disturb_fixed=True)))
        code = self._codes(s)
        s.select_net(code["N2"]); s.start_route(2.0, 10.0, "TOP"); s.route_to(18.0, 10.0); s.end_net()
        res = s.autoroute(AutorouteRequest(nets=[NetRequest(code["N1"])], protected=[code["N2"]]))
        self.assertEqual((res.ok, res.rolled_back), (False, True))
        self.assertEqual([row[0] for _k, row in fake.items.values()], ["N2"])       # N2 is back, N1's new copper is gone
        self.assertEqual(s.inspect_net(code["N2"])["pad_groups"], 1)

    def _bench(self, board, *argv):
        import io
        from contextlib import redirect_stderr, redirect_stdout

        from route_agent.cli.pipeline import main
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, {"ROUTEAGENT_ALLEGRO_TRANSPORT": "fake"}):
            path = os.path.join(d, "t.brd")
            Path(path).write_text(json.dumps(board))
            err = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                rc = main(["bench", path, "--out", os.path.join(d, "out"), *argv])
            rep = Path(d, "out", "bench_report.json")
            return rc, (json.loads(rep.read_text()) if rep.exists() else {}), err.getvalue()

    def test_router_first_then_hops_for_what_it_left(self):
        rc, rep, _ = self._bench(standard_allegro_board(router=dict(ROUTER, fail_nets=["N2"])))
        ex = rep["execution"]
        self.assertEqual((rc, ex["routing"]["autoroute"], ex["routing"]["downgraded"]), (0, True, ""))
        self.assertEqual((len(ex["final"]["done"]), rep["summary"]["score"]["edges_remaining"]), (4, 0))
        first = ex["routing"]["stage"]["passes"][0]
        self.assertEqual(len(first["edges_joined"]), 3)                              # N1 and both N3 edges; N2 left to the hops
        self.assertGreater(ex["adapter_calls"].get("finish", 0) + ex["adapter_calls"].get("route_to", 0), 0)

    def test_license_failure_downgrades_in_auto_and_fails_in_router_mode(self):
        board = standard_allegro_board(router=dict(ROUTER, license_error=True))
        rc, rep, _ = self._bench(board)
        ex = rep["execution"]
        self.assertEqual((rc, len(ex["final"]["done"])), (0, 4))                     # routed by hops after all
        self.assertTrue(ex["routing"]["downgraded"].startswith("unavailable"))
        self.assertEqual(rep["summary"]["routing"]["downgraded"], ex["routing"]["downgraded"])
        rc, rep, err = self._bench(board, "--routing", "router")
        self.assertEqual((rc, rep), (2, {}))
        self.assertIn("license", err)


class TestAllegroRollbackFidelity(unittest.TestCase):
    """What Allegro holds after a rollback, not just what the mirror says."""

    def test_lost_router_reply_still_rolls_the_board_back(self):
        from route_agent.core.types import AutorouteRequest, NetRequest
        fake = FakeAllegro(standard_allegro_board(router=dict(ROUTER)))

        class LosesRouterReply(InProcessTransport):
            def _exchange(self, line, timeout_s=None):
                out = super()._exchange(line, timeout_s)
                if '"router_run"' in line:                       # the router ran and imported; the reply never arrives
                    raise BridgeError("no reply from the Allegro bridge within 900s")
                return out
        s = BoardSession(AllegroDriver(LosesRouterReply(fake), "fake.brd"))
        n1 = next(c for c, n in s.driver.nets().items() if n == "N1")
        res = s.autoroute(AutorouteRequest(nets=[NetRequest(n1)]))
        self.assertEqual((res.ok, res.rolled_back), (False, True))
        self.assertEqual((fake.items, s.tracks()), ({}, []))     # Allegro itself is back, not only the mirror

    def test_router_wait_is_longer_than_the_router_timeout(self):
        from route_agent.core.types import AutorouteRequest, NetRequest
        fake = FakeAllegro(standard_allegro_board(router=dict(ROUTER)))
        seen = {}

        class Spy(InProcessTransport):
            def _exchange(self, line, timeout_s=None):
                if '"router_run"' in line:
                    seen["wait"] = timeout_s
                return super()._exchange(line, timeout_s)
        s = BoardSession(AllegroDriver(Spy(fake), "fake.brd"))
        s.autoroute(AutorouteRequest(nets=[NetRequest(1)], timeout_s=600.0))
        self.assertGreater(seen["wait"], 600.0)

    def test_restored_via_keeps_its_padstack(self):
        board = standard_allegro_board()
        board["layers"] = ["TOP", "IN1", "BOTTOM"]
        board["padstacks"] = [["VIA24", 0.6 / MIL, 0.3 / MIL], ["VIA40", 1.016 / MIL, 0.5 / MIL]]
        board["vias"] = [["N1", 6.0 / MIL, -2.0 / MIL, "VIA40", 1.016 / MIL, 0.5 / MIL, "TOP", "IN1"]]
        fake, s = make(board)
        n1 = next(c for c, n in s.driver.nets().items() if n == "N1")
        ck = s.checkpoint()["handle"]
        self.assertTrue(s.delete_net_routing([n1])["ok"])
        self.assertEqual(fake.items, {})
        self.assertTrue(s.rollback(ck)["ok"])
        (kind, row), = fake.items.values()
        self.assertEqual((kind, row[3]), ("via", "VIA40"))       # not the default VIA24

    def test_reading_copper_back_does_not_look_like_a_change(self):
        # pads on a 2.5-mil grid; a dogleg hop; then the board is read back through user units
        board = standard_allegro_board()
        for pin, (x, y) in zip(board["pins"], [(77.5, -82.5), (702.5, -237.5)]):
            pin[2], pin[3] = x, y
        _fake, s = make(board)
        n1 = next(c for c, n in s.driver.nets().items() if n == "N1")
        a, b = sorted((p.x_mm, p.y_mm) for p in s.pads() if p.net_name == "N1")
        s.select_net(n1); s.start_route(*a, "TOP"); self.assertTrue(s.route_to(*b)["ok"]); s.end_net()
        before = s._copper_signature([n1])
        ids = sorted(t.uuid for t in s.tracks())
        s.driver.reload()
        self.assertEqual(s._copper_signature([n1]), before)
        self.assertEqual(sorted(t.uuid for t in s.tracks()), ids)   # the same copper keeps its ids

    def test_stale_via_handle_falls_back_to_geometry(self):
        fake, s = make()
        n3 = next(c for c, n in s.driver.nets().items() if n == "N3")
        s.select_net(n3); s.start_route(2.0, 18.0, "TOP"); self.assertTrue(s.route_via(6.0, 18.0)["ok"]); s.end_net()
        fake.items = {f"x{k}": v for k, v in enumerate(fake.items.values())}   # every handle retired
        self.assertTrue(s.delete_net_routing([n3])["ok"])
        self.assertEqual((fake.items, "delete_via" in fake.log), ({}, True))


STUB = """#!{python}
import os, sys, time
sys.path.insert(0, {repo!r})
from route_agent.engines.allegro.fake import FakeAllegro
mode = os.environ.get("STUB_MODE", "serve")
open("pid", "w").write(str(os.getpid()))
if mode == "hang":
    time.sleep(120)
fake = FakeAllegro.from_file(sys.argv[-1])
req, rsp = open("req.fifo"), open("rsp.fifo", "w")
n = 0
for line in req:
    n += 1
    if mode == "slow" and n == 2:
        time.sleep(120)
    rsp.write(fake.handle_line(line) + "\\n"); rsp.flush()
    if fake.closed or (mode == "die" and n == 1):
        break
"""


@unittest.skipUnless(hasattr(os, "mkfifo"), "needs named pipes")
class TestFifoTransport(unittest.TestCase):
    """The pipe transport against a stand-in executable that serves ``FakeAllegro``."""

    def setUp(self):
        import stat
        import sys
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        d = Path(self.dir.name)
        self.exe = d / "allegro_stub"
        self.exe.write_text(STUB.format(python=sys.executable, repo=str(Path(__file__).resolve().parents[2])))
        self.exe.chmod(self.exe.stat().st_mode | stat.S_IXUSR)
        self.board = d / "b.brd"
        self.board.write_text(json.dumps(standard_allegro_board()))
        self.work = d / "work"

    def _alive(self) -> bool:
        pid = int((self.work / "pid").read_text())
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"

    def _open(self, mode, **kw):
        from route_agent.engines.allegro.transport import FifoTransport
        with patch.dict(os.environ, {"STUB_MODE": mode}):
            return FifoTransport(str(self.board), executable=str(self.exe), workdir=str(self.work), **kw)

    def test_conversation_over_pipes_and_clean_shutdown(self):
        tr = self._open("serve")
        s = BoardSession(AllegroDriver(tr, str(self.board)))
        n1 = next(c for c, n in s.driver.nets().items() if n == "N1")
        s.select_net(n1); s.start_route(2.0, 2.0, "TOP")
        self.assertTrue(s.route_to(18.0, 2.0)["ok"])
        self.assertEqual(s.inspect_net(n1)["pad_groups"], 1)
        s.close()
        self.assertFalse(self._alive())
        s.close()                                                # idempotent

    def test_a_bridge_that_never_connects_leaves_no_process(self):
        with self.assertRaisesRegex(BridgeError, "did not connect"):
            self._open("hang", startup_timeout_s=1.0)
        self.assertFalse(self._alive())

    def test_a_dead_bridge_is_a_bridge_error(self):
        tr = self._open("die")
        self.assertEqual(tr.request("hello")[0], 1)
        with self.assertRaises(BridgeError):
            tr.request("layers")
            tr.request("layers")
        with self.assertRaisesRegex(BridgeError, "no longer usable|closed|gone"):
            tr.request("layers")
        tr.close()
        self.assertFalse(self._alive())

    def test_a_timed_out_request_ends_the_conversation_and_close_returns(self):
        import time
        tr = self._open("slow", request_timeout_s=0.5)
        tr.request("hello")
        with self.assertRaisesRegex(BridgeError, "no reply"):
            tr.request("layers")
        with self.assertRaisesRegex(BridgeError, "no longer usable"):
            tr.request("layers")
        t0 = time.time()
        tr.close()
        self.assertLess(time.time() - t0, 25.0)
        self.assertFalse(self._alive())


FILE_STUB = """#!{python}
# stands in for `allegro -nograph -s <script> <board>`: does what RAServeFiles does in the bridge
import os, re, sys, time
sys.path.insert(0, {repo!r})
from route_agent.engines.allegro.fake import FakeAllegro
mode = os.environ.get("STUB_MODE", "serve")
open("pid", "w").write(str(os.getpid()))
if mode == "hang":
    time.sleep(120)
if mode == "exit":
    sys.exit(3)
script = open(sys.argv[sys.argv.index("-s") + 1]).read()
spool = re.search(r'RAServeFiles\\("([^"]+)"\\)', script).group(1)
fake = FakeAllegro.from_file(sys.argv[-1])
open(os.path.join(spool, "ready"), "w").write("1\\n")
k = 1
while not fake.closed and not os.path.exists(os.path.join(spool, "stop")):
    req = os.path.join(spool, "req_%d.txt" % k)
    if not os.path.exists(req):
        time.sleep(0.001)
        continue
    if mode == "slow" and k == 2:
        time.sleep(120)
    if mode == "die" and k == 2:
        break
    open(os.path.join(spool, "rsp_%d.txt" % k), "w").write(fake.handle_line(open(req).read()) + "\\n")
    open(os.path.join(spool, "rsp_%d.ok" % k), "w").close()
    k += 1
"""


class TestFileTransport(unittest.TestCase):
    """The file transport (the one for Windows) against a stand-in executable that serves
    ``FakeAllegro`` the way ``RAServeFiles`` does."""

    def setUp(self):
        import stat
        import sys
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        d = Path(self.dir.name)
        self.exe = d / "allegro_stub"
        self.exe.write_text(FILE_STUB.format(python=sys.executable, repo=str(Path(__file__).resolve().parents[2])))
        self.exe.chmod(self.exe.stat().st_mode | stat.S_IXUSR)
        self.board = d / "b.brd"
        self.board.write_text(json.dumps(standard_allegro_board()))
        self.work = d / "work"

    def _alive(self) -> bool:
        pid = int((self.work / "pid").read_text())
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"

    def _open(self, mode, **kw):
        from route_agent.engines.allegro.transport import FileTransport
        with patch.dict(os.environ, {"STUB_MODE": mode}):
            return FileTransport(str(self.board), executable=str(self.exe), workdir=str(self.work), **kw)

    def test_conversation_through_files_and_clean_shutdown(self):
        tr = self._open("serve")
        s = BoardSession(AllegroDriver(tr, str(self.board)))
        n1 = next(c for c, n in s.driver.nets().items() if n == "N1")
        s.select_net(n1); s.start_route(2.0, 2.0, "TOP")
        self.assertTrue(s.route_to(18.0, 2.0)["ok"])
        self.assertEqual(s.inspect_net(n1)["pad_groups"], 1)
        # consumed request / reply files do not pile up
        self.assertEqual([f.name for f in tr.spool.iterdir() if f.name.startswith(("req_", "rsp_"))], [])
        s.close()
        self.assertFalse(self._alive())
        s.close()                                                # idempotent

    def test_the_start_script_uses_forward_slashes_and_the_spool_of_this_run(self):
        tr = self._open("serve")
        self.addCleanup(tr.close)
        script = (self.work / "routeagent.scr").read_text().splitlines()
        self.assertTrue(script[0].startswith('skill load "') and script[0].endswith('ra_bridge.il"'))
        self.assertEqual(script[1], f'skill RAServeFiles("{tr.spool.as_posix()}")')
        self.assertNotIn("\\", script[0] + script[1])
        self.assertEqual(script[2], "exit")

    def test_each_conversation_gets_its_own_spool(self):
        a = self._open("serve")
        a.request("hello")
        a.close()
        b = self._open("serve")
        self.addCleanup(b.close)
        self.assertNotEqual(a.spool, b.spool)
        self.assertEqual(b.request("hello")[0], 1)

    def test_a_bridge_that_never_starts_leaves_no_process(self):
        with self.assertRaisesRegex(BridgeError, "did not start serving within"):
            self._open("hang", startup_timeout_s=1.0)
        self.assertFalse(self._alive())

    def test_an_allegro_that_exits_at_once_is_reported_with_its_log(self):
        with self.assertRaisesRegex(BridgeError, r"Allegro exited with 3; see .*allegro\.log"):
            self._open("exit", startup_timeout_s=30.0)

    def test_a_dead_bridge_is_a_bridge_error(self):
        tr = self._open("die")
        self.assertEqual(tr.request("hello")[0], 1)
        with self.assertRaisesRegex(BridgeError, "Allegro exited"):
            tr.request("layers")
        with self.assertRaisesRegex(BridgeError, "no longer usable"):
            tr.request("layers")
        tr.close()
        self.assertFalse(self._alive())

    def test_a_timed_out_request_ends_the_conversation_and_close_returns(self):
        import time
        tr = self._open("slow", request_timeout_s=0.5)
        tr.request("hello")
        with self.assertRaisesRegex(BridgeError, "no reply"):
            tr.request("layers")
        with self.assertRaisesRegex(BridgeError, "no longer usable"):
            tr.request("layers")
        t0 = time.time()
        tr.close()
        self.assertLess(time.time() - t0, 25.0)
        self.assertFalse(self._alive())

    def test_attach_prints_the_two_lines_and_serves_a_bridge_started_by_hand(self):
        # launch=False: the user types the two printed lines in an Allegro that is already open
        import contextlib
        import io
        import re
        import threading
        import time

        from route_agent.engines.allegro.transport import FileTransport
        fake = FakeAllegro(standard_allegro_board())
        err = io.StringIO()

        def by_hand():
            while "RAServeFiles" not in err.getvalue():
                time.sleep(0.01)
            spool = Path(re.search(r'RAServeFiles\("([^"]+)"\)', err.getvalue()).group(1))
            (spool / "ready").write_text("1\n")
            k = 1
            while not fake.closed:
                req = spool / f"req_{k}.txt"
                if not req.exists():
                    time.sleep(0.001)
                    continue
                (spool / f"rsp_{k}.txt").write_text(fake.handle_line(req.read_text()) + "\n")
                (spool / f"rsp_{k}.ok").write_text("")
                k += 1
        t = threading.Thread(target=by_hand, daemon=True)
        t.start()
        with contextlib.redirect_stderr(err):
            tr = FileTransport(str(self.board), launch=False, workdir=str(self.work), startup_timeout_s=20.0)
        self.assertIn('skill load "', err.getvalue())
        self.assertEqual(tr.request("hello")[0], 1)
        self.assertEqual(tr.request("layers"), ["TOP", "BOTTOM"])
        tr.close()
        t.join(5.0)
        self.assertFalse(t.is_alive())

    def test_engine_options_pick_the_transport(self):
        from route_agent.engines.allegro import _open_driver
        from route_agent.engines.allegro.transport import FileTransport, default_launch, default_transport
        with patch.dict(os.environ, {"ROUTEAGENT_ALLEGRO_TRANSPORT": "", "ROUTEAGENT_ALLEGRO_LAUNCH": ""}):
            with patch("os.name", "nt"):
                self.assertEqual(default_transport(), "file")     # Windows has no named pipes of this kind
            self.assertEqual(default_transport(), "fifo" if os.name != "nt" else "file")
            self.assertTrue(default_launch())
        with patch.dict(os.environ, {"ROUTEAGENT_ALLEGRO_LAUNCH": "0"}):
            self.assertFalse(default_launch())
        with patch.dict(os.environ, {"ROUTEAGENT_ALLEGRO_TRANSPORT": "file", "STUB_MODE": "serve"}):
            d = _open_driver(str(self.board), executable=str(self.exe), workdir=str(self.work))
        self.addCleanup(d.close)
        self.assertIsInstance(d.t, FileTransport)

    def test_bench_runs_end_to_end_through_files(self):
        from route_agent.cli.pipeline import main
        out = Path(self.dir.name) / "run"
        env = {"ROUTEAGENT_ALLEGRO_TRANSPORT": "file", "ROUTEAGENT_ALLEGRO": str(self.exe),
               "ROUTEAGENT_WORKDIR": str(self.work), "STUB_MODE": "serve"}
        import io
        from contextlib import redirect_stdout
        with patch.dict(os.environ, env), redirect_stdout(io.StringIO()):
            code = main(["bench", str(self.board), "--engine", "allegro", "--out", str(out), "--routing", "hops"])
        self.assertEqual(code, 0)
        self.assertTrue((out / "routed.brd").exists())
        self.assertFalse(self._alive())


if __name__ == "__main__":
    unittest.main()
