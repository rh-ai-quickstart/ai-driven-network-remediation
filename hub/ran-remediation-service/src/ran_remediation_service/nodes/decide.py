"""Select an AAP job template or escalate based on RCA confidence and category."""

from __future__ import annotations

from loguru import logger

from ran_remediation_service import config
from ran_remediation_service.models import EscalationReason, RemediationState

# Template names must match entries seeded in hub/infra/aap-mock/main.py.
_CATEGORY_TO_TEMPLATE = {
    "Co-Channel Interference (Mild)": "ran-interference-mitigation",
    "Co-Channel Interference (Severe)": "ran-severe-interference-mitigation",
    "Doppler Shift (Severe)": "ran-doppler-shift-response",
    "Faulty Handover Algorithm (Too Frequent)": "ran-handover-stabilization",
    "Buffer Overflow (Gradual Buildup)": "ran-buffer-relief",
    "High Network Congestion (Gradual Buildup)": "ran-load-balance",
    "High Network Congestion (Sudden Spike)": "ran-sudden-congestion-relief",
}

_NON_AUTO_REMEDIABLE_CATEGORIES = frozenset(
    {
        "Antenna Failure",
        "Faulty RF Filters (Temporal)",
        "Resource Allocation Bugs",
    }
)


def decide_node(state: RemediationState) -> dict:
    category = state.root_cause_category
    template = _CATEGORY_TO_TEMPLATE.get(category)
    reason: EscalationReason | None = None
    if state.ml_confidence < config.RCA_CONFIDENCE_THRESHOLD:
        reason = "low_confidence"
    elif template is None:
        reason = "manual_category" if category in _NON_AUTO_REMEDIABLE_CATEGORIES else "unknown_category"

    if reason is not None:
        logger.info(
            "Decide: incident_id={} category={} rca_confidence={} escalation_reason={}",
            state.incident_id,
            category,
            state.ml_confidence,
            reason,
        )
        return {"escalation_reason": reason, "template_name": "", "extra_vars": {}}

    extra_vars = {
        "incident_id": state.incident_id,
        "zone": state.zone,
        "application": state.application,
        "ad_label": state.ad_label,
        "ad_confidence": state.ad_confidence,
        "root_cause_category": state.root_cause_category,
        "root_cause": state.root_cause,
        "recommended_fix": state.recommended_fix,
    }

    logger.info(
        "Decide: incident_id={} zone={} → template={}",
        state.incident_id,
        state.zone,
        template,
    )
    return {"template_name": template, "extra_vars": extra_vars, "escalation_reason": None}
