"""Create a ServiceNow incident for a RAN anomaly that needs human attention."""

from __future__ import annotations

import json
from typing import Any

import httpx
from loguru import logger

from ran_remediation_service.config import (
    LLAMASTACK_HOST,
    LLAMASTACK_PORT,
    SERVICENOW_ASSIGNMENT_GROUP,
    now_iso,
)
from ran_remediation_service.models import RemediationState


async def _invoke_tool(tool_name: str, arguments: dict) -> dict[str, Any]:
    async with httpx.AsyncClient(base_url=f"http://{LLAMASTACK_HOST}:{LLAMASTACK_PORT}", timeout=30.0) as client:
        # Listing the toolgroup populates LlamaStack's invocation routing cache.
        try:
            tools = await client.get("/v1/tools", params={"toolgroup_id": "mcp::noc-servicenow"})
            tools.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("Could not warm the ServiceNow tool routing cache: {}", exc)
        response = await client.post("/v1/tool-runtime/invoke", json={"tool_name": tool_name, "kwargs": arguments})
        response.raise_for_status()

    try:
        result = response.json()
        if result.get("error_message"):
            return {"success": False, "error": result["error_message"]}

        content = result.get("content") or []
        if isinstance(content, str):
            text = content
        else:
            text = next(
                (block["text"] for block in content if isinstance(block, dict) and block.get("type") == "text"),
                "",
            )
        if error_code := result.get("error_code"):
            return {"success": False, "error": text.strip() or f"ServiceNow tool returned error code {error_code}"}

        payload = json.loads(text) if text else {}
    except json.JSONDecodeError as exc:
        return {"success": False, "error": f"unparseable response: {exc.doc[:200]}"}

    if not isinstance(payload, dict):
        raise TypeError("ServiceNow tool response must be a JSON object")
    return payload


async def escalate_node(state: RemediationState) -> dict:
    short_description = f"[AI-NOC][RAN] {state.root_cause_category} – {state.application} in {state.zone}"
    description = "\n".join(
        [
            f"Root Cause Category: {state.root_cause_category}",
            f"Escalation Reason: {state.escalation_reason}",
            f"Zone: {state.zone}",
            f"Application: {state.application}",
            f"Anomaly Detection Confidence: {state.ad_confidence}",
            f"RCA Confidence: {state.ml_confidence}",
            "",
            "--- Root Cause Analysis ---",
            f"Root Cause: {state.root_cause}",
            f"Recommended Fix: {state.recommended_fix}",
            "",
        ]
    )
    if state.escalation_reason == "low_confidence":
        description += "\nRCA confidence is below the automation threshold. Investigate the classification before taking action."
    elif state.escalation_reason == "remediation_failed":
        description += (
            "\n--- AAP Remediation Attempt ---\n"
            f"AAP Job ID: {state.job_id}\n"
            f"Failure Stage: {state.failure_stage}\n"
            f"Failure Reason: {state.failure_reason}"
        )

    logger.info("Creating RAN ServiceNow incident: incident_id={} {}", state.incident_id, short_description)
    try:
        result = await _invoke_tool(
            "create_incident",
            {
                "short_description": short_description,
                "description": description,
                "priority": state.escalation_priority,
                "assignment_group": SERVICENOW_ASSIGNMENT_GROUP,
                "subcategory": "RAN",
            },
        )
        if not result.get("success"):
            raise RuntimeError(result.get("error") or "ServiceNow tool failed without error details")

        ticket = result.get("ticket_number")
        if not isinstance(ticket, str) or not ticket.strip():
            raise ValueError("ServiceNow tool did not return a ticket number")
    except Exception as exc:  # noqa: BLE001 - Keep auditing if ticket creation fails.
        reason = str(exc) or type(exc).__name__
        logger.warning("RAN ServiceNow escalation failed: incident_id={} error={}", state.incident_id, reason)
        return {
            "servicenow_ticket": None,
            "servicenow_error": reason,
            "timestamp": now_iso(),
        }

    logger.info("RAN ServiceNow ticket created: incident_id={} ticket={}", state.incident_id, ticket)
    return {"servicenow_ticket": ticket, "timestamp": now_iso()}
