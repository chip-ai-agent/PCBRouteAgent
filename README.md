**English** | [简体中文](README_zh.md)

# PCBRouteAgent: an LLM agent for PCB routing, on pluggable routing engines

[![arXiv](https://img.shields.io/badge/arXiv-2611.08175-b31b1b.svg)](https://arxiv.org/abs/2611.08175)
[![License: BSD 3-Clause](https://img.shields.io/badge/License-BSD_3--Clause-blue.svg)](LICENSE)

Yue Zhang, Jilei Sun, Liqiang Jing, Yijie Wei, Ruohan Yang

[Paper](https://arxiv.org/abs/2611.08175) | [Project page](https://chip-ai-agent.github.io/research/pcbrouteagent)

PCBRouteAgent routes printed circuit boards with two cooperating roles. A **Global planner** (an LLM
that sees the board as images plus structured data) decides the strategy: which connections go where,
on which layers, in what order. A **Detailed executor** carries the plan out inside a real routing tool
and, when something does not fit, reports structured evidence that the planner uses to revise the plan.

The routing tool is a plug-in. The agent talks to one interface and each tool implements it, so the
same agent routes a KiCad board, an Allegro board, or a board in a tool you add yourself.

<p align="center"><img src="docs/assets/method.png" alt="Overview of the method" width="100%"></p>

This repository continues the code released with the paper
[PCBRouteAgent: How Close Are LLM Agents to Becoming PCB Routing Engineers?](https://arxiv.org/abs/2611.08175).
The paper's experiments run on the KiCad engine and reproduce with the same commands (see
[Reproduce the paper](#reproduce-the-paper)).

## Engines

| Engine | Board files | How it routes | Status | Docs |
|---|---|---|---|---|
| `kicad` | `.kicad_pcb` | KiCad's push-and-shove router, through [PCBWorld](https://github.com/LGAI-Research/PCBWorld)'s headless build | complete; the engine of the paper | [kicad.md](docs/engines/kicad.md) |
| `allegro` | `.brd` | Cadence Allegro PCB Editor through a SKILL bridge: hop-level routing, plus Allegro PCB Router when you have its license | **experimental**: tested against a protocol-level fake; the SKILL bridge commands were checked by hand on OrCAD X 26.1 | [allegro.md](docs/engines/allegro.md) |
| `sim` | `.simboard.json` | pure-Python in-memory board | complete; for tests, demos and engine development | [sim.md](docs/engines/sim.md) |

The engine is chosen from the board's file suffix; `--engine NAME` or `ROUTEAGENT_ENGINE` override it.

```bash
python -m route_agent.cli.pipeline engines      # list the engines
python -m route_agent.cli.pipeline status       # what is installed on this machine
```

## Quick start

No EDA tool is needed for this. Python 3.12 or newer.

```bash
git clone -b multi-engine https://github.com/chip-ai-agent/PCBRouteAgent.git && cd PCBRouteAgent
pip install -e .
python -m route_agent.cli.pipeline bench examples/demo.simboard.json --out runs/demo
```

This routes the demo board on the `sim` engine with the deterministic executor and no model. It prints
a result line (`edges 8/8 … clean_pass=True`) and writes to `runs/demo/`:

| File | Content |
|---|---|
| `routed.simboard.json` | the routed board |
| `bench_report.json` | the score, per-net results and the full execution trace |
| `snapshot.json`, `guide_baseline.json` | what the planner sees, and the plan that was executed |

## Use a model

Without a model the first plan is computed by code and failed connections are skipped. With one, the
Global planner re-plans the connections that fail, using the executor's evidence.

```bash
pip install -e ".[llm]"
mkdir -p ~/.config/routeagent && cp .env.example ~/.config/routeagent/env && chmod 600 ~/.config/routeagent/env
# put your key into that file, then:
python -m route_agent.cli.pipeline status --probe
python -m route_agent.cli.pipeline bench examples/demo.simboard.json --out runs/demo-llm \
    --provider anthropic --model claude-opus-5-5
```

`--provider` is `anthropic`, `openai` or `none` (default). Model calls are billed by the provider;
`scripts/api_spend.py RUN_DIR` reports what a run used.

## KiCad

```bash
git clone -b multi-engine --recurse-submodules https://github.com/chip-ai-agent/PCBRouteAgent.git && cd PCBRouteAgent
(cd third_party/PCBWorld && bash tools/setup/setup_all.sh)      # builds the engine; see its docs/QUICKSTART.md
conda activate pcbworld
pip install -e ".[llm]"
python -m route_agent.cli.pipeline bench BOARD_unrouted.kicad_pcb --out runs/one \
    --provider anthropic --model claude-opus-5-5 --reward-config drc_dense_errors_only_eval
```

To use an existing PCBWorld checkout, set `PCBWORLD_ROOT=/path/to/PCBWorld`. Saved boards are scored
with PCBWorld's official evaluator.

## Allegro

```bash
export ROUTEAGENT_ALLEGRO=/path/to/allegro        # if it is not on PATH
python -m route_agent.cli.pipeline bench board.brd --out runs/brd --routing auto
```

`--routing auto` (default) uses Allegro PCB Router for whole nets when it is available and hop-level
routing for what it leaves open; `--routing hops` never uses the router; `--routing router` requires it.

Allegro support is experimental; details are in [docs/engines/allegro.md](docs/engines/allegro.md).

Note: Allegro's API is often unstable. If a run times out, you may need to retry it; this is on
Allegro's side and we cannot optimise it.

## Reproduce the paper

```bash
export PCBWORLD_DATA_ROOT=/path/to/datasets       # PCBWorld-Bench test splits, prepared with PCBWorld's tooling
scripts/run_pcbworld.sh -m claude-opus-5-5                # D2, D3-A, D3-B and D3-C
scripts/run_pcbworld.sh -m claude-haiku-5-5 -s d3b        # one split
scripts/run_pcbworld.sh -m none -s "d3b d3c"              # without model calls
python scripts/summarize.py runs/<run>                    # result table of a finished run
```

The script routes every board of the chosen splits on the KiCad engine, scores each saved board with
PCBWorld's official evaluator and prints the result table. Options: `-o DIR` output directory, `-n` dry
run, arguments after `--` go to `benchset`.

## Add your own engine

A routing engine is one class (`EngineDriver`) and one registration (`EnginePlugin`), in your own package
if you like. Tools that can read and write their database but have no scriptable router need only six
methods, and a conformance test suite tells you when the driver is right.

- [docs/ADDING_AN_ENGINE.md](docs/ADDING_AN_ENGINE.md): step by step
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): how the pieces fit
- [CONTRIBUTING.md](CONTRIBUTING.md): running the tests

## Repository layout

```
route_agent/
  core/        the engine interface (EngineDriver), the session the agent drives, the engine registry
  engines/     kicad, allegro, sim, and kit (base class for tools that only place raw copper)
  snapshot/  guide/  global_planner/  prompts/     what the planner sees, and its plans
  exec/  loop/                                     the Detailed executor and the feedback loop
  cli/         python -m route_agent.cli.pipeline
  testing/     the driver conformance suite
configs/board_lists/   scripts/                    the paper's test splits and the end-to-end runner
docs/        architecture, engine guides, design records
examples/    a demo board for the sim engine
```

## Citation

```bibtex
@misc{zhang2026pcbrouteagentclosellmagents,
      title={PCBRouteAgent: How Close Are LLM Agents to Becoming PCB Routing Engineers?},
      author={Yue Zhang and Jilei Sun and Liqiang Jing and Yijie Wei and Ruohan Yang},
      year={2026},
      eprint={2611.08175},
      archivePrefix={arXiv},
      primaryClass={cs.AI},
      url={https://arxiv.org/abs/2611.08175},
}
```

## License

BSD 3-Clause. See [LICENSE](LICENSE) and [NOTICE.md](NOTICE.md). Routing tools are not part of this
repository: KiCad runs through PCBWorld, Allegro through your own licensed installation.
