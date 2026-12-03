"""Typed domain models for data crossing this service's boundaries."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel


def get_remediation_status(record: dict) -> Literal["completed", "failed", "escalated", "pending"]:
    """Interpret a remediation audit record, including legacy records without an action."""
    if record.get("remediation_action") == "escalate" or record.get("escalation_reason"):
        return "escalated"
    success = record.get("success")
    if success is None:
        return "pending"
    return "completed" if success else "failed"


def get_servicenow_error(record: dict) -> str | None:
    error = record.get("servicenow_error")
    if not error and record.get("failure_stage") == "servicenow_escalation":
        error = record.get("failure_reason")  # Older escalation records kept the error here.
    return error if isinstance(error, str) and error else None


class EnrichedAnomaly(BaseModel):
    """A single record from the ran-anomalies-enriched Kafka topic.

    Mirrors contracts/ran-anomaly-enriched.schema.json, published by
    ran-rca-service after LLM root cause analysis on ML-detected anomalies.
    """

    incident_id: str
    zone: str
    application: str
    kpi_window: list[dict]
    ad_label: str
    ad_confidence: float
    root_cause_category: str
    root_cause: str
    recommended_fix: str
    ml_confidence: float | None = None
    timestamp: str | None = None


class IncidentStatus(BaseModel):
    """Failed RCA status published independently of routable anomalies."""

    incident_id: str
    stage: str
    outcome: str
    error_reason: str
    timestamp: str
    zone: str
    application: str
    ad_label: str
    ad_confidence: float


class ModelSource(StrEnum):
    """Where a chat reply came from, returned by call_model()."""

    LIVE = "live"
    DISABLED = "disabled"
    UNREACHABLE = "unreachable"
    EMPTY = "empty"

    @staticmethod
    def http_error(status_code: int) -> str:
        return f"http-{status_code}"
