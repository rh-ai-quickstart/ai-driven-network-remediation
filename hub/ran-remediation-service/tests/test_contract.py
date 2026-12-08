"""Contract checks for the messages that enter and leave RAN remediation."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from unittest.mock import patch

import jsonschema
import pytest
from ran_remediation_service.models import RemediationState
from ran_remediation_service.nodes.audit import audit_node
from ran_remediation_service.nodes.decide import _CATEGORY_TO_TEMPLATE, _NON_AUTO_REMEDIABLE_CATEGORIES


def test_every_contract_root_cause_category_has_exactly_one_remediation_outcome():
    contract_path = Path(__file__).parents[3] / "contracts" / "ran-anomaly-enriched.schema.json"
    contract = json.loads(contract_path.read_text())
    categories = contract["properties"]["root_cause_category"]["enum"]

    automated = _CATEGORY_TO_TEMPLATE.keys()
    manual = _NON_AUTO_REMEDIABLE_CATEGORIES
    assert automated.isdisjoint(manual)
    assert automated | manual == set(categories)


@pytest.mark.parametrize(
    "outcome",
    [
        {"template_name": "ran-load-balance", "job_id": "42", "job_status": "successful", "success": True},
        {
            "template_name": "ran-load-balance",
            "job_status": "failed",
            "failure_stage": "aap_launch",
            "failure_reason": "Template not found",
        },
        {"escalation_reason": "manual_category", "servicenow_ticket": "INC0010001"},
        {"escalation_reason": "low_confidence", "servicenow_ticket": "INC0010002"},
        {"escalation_reason": "unknown_category", "servicenow_ticket": "INC0010003"},
        {
            "escalation_reason": "manual_category",
            "servicenow_error": "ServiceNow unavailable",
        },
        {
            "escalation_reason": "low_confidence",
            "servicenow_error": "ServiceNow unavailable",
        },
        {
            "escalation_reason": "unknown_category",
            "servicenow_error": "ServiceNow unavailable",
        },
        pytest.param(
            {
                "escalation_reason": "remediation_failed",
                "template_name": "ran-load-balance",
                "job_id": "42",
                "job_status": "failed",
                "failure_stage": "aap_job",
                "failure_reason": "AAP job finished with status failed",
                "servicenow_ticket": "INC0010003",
            },
            id="remediation_failed_with_ticket",
        ),
        pytest.param(
            {
                "escalation_reason": "remediation_failed",
                "template_name": "ran-load-balance",
                "job_id": "42",
                "job_status": "failed",
                "failure_stage": "aap_job",
                "failure_reason": "AAP job finished with status failed",
                "servicenow_ticket": None,
                "servicenow_error": "ServiceNow unavailable",
            },
            id="remediation_failed_with_servicenow_error",
        ),
    ],
)
def test_published_remediation_result_matches_contract(outcome):
    state = RemediationState(
        incident_id="incident-123", zone="B", application="File", ad_label="anomalous", ad_confidence=0.98, **outcome
    )
    with patch("ran_remediation_service.nodes.audit.publish_remediation_record", return_value=42) as publish:
        audit_node(state)

    publish.assert_called_once()
    payload = publish.call_args.args[0]
    contract = Path(__file__).parents[3] / "contracts" / "ran-remediation-results.schema.json"
    schema = json.loads(contract.read_text())
    jsonschema.Draft202012Validator.check_schema(schema)
    validator = jsonschema.Draft202012Validator(schema, format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER)
    validator.validate(payload)
    if payload["remediation_action"] == "escalate" and payload["servicenow_ticket"] is None:
        del payload["servicenow_error"]
        with pytest.raises(jsonschema.ValidationError, match="servicenow_error.*required"):
            validator.validate(payload)


def test_each_predicted_label_has_a_seeded_playbook_file():
    root = Path(__file__).parents[3]
    spec = importlib.util.spec_from_file_location("aap_mock_contract", root / "hub/infra/aap-mock/main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    templates = {item["name"]: item["playbook"] for item in module.job_templates_db.values()}

    for template in _CATEGORY_TO_TEMPLATE.values():
        assert template in templates
        assert (root / templates[template]).is_file()
