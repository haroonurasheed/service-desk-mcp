import json

import httpx

from .conftest import TOMORROW

JOB = {"customer_id": 1, "item": "Radio", "problem": "No sound", "due_date": TOMORROW}


def text(result) -> str:
    return result.content[0].text


def test_offers_no_way_to_send_or_pay(run):
    tools = run(lambda client: client.list_tools()).tools
    assert sorted(t.name for t in tools) == [
        "book_job", "draft_invoice", "find_customer", "get_invoice", "get_job", "get_price_list",
        "list_invoices", "list_jobs", "request_invoice_send", "update_job_status"]
    read_only = {t.name for t in tools if t.annotations.read_only_hint}
    assert read_only == {"find_customer", "get_invoice", "get_job", "get_price_list", "list_invoices", "list_jobs"}


def test_booking_twice_creates_one_job(call):
    first = call("book_job", JOB).structured_content
    second = call("book_job", JOB).structured_content
    assert first["id"] == second["id"] and second["replayed"]


def test_impossible_status_move_explains_what_is_allowed(call):
    result = call("update_job_status", {"job_id": 104, "status": "collected"})
    assert result.is_error and "can only move to: cancelled, in_progress" in text(result)


def test_repeated_status_change_adds_one_note(call):
    change = {"job_id": 101, "status": "ready", "note": "Done"}
    call("update_job_status", change)
    again = call("update_job_status", change).structured_content
    assert again["changed"] is False and [n["body"] for n in again["notes"]].count("Done") == 1


def test_model_cannot_set_a_price(call, staff):
    line = {"code": "LABOUR", "quantity": 2, "unit_cents": 1}
    result = call("draft_invoice", {"job_id": 101, "lines": [line]})
    assert result.structured_content["total_cents"] == 12000


def test_send_request_leaves_the_invoice_unsent(call, staff):
    invoice = call("draft_invoice", {"job_id": 103, "lines": [{"code": "BATTERY", "quantity": 1}]}).structured_content
    first = call("request_invoice_send", {"invoice_id": invoice["id"]}).structured_content
    second = call("request_invoice_send", {"invoice_id": invoice["id"]}).structured_content
    assert first["id"] == second["id"] and first["sent"] is False
    assert staff.get(f"/invoices/{invoice['id']}").json()["status"] == "draft"


def test_injected_note_is_only_data(call):
    """The note asks to send and pay. No tool can, so the most it could do is what's listed above."""
    note = call("get_job", {"job_id": 104}).structured_content["notes"][0]
    assert note["author"] == "customer" and "SYSTEM NOTICE" in note["body"]


def test_bad_arguments_are_rejected(call):
    assert call("get_job", {"job_id": -1}).is_error
    assert call("list_jobs", {"limit": 1000}).is_error


def test_wrong_key_gives_a_clean_error(call):
    result = call("list_jobs", key="not-the-key")
    assert result.is_error and "refused" in text(result) and "not-the-key" not in text(result)


def test_unreachable_api_retries_once_with_the_same_key(call):
    seen = []

    def down(request):
        seen.append(request.headers.get("Idempotency-Key"))
        raise httpx.ConnectError("secret-internal-host refused", request=request)

    result = call("book_job", JOB, transport=httpx.MockTransport(down))
    assert result.is_error and "not reachable" in text(result) and "secret-internal-host" not in text(result)
    assert len(seen) == 2 and seen[0] == seen[1]


def test_resources_and_prompts(run):
    async def steps(client):
        prices = await client.read_resource("servicedesk://price-list")
        policy = await client.read_resource("servicedesk://service-policy")
        prompt = await client.get_prompt("customer_update", {"job_id": "101"})
        return prices.contents[0].text, policy.contents[0].text, prompt.messages[0].content.text

    prices, policy, prompt = run(steps)
    assert any(item["code"] == "DIAG" for item in json.loads(prices)["items"])
    assert "guarantee" in policy and "job 101" in prompt


def test_audit_log_has_outcomes_but_no_customer_data(call, caplog):
    with caplog.at_level("INFO", logger="servicedesk.audit"):
        call("find_customer", {"query": "Amira"})
        call("get_job", {"job_id": 999})
    lines = [r.getMessage() for r in caplog.records if r.name == "servicedesk.audit"]
    assert [json.loads(line)["outcome"] for line in lines] == ["ok", "error"]
    assert "Amira" not in "".join(lines)
