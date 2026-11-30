"""Engine registry: selection, third-party registration, and that nothing loads an engine early."""
from __future__ import annotations

import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

from route_agent.core import registry
from route_agent.core.registry import EnginePlugin, open_session, register_engine, resolve_engine
from route_agent.engines.sim.driver import SimDriver
from route_agent.testing.conformance import standard_sim_board


class TestRegistry(unittest.TestCase):
    def test_engine_by_suffix(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ROUTEAGENT_ENGINE", None)
            self.assertEqual(resolve_engine("a/b.kicad_pcb"), "kicad")
            self.assertEqual(resolve_engine("a/B.BRD"), "allegro")
            self.assertEqual(resolve_engine("demo.simboard.json"), "sim")

    def test_explicit_engine_and_environment_win(self):
        with patch.dict(os.environ, {"ROUTEAGENT_ENGINE": "sim"}):
            self.assertEqual(resolve_engine("b.kicad_pcb"), "sim")
            self.assertEqual(resolve_engine("b.kicad_pcb", "allegro"), "allegro")

    def test_unknown_suffix_is_a_clear_error(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ROUTEAGENT_ENGINE", None)
            with self.assertRaisesRegex(ValueError, "pass --engine.*sim"):
                resolve_engine("board.unknown")
            from route_agent.cli.pipeline import main
            err = io.StringIO()
            with tempfile.TemporaryDirectory() as d, redirect_stderr(err):
                self.assertEqual(main(["bench", "board.unknown", "--out", d]), 2)
            self.assertIn("pass --engine", err.getvalue())
            self.assertNotIn("Traceback", err.getvalue())

    def test_unknown_engine_name_lists_the_engines(self):
        with self.assertRaisesRegex(KeyError, "available"):
            registry.get_engine("nope")

    def test_register_third_party_engine(self):
        plugin = EnginePlugin(name="toy", suffixes=(".toy",), description="test engine",
                              open_driver=lambda board, project=None, **kw: SimDriver(standard_sim_board(), board))
        self.addCleanup(registry._REGISTERED.pop, "toy", None)
        self.addCleanup(registry._SUFFIX_HINTS.pop, ".toy", None)
        register_engine(plugin)
        with self.assertRaises(ValueError):
            register_engine(plugin)
        s = open_session("b.toy")
        self.assertEqual((s.engine_name, len(s.pads())), ("sim", 7))
        self.assertIn("toy", registry.available_engines())
        self.assertEqual(plugin.make_evaluator().engine, "toy")

    def test_importing_route_agent_loads_no_engine(self):
        code = ("import sys, route_agent, route_agent.core, route_agent.exec.executor, route_agent.cli.pipeline\n"
                "bad = [m for m in sys.modules if m.startswith('pcb_world') or m.startswith('route_agent.engines.')]\n"
                "sys.exit(repr(bad) if bad else 0)")
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
