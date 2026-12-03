"""Notify node — sends a Slack Block Kit message after remediation or escalation.

Follows the same pattern as agent-service nodes/notify.py (Workflow 1):
same slack_sdk, same Block Kit structure, same SLACK_ENABLED gate.
Fields are ML-schema RAN-specific (incident_id/zone/application) instead of pod/namespace.
"""

from __future__ import annotations

import asyncio
from urllib.parse import quote

from loguru import logger
from slack_sdk import WebClient
from slack_sdk.models.attachments import BlockAttachment
from slack_sdk.models.blocks import DividerBlock, HeaderBlock, SectionBlock

from ran_remediation_service.config import (
    SERVICENOW_INSTANCE_URL,
    SLACK_BOT_TOKEN,
    SLACK_CHANNEL,
    SLACK_ENABLED,
    SLACK_TIMEOUT_SECONDS,
)
from ran_remediation_service.models import RemediationState

_STATUS_COLORS = {
    "Completed": "#00AA00",
    "Failed": "#FF0000",
    "Escalated": "#FFAA00",
}


def _ticket_reference(ticket: str | None) -> str:
    if not ticket:
        return "ServiceNow ticket creation failed."
    if not SERVICENOW_INSTANCE_URL:
        return ticket
    target = f"incident.do?sysparm_query=number={ticket}"
    url = f"{SERVICENOW_INSTANCE_URL}/nav_to.do?uri={quote(target, safe='')}"
    return f"<{url}|{ticket}>"


def _build_payload(state: RemediationState) -> dict:
    fields = [
        f"*Incident ID:*\n{state.incident_id}",
        f"*Zone:*\n{state.zone}",
        f"*Application:*\n{state.application}",
    ]
    failed_remediation = state.escalation_reason == "remediation_failed"
    if not state.escalation_reason or failed_remediation:
        fields += [
            f"*AAP Template:*\n{state.template_name}",
            f"*Job ID:*\n{state.job_id or 'N/A'}",
        ]
    if state.escalation_reason:
        status_label = "Escalated"
        emoji = "🔺"
        fields += [
            f"*Escalation reason:*\n{state.escalation_reason}",
            f"*Ticket:*\n{_ticket_reference(state.servicenow_ticket)}",
            f"*Priority:*\n{state.escalation_priority}",
        ]
        if failed_remediation:
            fields += [
                f"*Failure stage:*\n{state.failure_stage}",
                f"*Failure reason:*\n{state.failure_reason}",
            ]
    else:
        status_label = "Completed" if state.success else "Failed"
        emoji = "✅" if state.success else "❌"
        fields.append(f"*Status:*\n{emoji} {state.job_status}")
    title = f"[RAN Remediation {status_label}] {state.zone}/{state.application} — {state.incident_id}"

    blocks = [
        HeaderBlock(text=title[:150]),
        SectionBlock(fields=fields),
    ]
    if state.root_cause:
        blocks += [DividerBlock(), SectionBlock(text=f"*Root cause:*\n{state.root_cause[:300]}")]
    if state.output_summary:
        blocks.append(SectionBlock(text=f"*Output:*\n{state.output_summary[:300]}"))

    attachment = BlockAttachment(
        blocks=blocks,
        color=_STATUS_COLORS[status_label],
        fallback=title,
    )
    return {
        "text": f"{emoji} RAN remediation {status_label.lower()}: {state.zone}/{state.application} ({state.incident_id})",
        "attachments": [attachment.to_dict()],
    }


async def notify_node(state: RemediationState) -> dict:
    if not (SLACK_ENABLED and SLACK_BOT_TOKEN):
        logger.info(
            "Slack disabled — remediation result: incident_id={} success={}",
            state.incident_id,
            state.success,
        )
        return {}

    try:
        payload = _build_payload(state)
        client = WebClient(token=SLACK_BOT_TOKEN, timeout=SLACK_TIMEOUT_SECONDS)
        await asyncio.to_thread(client.chat_postMessage, channel=SLACK_CHANNEL, **payload)
    except Exception as exc:  # noqa: BLE001 - Slack delivery must not prevent audit publication.
        logger.warning("Slack remediation notification failed incident_id={} error={}", state.incident_id, exc)
        return {}
    logger.info("Slack remediation notification sent incident_id={}", state.incident_id)

    return {}
