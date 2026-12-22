"""Integration tests verifying noc-aap exposes and executes its MCP tools."""

import os
import time

import pytest

from .conftest import mcp_call, mcp_list_tools

_aap_mock_disabled = os.environ.get("ENABLE_AAP_MOCK", "true").lower() != "true"
_skip_mock_only = pytest.mark.skipif(_aap_mock_disabled, reason="requires AAP mock")
_restart_template = f"{os.environ.get('NAMESPACE', 'hub')}-restart-nginx" if _aap_mock_disabled else "restart-nginx"

EXPECTED_TOOLS = {
    "list_job_templates",
    "launch_job",
    "upsert_job_template",
    "get_job_status",
    "get_job_output",
    "commit_playbook",
    "sync_project",
    "get_project_update_status",
}


def test_aap_tools_list(mcp_aap_client):
    """Verify the MCP tools/list endpoint returns all expected AAP tools."""
    tool_names = mcp_list_tools(mcp_aap_client)
    assert EXPECTED_TOOLS.issubset(tool_names), f"Missing tools: {EXPECTED_TOOLS - tool_names}"


def test_list_job_templates(mcp_aap_client):
    """Call list_job_templates and verify seed templates are returned."""
    result = mcp_call(mcp_aap_client, "list_job_templates")
    assert result["success"] is True
    assert result["count"] >= 2
    names = [t["name"] for t in result["job_templates"]]
    assert _restart_template in names


def test_launch_job(mcp_aap_client):
    """Launch the seed template and wait for real AAP jobs to succeed."""
    arguments = {"job_template_name": _restart_template}
    if _aap_mock_disabled:
        arguments["extra_vars"] = {
            "namespace": os.environ.get("EDGE_NAMESPACE", "dark-noc-edge"),
            "deployment_name": os.environ.get("DEMO_WORKLOAD", "edge-nginx"),
        }
    result = mcp_call(mcp_aap_client, "launch_job", arguments)
    assert result["success"] is True
    assert "job_id" in result
    assert result["template_name"] == _restart_template
    if not _aap_mock_disabled:
        return

    job_id = result["job_id"]
    deadline = time.monotonic() + 180
    while True:
        job = mcp_call(mcp_aap_client, "get_job_status", {"job_id": job_id})
        assert job["success"], job
        status = job["status"]
        if status == "successful":
            return
        assert status in {"new", "pending", "waiting", "running"}, f"AAP job {job_id}: {status}"
        if time.monotonic() >= deadline:
            pytest.fail(f"AAP job {job_id} still {status} after 180s")
        time.sleep(2)


@_skip_mock_only
def test_get_job_status(mcp_aap_client):
    """Launch a job then check its status."""
    launch = mcp_call(
        mcp_aap_client,
        "launch_job",
        {"job_template_name": "restart-nginx"},
    )
    job_id = launch["job_id"]

    result = mcp_call(mcp_aap_client, "get_job_status", {"job_id": job_id})
    assert result["success"] is True
    assert result["job_id"] == job_id
    assert result["status"] == "successful"
    assert result["failed"] is False


@_skip_mock_only
def test_get_job_output(mcp_aap_client):
    """Launch a job then retrieve its stdout."""
    launch = mcp_call(
        mcp_aap_client,
        "launch_job",
        {"job_template_name": "restart-nginx"},
    )
    job_id = launch["job_id"]

    result = mcp_call(
        mcp_aap_client,
        "get_job_output",
        {"job_id": job_id, "last_lines": 50},
    )
    assert result["success"] is True
    assert result["job_id"] == job_id
    assert "PLAY" in result["output"]
    assert result["total_lines"] >= 1


@_skip_mock_only
def test_upsert_job_template(mcp_aap_client):
    """Create a new template via upsert (copy from seed) and verify."""
    result = mcp_call(
        mcp_aap_client,
        "upsert_job_template",
        {
            "template_name": "ci-test-template",
            "playbook": "ci-test.yml",
            "base_template_name": "restart-nginx",
        },
    )
    assert result["success"] is True
    assert result["playbook"] == "ci-test.yml"

    templates = mcp_call(mcp_aap_client, "list_job_templates")
    names = [t["name"] for t in templates["job_templates"]]
    assert "ci-test-template" in names
