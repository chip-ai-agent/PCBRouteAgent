"""The driver conformance suite on the built-in engines that need no EDA tool."""
from __future__ import annotations

import unittest

from route_agent.core.session import BoardSession
from route_agent.engines.sim.driver import SimDriver
from route_agent.testing.conformance import STANDARD_PADS, DriverConformance, standard_sim_board

try:
    from route_agent.engines.kicad.testing import FakeEngine, fake_session
except Exception:  # noqa: BLE001 - PCBWorld sources not available
    FakeEngine = None


class SimConformance(DriverConformance, unittest.TestCase):
    def make_session(self):
        return BoardSession(SimDriver(standard_sim_board()))


class SimAutorouteConformance(DriverConformance, unittest.TestCase):
    def make_session(self):
        return BoardSession(SimDriver(standard_sim_board(autoroute=True)))


@unittest.skipIf(FakeEngine is None, "PCBWorld sources not available (KiCad engine)")
class KiCadFakeConformance(DriverConformance, unittest.TestCase):
    """KiCadDriver over the KiCadEngine test double (the double's DRC is a configured list)."""
    drc_reports_unconnected = False

    def make_session(self):
        code = {"N1": 1, "N2": 2, "N3": 3}
        pads = [{"ref": r, "pad": p, "x": x, "y": y, "net": code[n], "name": n} for r, p, x, y, n in STANDARD_PADS]
        return fake_session(FakeEngine(pads, bbox=[0, 0, 20, 20]))


if __name__ == "__main__":
    unittest.main()
