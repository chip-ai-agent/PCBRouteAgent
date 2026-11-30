"""PCBRouteAgent: a Global / Detailed two-role LLM agent for PCB routing, on pluggable routing engines.

    core       engine-neutral contracts: EngineDriver (what an engine implements), BoardSession
               (what the agent drives), the engine registry, evaluators
    engines    one package per routing engine: kicad, allegro, sim (+ kit for raw-copper tools)
    schema     shared contracts: Snapshot, RouteGuidePlan, DetailedSubtask, FeedbackPacket, patch
    snapshot   Snapshot builder and the calibrated views the Global role looks at
    guide      plan validation, compilation into Detailed subtasks, patch merge, baseline plan
    exec       tool gateway and the deterministic Detailed executor + orchestrator
    loop       feedback routing policy and budgets
    prompts    Global / Detailed prompt bundles
    cli        ``python -m route_agent.cli.pipeline``

Importing this package loads no routing engine.
"""
__version__ = "0.2.0"
