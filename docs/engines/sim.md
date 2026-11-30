# Sim engine

A pure-Python in-memory board. No EDA tool, no native code. It exists for tests, for trying the agent
loop anywhere, and as the smallest complete engine to copy from (`route_agent/engines/sim/driver.py`).

Boards are JSON files named `*.simboard.json`, in the canonical frame (mm, y down):

```json
{"name": "demo", "layers": ["TOP", "BOTTOM"], "bbox": [0, 0, 30, 20],
 "rules": {"profiles": {"Default": {"track_width_mm": 0.25, "clearance_mm": 0.2,
                                    "via_diameter_mm": 0.6, "via_drill_mm": 0.3}},
           "net_profiles": {"VCC": "Default"}},
 "pads": [{"ref": "U1", "pad": "1", "x": 4, "y": 4, "net": "SDA", "w": 1.2, "h": 0.8, "layers": ["TOP"]},
          {"ref": "J1", "pad": "1", "x": 14, "y": 16, "net": "VCC", "w": 1.6, "h": 1.6}]}
```

A pad without `layers` is a through-hole pad. Saving writes the same format with `tracks` and `vias`,
so a routed board can be re-opened and scored. `"autoroute": true` makes the board's engine declare the
`autoroute` capability (served by the kit's reference autorouter), which lets you exercise
`--routing auto|router|hops` without a commercial tool.

Routing is the raw-copper kit's: octilinear hops that keep the net's clearance from foreign copper; no
shove. DRC is the kit's clearance check plus missing connections.
