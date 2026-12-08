"""Pydantic state model for the RAN remediation LangGraph pipeline."""

from __future__ import annotations

import time
from typing import Literal

from pydantic import BaseModel, Field

EscalationReason = Literal["manual_category", "unknown_category", "low_confidence", "remediation_failed"]


class RemediationState(BaseModel):
    # ── Input (from ran-anomalies-enriched) ──────────────────────
    incident_id: str = ""
    zone: str = ""
    application: str = ""
    ad_label: str = ""
    ad_confidence: float = 0.0
    ml_confidence: float = 0.0
    root_cause_category: str = "unknown"
    root_cause: str = ""
    recommended_fix: str = ""

    # ── Set by decide node ────────────────────────────────────────
    template_name: str = ""
    extra_vars: dict = Field(default_factory=dict)
    escalation_reason: EscalationReason | None = None  # Also set by remediate after an unsuccessful job.

    # ── Set by escalate node ──────────────────────────────────────
    servicenow_ticket: str | None = None
    servicenow_error: str = ""

    # ── Set by remediate node ─────────────────────────────────────
    job_id: str = ""
    job_status: str = ""
    success: bool = False
    timed_out: bool = False
    output_summary: str = ""
    failure_stage: str = ""
    failure_reason: str = ""

    # Overwritten by the node that records the final outcome.
    timestamp: str = ""

    # ── Set by audit node ─────────────────────────────────────────
    kafka_offset: int = -1

    # ── Internal timing (same pattern as Workflow 1 IncidentState) ─
    incident_start_ms: float = Field(default_factory=lambda: time.time() * 1000)
    total_duration_ms: float = 0.0

    @property
    def escalation_priority(self) -> int:
        return 2 if self.escalation_reason == "manual_category" else 3
