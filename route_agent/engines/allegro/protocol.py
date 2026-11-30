"""Wire protocol between the Python driver and the SKILL bridge inside Allegro.

One request per line, one reply per line, strictly alternating.

Request — a SKILL list, so the bridge parses it with ``lineread`` and needs no JSON reader::

    (17 "add_cline" "NET_A" "TOP" 6.0 1200.0 3400.0 1250.0 3400.0)

Reply — one JSON object, which SKILL can print with ``sprintf`` alone::

    {"id": 17, "ok": true, "result": ["h42", 0]}
    {"id": 17, "ok": false, "error": "unknown layer BOGUS"}

Results are positional arrays (no JSON objects), in the tool's own frame: design user units,
y up, net *names*, etch subclass names without the ``ETCH/`` class. The driver converts.

Commands (``PROTOCOL_VERSION`` 1)::

    hello                     -> [protocol, allegro_version, design_name, units, accuracy, [x1,y1,x2,y2]]
    layers                    -> [name, ...]                    etch subclasses, top to bottom
    nets                      -> [name, ...]
    pins                      -> [[refdes, pin, x, y, net, w, h, kind, [layer, ...]], ...]
                                 kind: "smd" | "thru" | "npth"; layers: the etch layers of the pad
    clines                    -> [[handle, net, layer, x1, y1, x2, y2, width], ...]   one row per segment
    vias                      -> [[handle, net, x, y, padstack, diameter, drill, top, bottom], ...]
    rules                     -> [line_width, spacing, [[padstack, diameter, drill], ...]]
                                 a number the bridge could not read is 0
    outline                   -> [[x1, y1, x2, y2], ...]
    add_cline net layer width x1 y1 x2 y2   -> [handle, drc]    drc: 1 when Allegro raised a DRC
    add_via net padstack x y                -> [handle, drc]
    delete handle...                        -> [handle, ...]    the handles that were NOT found
    delete_seg net layer x1 y1 x2 y2        -> [n_deleted]      by geometry (stale handle fallback)
    delete_via net x y                      -> [n_deleted]      by geometry (stale handle fallback)
    drc                       -> [[constraint, x, y, layer, [net, ...], text], ...]
    save path                 -> [path]
    router_probe              -> [available, detail]            1 when the PCB Router executable is there
    router_run (do_line ...) timeout_s      -> [exit_code, log_path, message]
                                 export the design, run the router in batch on the do file, import
                                 the result; exit_code -1: the router could not run at all (license),
                                 any other non-zero code: it ran and failed (124: timed out)
    quit                      -> []
"""
from __future__ import annotations

import json

PROTOCOL_VERSION = 1
UNIT_TO_MM = {"mils": 0.0254, "mil": 0.0254, "inches": 25.4, "inch": 25.4, "millimeters": 1.0, "mm": 1.0,
              "millimeter": 1.0, "centimeters": 10.0, "microns": 0.001, "micron": 0.001}


class BridgeError(RuntimeError):
    """The bridge answered ``ok: false`` or the conversation broke."""


def sexpr(value) -> str:
    """Python value -> SKILL literal."""
    if value is None or value is False:
        return "nil"
    if value is True:
        return "t"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return f"{value:.6f}"
    if isinstance(value, str):
        if "\n" in value or "\r" in value:
            raise ValueError("a request string must not contain a line break")
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    if isinstance(value, (list, tuple)):
        return "(" + " ".join(sexpr(v) for v in value) + ")"
    raise TypeError(f"cannot send {type(value).__name__} to the bridge")


def encode_request(req_id: int, command: str, args: tuple) -> str:
    return sexpr([int(req_id), command, *args])


def decode_reply(line: str, req_id: int):
    try:
        msg = json.loads(line)
    except json.JSONDecodeError as ex:
        raise BridgeError(f"bridge sent a line that is not JSON: {line[:200]!r}") from ex
    if msg.get("id") != req_id:
        raise BridgeError(f"bridge answered request {msg.get('id')} while {req_id} was pending")
    if not msg.get("ok"):
        raise BridgeError(str(msg.get("error") or "bridge reported a failure"))
    return msg.get("result")
