"""Run the server.

    python -m mcp_server           # stdio, for Claude Code and Claude Desktop
    python -m mcp_server --http    # Streamable HTTP on 127.0.0.1:8201
"""

import argparse
import logging
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from .api_client import BusinessApi
from .server import build_server


def main() -> None:
    parser = argparse.ArgumentParser(prog="mcp_server")
    parser.add_argument("--http", action="store_true", help="serve over HTTP instead of stdio")
    parser.add_argument("--port", type=int, default=8201)
    args = parser.parse_args()

    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    # stdout carries the protocol under stdio, so logs go to stderr.
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # request URLs can contain customer searches

    key = os.getenv("AGENT_API_KEY")
    if not key:
        sys.exit("AGENT_API_KEY is not set.")
    server = build_server(BusinessApi(os.getenv("BUSINESS_API_URL", "http://127.0.0.1:8200"), key))

    if not args.http:
        server.run("stdio")
        return

    import uvicorn

    from .http_auth import BearerAuth

    token = os.getenv("MCP_HTTP_TOKEN", "")
    if len(token) < 32:
        sys.exit("MCP_HTTP_TOKEN must be set to at least 32 characters.")
    # Binding to 127.0.0.1 also switches on the SDK's DNS rebinding protection.
    uvicorn.run(BearerAuth(server.streamable_http_app(host="127.0.0.1"), token), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
