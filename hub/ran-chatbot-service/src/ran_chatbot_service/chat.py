"""LLM chat: context building, model calls, and reply formatting."""

from __future__ import annotations

import logging
import re

import httpx

from .config import MODEL_API_URL, MODEL_MAX_TOKENS, MODEL_NAME
from .models import EnrichedAnomaly, ModelSource, get_remediation_status, get_servicenow_error

logger = logging.getLogger(__name__)

# Caps how many of the most recent buffered items go into the LLM prompt, so the
# context stays bounded even as the underlying deques fill up toward their much
# larger maxlen (ENRICHED_ANOMALIES_MAX_MESSAGES / REMEDIATION_RESULTS_MAX_MESSAGES).
_MAX_ITEMS_IN_PROMPT = 5


def select_anomaly(user_message: str, anomalies: list[EnrichedAnomaly]) -> EnrichedAnomaly | None:
    if not anomalies:
        return None
    return next(
        (
            anomaly
            for anomaly in reversed(anomalies)
            if re.search(rf"(?<![\w-]){re.escape(anomaly.incident_id)}(?![\w-])", user_message)
        ),
        anomalies[-1],
    )


def _ml_explanation(anomaly: EnrichedAnomaly) -> str:
    if anomaly.root_cause_category and anomaly.ml_confidence is not None:
        return f"{anomaly.root_cause_category} (RCA confidence {anomaly.ml_confidence:.2f})"
    return "unavailable"


def _format_anomalies(anomalies: list[EnrichedAnomaly]) -> str:
    """Format enriched RAN anomalies for LLM context."""
    if not anomalies:
        return "No recent RAN anomalies detected."
    lines = []
    for a in anomalies:
        ml_advice = f"Mantis RCA classification: {_ml_explanation(a)}.\n    "
        lines.append(
            f"  - Incident {a.incident_id} (zone={a.zone}, app={a.application}) "
            f"[AD confidence: {a.ad_confidence:.2f}]\n"
            f"    {ml_advice}"
            f"LLM explanation: {a.root_cause or 'unavailable'}\n"
            f"    Recommended fix: {a.recommended_fix or 'unavailable'}"
        )
    return "\n".join(lines)


def _describe_escalation(record: dict) -> str:
    reason = record.get("escalation_reason")
    ticket = record.get("servicenow_ticket")
    details = ["escalated for human follow-up"]
    if reason:
        details.append(f"reason: {reason.replace('_', ' ')}")
    if ticket:
        details.append(f"ServiceNow ticket {ticket}")
    else:
        error = get_servicenow_error(record)
        details.append(f"ServiceNow ticket unavailable: {error}" if error else "ServiceNow ticket unavailable")
    return " · ".join(details)


def _describe_automation(record: dict) -> str:
    details = (
        f"template={record.get('template_name') or 'n/a'}, job_id={record.get('job_id') or 'n/a'}, "
        f"job_status={record.get('job_status') or 'n/a'}, timed_out={record.get('timed_out', False)}"
    )
    if stage := record.get("failure_stage"):
        details += f", failure_stage={stage}"
    if reason := record.get("failure_reason"):
        details += f", failure_reason={reason}"
    return f"({details})\n    Output: {record.get('output_summary') or 'n/a'}"


def _format_remediations(remediations: list[dict]) -> str:
    """Format recent remediation results for LLM context."""
    if not remediations:
        return "No recent remediation results."
    lines = []
    for r in remediations:
        status = get_remediation_status(r)
        incident = f"  - Incident {r.get('incident_id')}: "
        if status == "escalated":
            line = incident + _describe_escalation(r)
            if r.get("job_id"):
                line += f"\n    AAP attempt: {_describe_automation(r)}"
        else:
            line = f"{incident}{status} {_describe_automation(r)}"
        lines.append(line)
    return "\n".join(lines)


def _prompt_items[T](items: list[T], selected: T | None) -> list[T]:
    recent = items[-_MAX_ITEMS_IN_PROMPT:]
    if selected is not None and selected not in recent:
        return [selected, *recent[-(_MAX_ITEMS_IN_PROMPT - 1):]]
    return recent


def build_chat_context(
    user_message: str,
    anomalies: list[EnrichedAnomaly],
    remediations: list[dict],
    history: list[dict[str, str]],
    *,
    selected_anomaly: EnrichedAnomaly | None = None,
    selected_remediation: dict | None = None,
) -> str:
    """Build a context-rich prompt for the LLM."""
    recent = history[-4:]
    convo = "\n".join(f"{item['role']}: {item['content']}" for item in recent) or "none"
    anomalies_context = _format_anomalies(_prompt_items(anomalies, selected_anomaly))
    remediations_context = _format_remediations(_prompt_items(remediations, selected_remediation))

    return (
        "You are a telco RAN engineer assistant for an O-RAN anomaly detection and root cause "
        "analysis system using ML-based binary anomaly detection on TelecomTS 5G lab traces.\n"
        "Answer the operator's request directly with concise, actionable analysis about the "
        "detected anomalies below.\n"
        "When discussing an anomaly, mention: the incident ID, zone, application context, "
        "the AD confidence score, Mantis RCA prediction and its confidence, "
        "LLM explanation, and recommended fix (including "
        "which vendor documentation section it references).\n"
        "When discussing remediation status, state whether it completed, failed, was escalated, "
        "or is pending (outcome not yet known). For escalated incidents, describe the handoff "
        "for human follow-up and report the reason and ServiceNow ticket availability. "
        "For automation attempts, report the job status and whether it timed out.\n"
        "Treat the Mantis RCA prediction as fixed. Use your text to explain the "
        "evidence and fix; do not choose a different category or remediation job. "
        "When the explanation or fix is unavailable, say so without inventing replacement text.\n"
        "Do NOT mention cell IDs, bands, or rule-based anomaly types — this system uses "
        "ML-based detection on full KPI windows.\n"
        "Keep output under 250 words.\n\n"
        f"Model: {MODEL_NAME}\n\n"
        f"Recently detected RAN anomalies:\n{anomalies_context}\n\n"
        f"Recent remediation results:\n{remediations_context}\n\n"
        f"Recent conversation: {convo}\n\n"
        f"Operator request: {user_message}\n\n"
        "Your analysis:"
    )


async def call_model(prompt: str, client: httpx.AsyncClient) -> tuple[str, str]:
    """Call the LLM endpoint. Returns (reply_text, source)."""
    if not MODEL_API_URL:
        return "", ModelSource.DISABLED
    payload = {
        "model": MODEL_NAME,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": MODEL_MAX_TOKENS,
        "temperature": 0.2,
    }
    try:
        resp = await client.post(MODEL_API_URL, json=payload)
        if resp.status_code != 200:
            logger.warning("LLM returned HTTP %d from %s", resp.status_code, MODEL_API_URL)
            return "", ModelSource.http_error(resp.status_code)
        data = resp.json()
        choices = data.get("choices", [])
        if choices:
            text = (choices[0].get("text") or choices[0].get("message", {}).get("content") or "").strip()
            if text:
                return text, ModelSource.LIVE
        return "", ModelSource.EMPTY
    except Exception:
        logger.warning("LLM unreachable at %s", MODEL_API_URL, exc_info=True)
        return "", ModelSource.UNREACHABLE


def format_chat_reply(
    user_message: str,
    raw_reply: str,
    selected: EnrichedAnomaly | None,
    *,
    anomaly_count: int,
    remediation: dict | None = None,
) -> str:
    """Format LLM output into a structured reply, or generate a deterministic fallback."""
    category_tag = ""
    if selected is None:
        anomaly_line = "- No RAN anomalies currently detected."
        root_cause = "n/a"
        recommended_fix = "n/a"
        ml_prediction = "- n/a"
    else:
        category_tag = f"[{selected.root_cause_category}] "
        anomaly_line = (
            f"- Latest anomaly: Incident {selected.incident_id} "
            f"(zone={selected.zone}, app={selected.application}) "
            f"[AD confidence: {selected.ad_confidence:.2f}]"
        )
        root_cause = selected.root_cause or "unavailable"
        recommended_fix = selected.recommended_fix or "unavailable"
        ml_prediction = f"- {_ml_explanation(selected)}"

    model_insight = raw_reply.strip()
    if selected is not None and (not selected.root_cause or not selected.recommended_fix):
        model_insight = "unavailable"
    escalation_line = ""
    if remediation and get_remediation_status(remediation) == "escalated":
        escalation_line = f"- Remediation: {_describe_escalation(remediation)}\n"

    return (
        category_tag + "Summary:\n"
        f"- Anomalies detected: {anomaly_count}\n"
        f"{anomaly_line}\n"
        f"{escalation_line}"
        f"- Request: {user_message}\n\n"
        "Mantis RCA Prediction:\n"
        f"{ml_prediction}\n\n"
        "LLM Explanation:\n"
        f"- {root_cause}\n\n"
        "Recommended Fix:\n"
        f"- {recommended_fix}\n\n"
        "Additional LLM Explanation:\n"
        f"- {model_insight}"
    )
