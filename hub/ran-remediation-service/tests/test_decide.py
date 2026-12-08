"""Unit tests for deciding whether to automate or escalate a Mantis RCA label."""

import pytest
from ran_remediation_service.models import RemediationState
from ran_remediation_service.nodes.decide import (
    _CATEGORY_TO_TEMPLATE,
    decide_node,
)


@pytest.mark.parametrize(("category", "expected_template"), _CATEGORY_TO_TEMPLATE.items())
def test_predicted_label_selects_its_own_template(category, expected_template):
    result = decide_node(RemediationState(root_cause_category=category, ml_confidence=0.95))
    assert result["template_name"] == expected_template
    assert result["extra_vars"]["root_cause_category"] == category


@pytest.mark.parametrize(
    ("category", "reason"),
    [
        ("Antenna Failure", "manual_category"),
        ("Faulty RF Filters (Temporal)", "manual_category"),
        ("Resource Allocation Bugs", "manual_category"),
        ("new category", "unknown_category"),
    ],
)
def test_category_without_an_automated_fix_escalates(category, reason):
    result = decide_node(RemediationState(root_cause_category=category, ml_confidence=0.95))
    assert result["escalation_reason"] == reason
    assert not result.get("template_name")
    assert not result.get("extra_vars")


def test_low_confidence_prediction_escalates_without_selecting_a_template():
    enriched = {
        "incident_id": "interference-001",
        "root_cause_category": "Co-Channel Interference (Severe)",
        "ml_confidence": 0.001,
    }
    result = decide_node(RemediationState.model_validate(enriched))
    assert result["escalation_reason"] == "low_confidence"
    assert result["template_name"] == ""
    assert result["extra_vars"] == {}


def test_decide_node_returns_incident_extra_vars():
    state = RemediationState(
        incident_id="abc123",
        zone="B",
        application="Twitch",
        ad_label="anomalous",
        ad_confidence=0.98,
        ml_confidence=0.95,
        root_cause_category="Doppler Shift (Severe)",
        root_cause="cell outage",
        recommended_fix="recover cell",
    )
    result = decide_node(state)
    assert result["template_name"] == "ran-doppler-shift-response"
    assert result["extra_vars"]["incident_id"] == "abc123"


def test_category_templates_are_unique():
    assert len(_CATEGORY_TO_TEMPLATE.values()) == len(set(_CATEGORY_TO_TEMPLATE.values()))
