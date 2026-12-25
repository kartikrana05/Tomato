"""Local HTTP integration tests. Optional admin and assignment fixture uses local Compose."""
import hmac
import json
import os
import subprocess
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import UUID, uuid4

from phase2_http import request


def payment_body(order, event_id=None, amount=24900):
    return json.dumps({"id": event_id or str(uuid4()), "type": "payment.succeeded",
                       "data": {"order_id": order, "amount": amount}}, indent=2).encode()


def webhook(body, timestamp=None, signed_body=None, secret=None):
    timestamp = str(int(time.time()) if timestamp is None else timestamp)
    if secret is None:
        secret = os.getenv("PAYMENT_WEBHOOK_SECRET", "whsec_aiopen_r2_test")
    message = timestamp.encode() + b"." + (body if signed_body is None else signed_body)
    digest = hmac.new(secret.encode(), message, "sha256").hexdigest()
    req = Request("http://127.0.0.1:8000/api/payments/webhook", data=body, headers={
        "Content-Type": "application/json", "X-Signature": f"t={timestamp},v1={digest}"})
    try:
        response = urlopen(req, timeout=15)
    except HTTPError as exc:
        response = exc
    with response:
        return response.status, json.load(response)


def race(*calls):
    barrier = Barrier(len(calls))

    def run(call):
        barrier.wait(timeout=10)
        return call()[0]

    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return list(pool.map(run, calls))


class PaymentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        status, group = request("/api/eval/actors", {
            "riders": 2, "restaurants": 2, "customers": 1, "rider_capacity": 2,
            "near": {"lat": 28.6, "lng": 77.2},
        })
        assert status == 200
        cls.customer = group["customers"][0]["token"]
        cls.restaurant, cls.other = group["restaurants"]
        cls.rider, cls.other_rider = group["riders"]

    def order(self):
        status, row = request("/api/orders", {"restaurant_id": self.restaurant["id"], "total": 24900},
                              self.customer, str(uuid4()))
        self.assertEqual(status, 201)
        return row["id"]

    def change(self, order, status, token=None):
        return request(f"/api/orders/{order}/status", {"status": status}, token or self.restaurant["token"])

    def test_signatures_and_amount(self):
        order = self.order()
        body = payment_body(order)
        for options in ({"secret": "wrong"}, {"timestamp": int(time.time()) - 310},
                        {"timestamp": int(time.time()) + 310}, {"signed_body": body + b" "}):
            self.assertEqual(webhook(body, **options)[0], 401)
        self.assertEqual(webhook(payment_body(order, amount=1))[0], 409)
        self.assertEqual(webhook(payment_body(str(uuid4())))[0], 404)
        self.assertEqual(webhook(body.replace(b"payment.succeeded", b"other"))[0], 422)
        self.assertEqual(self.change(order, "ACCEPTED")[0], 409)
        self.assertEqual(webhook(body)[0], 200)
        self.assertEqual(request("/api/orders/"+order, token=self.customer)[1]["status"], "PLACED")

    def test_replayed_payments(self):
        order = self.order()
        event = str(uuid4())
        body = payment_body(order, event)
        self.assertCountEqual(race(*([lambda: webhook(body)] * 8)), [200] + [409] * 7)
        self.assertEqual(webhook(payment_body(order))[0], 409)
        second = self.order()
        self.assertEqual(webhook(payment_body(second, event))[0], 409)
        self.assertEqual(self.change(second, "ACCEPTED")[0], 409)
        self.assertEqual(self.change(order, "ACCEPTED")[0], 200)
        self.assertEqual(self.change(order, "READY")[0], 200)
        self.assertEqual(webhook(body)[0], 409)
        self.assertEqual(request("/api/orders/"+order, token=self.customer)[1]["status"], "READY")

    def test_acceptance_race(self):
        order = self.order()
        paid, accepted = race(lambda: webhook(payment_body(order)), lambda: self.change(order, "ACCEPTED"))
        self.assertEqual(paid, 200)
        if accepted == 409:
            self.assertEqual(self.change(order, "ACCEPTED")[0], 200)
        else:
            self.assertEqual(accepted, 200)
        self.assertEqual(self.change(order, "ACCEPTED")[0], 409)

    def test_status_permissions_and_cancellation(self):
        order = self.order()
        self.assertEqual(self.change(order, "ACCEPTED", self.other["token"])[0], 404)
        self.assertEqual(self.change(order, "ACCEPTED", self.customer)[0], 403)
        self.assertEqual(self.change(order, "READY")[0], 409)
        self.assertEqual(self.change(order, "CANCELLED", self.customer)[0], 200)
        self.assertEqual(webhook(payment_body(order))[0], 200)
        self.assertEqual(self.change(order, "ACCEPTED")[0], 409)
        order = self.order()
        self.assertEqual(webhook(payment_body(order))[0], 200)
        self.assertCountEqual(race(lambda: self.change(order, "ACCEPTED"),
                                   lambda: self.change(order, "ACCEPTED")), [200, 409])
        self.assertEqual(self.change(order, "CANCELLED", self.customer)[0], 409)
        self.assertEqual(self.change(order, "READY")[0], 200)
        self.assertEqual(self.change(order, "PICKED_UP", self.rider["token"])[0], 404)
        self.assertEqual(self.change(order, "CANCELLED")[0], 200)

    @unittest.skipUnless(os.getenv("TEST_COMPOSE_FIXTURES") == "1", "requires local Compose fixture")
    def test_assigned_delivery(self):
        # Isolate state-machine behavior by seeding only this test order's assignment.
        order = self.order()
        sql = f"UPDATE orders SET rider_id='{UUID(self.rider['id'])}' WHERE id='{UUID(order)}'"
        self.assertEqual(webhook(payment_body(order))[0], 200)
        self.assertEqual(self.change(order, "ACCEPTED")[0], 200)
        self.assertEqual(self.change(order, "READY")[0], 200)
        admin = subprocess.check_output(["docker","compose","exec","-T","api","python","-m","app.admin"],
                                        text=True).strip()
        self.assertEqual(self.change(order, "PICKED_UP", admin)[0], 409)
        subprocess.run(["docker","compose","exec","-T","db","psql","-U","tomato","-d","tomato",
                        "-v","ON_ERROR_STOP=1","-c",sql], check=True, stdout=subprocess.DEVNULL)
        rider = self.rider["token"]
        self.assertEqual(self.change(order, "PICKED_UP", self.other_rider["token"])[0], 404)
        self.assertEqual(self.change(order, "DELIVERED", rider)[0], 409)
        self.assertEqual(self.change(order, "PICKED_UP", rider)[0], 200)
        self.assertEqual(self.change(order, "CANCELLED")[0], 409)
        self.assertEqual(self.change(order, "DELIVERED", rider)[0], 200)
        self.assertEqual(self.change(order, "READY")[0], 409)


if __name__ == "__main__":
    unittest.main(verbosity=2)
