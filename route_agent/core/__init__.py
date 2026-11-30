"""Engine-neutral core: the driver interface, the session facade and the engine registry."""
from route_agent.core.driver import (  # noqa: F401
    ALL_CAPABILITIES,
    OPTIONAL_CAPABILITIES,
    REQUIRED_CAPABILITIES,
    UNSUPPORTED_FEATURES,
    EngineDriver,
    Unsupported,
)
from route_agent.core.evaluator import Evaluator, SessionEvaluator  # noqa: F401
from route_agent.core.registry import (  # noqa: F401
    EnginePlugin,
    available_engines,
    get_engine,
    open_session,
    register_engine,
    resolve_engine,
)
from route_agent.core.session import BoardSession  # noqa: F401
from route_agent.core.types import (  # noqa: F401
    MODE_SHOVE,
    MODE_WALKAROUND,
    AutorouteRequest,
    AutorouteResult,
    CleanupResult,
    DesignRules,
    EngineInfo,
    LayerStack,
    NetRequest,
    NetResult,
    RatsEdge,
    SessionState,
    Violation,
)
