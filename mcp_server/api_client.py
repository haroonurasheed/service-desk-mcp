"""The only way the MCP server reaches the business: HTTP calls with a limited API key."""

import hashlib
import json

import httpx
from mcp.server.mcpserver.exceptions import ToolError


class BusinessApi:
    def __init__(self, base_url: str, api_key: str, transport: httpx.AsyncBaseTransport | None = None):
        self._client = httpx.AsyncClient(base_url=base_url, transport=transport, timeout=5,
                                         headers={"Authorization": f"Bearer {api_key}"})

    async def get(self, path: str, **params) -> dict:
        return await self._send("GET", path, params=params, retry=True)

    async def post(self, path: str, body: dict | None = None, *, once: bool = False) -> dict:
        """With once=True, send a key derived from the request so that a repeat cannot create a duplicate."""
        headers = {}
        if once:
            material = json.dumps([path, body], sort_keys=True).encode()
            headers["Idempotency-Key"] = hashlib.sha256(material).hexdigest()
        return await self._send("POST", path, json=body, headers=headers, retry=once)

    async def patch(self, path: str, body: dict) -> dict:
        return await self._send("PATCH", path, json=body, retry=True)

    async def _send(self, method: str, path: str, *, retry: bool, **kwargs) -> dict:
        for attempt in (1, 2):
            try:
                response = await self._client.request(method, path, **kwargs)
                break
            except httpx.TransportError:
                if not retry or attempt == 2:
                    unsure = "" if method == "GET" else " The change may or may not have been made; check first."
                    raise ToolError(f"The service desk system is not reachable.{unsure}") from None
        if response.status_code in (401, 403):
            raise ToolError("The service desk system refused this server's API key for that action.")
        if response.status_code >= 500:
            raise ToolError("The service desk system had an internal error. Try again later.")
        if response.is_error:
            detail = response.json().get("detail")
            if isinstance(detail, list):  # FastAPI validation errors
                detail = "; ".join(f"{e['loc'][-1]}: {e['msg']}" for e in detail)
            raise ToolError(str(detail))
        return response.json()

    async def close(self) -> None:
        await self._client.aclose()
