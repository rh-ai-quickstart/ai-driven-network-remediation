"""Route RAN anomalies through automated remediation or escalation, then notify and audit."""

from __future__ import annotations

from typing import Literal

from langgraph.graph import END, START, StateGraph

from ran_remediation_service.models import RemediationState
from ran_remediation_service.nodes import (
    audit_node,
    decide_node,
    escalate_node,
    notify_node,
    remediate_node,
)


def _route_decision(state: RemediationState) -> Literal["escalate", "remediate"]:
    return "escalate" if state.escalation_reason else "remediate"


def _route_remediation(state: RemediationState) -> Literal["escalate", "notify"]:
    return "escalate" if state.escalation_reason else "notify"


def build_graph():
    graph = StateGraph(RemediationState)

    graph.add_node("decide", decide_node)
    graph.add_node("remediate", remediate_node)
    graph.add_node("escalate", escalate_node)
    graph.add_node("notify", notify_node)
    graph.add_node("audit", audit_node)

    graph.add_edge(START, "decide")
    graph.add_conditional_edges("decide", _route_decision)
    graph.add_conditional_edges("remediate", _route_remediation)
    graph.add_edge("escalate", "notify")
    graph.add_edge("notify", "audit")
    graph.add_edge("audit", END)

    return graph.compile()
