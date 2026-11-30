**English** | [简体中文](ARCHITECTURE_zh.md)

# Architecture

## Layers

```
Global planner / Detailed executor / loop / CLI      engine-neutral agent code
        ToolGateway        exec/gateway.py           tool specs, preconditions, budget
        BoardSession       core/session.py           revision, call log, guards, aggregates
        EngineDriver       core/driver.py            ONE class per routing engine
   kicad | allegro | sim | third-party plug-ins      engines/<name>/
```

Agent-side code never imports an engine and never branches on an engine's name. Everything an engine
can or cannot do is expressed as a *capability*.

## Two interfaces

- **`EngineDriver`** is what an engine author implements: read the board, connectivity, a hop-level
  routing session, edits, checkpoints, DRC, save, and optionally a net-level autorouter.
- **`BoardSession`** is what the agent uses. It wraps one driver and owns what is the same everywhere:
  the board revision (stale tool requests are refused), the call log the budget is charged from,
  capability checks, guards that must not depend on the tool (profile whitelist, via-size floor,
  frozen nets), and aggregate queries built from driver primitives. Its method names are the tool names.

## The canonical frame

Millimetres; y pointing down; copper layers addressed by the tool's own layer *names*, ordered top to
bottom in a `LayerStack`; nets addressed by an integer `net_code` that is stable while a board is open.
A driver converts at its boundary and nowhere else. Board geometry travels as the `schema.snapshot`
records (`PadRec`, `TrackRec`, `ViaRec` …).

## Capabilities

Required capabilities are the surface every engine has. Optional ones are declared per driver:

| Capability | Meaning | Without it |
|---|---|---|
| `route_via` | segment + via in one commit | plans with layer changes are marked unsupported for that engine |
| `finish` | the tool closes an open route to the nearest unconnected pad itself | the executor uses explicit hops only |
| `shove` | a hop may push foreign tracks aside | walkaround only, no shove retry |
| `cleanup` | the tool's track cleaner | the final cleanup is skipped |
| `delete_segment` | remove one segment | the corner-repair pass is skipped |
| `lock_net`, `set_corner_mode`, `undo_last`, `flip_posture` | tool niceties | the corresponding tool is not offered |
| `autoroute` | the tool's own net-level autorouter | the net-level stage is skipped |

A tool the engine lacks answers `{"ok": false, "unsupported": true}`; `tools_schema(capabilities=…)`
exports only what an engine can execute.

## The hop contract

A hop is `start_route(x, y, layer)` followed by exactly one commit: `route_to`, `route_via` or `finish`.
A commit is all-or-nothing and always leaves the session idle. Failure reasons are short strings in
`native_reason`; `"stuck"` is reserved for "the tool found no legal path".

## Two levels of routing

1. **Net level** (only with `autoroute`, chosen by `--routing`): the loop hands whole nets to the tool's
   autorouter, with a fence and allowed layers derived from the plan's corridors. One call is a
   transaction: it is rolled back when a protected net changed or a net ended up worse connected.
2. **Hop level** (always available): the Detailed executor walks each remaining connection through its
   corridors, retries locally, and reports evidence for the Global planner when it cannot get through.

The plan stays edge-based across both levels: after a router call, an edge is done when its two
clusters share copper; the rest go to the hop level with their planned corridors. Router calls are not
charged to the executor's call budget; they have their own cap and timeout and are reported separately.

## Engines and plug-ins

`core/registry.py` maps a board to an engine: `--engine`, then `$ROUTEAGENT_ENGINE`, then the file
suffix. An `EnginePlugin` names the engine, opens drivers, and may supply an evaluator, installation
status, and a board-list hook. Built-in engines are imported only when used; third-party engines
register through the entry-point group `route_agent.engines`.

`engines/kit` is for tools that can read and write their database but have no scriptable router:
`CopperDbDriver` turns six primitives into a complete driver (connectivity from geometry, octilinear
hops checked against clearances and then by the tool's own DRC, snapshot checkpoints). The Allegro and
sim engines are built on it.

## Scoring

An `Evaluator` scores a saved board. The KiCad engine ships PCBWorld's official evaluator, the only
source of the paper's numbers. Other engines default to `SessionEvaluator`, which re-opens the saved
board in the same engine and measures connectivity, DRC, wirelength and vias through the driver
interface. The `source` field of a score says which one produced it; the two are not comparable.

## Testing

`route_agent/testing/conformance.py` is the contract in executable form: one mixin, run against every
built-in driver (KiCad on a test double, sim, Allegro on a protocol fake, with and without a router).
A new engine adds one subclass.
