# RAN Remediation Service

Handles ML-detected RAN anomalies from `ran-rca-service`. Uses the RCA
confidence and category to decide whether to run an AAP playbook or open a
ServiceNow ticket. Both paths publish an audit record to
`ran-remediation-results` and can notify Slack.

---

## Where it fits in Workflow 2

```
ran-rca-service
  → Kafka: ran-anomalies-enriched
  → ran-remediation-service
      → AAP / aap-mock (launch job, poll, get output)
      → ServiceNow (create incident on the escalation path)
      → Slack notification (optional)
      → Kafka: ran-remediation-results
```

This is the "act" layer that completes the **detect → explain → act → confirm** loop.
`ran-anomaly-detector` detects, `ran-rca-service` explains, this service acts.

---

## Input contract (`ran-anomalies-enriched` topic)

Consumes the enriched records produced by `ran-rca-service`. The authoritative
field list is [`contracts/ran-anomaly-enriched.schema.json`](../contracts/ran-anomaly-enriched.schema.json),
enforced by `tests/test_contract.py` — it is deliberately not duplicated here.

Routing uses `ml_confidence` (the RCA confidence) and `root_cause_category`.

---

## LangGraph pipeline

```
START → decide ──→ remediate ──→ notify → audit → END
           │           │            ↑
           ↓           ↓            │
        escalate ←─────┘            │
           └────────────────────────┘
```

- **`decide`** checks RCA confidence, then maps eligible categories to AAP job
  templates and builds the `extra_vars` payload.
- **`remediate`** launches an AAP job and polls for its result. A successful job
  or a launch failure goes straight to `notify`. An unsuccessful launched job
  goes to `escalate`.
- **`escalate`** opens a ServiceNow ticket with the escalation reason and RCA context.
- **`notify`** sends a Slack Block Kit message in green for success, red for
  failure, or amber for escalation. Posting requires enablement and a bot token.
- **`audit`** publishes a structured record to the `ran-remediation-results` Kafka topic.

### Escalation triggers

| Reason | Trigger | ServiceNow priority |
|---|---|---|
| `low_confidence` | RCA confidence is below the configured threshold | 3 |
| `manual_category` | Confidence meets the threshold and the category requires manual work | 2 |
| `unknown_category` | Confidence meets the threshold and the category is unrecognized | 3 |
| `remediation_failed` | A launched AAP job ends unsuccessfully, its status cannot be retrieved, or polling times out | 3 |

A failed job now opens a ServiceNow incident assigned to the configured NOC group,
giving the fault an owner in addition to an audit record. The ticket and Slack
notification include the AAP job ID, failure stage, and reason. Slack also shows
the AAP template. If AAP never returns a job ID, the launch failure is audited
and uses the red failure notification.

### Root cause → template mapping (`decide` node)

ML-based detection produces typeless anomalies (no `anomaly_type` field), so `ran-rca-service`
classifies each one into a `root_cause_category` from a closed enum. Once RCA
confidence meets the automation threshold, the `decide` node looks up the
category. Supported automation categories select a template. Categories that
need manual work and unrecognized categories escalate as `manual_category`
and `unknown_category`, respectively.

The automation allowlist (`_CATEGORY_TO_TEMPLATE`) and manual list
(`_NON_AUTO_REMEDIABLE_CATEGORIES`) live in
[`nodes/decide.py`](../hub/ran-remediation-service/src/ran_remediation_service/nodes/decide.py).
When changing the taxonomy or template inventory, keep these three sources in sync.

1. Give every category in the [enriched-anomaly contract enum](../contracts/ran-anomaly-enriched.schema.json)
   exactly one entry across the automation allowlist and manual list. Every entry
   in either list must come from the enum.
2. For an automated category, map it to an existing template or add a template
   seed with a matching name and playbook file in the [AAP mock](../hub/infra/aap-mock/main.py).
3. For a manual category, add it to the manual list. That entry routes directly
   to escalation and requires no AAP seed. The mock inventory also contains
   [intentionally unreachable placeholders](#aap-template-inventory).

The manual list reflects a design decision based on where the fix lies. Fixes
outside the RAN management plane go to a human. Antenna Failure and Faulty RF
Filters (Temporal) require physical hardware work. Resource Allocation Bugs
require a vendor software patch. All RAN playbooks are empty placeholders.
Revisit the category split when real playbooks can exercise the proposed fixes.

### Tune the RCA confidence threshold

The default threshold is **0.80**, matching the Network workflow's remediation
threshold. An RCA score below it escalates as `low_confidence` with a priority-3
ServiceNow ticket asking the NOC to investigate the classification. At or above
the threshold, the category determines whether to launch a playbook or escalate.

After retraining, review scores on held-out in-domain examples and the demo
fixtures before updating the threshold. The current in-domain fixtures score
roughly 0.90–0.96. Out-of-domain inputs have scored as high as 0.84 and can
clear the automation cutoff. Detecting them requires a separate signal.
[RCA model card](../model-serving/ran-rca-ml-service/rca-model-card.md)

Set `telco.ranRemediationService.env.rcaConfidenceThreshold` in the hub Helm
values and apply it on the next Helm upgrade. For example, to raise the threshold
to 0.85:

```yaml
telco:
  ranRemediationService:
    env:
      rcaConfidenceThreshold: "0.85"
```

For a standalone remediation service, set `RCA_CONFIDENCE_THRESHOLD` in the
service environment and restart it. The accepted range is 0 through 1.

### Tune the AAP polling timeout

The default polling timeout is 120 seconds. For real playbooks, set it above the
expected time for the AAP job to reach a terminal state, including time spent
queued. Set `telco.ranRemediationService.env.jobTimeoutSeconds` in the hub Helm
values and apply it on the next Helm upgrade. For a standalone service, set
`JOB_TIMEOUT_SECONDS` in the service environment and restart it.

If polling times out, the service records the job as `timed_out` and attempts to
open a ServiceNow incident. The job can continue running in AAP. The service
stops polling and leaves the ticket and audit record as they were at escalation.
Look up the AAP job ID in the controller before starting manual remediation or
rerunning the job.

### Set the ServiceNow assignment group

RAN escalation tickets default to **NOC-Team**, the same group used by the
Network workflow. To send RAN tickets to a different group, set
`telco.ranRemediationService.env.servicenowAssignmentGroup` in the hub Helm
values and apply it on the next Helm upgrade.

```yaml
telco:
  ranRemediationService:
    env:
      servicenowAssignmentGroup: "RAN Operations"
```

For a standalone remediation service, set `SERVICENOW_ASSIGNMENT_GROUP` in the
service environment and restart it.

### Faulty RF Filters (Temporal) demo

The `rf_filter_fault` scenario is a 128 × 18 KPI window from the pinned TelecomTS
dataset revision `1b3a88a440f4922edfcd1e230e42c003c0e13bdf` (first matching
sample, shard 0, row 283). Its source label is `Faulty RF Filters (Temporal)`.
Run `make generate-fixtures` to generate
`hub/telco-oran/src/telco_oran/fixtures/rf_filter_fault.json` before local tests
or demo use. The RAN chatbot image build generates fixtures automatically.

In Demo Mode, select **Faulty RF Filters (Temporal)**. The sample enters the usual
`ran-combined-metrics` topic. If Mantis AD reports `anomalous` and Mantis RCA
returns `Faulty RF Filters (Temporal)`, remediation opens a ServiceNow ticket.
At or above the RCA threshold, the ticket uses `manual_category` at priority 2
for physical inspection. Below the threshold, it uses `low_confidence` at
priority 3 to request classification review. The incident card shows
**Escalated** and the ticket number when ticket creation succeeds.

### Doppler Shift (Severe) demo

The checked-in `doppler_shift_severe` fixture contains a controlled 128 × 18
TelecomTS KPI window with source label `Doppler Shift (Severe)`. Select that
scenario in Demo Mode to send the window through the normal anomaly flow. When
Mantis AD marks it `anomalous` and Mantis RCA returns the source label, RCA
assigns the exact `doppler_shift` category. Remediation selects
`ran-doppler-shift-response`; if that template is unavailable, the launch fails
without selecting `ran-generic-remediation`.

The AAP mock job reports a simulated Doppler frequency-offset tracking and
compensation plan, a successful result, and `changed=0` in its stdout. It never
changes a RAN device. `GET /api/anomalies` joins the original label, category,
selected job, status, and output under the same incident ID; the incident card
shows those fields and the action result. The local public-flow checks are
`test_doppler_window_keeps_its_mantis_category_when_explanation_fails` and
`test_doppler_incident_reaches_frequency_tracking_mock_job_api_and_card`. They
use the controlled window and a stubbed classifier response; they do not test
live model accuracy.

For a deployed check against the pinned predictor, run the opt-in
`hub/integration-tests/tests/telco/test_rca_real_e2e.py` flow with
`RCA_FIXTURE_SCENARIO=doppler_shift_severe` and `RCA_REAL_E2E=1`. It verifies
the model label, category, mock job result, and anomalies API join using the
triggered incident ID.

### Faulty Handover Algorithm (Too Frequent) demo

The `handover_fault` fixture is a controlled 128 × 18 KPI window from the pinned
TelecomTS revision `1b3a88a440f4922edfcd1e230e42c003c0e13bdf` (first
matching sample, shard 0, row 373). Its source label is `Faulty Handover
Algorithm (Too Frequent)`. Run `make generate-fixtures` before local tests or
demo use; the RAN chatbot image build generates fixtures automatically. Select
that scenario in Demo Mode to publish the window to
`ran-combined-metrics`. When Mantis AD marks it anomalous and Mantis RCA returns
the source label, RCA assigns exactly `handover_fault`. Remediation selects
`ran-handover-stabilization`; a missing template fails launch without choosing
`ran-generic-remediation`.

The AAP mock job reports simulated handover threshold and timer tuning to reduce
excessive handovers, a successful result, and `changed=0`. It does not change a
RAN device. `GET /api/anomalies` joins the original label, category, selected
job, status, and output under one incident ID; the incident card shows them.
Local public-flow checks are
`test_handover_window_publishes_exact_mantis_category` and
`test_handover_incident_reaches_stabilization_mock_job_api_and_card`. They use a
controlled window and a stubbed classifier response, so they do not measure
live model accuracy.

For a deployed predictor check, run the opt-in
`hub/integration-tests/tests/telco/test_rca_real_e2e.py` flow with
`RCA_FIXTURE_SCENARIO=handover_fault` and `RCA_REAL_E2E=1`. It checks the live
label, category, mock job output, and anomalies API join using the trigger's
incident ID.

### Buffer Overflow (Gradual Buildup) demo

The `buffer_overflow` fixture is a controlled 128 × 18 KPI window from the pinned
TelecomTS revision `1b3a88a440f4922edfcd1e230e42c003c0e13bdf` (first
matching sample, shard 0, row 447). Run `make generate-fixtures` before local
tests or demo use; the RAN chatbot image build generates it automatically. In
Demo Mode, select **Buffer Overflow (Gradual Buildup)** to publish the window
to `ran-combined-metrics`.

When Mantis AD marks the window anomalous and Mantis RCA returns its source
label, RCA assigns exactly `buffer_overflow`. Remediation selects
`ran-buffer-relief`; a missing template fails launch without choosing the
generic fallback. The AAP mock job reports a simulated uplink queue drain and
traffic shaping plan, a successful result, and `changed=0`. It does not change
a RAN device. `GET /api/anomalies` joins the original label, category, selected
job, ID, status, and output under the trigger's incident ID; the incident card
shows the same fields.

Local checks are `test_demo_trigger_buffer_overflow_publishes_controlled_window`,
`test_buffer_overflow_window_publishes_exact_mantis_category`, and
`test_buffer_overflow_incident_reaches_buffer_relief_mock_job_api_and_card`.
They use the controlled window and stubbed classifier response, so they do not
measure live model accuracy. For a deployed predictor check, run the opt-in
`hub/integration-tests/tests/telco/test_rca_real_e2e.py` flow with
`RCA_FIXTURE_SCENARIO=buffer_overflow` and `RCA_REAL_E2E=1`.

### High Network Congestion demos

Demo Mode offers **High Network Congestion (Gradual Buildup)** and **High
Network Congestion (Sudden Spike)**. Both send controlled 128 × 18 TelecomTS
KPI windows through `ran-combined-metrics`; the gradual sample is generated
from the pinned TelecomTS revision by `make generate-fixtures`. When Mantis AD
marks either window anomalous, Mantis RCA returns the label directly as
`root_cause_category`. Remediation selects `ran-load-balance` for gradual
congestion and `ran-sudden-congestion-relief` for a sudden spike.

The AAP mock reports a simulated UE redistribution plan across adjacent cells,
`successful` job status, and `changed=0`. The result says that no RAN device
changed. `GET /api/anomalies` joins each label, template, job ID, status, and
output under its incident ID. The incident card displays the predicted label
and synthetic job result.

Local public-flow checks cover both labels with controlled windows and stubbed
classifier responses, so they verify routing and presentation rather than live
model accuracy. For deployed predictor checks,
run the opt-in `hub/integration-tests/tests/telco/test_rca_real_e2e.py` flow
separately with `RCA_FIXTURE_SCENARIO=high_congestion_gradual` and
`RCA_FIXTURE_SCENARIO=high_congestion_sudden`, plus `RCA_REAL_E2E=1`.

The RCA model supports only its ten-class TelecomTS input population. Inputs
outside that population, such as Jamming, can receive a confident but wrong
supported label; confidence alone cannot identify them. The current binary
anomaly detector does not exclude Jamming before RCA. See the
[RCA model card](../model-serving/ran-rca-ml-service/rca-model-card.md) for
the validation limits.

### How AAP is called

`ran-remediation-service` calls AAP directly via `aap_client.py`.

In local development the `aap-mock` service handles these calls, returning synthetic
`"status": "successful"` responses without running any real playbook.

For a real controller, use `ENABLE_AAP_MOCK=false` and `AAP_TOKEN` (or
`AAP_SECRET_NAME`), as for Network. Both use `http://aap.aap.svc` by default.
The shared `noc-aap-secret` is also created in Telco-only deployments.

### AAP template inventory

All fourteen `playbooks/ran-*.yml` files are empty demo placeholders. To
exercise the seven allowlisted templates on a real controller, sync their
playbooks into an existing AAP project and create matching job templates using
a localhost inventory and Prompt on launch for Variables. Template names must
match the allowlist values in `nodes/decide.py` exactly. A successful job
verifies the AAP execution path.

The other seven templates are intentionally unreachable from the current RAN
graph. Their playbooks and mock seeds are retained for the deferred
mitigate-and-escalate enhancement.

| Templates | Why the graph leaves them unused |
| --- | --- |
| `ran-cell-recovery`, `ran-rf-filter-response`, `ran-resource-allocation-correction` | Their categories now escalate directly for manual work. |
| `ran-generic-remediation` | Unknown categories now escalate. This template previously served as the generic fallback. |
| `ran-antenna-tilt-adjust`, `ran-scheduler-optimize`, `ran-capacity-expand` | These templates already had no category mapping. |

---

## Kafka topics

| Topic | Direction | Purpose |
|---|---|---|
| `ran-anomalies-enriched` | Consumed | Input — enriched anomaly records from `ran-rca-service` |
| `ran-remediation-results` | Produced | Audit trail — one record per remediation attempt |

The consumer group `ran-remediation-service` distributes Kafka partitions across
replicas. The consumer processes records synchronously and auto-commits offsets
independently of the graph outcome. If a batch takes longer than Kafka's maximum
poll interval, a rebalance can redeliver records whose offsets are still
uncommitted. Reprocessing can launch duplicate AAP jobs or open duplicate
ServiceNow tickets for the same incident. If the consumer stops after committing
an offset but before the graph finishes, the group can resume past that record.

### `ran-remediation-results` record shape

The [results schema](../contracts/ran-remediation-results.schema.json) defines
the full audit record. An unsuccessful job that escalates records
`remediation_action: "escalate"` and `escalation_reason: "remediation_failed"`.
`success` still reports whether the AAP job succeeded. If ticket creation fails,
`servicenow_error` records the ticket error for any escalation. The
`failure_stage` and `failure_reason` fields carry AAP failure details.
For escalations, `timestamp` records when the ticket attempt finished.

```json
{
  "timestamp":          "2026-09-21T10:00:00Z",
  "incident_id":        "a3f7c2d1",
  "zone":               "A",
  "application":        "File",
  "ad_label":           "anomalous",
  "ad_confidence":      0.9995,
  "root_cause":         "High Doppler spread destabilized the link.",
  "remediation_action": "launch_template",
  "servicenow_ticket":  null,
  "escalation_reason":  null,
  "template_name":      "ran-doppler-shift-response",
  "job_id":             "7",
  "job_status":         "successful",
  "success":            true,
  "timed_out":          false,
  "output_summary":     "PLAY RECAP: cell-tower-01 ok=3 changed=2 unreachable=0 failed=0",
  "failure_stage":      "",
  "failure_reason":     "",
  "total_duration_ms":  1500.0
}
```

---

## Endpoints

| Path | Purpose |
|---|---|
| `GET /health` | Liveness probe |
| `GET /ready` | Readiness (Kafka consumer thread alive) |
| `GET /remediation-results` | Recent remediation records (in-memory buffer) |

---

## Enable Slack notifications

Slack defaults to off. With Make, `ENABLE_SLACK=true` now enables notifications for
both installed profiles by default. Set `ENABLE_NETWORK_SLACK` or `ENABLE_TELCO_SLACK`
to `true` or `false` to override the default for that profile. Set `SLACK_CHANNEL`
for Network and `TELCO_SLACK_CHANNEL` for Telco.

Set `SLACK_BOT_TOKEN` in your environment to use the shared bot in these examples.
Set `TELCO_SLACK_SECRET_NAME` to select a Telco bot Secret with a `token` key.
The selected Secret takes precedence for Telco.

```bash
# Enable both installed profiles and send to separate channels.
make deploy ENABLE_SLACK=true SLACK_CHANNEL='#network-ops' TELCO_SLACK_CHANNEL='#ran-ops'

# Enable Slack for Telco only, even if both profiles are installed.
make deploy ENABLE_SLACK=false ENABLE_TELCO_SLACK=true TELCO_SLACK_CHANNEL='#ran-ops'

# Enable Slack for Network only by overriding the hub default for Telco.
make deploy ENABLE_SLACK=true ENABLE_TELCO_SLACK=false SLACK_CHANNEL='#network-ops'
```

For direct Helm installs, set `global.slack.enabled` for any combination of installed
profiles. These values enable Telco and turn off Network notifications for a hub
with both profiles.

```yaml
global:
  slack:
    enabled: true
network:
  agentService:
    slack:
      enabled: false
      channel: "#network-ops"
telco:
  ranRemediationService:
    env:
      slackChannel: "#ran-ops"
```

Set `global.slack.botToken` for the shared bot or select a Telco Secret with
`telco.ranRemediationService.slack.existingSecret`. Telco falls back to the
`token` key in `slack-secret` when both settings are empty. Set
`telco.ranRemediationService.env.slackEnabled` to override Telco enablement.
A saved profile enablement value still acts as an explicit override when
carried forward. [Slack setup and upgrade examples](single-cluster-deploy.md#slack-configuration)

## Config (env vars)

| Variable | Default | Notes |
|---|---|---|
| `AAP_URL` | `http://aap-mock:8080` | Python default; Helm uses `http://aap.aap.svc`, overridden by Make when the mock is enabled |
| `AAP_TOKEN` | *(empty)* | AAP auth token; unset against the mock |
| `RCA_CONFIDENCE_THRESHOLD` | `0.80` | Minimum RCA confidence for automated remediation |
| `KAFKA_BOOTSTRAP` | `kafka:9092` | |
| `KAFKA_ENRICHED_TOPIC` | `ran-anomalies-enriched` | Input topic |
| `KAFKA_REMEDIATION_TOPIC` | `ran-remediation-results` | Output/audit topic |
| `KAFKA_GROUP_ID` | `ran-remediation-service` | Consumer group |
| `KAFKA_CONSUMER_ENABLED` | `true` | Set `false` for local runs without Kafka |
| `SLACK_ENABLED` | `false` | Set `true` to enable Slack notifications |
| `SLACK_BOT_TOKEN` | *(empty)* | Required when `SLACK_ENABLED=true` |
| `SLACK_CHANNEL` | `#ran-alerts` | |
| `POLL_INTERVAL_SECONDS` | `5` | AAP job poll cadence |
| `JOB_TIMEOUT_SECONDS` | `120` | AAP job polling timeout in seconds |
| `RECENT_RESULTS_LIMIT` | `100` | In-memory buffer size for `/remediation-results` |

---

## Reused patterns (no code shared — independent reimplementation)

Where this service mirrors an existing one, it reimplements the pattern rather than
importing it. That is deliberate: hub services stay independently deployable and do not
take cross-service Python dependencies on each other.

| Pattern | Source | Notes |
|---|---|---|
| LangGraph `StateGraph` + Pydantic state | `agent-service`, `ran-rca-service` | Same library, typed `RemediationState` |
| `TopicConsumer` background thread | `shared.kafka` | Identical usage to `ran-rca-service` |
| FastAPI `/health` + `/ready` probes | All hub services | Same convention |
| Slack Block Kit notify | `agent-service/nodes/notify.py` | RAN-specific fields (incident_id/zone/application vs. pod/namespace) |
| Kafka audit publish | `agent-service/nodes/audit.py` | RAN fields, `ran-remediation-results` topic |
| Two-stage `uv` Containerfile with `hub/` context | `ran-rca-service` | Same build pattern |

### Newly built in this service

| Component | Why new |
|---|---|
| `aap_client.py` | Direct AAP HTTP client — no MCP indirection |
| `nodes/decide.py` | Root cause category → AAP template mapping (ML-schema aware) |
| `ran-remediation-results` Kafka topic | New audit topic for Workflow 2 |
| `ranRemediationService` Helm block | New `enabled` toggle in telco chart |
| 7 AAP seed templates in `aap-mock` | RAN-specific job templates added to existing mock |


---

## Local dev

```bash
cd hub/ran-remediation-service
uv sync --group dev
uv run ran-remediation-service          # runs one sample anomaly through the graph (no Kafka)
uv run pytest                           # full test suite
```

For a full end-to-end test with Kafka and the demo trigger:

```bash
# In one terminal — start all services (Kafka, LlamaStack, ran-anomaly-detector,
# ran-rca-service, this service)
make deploy-local

# In another terminal — inject a synthetic anomaly
curl -X POST http://localhost:8003/api/demo/trigger \
     -H 'Content-Type: application/json' \
     -d '{"scenario": "low_signal"}'

# Watch remediation results
curl http://localhost:8004/remediation-results
```

---

## Where to find things

| What | Where |
|---|---|
| Service source | [`hub/ran-remediation-service/`](../hub/ran-remediation-service/) |
| LangGraph graph | [`hub/ran-remediation-service/src/ran_remediation_service/graph.py`](../hub/ran-remediation-service/src/ran_remediation_service/graph.py) |
| AAP client | [`hub/ran-remediation-service/src/ran_remediation_service/aap_client.py`](../hub/ran-remediation-service/src/ran_remediation_service/aap_client.py) |
| Decide node (root cause mapping) | [`hub/ran-remediation-service/src/ran_remediation_service/nodes/decide.py`](../hub/ran-remediation-service/src/ran_remediation_service/nodes/decide.py) |
| AAP mock (seed templates) | [`hub/infra/aap-mock/main.py`](../hub/infra/aap-mock/main.py) |
| Kafka topic definition | [`hub/helm/charts/kafka/values.yaml`](../hub/helm/charts/kafka/values.yaml) |
| Helm Deployment + Service | [`hub/helm/charts/telco/templates/ran-remediation-service.yaml`](../hub/helm/charts/telco/templates/ran-remediation-service.yaml) |
| Helm values block | [`hub/helm/charts/telco/values.yaml`](../hub/helm/charts/telco/values.yaml) (`ranRemediationService:`) |
| Upstream detection | [`docs/telco-oran-anomaly-detection.md`](telco-oran-anomaly-detection.md) |
| Upstream RCA | [`docs/telco-oran-rca.md`](telco-oran-rca.md) |
