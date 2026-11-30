"""``FakeAllegro``: a Python stand-in for the SKILL bridge, speaking the wire protocol.

It keeps a board the way Allegro does — user units (mils by default), y up, net names, etch
subclass names — and answers the commands of ``protocol.py`` line for line, so ``AllegroDriver``
is exercised through the real request encoder and reply decoder, frame conversion included.
It is a test double: placing copper is bookkeeping, and "DRC" is a list of rectangles
(``drc_zones``) that flag any cline or via touching them.

Board file (JSON; only this fake reads it)::

    {"design": "demo", "units": "mils", "layers": ["TOP", "BOTTOM"], "extents": [0, 0, 1200, 800],
     "line_width": 6, "spacing": 6, "padstacks": [["VIA26", 26, 13]],
     "pins": [["U1", "1", 100, 700, "NET_A", 40, 30, "smd", ["TOP"]], ...],
     "clines": [], "vias": [], "drc_zones": [],
     "router": {"available": true, "fail_nets": [], "license_error": false, "disturb_fixed": false}}

``router`` makes the fake answer ``router_probe`` / ``router_run`` like an installation with
Allegro PCB Router: it reads the do file, joins the pins of every selected net with straight
clines (inside the fence, on the first allowed layer), and gives every item a new handle, as a
re-import of the routed design does.
"""
from __future__ import annotations

import json
from pathlib import Path

from route_agent.engines.allegro.protocol import PROTOCOL_VERSION


def parse_sexpr(text: str):
    """Just enough of a SKILL reader for one request line: lists, strings, numbers, nil / t."""
    pos = 0

    def skip():
        nonlocal pos
        while pos < len(text) and text[pos].isspace():
            pos += 1

    def read():
        nonlocal pos
        skip()
        c = text[pos]
        if c == "(":
            pos += 1
            out = []
            while True:
                skip()
                if text[pos] == ")":
                    pos += 1
                    return out
                out.append(read())
        if c == '"':
            pos += 1
            buf = []
            while text[pos] != '"':
                if text[pos] == "\\":
                    pos += 1
                buf.append(text[pos])
                pos += 1
            pos += 1
            return "".join(buf)
        start = pos
        while pos < len(text) and not text[pos].isspace() and text[pos] not in "()":
            pos += 1
        tok = text[start:pos]
        if tok == "nil":
            return None
        if tok == "t":
            return True
        return float(tok) if any(ch in tok for ch in ".eE") else int(tok)
    return read()


class FakeAllegro:
    def __init__(self, board: dict) -> None:
        self.b = json.loads(json.dumps(board))                  # private copy
        self.b.setdefault("clines", [])
        self.b.setdefault("vias", [])
        self._n = 0
        self.items: dict[str, tuple] = {}                       # handle -> ("cline" | "via", row)
        for row in self.b["clines"]:
            self.items[self._handle()] = ("cline", list(row))
        for row in self.b["vias"]:
            self.items[self._handle()] = ("via", list(row))
        self.log: list[str] = []                                # commands received, in order
        self.merge_next_cline = False                           # test hook: retire the next cline's handle
        self.closed = False

    @classmethod
    def from_file(cls, path: str) -> FakeAllegro:
        return cls(json.loads(Path(path).read_text()))

    def _handle(self) -> str:
        self._n += 1
        return f"h{self._n}"

    def handle_line(self, line: str) -> str:
        rid, cmd, *args = parse_sexpr(line)
        self.log.append(cmd)
        try:
            fn = getattr(self, "cmd_" + cmd, None)
            if fn is None:
                raise ValueError(f"unknown command {cmd}")
            return json.dumps({"id": rid, "ok": True, "result": fn(*args)})
        except Exception as ex:  # noqa: BLE001 - the bridge reports, it never dies
            return json.dumps({"id": rid, "ok": False, "error": f"{type(ex).__name__}: {ex}"})

    # -- commands ------------------------------------------------------------
    def cmd_hello(self):
        return [PROTOCOL_VERSION, "fake-17.4", self.b.get("design", "fake"), self.b.get("units", "mils"), 2, self.b["extents"]]

    def cmd_layers(self):
        return list(self.b["layers"])

    def cmd_nets(self):
        return sorted({p[4] for p in self.b["pins"] if p[4]})

    def cmd_pins(self):
        return [list(p) for p in self.b["pins"]]

    def cmd_clines(self):
        return [[h, *row] for h, (kind, row) in self.items.items() if kind == "cline"]

    def cmd_vias(self):
        return [[h, *row] for h, (kind, row) in self.items.items() if kind == "via"]

    def cmd_rules(self):
        return [self.b.get("line_width", 0), self.b.get("spacing", 0), [list(p) for p in self.b.get("padstacks", [])]]

    def cmd_outline(self):
        x1, y1, x2, y2 = self.b["extents"]
        return [[x1, y1, x2, y1], [x2, y1, x2, y2], [x2, y2, x1, y2], [x1, y2, x1, y1]]

    def _in_zone(self, pts) -> bool:
        for zx1, zy1, zx2, zy2 in self.b.get("drc_zones", []):
            for k in range(33):
                for (ax, ay), (bx, by) in zip(pts, pts[1:] or pts):
                    x, y = ax + (bx - ax) * k / 32, ay + (by - ay) * k / 32
                    if zx1 <= x <= zx2 and zy1 <= y <= zy2:
                        return True
        return False

    def cmd_add_cline(self, net, layer, width, x1, y1, x2, y2):
        if layer not in self.b["layers"]:
            raise ValueError(f"unknown layer {layer}")
        h = self._handle()
        self.items[h] = ("cline", [net, layer, x1, y1, x2, y2, width])
        if self.merge_next_cline:                               # Allegro merged it into a neighbour
            self.merge_next_cline = False
            self.items[self._handle()] = self.items.pop(h)
        return [h, 1 if self._in_zone([(x1, y1), (x2, y2)]) else 0]

    def cmd_add_via(self, net, padstack, x, y):
        stacks = {p[0]: p for p in self.b.get("padstacks", [])}
        if padstack not in stacks:
            raise ValueError(f"unknown padstack {padstack}")
        h = self._handle()
        self.items[h] = ("via", [net, x, y, padstack, stacks[padstack][1], stacks[padstack][2],
                                 self.b["layers"][0], self.b["layers"][-1]])
        return [h, 1 if self._in_zone([(x, y)]) else 0]

    def cmd_delete(self, *handles):
        return [h for h in handles if self.items.pop(h, None) is None]

    def cmd_delete_seg(self, net, layer, x1, y1, x2, y2):
        def same(row):
            a, b = (row[2], row[3]), (row[4], row[5])
            near = lambda p, q: abs(p[0] - q[0]) < 0.01 and abs(p[1] - q[1]) < 0.01
            return row[0] == net and row[1] == layer and ((near(a, (x1, y1)) and near(b, (x2, y2))) or
                                                          (near(a, (x2, y2)) and near(b, (x1, y1))))
        hit = [h for h, (kind, row) in self.items.items() if kind == "cline" and same(row)]
        for h in hit:
            del self.items[h]
        return [len(hit)]

    def cmd_delete_via(self, net, x, y):
        hit = [h for h, (kind, row) in self.items.items()
               if kind == "via" and row[0] == net and abs(row[1] - x) < 0.01 and abs(row[2] - y) < 0.01]
        for h in hit:
            del self.items[h]
        return [len(hit)]

    def cmd_drc(self):
        out = []
        for kind, row in self.items.values():
            pts = [(row[2], row[3]), (row[4], row[5])] if kind == "cline" else [(row[1], row[2])]
            if self._in_zone(pts):
                out.append(["Line to Shape Spacing", pts[0][0], pts[0][1], row[1] if kind == "cline" else "", [row[0]], "fake zone"])
        return out

    def cmd_save(self, path):
        out = dict(self.b)
        out["clines"] = [row for kind, row in self.items.values() if kind == "cline"]
        out["vias"] = [row for kind, row in self.items.values() if kind == "via"]
        Path(path).write_text(json.dumps(out, indent=1) + "\n")
        return [path]

    def cmd_router_probe(self):
        r = self.b.get("router") or {}
        return [1 if r.get("available") else 0, "fake router"]

    def cmd_router_run(self, lines, timeout_s):
        r = self.b.get("router") or {}
        self.do_lines = list(lines)
        if not r.get("available") or r.get("license_error"):
            return [-1, "", "license checkout failed"]
        selected, fence, off = [], None, set()
        for line in lines:
            w = line.split()
            if w[:2] == ["fix", "net"] and r.get("disturb_fixed"):
                for h in [h for h, (k, row) in self.items.items() if row[0] == w[2]]:
                    del self.items[h]
            elif w[:2] == ["select", "net"]:
                selected.append(w[2])
            elif w[0] == "fence":
                fence = [float(v) for v in w[1:5]]
            elif w[:2] == ["unselect", "layer"]:
                off.add(w[2])
            elif w[:2] == ["select", "layer"]:
                off.discard(w[2])
            elif w[0] == "route":
                layer = next(ly for ly in self.b["layers"] if ly not in off)
                for net in selected:
                    if net in r.get("fail_nets", []):
                        continue
                    pins = sorted((p[2], p[3]) for p in self.b["pins"] if p[4] == net)
                    inside = lambda p: fence is None or (fence[0] <= p[0] <= fence[2] and fence[1] <= p[1] <= fence[3])
                    have = {(row[2], row[3], row[4], row[5]) for k, row in self.items.values() if k == "cline" and row[0] == net}
                    for a, b in zip(pins, pins[1:]):
                        if inside(a) and inside(b) and (*a, *b) not in have:
                            self.items[self._handle()] = ("cline", [net, layer, a[0], a[1], b[0], b[1], self.b.get("line_width", 6)])
            elif w[:3] == ["unselect", "all", "nets"]:
                selected, fence = [], None
        self.items = {self._handle(): v for v in self.items.values()}      # the import renumbers everything
        return [0, "/fake/router.log", ""]

    def cmd_quit(self):
        self.closed = True
        return []
