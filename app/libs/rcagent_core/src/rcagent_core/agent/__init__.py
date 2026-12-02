"""LLM agent: read-only tools, the verification loop, prompts and the rules of configuration (g)
(docs/ARCHITECTURE.md §7)."""

from rcagent_core.agent.brief import DecisionSession, Feedback, IncidentBrief
from rcagent_core.agent.loop import Agent, AgentLimits, AgentSession
from rcagent_core.agent.prompts import PROMPTS_VERSION, Prompts, load_prompts
from rcagent_core.agent.rules import RulesAgent, RulesSession
from rcagent_core.agent.tools import ToolBox, ToolResult, investigation_scope, spanmetrics_edges

__all__ = [
    "PROMPTS_VERSION",
    "Agent",
    "AgentLimits",
    "AgentSession",
    "DecisionSession",
    "Feedback",
    "IncidentBrief",
    "Prompts",
    "RulesAgent",
    "RulesSession",
    "ToolBox",
    "ToolResult",
    "investigation_scope",
    "load_prompts",
    "spanmetrics_edges",
]
