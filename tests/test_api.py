from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from business_api.app import create_app

from .conftest import TOMORROW


def test_requires_a_known_key(app):
    client = TestClient(app)
    assert client.get("/jobs").status_code == 401
    assert client.get("/jobs", headers={"Authorization": "Bearer nope"}).status_code == 401


@pytest.mark.parametrize("path", ["/send-requests/1/approve", "/invoices/5001/payment"])
def test_agent_key_cannot_approve_or_record_payment(agent, path):
    assert agent.post(path).status_code == 403


def test_keys_must_differ(tmp_path):
    with pytest.raises(RuntimeError):
        create_app(tmp_path / "x.db", "same-key-same-key", "same-key-same-key")


def test_idempotency_key_replays_and_rejects_reuse(agent):
    body = {"customer_id": 1, "item": "Radio", "problem": "No sound", "due_date": TOMORROW}
    headers = {"Idempotency-Key": "key-12345678"}
    first = agent.post("/jobs", json=body, headers=headers).json()
    again = agent.post("/jobs", json=body, headers=headers).json()
    assert (first["id"], again["replayed"]) == (again["id"], True)
    assert agent.post("/jobs", json={**body, "item": "TV"}, headers=headers).status_code == 422


def test_failed_request_is_not_remembered(agent):
    past = (date.today() - timedelta(days=1)).isoformat()
    body = {"customer_id": 1, "item": "Radio", "problem": "No sound", "due_date": past}
    headers = {"Idempotency-Key": "key-12345678"}
    assert agent.post("/jobs", json=body, headers=headers).status_code == 422
    assert agent.post("/jobs", json={**body, "due_date": TOMORROW}, headers=headers).status_code == 201


def test_search_treats_wildcards_as_text(agent):
    assert agent.get("/customers", params={"q": "%%"}).json()["customers"] == []


def test_approval_sends_then_payment_closes(agent, staff):
    invoice = agent.post("/invoices", json={"job_id": 103, "lines": [{"code": "BATTERY", "quantity": 1}]},
                         headers={"Idempotency-Key": "key-abcdefgh"}).json()
    request = agent.post(f"/invoices/{invoice['id']}/send-requests").json()
    assert agent.get(f"/invoices/{invoice['id']}").json()["status"] == "draft"
    assert staff.post(f"/send-requests/{request['id']}/approve").json()["status"] == "approved"
    assert staff.post(f"/send-requests/{request['id']}/approve").status_code == 409
    assert staff.post(f"/invoices/{invoice['id']}/payment").json()["status"] == "paid"
