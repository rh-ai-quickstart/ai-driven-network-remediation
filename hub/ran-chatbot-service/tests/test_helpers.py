"""Unit tests for helper functions: chat formatting.

build_deps() and normalize_session_id() are tested in hub/shared/tests
instead, since that's where they now live. Kafka consumption itself
(AnomaliesConsumer) is tested separately in test_kafka_consumer.py.
"""

import httpx
import pytest
import respx
from ran_chatbot_service.chat import build_chat_context, call_model, format_chat_reply, select_anomaly
from ran_chatbot_service.config import MODEL_API_URL
from ran_chatbot_service.models import ModelSource


def test_enriched_anomaly_includes_root_cause_category(sample_anomaly):
    assert sample_anomaly.root_cause_category == "Antenna Failure"


def test_select_anomaly_matches_whole_incident_id(sample_anomaly):
    older = sample_anomaly.model_copy(update={"incident_id": "inc-1"})
    middle = sample_anomaly.model_copy(update={"incident_id": "inc-10"})
    newest = sample_anomaly.model_copy(update={"incident_id": "inc-2"})
    anomalies = [older, middle, newest]

    assert select_anomaly("Explain inc-1, please", anomalies) is older
    assert select_anomaly("Explain inc-10", anomalies) is middle
    assert select_anomaly("Explain inc-100", anomalies) is newest


class TestBuildChatContext:
    def test_ml_advice_is_separate_from_final_diagnosis(self, sample_anomaly):
        anomaly = sample_anomaly.model_copy(
            update={
                "root_cause_category": "Co-Channel Interference (Severe)",
                "ml_confidence": 0.93,
            }
        )
        prompt = build_chat_context("Explain", [anomaly], [], [])
        assert "Co-Channel Interference (Severe) (RCA confidence 0.93)" in prompt
        assert "ML-derived operational category" not in prompt
        reply = format_chat_reply("Explain", "Diagnosis", anomaly, anomaly_count=1)
        assert "Mantis RCA Prediction:\n- Co-Channel Interference (Severe) (RCA confidence 0.93)" in reply
        assert "ML-Derived Operational Category" not in reply

    def test_includes_anomaly_details(self, sample_anomalies):
        prompt = build_chat_context("What's happening?", sample_anomalies, [], [])
        assert "test-001" in prompt
        assert "zone=A" in prompt
        assert "Twitch" in prompt
        assert "0.94" in prompt
        assert "Signal degradation" in prompt
        assert "Section 4.2" in prompt
        assert "What's happening?" in prompt

    def test_handles_no_anomalies(self):
        prompt = build_chat_context("Any issues?", [], [], [])
        assert "No recent RAN anomalies detected." in prompt

    def test_includes_recent_conversation_history(self):
        history = [{"role": "user", "content": "hello"}, {"role": "assistant", "content": "hi"}]
        prompt = build_chat_context("next question", [], [], history)
        assert "user: hello" in prompt
        assert "assistant: hi" in prompt

    def test_blank_root_cause_and_fix_render_as_unavailable(self, sample_anomaly):
        anomaly = sample_anomaly.model_copy(update={"root_cause": "", "recommended_fix": ""})
        prompt = build_chat_context("What's wrong?", [anomaly], [], [])
        assert "LLM explanation: unavailable" in prompt
        assert "Recommended fix: unavailable" in prompt

    def test_uses_the_five_most_recent_anomalies(self, sample_anomaly):
        anomalies = [sample_anomaly.model_copy(update={"incident_id": f"inc-{i}"}) for i in range(7)]
        prompt = build_chat_context("Status?", anomalies, [], [])
        for i in range(2, 7):
            assert f"inc-{i}" in prompt
        for i in range(0, 2):
            assert f"Incident inc-{i} " not in prompt

    def test_includes_remediation_details(self, sample_remediations):
        prompt = build_chat_context("Was the fix successful?", [], sample_remediations, [])
        assert "test-001: completed" in prompt
        assert "job_status=successful" in prompt
        assert "ran-antenna-tilt-adjust" in prompt
        assert "PLAY RECAP: ok=3 changed=2" in prompt

    def test_handles_no_remediations(self):
        prompt = build_chat_context("Any fixes applied?", [], [], [])
        assert "No recent remediation results." in prompt

    def test_remediation_failed_status_is_labeled_failed(self, sample_remediation):
        failed = {
            **sample_remediation,
            "remediation_action": "launch_template",
            "escalation_reason": None,
            "success": False,
            "job_status": "failed",
        }
        prompt = build_chat_context("Did it fail?", [], [failed], [])
        assert "test-001: failed" in prompt
        assert "job_status=failed" in prompt

    def test_legacy_record_without_an_action_is_labeled_failed(self, sample_remediation):
        failed = {**sample_remediation, "success": False, "job_status": "failed"}
        prompt = build_chat_context("Did it fail?", [], [failed], [])
        assert "test-001: failed" in prompt

    def test_escalation_is_described_as_a_human_handoff(self, sample_escalation):
        prompt = build_chat_context("Was it fixed?", [], [sample_escalation], [])
        assert "test-001: escalated for human follow-up" in prompt
        assert "manual category" in prompt
        assert (sample_escalation["servicenow_ticket"] or "ServiceNow ticket unavailable") in prompt
        if not sample_escalation["servicenow_ticket"]:
            assert "ServiceNow ticket unavailable: ServiceNow unavailable" in prompt
        assert "test-001: failed" not in prompt
        assert "AAP attempt:" not in prompt

    @pytest.mark.parametrize(
        ("job_status", "timed_out", "stage", "reason"),
        [
            ("failed", False, "aap_job", "Job 42 finished with status failed"),
            ("timed_out", True, "aap_timeout", "Job 42 timed out after 120s"),
        ],
    )
    def test_escalation_includes_aap_attempt(self, sample_remediation, job_status, timed_out, stage, reason):
        escalated = {
            **sample_remediation,
            "escalation_reason": "remediation_failed",
            "success": False,
            "servicenow_ticket": "INC0012345",
            "job_status": job_status,
            "timed_out": timed_out,
            "failure_stage": stage,
            "failure_reason": reason,
            "output_summary": "AAP output summary",
        }
        prompt = build_chat_context("What happened to the playbook?", [], [escalated], [])
        assert "test-001: escalated for human follow-up" in prompt
        assert "ServiceNow ticket INC0012345" in prompt
        assert "AAP attempt: (template=ran-antenna-tilt-adjust, job_id=42" in prompt
        assert f"job_status={job_status}, timed_out={timed_out}" in prompt
        assert f"failure_stage={stage}, failure_reason={reason}" in prompt
        assert "Output: AAP output summary" in prompt

    def test_uses_the_five_most_recent_remediations(self, sample_remediation):
        remediations = [{**sample_remediation, "incident_id": f"inc-{i}"} for i in range(7)]
        prompt = build_chat_context("Status?", [], remediations, [])
        for i in range(2, 7):
            assert f"inc-{i}" in prompt
        for i in range(0, 2):
            assert f"Incident inc-{i}:" not in prompt

    def test_remediation_missing_success_key_is_labeled_pending_not_failed(self, sample_remediation):
        """RemediationConsumer doesn't schema-validate, so a malformed/older-schema
        record could be missing `success` entirely — that must read as "pending"
        (unknown outcome), not be silently reported as a definite "failed"."""
        unknown = {k: v for k, v in sample_remediation.items() if k != "success"}
        prompt = build_chat_context("What's the status?", [], [unknown], [])
        assert "test-001: pending" in prompt
        assert "test-001: failed" not in prompt

    def test_remediation_missing_timed_out_key_renders_as_false_not_none(self, sample_remediation):
        no_timed_out = {k: v for k, v in sample_remediation.items() if k != "timed_out"}
        prompt = build_chat_context("Did it time out?", [], [no_timed_out], [])
        assert "timed_out=False" in prompt
        assert "timed_out=None" not in prompt


class TestCallModel:
    @pytest.mark.asyncio
    @respx.mock
    async def test_live_reply(self):
        respx.post(MODEL_API_URL).mock(
            return_value=httpx.Response(200, json={"choices": [{"text": "Incident shows signal degradation."}]})
        )
        async with httpx.AsyncClient() as client:
            reply, source = await call_model("prompt", client)

        assert reply == "Incident shows signal degradation."
        assert source == ModelSource.LIVE

    @pytest.mark.asyncio
    @respx.mock
    async def test_http_error_reported_with_status_code(self):
        respx.post(MODEL_API_URL).mock(return_value=httpx.Response(404))
        async with httpx.AsyncClient() as client:
            reply, source = await call_model("prompt", client)

        assert reply == ""
        assert source == "http-404"

    @pytest.mark.asyncio
    @respx.mock
    async def test_empty_choices_reported_as_empty(self):
        respx.post(MODEL_API_URL).mock(return_value=httpx.Response(200, json={"choices": []}))
        async with httpx.AsyncClient() as client:
            reply, source = await call_model("prompt", client)

        assert reply == ""
        assert source == ModelSource.EMPTY

    @pytest.mark.asyncio
    @respx.mock
    async def test_connection_error_reported_as_unreachable(self):
        respx.post(MODEL_API_URL).mock(side_effect=httpx.ConnectError("connection refused"))
        async with httpx.AsyncClient() as client:
            reply, source = await call_model("prompt", client)

        assert reply == ""
        assert source == ModelSource.UNREACHABLE

    @pytest.mark.asyncio
    @respx.mock
    async def test_reuses_the_same_client_instance_across_multiple_calls(self):
        route = respx.post(MODEL_API_URL).mock(return_value=httpx.Response(200, json={"choices": [{"text": "ok"}]}))
        async with httpx.AsyncClient() as client:
            first = await call_model("prompt one", client)
            second = await call_model("prompt two", client)

        assert first == ("ok", ModelSource.LIVE)
        assert second == ("ok", ModelSource.LIVE)
        assert route.call_count == 2


class TestFormatChatReply:
    def test_requested_incident_uses_its_own_ml_prediction(self, sample_anomaly):
        older = sample_anomaly.model_copy(
            update={
                "incident_id": "older-123",
                "root_cause_category": "Antenna Failure",
                "ml_confidence": 0.93,
            }
        )
        newer = sample_anomaly.model_copy(
            update={
                "incident_id": "newer-456",
                "root_cause_category": "Resource Allocation Bugs",
                "ml_confidence": 0.8,
            }
        )
        anomalies = [older, newer]
        request = "Explain older-123"
        reply = format_chat_reply(request, "analysis", select_anomaly(request, anomalies), anomaly_count=len(anomalies))
        assert "Incident older-123" in reply
        assert "Mantis RCA Prediction:\n- Antenna Failure (RCA confidence 0.93)" in reply
        assert "Resource Allocation Bugs" not in reply

    def test_missing_prediction_is_distinct_from_explanation(self, sample_anomaly):
        anomaly = sample_anomaly
        prompt = build_chat_context("Explain", [anomaly], [], [])
        reply = format_chat_reply("Explain", "Diagnosis", anomaly, anomaly_count=1)
        assert "Mantis RCA classification: unavailable" in prompt
        assert "Mantis RCA Prediction:\n- unavailable" in reply
        assert "ML-derived operational category" not in prompt
        assert "ML-Derived Operational Category" not in reply
        assert "zone=A, app=Twitch" in reply

    def test_legacy_record_without_ml_fields_is_unavailable(self, sample_anomaly_dict):
        from ran_chatbot_service.models import EnrichedAnomaly

        anomaly = EnrichedAnomaly.model_validate(sample_anomaly_dict)
        reply = format_chat_reply("Explain", "Diagnosis", anomaly, anomaly_count=1)
        assert "Mantis RCA Prediction:\n- unavailable" in reply
        assert "incident" in reply.lower()

    def test_with_anomalies_and_live_reply(self, sample_anomaly):
        reply = format_chat_reply("What's wrong?", "Signal degradation in zone A.", sample_anomaly, anomaly_count=1)
        assert reply.startswith("[Antenna Failure] ")
        assert "Anomalies detected: 1" in reply
        assert "Incident test-001" in reply
        assert "zone=A" in reply
        assert "AD confidence: 0.94" in reply
        assert "Signal degradation" in reply

    def test_with_no_anomalies(self):
        reply = format_chat_reply("Any issues?", "All clear.", None, anomaly_count=0)
        assert "Anomalies detected: 0" in reply
        assert "No RAN anomalies currently detected." in reply

    def test_empty_model_reply_produces_empty_model_output(self):
        reply = format_chat_reply("Status?", "", None, anomaly_count=0)
        assert "Additional LLM Explanation:\n- " in reply

    def test_blank_root_cause_and_fix_render_as_unavailable(self, sample_anomaly):
        anomaly = sample_anomaly.model_copy(update={"root_cause": "", "recommended_fix": ""})
        reply = format_chat_reply("What's wrong?", "insight", anomaly, anomaly_count=1)
        assert "LLM Explanation:\n- unavailable" in reply
        assert "Recommended Fix:\n- unavailable" in reply
        assert "Additional LLM Explanation:\n- unavailable" in reply
        assert "insight" not in reply

    def test_latest_anomaly_is_the_last_element_not_the_first(self, sample_anomaly):
        oldest = sample_anomaly.model_copy(update={"incident_id": "inc-old"})
        newest = sample_anomaly.model_copy(update={"incident_id": "inc-new"})
        anomalies = [oldest, newest]
        request = "What's wrong?"
        reply = format_chat_reply(request, "insight", select_anomaly(request, anomalies), anomaly_count=len(anomalies))
        assert "Incident inc-new" in reply

    def test_category_tag_uses_predicted_label(self, sample_anomaly):
        anomaly = sample_anomaly.model_copy(update={"root_cause_category": "Resource Allocation Bugs"})

        reply = format_chat_reply("What's wrong?", "insight", anomaly, anomaly_count=1)

        assert reply.startswith("[Resource Allocation Bugs] ")
