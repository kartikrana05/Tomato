"""Send a payment.succeeded event to the local Tomato API."""
import argparse
import hmac
import json
import os
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4


def send_payment(order_id, amount, event_id):
    body = json.dumps({
        "id": event_id, "type": "payment.succeeded",
        "data": {"order_id": order_id, "amount": amount},
    }).encode()
    timestamp = str(int(time.time()))
    key = os.getenv("PAYMENT_WEBHOOK_SECRET", "whsec_aiopen_r2_test").encode()
    signature = hmac.new(key, timestamp.encode() + b"." + body, "sha256").hexdigest()
    request = Request("http://127.0.0.1:8000/api/payments/webhook", data=body, headers={
        "Content-Type": "application/json", "X-Signature": f"t={timestamp},v1={signature}",
    })
    try:
        response = urlopen(request, timeout=10)
    except HTTPError as exc:
        response = exc
    with response:
        print(f"HTTP {response.status}", response.read().decode())
        return response.status


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("order_id")
    parser.add_argument("amount", type=int, help="Full order total in paise")
    parser.add_argument("--event-id", default=str(uuid4()), help="Reuse an ID to test replay handling")
    args = parser.parse_args()
    raise SystemExit(0 if send_payment(args.order_id, args.amount, args.event_id) == 200 else 1)
