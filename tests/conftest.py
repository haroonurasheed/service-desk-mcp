import asyncio
from datetime import date, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from mcp import Client

from business_api.app import create_app
from mcp_server.api_client import BusinessApi
from mcp_server.server import build_server

AGENT_KEY = "agent-key-for-tests-only"
STAFF_KEY = "staff-key-for-tests-only"
TOMORROW = (date.today() + timedelta(days=1)).isoformat()


@pytest.fixture
def app(tmp_path):
    return create_app(tmp_path / "test.db", AGENT_KEY, STAFF_KEY)


@pytest.fixture
def staff(app):
    return TestClient(app, headers={"Authorization": f"Bearer {STAFF_KEY}"})


@pytest.fixture
def agent(app):
    return TestClient(app, headers={"Authorization": f"Bearer {AGENT_KEY}"})


@pytest.fixture
def run(app):
    """Run `steps(client)` with a real MCP client, in process, against the real API."""
    def runner(steps, key=AGENT_KEY, transport=None):
        async def main():
            api = BusinessApi("http://api", key, transport=transport or httpx.ASGITransport(app=app))
            try:
                async with Client(build_server(api)) as client:
                    return await steps(client)
            finally:
                await api.close()
        return asyncio.run(main())
    return runner


@pytest.fixture
def call(run):
    def one(name, arguments=None, **kwargs):
        return run(lambda client: client.call_tool(name, arguments or {}), **kwargs)
    return one
