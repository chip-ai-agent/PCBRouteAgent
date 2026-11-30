"""Do file for Allegro PCB Router (the SPECCTRA autorouter) from an ``AutorouteRequest``.

The do file is plain text in the router's own command language and the design's own frame (user
units, y up). ``build_do`` only writes the routing part; the bridge adds the lines that write the
result and quit, because only it knows the file names it exchanges with the router.

One block per requested net, in request order::

    unit mil
    fix net GND                      # protected nets: the router may not alter them
    select net N1
    fence 0.000 -157.480 787.402 0.000
    unselect layer BOTTOM            # layers the net may not use
    route 25
    clean 2
    select layer BOTTOM
    unselect all nets

VERIFY on a licensed installation (docs/engines/allegro.md): the exact spelling of ``fix net``,
``fence`` and the layer selection commands in the installed router release.
"""
from __future__ import annotations

from collections.abc import Callable

from route_agent.core.types import AutorouteRequest

ROUTER_UNITS = {"mils": "mil", "mil": "mil", "inches": "inch", "inch": "inch", "millimeters": "mm", "mm": "mm",
                "millimeter": "mm", "centimeters": "cm", "microns": "um", "micron": "um"}


def build_do(request: AutorouteRequest, *, net_names: dict[int, str], layer_names: list[str],
             to_user: Callable[[float, float], tuple[float, float]], unit: str) -> list[str]:
    """Do-file lines (no line breaks inside a line)."""
    lines = [f"unit {ROUTER_UNITS[unit.lower()]}"]
    for code in request.protected:
        if int(code) in net_names:
            lines.append(f"fix net {net_names[int(code)]}")
    for n in request.nets:
        lines.append(f"select net {net_names[int(n.net_code)]}")
        if n.fence:
            (ax, ay), (bx, by) = to_user(n.fence[0], n.fence[1]), to_user(n.fence[2], n.fence[3])
            box = [min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)]
            lines.append("fence " + " ".join(f"{v + 0.0:.3f}" for v in box))       # + 0.0: never print "-0.000"
        off = [ly for ly in layer_names if n.layers and ly not in n.layers]
        lines += [f"unselect layer {ly}" for ly in off]
        lines += [f"route {int(request.passes)}", f"clean {int(request.clean_passes)}"]
        lines += [f"select layer {ly}" for ly in off]
        lines.append("unselect all nets")
    return lines
