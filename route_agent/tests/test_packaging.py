"""Packaging and documentation invariants."""
from __future__ import annotations

import re
import shutil
import subprocess
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PAIRS = [("README.md", "README_zh.md"), ("docs/ARCHITECTURE.md", "docs/ARCHITECTURE_zh.md"),
         ("docs/ADDING_AN_ENGINE.md", "docs/ADDING_AN_ENGINE_zh.md"), ("docs/engines/allegro.md", "docs/engines/allegro_zh.md")]


def headings(path: Path) -> list[str]:
    text = re.sub(r"```.*?```", "", path.read_text(), flags=re.DOTALL)
    return re.findall(r"^(#{1,3}) ", text, flags=re.MULTILINE)


class TestPackaging(unittest.TestCase):
    def test_bridge_script_is_package_data(self):
        from route_agent.engines.allegro.transport import BRIDGE_IL
        self.assertTrue(BRIDGE_IL.is_file())
        cfg = tomllib.loads((ROOT / "pyproject.toml").read_text())
        self.assertIn("engines/allegro/skill/*.il", cfg["tool"]["setuptools"]["package-data"]["route_agent"])
        self.assertEqual(cfg["project"]["scripts"]["routeagent"], "route_agent.cli.pipeline:main")
        import route_agent
        self.assertEqual(cfg["project"]["version"], route_agent.__version__)

    def test_bridge_script_parentheses_balance(self):
        from route_agent.engines.allegro.transport import BRIDGE_IL
        code = "\n".join(line.split(";", 1)[0] for line in BRIDGE_IL.read_text().splitlines())
        code = re.sub(r'"(?:\\.|[^"\\])*"', '""', code)
        self.assertEqual(code.count("("), code.count(")"))

    def test_bridge_dispatches_every_protocol_command(self):
        from route_agent.engines.allegro import protocol
        from route_agent.engines.allegro.fake import FakeAllegro
        from route_agent.engines.allegro.transport import BRIDGE_IL
        il = BRIDGE_IL.read_text()
        fake = {n[4:] for n in dir(FakeAllegro) if n.startswith("cmd_")}
        for cmd in fake:
            self.assertIn(cmd, protocol.__doc__, cmd)
            if cmd != "quit":
                self.assertIn(f'cmd == "{cmd}"', il, cmd)

    def test_docs_have_the_same_sections_in_both_languages(self):
        for en, zh in PAIRS:
            self.assertEqual(headings(ROOT / en), headings(ROOT / zh), (en, zh))

    def test_doc_links_resolve(self):
        for doc in [ROOT / p for pair in PAIRS for p in pair] + [ROOT / "docs/engines/kicad.md", ROOT / "docs/engines/sim.md", ROOT / "CONTRIBUTING.md"]:
            for target in re.findall(r"\]\((?!https?://)([^)#]+)", doc.read_text()):
                self.assertTrue((doc.parent / target).exists(), f"{doc.name}: {target}")

    def test_readme_images_exist(self):
        for name in ("README.md", "README_zh.md"):
            for src in re.findall(r'<img src="([^"]+)"', (ROOT / name).read_text()):
                self.assertTrue((ROOT / src).is_file(), f"{name}: {src}")

    def test_demo_board_routes(self):
        import io
        import tempfile
        from contextlib import redirect_stdout

        from route_agent.cli.pipeline import main
        with tempfile.TemporaryDirectory() as d, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["bench", str(ROOT / "examples/demo.simboard.json"), "--out", d]), 0)
        self.assertIn("clean_pass=True", out.getvalue())

    def test_run_script_dry_run(self):
        from route_agent.core.registry import get_engine
        try:
            st = get_engine("kicad").status()
        except Exception:  # noqa: BLE001
            self.skipTest("KiCad engine not importable")
        if not (st["engine_built"] and st["data_root_exists"] and shutil.which("bash")):
            self.skipTest("KiCad engine or datasets not present")
        r = subprocess.run(["bash", str(ROOT / "scripts/run_pcbworld.sh"), "-n", "-m", "none", "-s", "d3b"],
                           capture_output=True, text=True, cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(len([ln for ln in r.stdout.splitlines() if "benchset --engine kicad" in ln]), 1)


if __name__ == "__main__":
    unittest.main()
