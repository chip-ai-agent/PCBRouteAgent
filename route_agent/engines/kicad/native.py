"""Native KiCad layer plots for the Global planner: ``kicad-cli pcb export svg`` per copper layer."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from route_agent.engines.kicad.paths import pcbworld_root


def find_kicad_cli(repo_root: str | Path | None = None) -> str | None:
    env = os.environ.get("KICAD_CLI")
    if env and Path(env).exists():
        return env
    w = shutil.which("kicad-cli")
    if w:
        return w
    root = Path(repo_root) if repo_root else pcbworld_root()
    cand = root / "build_rl" / "kicad" / "kicad-cli"
    return str(cand) if cand.exists() else None


def export_native_layer_svgs(board_path: str, out_dir: str | Path, layers: list[str],
                             repo_root: str | Path | None = None, rasterize: bool = True) -> list[dict]:
    """kicad-cli ``pcb export svg`` per copper layer (+Edge.Cuts). Returns [{layer, svg, png}].
    The in-tree build of kicad-cli needs ``KICAD_RUN_FROM_BUILD_DIR=1`` to find its kiface."""
    cli = find_kicad_cli(repo_root)
    if not cli:
        return []
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, KICAD_RUN_FROM_BUILD_DIR="1")
    out = []
    for layer in layers:
        svg = out_dir / f"native_{layer.replace('.', '_')}.svg"
        cmd = [cli, "pcb", "export", "svg", "--layers", f"{layer},Edge.Cuts", "--mode-single",
               "--page-size-mode", "2", "-o", str(svg), str(board_path)]
        r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=180)
        if r.returncode != 0 or not svg.exists():
            continue
        rec = {"layer": layer, "svg": str(svg), "png": ""}
        if rasterize:
            try:
                import cairosvg
                png = svg.with_suffix(".png")
                cairosvg.svg2png(url=str(svg), write_to=str(png), output_width=1600)
                rec["png"] = str(png)
            except Exception as ex:          # rasteriser optional
                rec["error"] = f"rasterize: {ex}"
        out.append(rec)
    return out
