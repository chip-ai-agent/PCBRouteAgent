# Contributing

Bug reports and pull requests are welcome.

```bash
git clone -b multi-engine https://github.com/chip-ai-agent/PCBRouteAgent.git && cd PCBRouteAgent
pip install -e ".[llm,test]"

# no EDA tool needed: core, sim engine, Allegro engine against its protocol fake
python -m unittest route_agent.tests.test_conformance route_agent.tests.test_registry \
    route_agent.tests.test_allegro route_agent.tests.test_netstage route_agent.tests.test_packaging route_agent.tests.test_kit

# everything (KiCad tests need PCBWorld's Python sources: clone with --recurse-submodules or set PCBWORLD_ROOT)
python -m unittest discover -s route_agent/tests
```

- Adding a routing engine: [docs/ADDING_AN_ENGINE.md](docs/ADDING_AN_ENGINE.md). A new driver comes with a
  `DriverConformance` test class.
- Agent-side code (`core`, `exec`, `loop`, `guide`, `snapshot`, `cli`) never imports an engine package
  and never branches on an engine name; engine differences are capabilities.
- If you have Allegro: running the bridge check in
  [docs/engines/allegro.md](docs/engines/allegro.md) and reporting the results is a very useful contribution.
- Never commit API keys, run outputs, routed boards, datasets, or files that belong to an EDA vendor.
