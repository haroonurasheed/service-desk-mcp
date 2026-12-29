"""The business's own REST API. It owns the data, the rules and the permissions."""

import hashlib
import json
import os
import secrets
import sqlite3
from datetime import date
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from .db import connect, initialise

READ = {"customers:read", "jobs:read", "invoices:read", "catalogue:read"}
# The assistant can prepare work. It has no scope that sends an invoice or records a payment.
AGENT_SCOPES = READ | {"jobs:write", "invoices:draft", "invoices:request_send"}
STAFF_SCOPES = AGENT_SCOPES | {"invoices:approve", "invoices:pay"}

TRANSITIONS = {
    "booked": {"in_progress", "cancelled"},
    "in_progress": {"waiting_parts", "ready", "cancelled"},
    "waiting_parts": {"in_progress", "cancelled"},
    "ready": {"collected"},
    "collected": set(),
    "cancelled": set(),
}
OPEN_STATUSES = ("booked", "in_progress", "waiting_parts", "ready")
JobStatus = Literal["booked", "in_progress", "waiting_parts", "ready", "collected", "cancelled"]

SERVICE_POLICY = """# Service policy
- Diagnosis costs the DIAG price and is charged even if the customer declines the repair.
- Repairs carry a 90 day guarantee on parts fitted and labour.
- Items not collected within 60 days of being ready may incur storage charges.
- Invoices are checked by a member of staff before they are sent.
"""


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class NewJob(Body):
    customer_id: int
    item: str = Field(min_length=2, max_length=80)
    problem: str = Field(min_length=3, max_length=500)
    due_date: date


class StatusChange(Body):
    status: JobStatus
    note: str | None = Field(default=None, max_length=500)


class Line(Body):
    code: str = Field(max_length=20)
    quantity: int = Field(ge=1, le=20)


class NewInvoice(Body):
    job_id: int
    lines: list[Line] = Field(min_length=1, max_length=20)


def rows(conn: sqlite3.Connection, sql: str, *params) -> list[dict]:
    return [dict(r) for r in conn.execute(sql, params)]


def one(conn: sqlite3.Connection, what: str, sql: str, *params) -> dict:
    row = conn.execute(sql, params).fetchone()
    if row is None:
        raise HTTPException(404, f"No such {what}.")
    return dict(row)


def job_detail(conn: sqlite3.Connection, job_id: int) -> dict:
    job = one(conn, "job", "SELECT j.*, c.name AS customer_name FROM jobs j "
              "JOIN customers c ON c.id = j.customer_id WHERE j.id = ?", job_id)
    job["notes"] = rows(conn, "SELECT author, body, created_at FROM job_notes WHERE job_id = ? ORDER BY id", job_id)
    return job


def invoice_detail(conn: sqlite3.Connection, invoice_id: int) -> dict:
    invoice = one(conn, "invoice", "SELECT i.*, c.name AS customer_name FROM invoices i "
                  "JOIN jobs j ON j.id = i.job_id JOIN customers c ON c.id = j.customer_id "
                  "WHERE i.id = ?", invoice_id)
    invoice["lines"] = rows(conn, "SELECT code, description, quantity, unit_cents FROM invoice_lines "
                            "WHERE invoice_id = ? ORDER BY id", invoice_id)
    return invoice


def idempotent(conn: sqlite3.Connection, caller: str, key: str, request: dict, create) -> dict:
    """Run `create` once per key. A repeat of the same request returns the first answer."""
    digest = hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()
    conn.execute("DELETE FROM idempotency_keys WHERE created_at < datetime('now', '-1 day')")
    seen = conn.execute("SELECT request_hash, response FROM idempotency_keys WHERE caller = ? AND key = ?",
                        (caller, key)).fetchone()
    if seen:
        if seen["request_hash"] != digest:
            raise HTTPException(422, "This idempotency key was already used for a different request.")
        return {**json.loads(seen["response"]), "replayed": True}
    result = create()
    conn.execute("INSERT INTO idempotency_keys (caller, key, request_hash, response) VALUES (?,?,?,?)",
                 (caller, key, digest, json.dumps(result)))
    return {**result, "replayed": False}


def create_app(db_path: Path, agent_key: str, staff_key: str) -> FastAPI:
    if len(agent_key) < 16 or len(staff_key) < 16 or agent_key == staff_key:
        raise RuntimeError("AGENT_API_KEY and STAFF_API_KEY must differ and be at least 16 characters.")
    initialise(db_path)
    app = FastAPI(title="Service Desk business API")
    keys = [("agent", agent_key, AGENT_SCOPES), ("staff", staff_key, STAFF_SCOPES)]

    def need(scope: str):
        def check(authorization: str = Header(default="")) -> str:
            token = authorization.removeprefix("Bearer ").encode()
            for caller, key, scopes in keys:
                if secrets.compare_digest(token, key.encode()):
                    if scope not in scopes:
                        raise HTTPException(403, f"This API key is not allowed to do that ({scope}).")
                    return caller
            raise HTTPException(401, "Missing or unknown API key.")
        return check

    @app.get("/customers", dependencies=[Depends(need("customers:read"))])
    def find_customers(q: str = Query(min_length=2, max_length=80)):
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        with connect(db_path) as conn:
            found = rows(conn, "SELECT * FROM customers WHERE name LIKE ? ESCAPE '\\' OR phone LIKE ? "
                         "ESCAPE '\\' OR email LIKE ? ESCAPE '\\' ORDER BY name LIMIT 10", like, like, like)
            for customer in found:
                customer["jobs"] = rows(conn, "SELECT id, item, status FROM jobs WHERE customer_id = ? "
                                        "ORDER BY id DESC LIMIT 10", customer["id"])
        return {"customers": found}

    @app.get("/jobs", dependencies=[Depends(need("jobs:read"))])
    def list_jobs(status: JobStatus | Literal["open"] = "open", limit: int = Query(20, ge=1, le=50)):
        wanted = OPEN_STATUSES if status == "open" else (status,)
        marks = ",".join("?" * len(wanted))
        with connect(db_path) as conn:
            found = rows(conn, f"SELECT j.id, j.item, j.problem, j.status, j.due_date, c.name AS customer_name "
                         f"FROM jobs j JOIN customers c ON c.id = j.customer_id WHERE j.status IN ({marks}) "
                         f"ORDER BY j.due_date, j.id LIMIT ?", *wanted, limit + 1)
        return {"jobs": found[:limit], "more": len(found) > limit}

    @app.get("/jobs/{job_id}", dependencies=[Depends(need("jobs:read"))])
    def get_job(job_id: int):
        with connect(db_path) as conn:
            return job_detail(conn, job_id)

    @app.post("/jobs", status_code=201)
    def book_job(body: NewJob, caller: str = Depends(need("jobs:write")),
                 idempotency_key: str = Header(min_length=8, max_length=100)):
        with connect(db_path) as conn:
            def create():
                one(conn, "customer", "SELECT id FROM customers WHERE id = ?", body.customer_id)
                if body.due_date < date.today():
                    raise HTTPException(422, "The due date is in the past.")
                job_id = conn.execute(
                    "INSERT INTO jobs (customer_id, item, problem, status, due_date) VALUES (?,?,?,'booked',?)",
                    (body.customer_id, body.item, body.problem, body.due_date.isoformat())).lastrowid
                return job_detail(conn, job_id)
            return idempotent(conn, caller, idempotency_key, {"job": body.model_dump(mode="json")}, create)

    @app.patch("/jobs/{job_id}/status")
    def change_status(job_id: int, body: StatusChange, caller: str = Depends(need("jobs:write"))):
        with connect(db_path) as conn:
            current = one(conn, "job", "SELECT status FROM jobs WHERE id = ?", job_id)["status"]
            if body.status == current:  # a retry, so change nothing and add no second note
                return {**job_detail(conn, job_id), "changed": False}
            if body.status not in TRANSITIONS[current]:
                allowed = ", ".join(sorted(TRANSITIONS[current])) or "nothing"
                raise HTTPException(409, f"A job that is {current} can only move to: {allowed}.")
            conn.execute("UPDATE jobs SET status = ? WHERE id = ?", (body.status, job_id))
            if body.note:
                conn.execute("INSERT INTO job_notes (job_id, author, body) VALUES (?,?,?)",
                             (job_id, caller, body.note))
            return {**job_detail(conn, job_id), "changed": True}

    @app.get("/invoices", dependencies=[Depends(need("invoices:read"))])
    def list_invoices(status: Literal["draft", "unpaid", "paid"] = "unpaid"):
        stored = "sent" if status == "unpaid" else status
        with connect(db_path) as conn:
            return {"invoices": rows(conn, "SELECT i.id, i.job_id, i.total_cents, i.issued_on, "
                    "c.name AS customer_name FROM invoices i JOIN jobs j ON j.id = i.job_id "
                    "JOIN customers c ON c.id = j.customer_id WHERE i.status = ? ORDER BY i.id LIMIT 50", stored)}

    @app.get("/invoices/{invoice_id}", dependencies=[Depends(need("invoices:read"))])
    def get_invoice(invoice_id: int):
        with connect(db_path) as conn:
            return invoice_detail(conn, invoice_id)

    @app.post("/invoices", status_code=201)
    def draft_invoice(body: NewInvoice, caller: str = Depends(need("invoices:draft")),
                      idempotency_key: str = Header(min_length=8, max_length=100)):
        with connect(db_path) as conn:
            def create():
                job = one(conn, "job", "SELECT status FROM jobs WHERE id = ?", body.job_id)
                if job["status"] == "cancelled":
                    raise HTTPException(409, "That job was cancelled.")
                existing = conn.execute("SELECT id FROM invoices WHERE job_id = ? AND status != 'void'",
                                        (body.job_id,)).fetchone()
                if existing:
                    raise HTTPException(409, f"Job {body.job_id} already has invoice {existing['id']}.")
                priced = []
                for line in body.lines:  # prices come from the price list, never from the caller
                    price = conn.execute("SELECT * FROM price_list WHERE code = ?", (line.code,)).fetchone()
                    if price is None:
                        raise HTTPException(422, f"Unknown price code {line.code!r}.")
                    priced.append((price["code"], price["description"], line.quantity, price["unit_cents"]))
                total = sum(quantity * unit for _, _, quantity, unit in priced)
                invoice_id = conn.execute("INSERT INTO invoices (job_id, status, total_cents) VALUES (?, 'draft', ?)",
                                          (body.job_id, total)).lastrowid
                conn.executemany("INSERT INTO invoice_lines (invoice_id, code, description, quantity, unit_cents) "
                                 "VALUES (?,?,?,?,?)", [(invoice_id, *p) for p in priced])
                return invoice_detail(conn, invoice_id)
            return idempotent(conn, caller, idempotency_key, {"invoice": body.model_dump(mode="json")}, create)

    @app.post("/invoices/{invoice_id}/send-requests", dependencies=[Depends(need("invoices:request_send"))])
    def request_send(invoice_id: int):
        with connect(db_path) as conn:
            if invoice_detail(conn, invoice_id)["status"] != "draft":
                raise HTTPException(409, "Only a draft invoice can be sent.")
            conn.execute("INSERT OR IGNORE INTO send_requests (invoice_id) VALUES (?)", (invoice_id,))
            return one(conn, "request", "SELECT id, invoice_id, status FROM send_requests "
                       "WHERE invoice_id = ? AND status = 'pending'", invoice_id)

    @app.get("/send-requests", dependencies=[Depends(need("invoices:approve"))])
    def pending_requests():
        with connect(db_path) as conn:
            pending = rows(conn, "SELECT id, invoice_id, requested_at FROM send_requests "
                           "WHERE status = 'pending' ORDER BY id")
            for request in pending:
                request["invoice"] = invoice_detail(conn, request["invoice_id"])
        return {"requests": pending}

    @app.post("/send-requests/{request_id}/{decision}", dependencies=[Depends(need("invoices:approve"))])
    def decide(request_id: int, decision: Literal["approve", "reject"]):
        with connect(db_path) as conn:
            request = one(conn, "request", "SELECT * FROM send_requests WHERE id = ?", request_id)
            if request["status"] != "pending":
                raise HTTPException(409, f"That request was already {request['status']}.")
            outcome = "approved" if decision == "approve" else "rejected"
            conn.execute("UPDATE send_requests SET status = ?, decided_at = CURRENT_TIMESTAMP WHERE id = ?",
                         (outcome, request_id))
            if decision == "approve":  # a real system would email the customer here
                conn.execute("UPDATE invoices SET status = 'sent', issued_on = ? WHERE id = ?",
                             (date.today().isoformat(), request["invoice_id"]))
        return {"id": request_id, "status": outcome}

    @app.post("/invoices/{invoice_id}/payment", dependencies=[Depends(need("invoices:pay"))])
    def record_payment(invoice_id: int):
        with connect(db_path) as conn:
            if invoice_detail(conn, invoice_id)["status"] != "sent":
                raise HTTPException(409, "Only a sent invoice can be paid.")
            conn.execute("UPDATE invoices SET status = 'paid', paid_on = ? WHERE id = ?",
                         (date.today().isoformat(), invoice_id))
            return invoice_detail(conn, invoice_id)

    @app.get("/price-list", dependencies=[Depends(need("catalogue:read"))])
    def price_list():
        with connect(db_path) as conn:
            return {"items": rows(conn, "SELECT * FROM price_list ORDER BY code")}

    @app.get("/service-policy", dependencies=[Depends(need("catalogue:read"))])
    def service_policy():
        return {"markdown": SERVICE_POLICY}

    return app


def app_from_env() -> FastAPI:
    """Entry point: uvicorn --factory business_api.app:app_from_env"""
    load_dotenv()
    root = Path(__file__).resolve().parent.parent
    return create_app(Path(os.getenv("SERVICE_DESK_DB", root / "data" / "servicedesk.db")),
                      os.getenv("AGENT_API_KEY", ""), os.getenv("STAFF_API_KEY", ""))
