"""For staff: review and decide invoice send requests. Uses the staff key, which the assistant never sees.

    python -m business_api.approve
"""

import os
import sys

import httpx
from dotenv import load_dotenv


def main() -> None:
    load_dotenv()
    with httpx.Client(base_url=os.getenv("BUSINESS_API_URL", "http://127.0.0.1:8200"), timeout=10,
                      headers={"Authorization": f"Bearer {os.getenv('STAFF_API_KEY', '')}"}) as api:
        response = api.get("/send-requests")
        if response.is_error:
            sys.exit(f"The API answered {response.status_code}: {response.text}")
        pending = response.json()["requests"]
        if not pending:
            print("Nothing is waiting for approval.")
        for request in pending:
            invoice = request["invoice"]
            print(f"\nInvoice {invoice['id']} for {invoice['customer_name']} (job {invoice['job_id']})")
            for line in invoice["lines"]:
                print(f"  {line['quantity']} x {line['description']:<32} {line['unit_cents'] / 100:>8.2f}")
            print(f"  {'Total':<36} {invoice['total_cents'] / 100:>8.2f}")
            answer = input("Send it? [y]es / [n]o, reject / Enter to skip: ").strip().lower()
            if answer in ("y", "n"):
                result = api.post(f"/send-requests/{request['id']}/{'approve' if answer == 'y' else 'reject'}")
                print(result.json().get("status") or result.json().get("detail"))


if __name__ == "__main__":
    main()
