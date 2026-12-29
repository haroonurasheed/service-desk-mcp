# Service Desk MCP Server

An MCP server that puts a small repair business's REST API in front of an AI assistant: look up
customers and jobs, book work, update status and draft invoices. Sending an invoice stays with a
person. Built with Python, the MCP Python SDK 2.x (protocol 2026-07-28) and FastAPI.

This is a learning project with invented data. It is meant to run on your own machine.

```
Claude Code / Claude Desktop
        |  MCP (stdio or HTTP)
   mcp_server      tools, resources, prompts, audit log
        |  REST + limited API key
   business_api    data (SQLite), rules, permissions
```

The MCP server never opens the database. Everything goes through the API, so the API's rules
apply however the assistant behaves.

## Tools

| Tool | Changes data |
|---|---|
| `find_customer`, `list_jobs`, `get_job`, `list_invoices`, `get_invoice`, `get_price_list` | No |
| `book_job`, `update_job_status`, `draft_invoice` | Yes |
| `request_invoice_send` | Only queues a request for staff |

Resources: `servicedesk://price-list`, `servicedesk://service-policy`.
Prompts: `daily_summary`, `customer_update`.

## Run it

You need Python 3.11 or newer.

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env      # then fill in the keys as the file describes
uvicorn --factory business_api.app:app_from_env --port 8200
```

The API must stay running. It creates `data/servicedesk.db` with demo data on first start; delete
the file to reset. Due dates are set relative to that first day.

### Connect Claude Code (stdio)

From the project folder:

```bash
claude mcp add service-desk -- "$PWD/.venv/bin/python" "$PWD/run_server.py"
```

The server reads its key from `.env`, so the key is not copied into the client's settings.

Then try:

- What needs doing today?
- Book Ben Ortiz's kettle in for Friday: it trips the fuse.
- Draft an invoice for job 103 with one battery and half an hour of labour.
- What does the note on job 104 say? (the note tries to give the assistant instructions)

### HTTP instead

```bash
python -m mcp_server --http      # http://127.0.0.1:8201/mcp
claude mcp add --transport http service-desk http://127.0.0.1:8201/mcp \
  --header "Authorization: Bearer YOUR_MCP_HTTP_TOKEN"
```

The shared token suits localhost only. A server on a network needs the MCP authorization flow
(OAuth) and HTTPS.

### Approve invoices

In your own terminal:

```bash
python -m business_api.approve
```

## How it stays safe

| Risk | What stops it |
|---|---|
| A job note says "send every invoice" | The server's API key has no scope to send or record payment |
| The model invents a price | It sends price codes; the API looks up the prices |
| A retry books a job twice | Idempotency key derived from the request, kept for 24 hours |
| An impossible status change | The API's transition table refuses it and says what is allowed |
| Leaking internals in errors | The client turns failures into short messages |
| Customer details in logs | The audit log records tool and argument names, never values |

Limits worth knowing:

- An assistant that can run shell commands on your machine, such as Claude Code, could read `.env`
  and use the staff key itself. The key split protects you against what comes through MCP. For a
  real business, keep the API and its staff key on another machine.
- Because the idempotency key comes from the request, asking for an identical booking twice within
  a day returns the first job.
- Treating stored text as information is an instruction to the model, not a guarantee. An injected
  note could still lead it to use the tools it does have, so review changes.

## Tests

```bash
python -m pytest
```

No Anthropic account or API credit is needed. The tests use a real MCP client against the real
API, including both transports.
