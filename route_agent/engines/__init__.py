"""Routing engines. One sub-package per engine, each exporting ``PLUGIN`` (an ``EnginePlugin``).

    kicad     KiCad's push-and-shove router through PCBWorld's headless engine
    allegro   Cadence Allegro PCB Editor through a SKILL bridge
    sim       pure-Python in-memory board (tests, demos, driver development)
    kit       building blocks for engines that only place raw copper

Nothing here is imported until an engine is used (``core.registry``).
"""
