"""Integration tests for the full LangGraph pipeline."""

import json
from contextlib import ExitStack, contextmanager
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from unittest.mock import patch
from unittest.mock import patch as sync_patch

import jsonschema
import pytest
from ran_remediation_service import config
from ran_remediation_service.aap_client import AAPError
from ran_remediation_service.graph import build_graph
from ran_remediation_service.models import RemediationState
from ran_remediation_service.nodes.audit import (
    audit_node,
    build_audit_payload,
    publish_remediation_record,
)

_ANTENNA_SAMPLE = {
    "incident_id": "a3f7c2d1",
    "zone": "A",
    "application": "File",
    "ad_label": "anomalous",
    "ad_confidence": 0.9995,
    "ml_confidence": 0.82,
    "root_cause_category": "Antenna Failure",
    "root_cause": "Signal degradation consistent with antenna misalignment.",
    "recommended_fix": "Adjust antenna tilt per vendor guide Section 4.3.2.",
}

_DOPPLER_SAMPLE = {
    "incident_id": "b9e1f4a2",
    "zone": "C",
    "application": "Twitch",
    "ad_label": "anomalous",
    "ad_confidence": 0.9999,
    "ml_confidence": 0.95,
    "root_cause_category": "Doppler Shift (Severe)",
    "root_cause": "High Doppler spread destabilized the link.",
    "recommended_fix": "Apply the Doppler shift response.",
}

_GENERIC_SAMPLE = {
    "incident_id": "c0d2e5b3",
    "zone": "B",
    "application": "YouTube",
    "ad_label": "anomalous",
    "ad_confidence": 0.88,
    "ml_confidence": 0.95,
    "root_cause_category": "unknown",
    "root_cause": "Undetermined anomaly — no specific pattern matched.",
    "recommended_fix": "Check system logs.",
}


@contextmanager
def _patch_aap(job_id: int, output: str):
    """Patch the aap_client calls for a job that launches and succeeds at once."""
    values = {
        "launch_job": job_id,
        "get_job_status": {
            "status": "successful",
            "failed": False,
            "elapsed": 1.0,
            "finished": "2026-09-21T10:00:00Z",
        },
        "get_job_output": output,
    }
    with ExitStack() as stack:
        for name, value in values.items():
            stack.enter_context(
                patch(f"ran_remediation_service.nodes.remediate.{name}", new_callable=AsyncMock, return_value=value)
            )
        yield


@pytest.mark.asyncio
async def test_graph_remediates_at_the_default_confidence_threshold():
    with (
        _patch_aap(10, "ok=2 changed=1"),
        patch("ran_remediation_service.nodes.escalate._invoke_tool", new_callable=AsyncMock) as invoke,
        patch("ran_remediation_service.nodes.audit.publish_remediation_record", return_value=0) as publish,
        patch("ran_remediation_service.nodes.notify.SLACK_ENABLED", True),
        patch("ran_remediation_service.nodes.notify.SLACK_BOT_TOKEN", "test"),
        patch("ran_remediation_service.nodes.notify.WebClient") as slack_client,
    ):
        result = await build_graph().ainvoke({**_DOPPLER_SAMPLE, "ml_confidence": 0.80})

    assert result["template_name"] == "ran-doppler-shift-response"
    assert result["success"] is True
    assert result["job_id"] == "10"
    invoke.assert_not_awaited()
    post_message = slack_client.return_value.chat_postMessage
    post_message.assert_called_once()
    attachment, = post_message.call_args.kwargs["attachments"]
    assert attachment["color"] == "#00AA00"
    publish.assert_called_once()
    record = publish.call_args.args[0]
    assert record["remediation_action"] == "launch_template"
    assert record["servicenow_ticket"] is None
    assert record["escalation_reason"] is None
    assert record["success"] is True


@pytest.mark.asyncio
async def test_graph_launches_doppler_response_when_llm_explanation_is_unavailable():
    graph = build_graph()
    enriched = {**_DOPPLER_SAMPLE, "root_cause": "", "recommended_fix": ""}
    with (
        patch("ran_remediation_service.nodes.remediate.launch_job", new_callable=AsyncMock, return_value=42) as launch,
        patch("ran_remediation_service.nodes.remediate.get_job_status", new_callable=AsyncMock, return_value={
            "status": "successful", "failed": False, "elapsed": 1.0, "finished": "2026-10-22T10:31:00Z",
        }),
        patch("ran_remediation_service.nodes.remediate.get_job_output", new_callable=AsyncMock, return_value="Doppler response complete"),
        patch("ran_remediation_service.nodes.audit.publish_remediation_record", return_value=0),
        patch("ran_remediation_service.nodes.notify.SLACK_ENABLED", False),
    ):
        result = await graph.ainvoke(enriched)

    assert result["template_name"] == "ran-doppler-shift-response"
    assert result["job_status"] == "successful"
    assert result["success"] is True
    launch.assert_awaited_once()
    assert launch.await_args.args[0] == "ran-doppler-shift-response"
    assert launch.await_args.args[1]["root_cause"] == ""
    assert launch.await_args.args[1]["recommended_fix"] == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("label", ["Co-Channel Interference (Mild)", "Co-Channel Interference (Severe)"])
async def test_graph_launches_interference_mock_job_just_above_the_threshold(label):
    graph = build_graph()
    enriched = {
        **_ANTENNA_SAMPLE,
        "root_cause_category": label,
        "ml_confidence": 0.801,
    }
    with (
        patch("ran_remediation_service.nodes.remediate.launch_job", new_callable=AsyncMock, return_value=21) as launch,
        patch("ran_remediation_service.nodes.remediate.get_job_status", new_callable=AsyncMock, return_value={
            "status": "successful", "failed": False, "elapsed": 1.0, "finished": "2026-09-21T10:00:00Z",
        }),
        patch("ran_remediation_service.nodes.remediate.get_job_output", new_callable=AsyncMock, return_value="ok"),
        patch("ran_remediation_service.nodes.audit.publish_remediation_record", return_value=0),
        patch("ran_remediation_service.nodes.notify.SLACK_ENABLED", False),
    ):
        result = await graph.ainvoke(enriched)

    assert result["template_name"] == ("ran-interference-mitigation" if label.endswith("(Mild)") else "ran-severe-interference-mitigation")
    assert result["success"] is True
    launch.assert_awaited_once()
    assert launch.await_args.args[0] == result["template_name"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("anomaly", "reason", "priority", "threshold"),
    [
        pytest.param(_ANTENNA_SAMPLE, "manual_category", 2, None, id="manual-category"),
        pytest.param(_GENERIC_SAMPLE, "unknown_category", 3, None, id="unknown-category"),
        pytest.param(
            {**_DOPPLER_SAMPLE, "ml_confidence": 0.799}, "low_confidence", 3, None, id="below-default-threshold"
        ),
        pytest.param(
            {**_DOPPLER_SAMPLE, "ml_confidence": 0.849}, "low_confidence", 3, 0.85, id="below-custom-threshold"
        ),
        pytest.param(
            {**_ANTENNA_SAMPLE, "ml_confidence": 0.799}, "low_confidence", 3, None, id="uncertain-hardware-fault"
        ),
    ],
)
async def test_graph_escalates_to_servicenow_without_launching_aap(anomaly, reason, priority, threshold, monkeypatch):
    if threshold is not None:
        monkeypatch.setattr(config, "RCA_CONFIDENCE_THRESHOLD", threshold)

    with (
        patch("ran_remediation_service.nodes.remediate.launch_job", new_callable=AsyncMock) as launch,
        patch(
            "ran_remediation_service.nodes.escalate._invoke_tool",
            new_callable=AsyncMock,
            return_value={"success": True, "ticket_number": "INC0010001"},
        ) as invoke,
        patch("ran_remediation_service.nodes.escalate.SERVICENOW_ASSIGNMENT_GROUP", "RAN-NOC"),
        patch("ran_remediation_service.nodes.audit.publish_remediation_record", return_value=0) as publish,
        patch("ran_remediation_service.nodes.notify.SLACK_ENABLED", True),
        patch("ran_remediation_service.nodes.notify.SLACK_BOT_TOKEN", "test"),
        patch("ran_remediation_service.nodes.notify.SERVICENOW_INSTANCE_URL", "https://tickets.example.test"),
        patch("ran_remediation_service.nodes.notify.WebClient") as slack_client,
    ):
        result = await build_graph().ainvoke(anomaly)

    launch.assert_not_awaited()
    invoke.assert_awaited_once()
    tool, args = invoke.await_args.args
    assert tool == "create_incident"
    category, app, zone = (anomaly[key] for key in ("root_cause_category", "application", "zone"))
    assert args["short_description"] == f"[AI-NOC][RAN] {category} – {app} in {zone}"
    assert args["subcategory"] == "RAN"
    assert args["assignment_group"] == "RAN-NOC"
    assert args["priority"] == priority
    assert anomaly["root_cause"] in args["description"]
    assert anomaly["recommended_fix"] in args["description"]
    assert f"Escalation Reason: {reason}" in args["description"]
    assert f"Zone: {zone}" in args["description"]
    assert f"Application: {app}" in args["description"]
    assert f"Anomaly Detection Confidence: {anomaly['ad_confidence']}" in args["description"]
    assert f"RCA Confidence: {anomaly['ml_confidence']}" in args["description"]
    if reason == "low_confidence":
        assert "Investigate the classification before taking action." in args["description"]

    post_message = slack_client.return_value.chat_postMessage
    post_message.assert_called_once()
    message = post_message.call_args.kwargs
    assert "escalated" in message["text"]
    attachment, = message["attachments"]
    assert attachment["color"] == "#FFAA00"
    fields = [field["text"] for block in attachment["blocks"] for field in block.get("fields", [])]
    assert fields == [
        f"*Incident ID:*\n{anomaly['incident_id']}",
        f"*Zone:*\n{zone}",
        f"*Application:*\n{app}",
        f"*Escalation reason:*\n{reason}",
        "*Ticket:*\n<https://tickets.example.test/nav_to.do?uri=incident.do%3Fsysparm_query%3Dnumber%3DINC0010001|INC0010001>",
        f"*Priority:*\n{priority}",
    ]

    assert result["servicenow_ticket"] == "INC0010001"
    publish.assert_called_once()
    record = publish.call_args.args[0]
    assert record["remediation_action"] == "escalate"
    assert record["escalation_reason"] == reason
    assert record["servicenow_ticket"] == "INC0010001"
    assert record["template_name"] == ""
    assert record["job_id"] == ""
    assert record["success"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("slack_unavailable", [False, True], ids=["slack-available", "slack-unavailable"])
@pytest.mark.parametrize(
    ("tool_result", "expected_error"),
    [
        ({"return_value": {"success": False, "error": "ServiceNow unavailable"}}, "ServiceNow unavailable"),
        ({"side_effect": RuntimeError("ServiceNow unavailable")}, "ServiceNow unavailable"),
        ({"return_value": {"success": True}}, "ServiceNow tool did not return a ticket number"),
    ],
)
async def test_graph_audits_a_servicenow_failure_and_continues_to_notify(tool_result, expected_error, slack_unavailable):
    with (
        patch("ran_remediation_service.nodes.remediate.launch_job", new_callable=AsyncMock) as launch,
        patch("ran_remediation_service.nodes.escalate._invoke_tool", new_callable=AsyncMock, **tool_result),
        patch("ran_remediation_service.nodes.audit.publish_remediation_record", return_value=0) as publish,
        patch("ran_remediation_service.nodes.notify.SLACK_ENABLED", True),
        patch("ran_remediation_service.nodes.notify.SLACK_BOT_TOKEN", "test"),
        patch("ran_remediation_service.nodes.notify.WebClient") as slack_client,
    ):
        post_message = slack_client.return_value.chat_postMessage
        if slack_unavailable:
            post_message.side_effect = OSError("Slack unavailable")
        await build_graph().ainvoke(_ANTENNA_SAMPLE)

    launch.assert_not_awaited()
    post_message.assert_called_once()
    attachment, = post_message.call_args.kwargs["attachments"]
    assert attachment["color"] == "#FFAA00"
    fields = [field["text"] for block in attachment["blocks"] for field in block.get("fields", [])]
    assert "*Ticket:*\nServiceNow ticket creation failed." in fields
    assert all("nav_to.do" not in field for field in fields)
    publish.assert_called_once()
    record = publish.call_args.args[0]
    assert record["remediation_action"] == "escalate"
    assert record["escalation_reason"] == "manual_category"
    assert record["servicenow_ticket"] is None
    assert record["servicenow_error"] == expected_error
    assert record["failure_stage"] == ""
    assert record["failure_reason"] == ""
    assert record["success"] is False


@pytest.mark.parametrize(
    "tool_result",
    [
        {"success": True, "ticket_number": "INC0010001"},
        {"success": False, "error": "ServiceNow unavailable"},
    ],
    ids=["ticket-created", "ticket-unavailable"],
)
async def test_graph_audits_when_escalation_finishes(tool_result):
    enrichment_time = "2026-11-19T10:00:00Z"
    escalation_time = "2026-11-19T10:04:30Z"
    with (
        patch("ran_remediation_service.nodes.escalate.now_iso", return_value=escalation_time),
        patch("ran_remediation_service.nodes.escalate._invoke_tool", new_callable=AsyncMock, return_value=tool_result),
        patch("ran_remediation_service.nodes.audit.publish_remediation_record", return_value=0) as publish,
        patch("ran_remediation_service.nodes.notify.SLACK_ENABLED", False),
    ):
        await build_graph().ainvoke({**_ANTENNA_SAMPLE, "timestamp": enrichment_time})

    assert publish.call_args.args[0]["timestamp"] == escalation_time


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_response", "timeout", "job_status", "stage", "reason"),
    [
        pytest.param(
            {"return_value": {
                "status": "failed",
                "failed": True,
                "result_traceback": "Traceback (most recent call last):\n    run_playbook()\nRuntimeError: AAP task failed",
            }},
            120, "failed", "aap_job", "RuntimeError: AAP task failed", id="failed",
        ),
        pytest.param(
            {"return_value": {"status": "error"}}, 120, "error", "aap_job",
            "Job 42 finished with status error", id="errored",
        ),
        pytest.param(
            {"return_value": {"status": "successful", "failed": True}}, 120, "failed", "aap_job",
            "Job 42 finished with status failed", id="successful-status-with-failure-flag",
        ),
        pytest.param(
            {"side_effect": AAPError("Controller unavailable")}, 120, "failed", "aap_poll",
            "Controller unavailable", id="poll-error",
        ),
        pytest.param(
            {"return_value": {"status": "running"}}, 0.01, "timed_out", "aap_timeout",
            "Job 42 timed out after 0.01s", id="timed-out",
        ),
    ],
)
@pytest.mark.parametrize("ticket_created", [True, False], ids=["ticket-created", "ticket-unavailable"])
async def test_graph_escalates_unsuccessful_aap_job_with_failure_details(
    status_response, timeout, job_status, stage, reason, ticket_created,
):
    tool_result = (
        {"success": True, "ticket_number": "INC0010001"}
        if ticket_created else {"success": False, "error": "ServiceNow unavailable"}
    )
    escalation_time = "2026-11-19T10:04:30Z"
    with (
        patch("ran_remediation_service.nodes.escalate.now_iso", return_value=escalation_time),
        patch("ran_remediation_service.nodes.remediate.launch_job", return_value=42),
        patch("ran_remediation_service.nodes.remediate.get_job_status", **status_response),
        patch("ran_remediation_service.nodes.remediate.get_job_output", return_value="PLAY RECAP"),
        patch("ran_remediation_service.nodes.remediate.JOB_TIMEOUT_SECONDS", timeout),
        patch(
            "ran_remediation_service.nodes.escalate._invoke_tool",
            new_callable=AsyncMock,
            return_value=tool_result,
        ) as invoke,
        patch("ran_remediation_service.nodes.audit.publish_remediation_record", return_value=0) as publish,
        patch("ran_remediation_service.nodes.notify.SLACK_ENABLED", True),
        patch("ran_remediation_service.nodes.notify.SLACK_BOT_TOKEN", "test"),
        patch("ran_remediation_service.nodes.notify.SERVICENOW_INSTANCE_URL", ""),
        patch("ran_remediation_service.nodes.notify.WebClient") as slack_client,
    ):
        await build_graph().ainvoke(_DOPPLER_SAMPLE)

    invoke.assert_awaited_once()
    tool, args = invoke.await_args.args
    assert tool == "create_incident"
    assert args["priority"] == 3
    assert "Escalation Reason: remediation_failed" in args["description"]
    assert "AAP Job ID: 42" in args["description"]
    assert f"Failure Stage: {stage}" in args["description"]
    assert f"Failure Reason: {reason}" in args["description"]

    post_message = slack_client.return_value.chat_postMessage
    post_message.assert_called_once()
    attachment, = post_message.call_args.kwargs["attachments"]
    assert attachment["color"] == "#FFAA00"
    fields = [field["text"] for block in attachment["blocks"] for field in block.get("fields", [])]
    assert "*Escalation reason:*\nremediation_failed" in fields
    ticket_reference = "INC0010001" if ticket_created else "ServiceNow ticket creation failed."
    assert f"*Ticket:*\n{ticket_reference}" in fields
    assert "*AAP Template:*\nran-doppler-shift-response" in fields
    assert "*Job ID:*\n42" in fields
    assert f"*Failure stage:*\n{stage}" in fields
    assert f"*Failure reason:*\n{reason}" in fields

    publish.assert_called_once()
    record = publish.call_args.args[0]
    assert record["remediation_action"] == "escalate"
    assert record["escalation_reason"] == "remediation_failed"
    assert record["servicenow_ticket"] == ("INC0010001" if ticket_created else None)
    assert record.get("servicenow_error") == (None if ticket_created else "ServiceNow unavailable")
    assert record["success"] is False
    assert record["job_id"] == "42"
    assert record["job_status"] == job_status
    assert record["timed_out"] is (job_status == "timed_out")
    assert record["failure_stage"] == stage
    assert record["failure_reason"] == reason
    assert record["timestamp"] == escalation_time
    contract = Path(__file__).parents[3] / "contracts" / "ran-remediation-results.schema.json"
    jsonschema.Draft202012Validator(json.loads(contract.read_text())).validate(record)


@pytest.mark.asyncio
async def test_graph_audits_a_launch_failure_without_escalating():
    graph = build_graph()
    audited = []

    with (
        patch(
            "ran_remediation_service.nodes.remediate.launch_job",
            new_callable=AsyncMock,
            side_effect=AAPError("template not found"),
        ),
        patch(
            "ran_remediation_service.nodes.audit.publish_remediation_record",
            side_effect=lambda p, **kw: audited.append(p) or 0,
        ),
        patch("ran_remediation_service.nodes.escalate._invoke_tool", new_callable=AsyncMock) as invoke,
        patch("ran_remediation_service.nodes.notify.SLACK_ENABLED", False),
    ):
        result = await graph.ainvoke(_DOPPLER_SAMPLE)

    assert result["success"] is False
    invoke.assert_not_awaited()
    assert len(audited) == 1
    assert audited[0]["success"] is False
    assert audited[0]["remediation_action"] == "launch_template"
    assert audited[0]["incident_id"] == _DOPPLER_SAMPLE["incident_id"]


# ── Audit publish coverage ──────────────────────────────────────────────────


def _audit_state():
    return RemediationState(
        incident_id="a3f7c2d1",
        zone="A",
        application="File",
        ad_label="anomalous",
        ad_confidence=0.9995,
        root_cause="high Doppler spread",
        template_name="ran-doppler-shift-response",
        job_id="7",
        job_status="successful",
        success=True,
        output_summary="ok=3",
    )


def test_build_audit_payload_fields():
    state = _audit_state()
    payload = build_audit_payload(state)
    assert payload["incident_id"] == "a3f7c2d1"
    assert payload["zone"] == "A"
    assert payload["application"] == "File"
    assert payload["success"] is True
    assert payload["template_name"] == "ran-doppler-shift-response"


def test_publish_remediation_record_calls_kafka():
    mock_producer = MagicMock()
    mock_future = MagicMock()
    mock_future.get.return_value = MagicMock(offset=5)
    mock_producer.send.return_value = mock_future

    with sync_patch("ran_remediation_service.nodes.audit.KafkaProducer", return_value=mock_producer):
        offset = publish_remediation_record(
            {"incident_id": "x", "success": True},
            bootstrap_servers="localhost:9092",
            topic="ran-remediation-results",
        )

    assert offset == 5
    mock_producer.send.assert_called_once()
    mock_producer.close.assert_called_once()


def test_audit_node_kafka_failure_propagates():
    state = _audit_state()
    with sync_patch(
        "ran_remediation_service.nodes.audit.publish_remediation_record", side_effect=Exception("kafka down")
    ):
        with pytest.raises(Exception, match="kafka down"):
            audit_node(state)
