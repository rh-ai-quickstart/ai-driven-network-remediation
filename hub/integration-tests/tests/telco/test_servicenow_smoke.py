"""Exercise the shared ServiceNow toolgroup via LlamaStack."""

import json
from uuid import uuid4

import pytest


@pytest.fixture
def mock_incident(servicenow_mock_client):
    assert "incidents_count" in servicenow_mock_client.get("/healthz").json()
    response = servicenow_mock_client.post(
        "/api/now/table/incident",
        json={"short_description": f"Telco ServiceNow smoke test {uuid4()}"},
    )
    response.raise_for_status()
    return response.json()["result"]


def test_telco_hub_can_read_a_servicenow_incident(mock_incident, llamastack_client):
    response = llamastack_client.get("/v1/toolgroups")
    response.raise_for_status()
    groups = response.json()
    (servicenow,) = [
        group
        for group in groups.get("data", groups)
        if "mcp::noc-servicenow" in (group.get("identifier"), group.get("provider_resource_id"))
    ]
    assert servicenow["provider_id"] == "model-context-protocol"
    assert servicenow["mcp_endpoint"]["uri"] == "http://mcp-noc-servicenow:8000/mcp"

    # Listing the tools populates LlamaStack's routing cache before invocation.
    llamastack_client.get("/v1/tools").raise_for_status()
    response = llamastack_client.post(
        "/v1/tool-runtime/invoke",
        json={"tool_name": "get_incident", "kwargs": {"ticket_number": mock_incident["number"]}},
    )
    response.raise_for_status()
    result = response.json()
    assert not result.get("error_message"), result
    content = result["content"]
    incident = json.loads(content) if isinstance(content, str) else json.loads(content[0]["text"])
    assert incident["ticket_number"] == mock_incident["number"]
    assert incident["short_description"] == mock_incident["short_description"]
