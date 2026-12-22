from .base import Method
from .random_baseline import RandomBaseline
from .rule_baseline import RuleBaseline
from .baro_baseline import BaroBaseline
from .llm_baseline import LLMBaseline
from .agent_method import AgentMethod, MultiAgentMethod

# Name in config -> class.
REGISTRY: dict[str, type[Method]] = {
    RandomBaseline.name: RandomBaseline,
    RuleBaseline.name: RuleBaseline,
    BaroBaseline.name: BaroBaseline,
    LLMBaseline.name: LLMBaseline,
    AgentMethod.name: AgentMethod,
    MultiAgentMethod.name: MultiAgentMethod,
}

__all__ = ["Method", "RandomBaseline", "RuleBaseline", "BaroBaseline", "LLMBaseline", "AgentMethod",
           "MultiAgentMethod", "REGISTRY"]
