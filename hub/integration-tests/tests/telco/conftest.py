import os

import httpx
import pytest

from tests.conftest import _wait_for_health


@pytest.fixture(scope="session")
def ran_chatbot_client():
    base_url = os.environ.get("RAN_CHATBOT_SERVICE_URL", "http://localhost:8008")
    with httpx.Client(base_url=base_url, timeout=30.0) as client:
        yield client


@pytest.fixture(scope="session")
def servicenow_mock_client():
    url = os.environ.get("SERVICENOW_MOCK_URL")
    if not url:
        pytest.skip("Set SERVICENOW_MOCK_URL to run against the deployed mock")

    _wait_for_health(url, "/healthz", "servicenow-mock")
    api_key = os.environ.get("SERVICENOW_MOCK_API_KEY")
    headers = {"x-sn-apikey": api_key} if api_key else {}
    auth = (
        None
        if api_key
        else (
            os.environ.get("SERVICENOW_MOCK_USERNAME", "admin"),
            os.environ.get("SERVICENOW_MOCK_PASSWORD", "admin"),
        )
    )
    with httpx.Client(base_url=url, auth=auth, headers=headers, timeout=30.0) as client:
        yield client
