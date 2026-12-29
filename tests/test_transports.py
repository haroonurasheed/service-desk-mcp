"""End to end: real processes, real sockets, both transports."""

import asyncio
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.client.streamable_http import streamable_http_client

from .conftest import AGENT_KEY, STAFF_KEY

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "http-token-for-tests-only-0123456789"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start(args: list[str], env: dict, port: int) -> subprocess.Popen:
    process = subprocess.Popen([sys.executable, *args], cwd=ROOT, env=env,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return process
        except OSError:
            time.sleep(0.1)
    process.kill()
    raise RuntimeError(f"Nothing started listening on {port}")


@pytest.fixture
def env(tmp_path):
    port = free_port()
    env = {**os.environ, "AGENT_API_KEY": AGENT_KEY, "STAFF_API_KEY": STAFF_KEY, "MCP_HTTP_TOKEN": TOKEN,
           "SERVICE_DESK_DB": str(tmp_path / "e2e.db"), "BUSINESS_API_URL": f"http://127.0.0.1:{port}"}
    api = start(["-m", "uvicorn", "--factory", "business_api.app:app_from_env", "--port", str(port)], env, port)
    yield env
    api.terminate()
    api.wait(timeout=10)


async def first_job(server) -> int:
    async with Client(server) as client:
        result = await client.call_tool("list_jobs", {})
        return result.structured_content["jobs"][0]["id"]


def test_stdio(env):
    server = StdioServerParameters(command=sys.executable, args=["-m", "mcp_server"], env=env, cwd=ROOT)
    assert asyncio.run(first_job(server)) == 102


def test_http_needs_the_token(env):
    port = free_port()
    process = start(["-m", "mcp_server", "--http", "--port", str(port)], env, port)
    url = f"http://127.0.0.1:{port}/mcp"

    async def with_token():
        async with httpx.AsyncClient(headers={"Authorization": f"Bearer {TOKEN}"}, timeout=10) as http:
            return await first_job(streamable_http_client(url, http_client=http))

    try:
        assert httpx.post(url, json={}).status_code == 401
        assert httpx.post(url, json={}, headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert asyncio.run(with_token()) == 102
    finally:
        process.terminate()
        process.wait(timeout=10)
