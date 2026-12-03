"""Exercise the ServiceNow tool client against mocked Llama Stack HTTP responses."""

import json

import httpx
import pytest
import respx
from ran_remediation_service.nodes import escalate

_TICKET = {"success": True, "ticket_number": "INC0010001"}
_IMAGE_BLOCK = {"type": "image", "data": "image-data"}


@pytest.fixture
def llama_stack(monkeypatch):
    monkeypatch.setattr(escalate, "LLAMASTACK_HOST", "llamastack.test")
    monkeypatch.setattr(escalate, "LLAMASTACK_PORT", "8321")
    with respx.mock(base_url="http://llamastack.test:8321", assert_all_called=False) as router:
        yield router


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        pytest.param({"content": json.dumps(_TICKET)}, _TICKET, id="bare-string"),
        pytest.param(
            {"content": [_IMAGE_BLOCK, {"type": "text", "text": json.dumps(_TICKET)}]},
            _TICKET,
            id="typed-blocks",
        ),
        pytest.param({"content": [_IMAGE_BLOCK]}, {}, id="no-text-block"),
        pytest.param(
            {"error_message": "ServiceNow unavailable"},
            {"success": False, "error": "ServiceNow unavailable"},
            id="error-message",
        ),
        pytest.param(
            {"error_code": 503, "content": [{"type": "text", "text": "Tool unavailable"}]},
            {"success": False, "error": "Tool unavailable"},
            id="error-code-with-text",
        ),
        pytest.param(
            {"error_code": 503},
            {"success": False, "error": "ServiceNow tool returned error code 503"},
            id="error-code-without-text",
        ),
    ],
)
async def test_invoke_tool_decodes_llama_stack_response(llama_stack, response, expected):
    tools = llama_stack.get("/v1/tools", params={"toolgroup_id": "mcp::noc-servicenow"}).respond(200, json=[])
    invoke = llama_stack.post("/v1/tool-runtime/invoke").respond(200, json=response)
    arguments = {"short_description": "Antenna failure"}

    assert await escalate._invoke_tool("create_incident", arguments) == expected
    assert tools.called
    assert json.loads(invoke.calls.last.request.content) == {"tool_name": "create_incident", "kwargs": arguments}


@pytest.mark.parametrize("body", ["http-body", "bare-string", "typed-blocks"])
async def test_invoke_tool_reports_a_bounded_preview_for_unparseable_responses(llama_stack, body):
    llama_stack.get("/v1/tools").respond(200, json=[])
    invoke = llama_stack.post("/v1/tool-runtime/invoke")
    preview = "<html>Proxy error" + "x" * 200
    if body == "http-body":
        invoke.respond(200, text=preview)
    elif body == "bare-string":
        invoke.respond(200, json={"content": preview})
    else:
        invoke.respond(200, json={"content": [{"type": "text", "text": preview}]})

    assert await escalate._invoke_tool("create_incident", {}) == {
        "success": False,
        "error": f"unparseable response: {preview[:200]}",
    }


@pytest.mark.parametrize("failure_path", ["/v1/tools", "/v1/tool-runtime/invoke"])
async def test_invoke_tool_propagates_http_failure(llama_stack, failure_path):
    tools = llama_stack.get("/v1/tools").respond(503 if failure_path == "/v1/tools" else 200)
    invoke = llama_stack.post("/v1/tool-runtime/invoke").respond(503)

    with pytest.raises(httpx.HTTPStatusError) as error:
        await escalate._invoke_tool("create_incident", {})

    assert error.value.request.url.path == failure_path
    assert error.value.response.status_code == 503
    assert tools.called
    assert invoke.called is (failure_path == "/v1/tool-runtime/invoke")
