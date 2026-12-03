"""End-to-end Telco O-RAN incident outcome test.

Drives the whole Workflow 2 chain from the chatbot BFF: a demo trigger publishes
a TelecomTS fixture to Kafka, ran-anomaly-detector flags it, ran-rca-service
enriches it, and ran-remediation-service launches an AAP job or opens a ticket. The
chatbot joins the remediation result or RCA failure status by incident_id.
The Kind PR environment has no RCA classifier and must stop at classification;
deployments with a classifier exercise AAP remediation and ServiceNow escalation.

Set RAN_CHATBOT_SERVICE_URL to override the default http://localhost:8008 and
REMEDIATION_E2E_TIMEOUT to allow more than 240s for the chain to settle.
RCA_E2E_EXPECT_CLASSIFIER=false selects the Kind failure-status expectation.
"""

import os
import time

import pytest

pytestmark = pytest.mark.telco

_TIMEOUT_SECONDS = int(os.environ.get("REMEDIATION_E2E_TIMEOUT", "240"))
_POLL_SECONDS = 5
_EXPECT_CLASSIFIER = os.environ.get("RCA_E2E_EXPECT_CLASSIFIER", "true").lower() == "true"


def _trigger_and_wait(ran_chatbot_client, scenario: str) -> dict:
    trigger = ran_chatbot_client.post("/api/demo/trigger", json={"scenario": scenario})
    assert trigger.status_code == 200
    incident_id = trigger.json()["incident_id"]

    deadline = time.monotonic() + _TIMEOUT_SECONDS
    anomaly = None
    while time.monotonic() < deadline:
        response = ran_chatbot_client.get("/api/anomalies")
        assert response.status_code == 200
        anomaly = next((a for a in response.json()["anomalies"] if a["incident_id"] == incident_id), None)
        if anomaly is not None:
            incident_status = anomaly["incident_status"] or {}
            if anomaly["remediation_status"] is not None or incident_status.get("stage") == "rca_classification":
                return anomaly
        time.sleep(_POLL_SECONDS)
    stage = "was never detected" if anomaly is None else "had no final outcome"
    pytest.fail(f"incident {incident_id} {stage} within {_TIMEOUT_SECONDS}s (last seen: {anomaly})")


def test_demo_trigger_reaches_expected_incident_outcome(ran_chatbot_client):
    scenario = "handover_fault" if _EXPECT_CLASSIFIER else "antenna_failure"
    anomaly = _trigger_and_wait(ran_chatbot_client, scenario)
    if not _EXPECT_CLASSIFIER:
        status = anomaly["incident_status"]
        assert status is not None, anomaly
        assert status["incident_id"] == anomaly["incident_id"]
        assert status["stage"] == "rca_classification"
        assert status["outcome"] == "failed"
        assert status["error_reason"] == "classifier not configured"
        assert anomaly["remediation_status"] is None, anomaly
        assert anomaly["remediation_job_id"] is None, anomaly
        return

    assert anomaly["incident_status"] is None, anomaly
    assert anomaly["remediation_status"] == "completed", anomaly
    assert anomaly["remediation_template_name"] == "ran-handover-stabilization"
    assert anomaly["remediation_job_id"]


@pytest.mark.skipif(not _EXPECT_CLASSIFIER, reason="Escalation requires the deployed RCA classifier")
def test_antenna_failure_escalates_to_mock_servicenow_without_an_aap_job(ran_chatbot_client, servicenow_mock_client):
    anomaly = _trigger_and_wait(ran_chatbot_client, "antenna_failure")
    assert anomaly["root_cause_category"] == "Antenna Failure", anomaly
    assert anomaly["remediation_status"] == "escalated", anomaly
    assert anomaly["remediation_escalation_reason"] == "manual_category"
    assert not anomaly["remediation_template_name"]
    assert not anomaly["remediation_job_id"]
    ticket_number = anomaly["remediation_servicenow_ticket"]
    assert ticket_number, anomaly

    response = servicenow_mock_client.get("/nav_to.do", params={"uri": f"incident.do?sysparm_query=number={ticket_number}"})
    response.raise_for_status()
    ticket = response.json()["result"]
    assert ticket["number"] == ticket_number
    assert ticket["short_description"] == f"[AI-NOC][RAN] Antenna Failure – {anomaly['application']} in {anomaly['zone']}"
    assert "Escalation Reason: manual_category" in ticket["description"]
    assert str(ticket["priority"]) == "2"
