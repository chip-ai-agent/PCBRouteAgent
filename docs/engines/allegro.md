**English** | [简体中文](allegro_zh.md)

# Allegro engine

Routes a Cadence Allegro `.brd` inside Allegro PCB Editor. You need your own licensed installation;
nothing from Cadence is part of this repository.

## Status

**Experimental.** The commands of the SKILL bridge `route_agent/engines/allegro/skill/ra_bridge.il` have been
checked by hand on OrCAD X 26.1 (Windows). Reports from your installation are welcome as issues.

Note: Allegro's API is often unstable. If a run times out, you may need to retry it; this is on
Allegro's side and we cannot optimise it.

## How it works

Allegro runs the bridge script; Python sends one request per line and reads one reply per line, over two
named pipes (Linux) or through files in a spool directory (Windows, see *Transports*). Requests are SKILL lists, replies are JSON. The bridge works in the design's own
frame (user units, y up, net names); the driver converts to the canonical frame.

Two routing modes, chosen with `--routing`:

| Mode | What routes | Needs |
|---|---|---|
| hops | PCBRouteAgent computes 45-degree paths, checks clearances, places clines and vias through the SKILL database API; Allegro's DRC confirms each item and a flagged item is removed again | Allegro PCB Editor |
| router | Allegro PCB Router (the SPECCTRA autorouter) routes whole nets from a generated do file: net order, a fence and allowed layers per net, protected nets | additionally the PCB Router license; lower license tiers limit the number of routing layers |

`--routing auto` (default) uses the router when the bridge finds its executable, then hops for the
connections it left open. If the router cannot start at run time (no license seat), `auto` continues
with hops and records the reason in the report; `--routing router` stops with an error instead.
`--routing hops` never starts the router. A router call is a transaction: if a protected net changed or
a net ended up worse connected, the board is put back.

## Start

Linux:

```bash
export ROUTEAGENT_ALLEGRO=/path/to/allegro            # if not on PATH
python -m route_agent.cli.pipeline status --engine allegro
python -m route_agent.cli.pipeline bench board.brd --out runs/brd
```

Windows (Command Prompt; use the classic editor `allegro.exe`, not the new layout editor):

```bat
set ROUTEAGENT_ALLEGRO=C:\Cadence\OrCADX_26.1\tools\bin\allegro.exe
python -m route_agent.cli.pipeline status --engine allegro
python -m route_agent.cli.pipeline bench board.brd --out runs\brd --routing hops
```

This starts `allegro -nograph -s <script> board.brd`; the script loads the bridge and serves until the
run ends. Extra arguments for that command line go in `ROUTEAGENT_ALLEGRO_ARGS`.

**Attach to an editor you opened yourself** (the surest way on Windows, where your normal start-up
already has the right license settings): open the board in Allegro, set `ROUTEAGENT_ALLEGRO_LAUNCH=0`
and run the same command. It prints two lines; type them at the Allegro command line:

```
skill load "<repo>/route_agent/engines/allegro/skill/ra_bridge.il"
skill RAServeFiles("<workdir>/spool_xxxx")
```

Allegro does not react to the mouse while the run lasts; it comes back when the run ends. The routed
board is saved under `--out` as `routed.brd`; the board you opened is not saved.

### Transports

| Transport | How Python and Allegro talk | Where |
|---|---|---|
| `fifo` | two named pipes | Linux (default there) |
| `file` | one request file and one reply file per command, in a spool directory under the work directory | everywhere; the default on Windows |
| `fake` | no Allegro: an in-process stand-in reading a JSON board | tests |

Choose with `ROUTEAGENT_ALLEGRO_TRANSPORT` or the `transport` option.

## Options

Passed to `open_session(..., engine="allegro", ...)`:

| Option | Meaning |
|---|---|
| `transport` | `"fifo"`, `"file"`, `"fake"`, or your own `BridgeTransport` (default: `file` on Windows, `fifo` elsewhere) |
| `executable`, `launch`, `workdir` | which Allegro to start, whether to start it, where pipes and logs go |
| `via_padstack` | padstack for new vias (default: first via of the constraint set, else the one most used on the board). Without one the engine does not offer layer changes. In Allegro the padstack decides a via's size and span; `via_diameter_mm` / `via_drill_mm` only tell the clearance pre-check how big it is |
| `track_width_mm`, `clearance_mm`, `via_diameter_mm`, `via_drill_mm` | override what the bridge reads from the constraint set |
| `routing_tool` | `True` / `False`: PCB Router is / is not available (default: ask the bridge) |

Environment: `ROUTEAGENT_ALLEGRO` (editor executable), `ROUTEAGENT_ALLEGRO_ROUTER` (router executable),
`ROUTEAGENT_ALLEGRO_TRANSPORT` (`fifo` / `file` / `fake`), `ROUTEAGENT_ALLEGRO_LAUNCH` (`0`: attach instead of starting
Allegro), `ROUTEAGENT_ALLEGRO_ARGS` (extra command-line arguments), `ROUTEAGENT_WORKDIR` (pipes or spool, log, router files).

## Checking the bridge on your installation

Open a **copy** of a small board in Allegro, load the bridge (`skill load "…/ra_bridge.il"`), then type
each expression at the Allegro command line as `skill <expression>` and compare. Lines marked VERIFY in
the bridge are the calls most likely to need a change.

| # | Expression | Expected |
|---|---|---|
| 1 | `RACmdHello()` | `(1 "<version>" "<design>" "mils" 2 (x1 y1 x2 y2))` with your units and extents |
| 2 | `RACmdLayers()` | etch layers, top to bottom: `("TOP" … "BOTTOM")` |
| 3 | `length(RACmdNets())` | the number of nets |
| 4 | `car(RACmdPins())` | `(refdes pin x y net w h "smd"\|"thru"\|"npth" (layers…))`; check an SMD pin on the bottom side reports the bottom layer |
| 5 | `car(RACmdClines())` | `(handle net layer x1 y1 x2 y2 width)` for an existing trace |
| 6 | `car(RACmdVias())` | `(handle net x y padstack diameter 0.0 top bottom)` |
| 7 | `RACmdRules()` | `(line_width spacing ((padstack 0 0) …))`; zeros mean the constraint read failed — pass the options above |
| 8 | `RACmdAddCline("<net>" "TOP" 6.0 x1 y1 x2 y2)` between two points of that net | `("hN" 0)` and the trace appears; with a path across foreign copper: `("hN" 1)` |
| 9 | `RACmdDelete("hN")` | `nil` (nothing missing) and the trace is gone |
| 10 | `RACmdAddVia("<net>" "<padstack>" x y)` then `RACmdDelete` | a via appears / disappears |
| 11 | `RACmdDeleteSeg("<net>" "TOP" x1 y1 x2 y2)` on a trace placed in step 8 | `(1)` |
| 12 | `RACmdDrc()` | one row per DRC marker: `(constraint x y layer (nets…) text)` |
| 13 | `RACmdSave("/tmp/ra_test.brd")` | the file is written |
| 14 | `RACmdRouterProbe()` | `(1 "<path>")` when PCB Router is installed |
| 15 | `RACmdRouterRun(list("unit mil" "select net <net>" "route 5" "unselect all nets") 120)` | `(0 "<log>" "")` and the net is routed; inspect the log and `ra_router_*.do` next to it when it is not |

Then the full path: `python -m route_agent.cli.pipeline bench copy.brd --out runs/t --routing hops`,
and once step 15 works, `--routing auto`.

If the do-file commands of step 15 differ in your router release, they are generated in one place:
`route_agent/engines/allegro/router.py`.

## License notes

- Hop mode needs only what lets you open the board and run SKILL.
- Router mode checks out a PCB Router license per run; parallel runs need as many seats.
- Before publishing numbers obtained with Allegro, check the terms of your Cadence agreement.
