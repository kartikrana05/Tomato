"""Run against the local Compose API with ENABLE_EVAL_ACTORS=true."""
import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4


def request(path, body=None, token=None, key=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if key:
        headers["Idempotency-Key"] = key
    data = json.dumps(body).encode() if body is not None else None
    req = Request("http://127.0.0.1:8000" + path, data=data, headers=headers)
    try:
        response = urlopen(req, timeout=15)
    except HTTPError as exc:
        response = exc
    with response:
        return response.status, json.load(response)


class OrderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        status, group = request("/api/eval/actors", {
            "riders": 1, "restaurants": 2, "customers": 2,
            "near": {"lat": 28.6, "lng": 77.2}, "rider_capacity": 2,
        })
        assert status == 200, (status, group.get("error"))
        cls.owner, cls.other = [c["token"] for c in group["customers"]]
        cls.restaurant, cls.unrelated = group["restaurants"]
        cls.rider = group["riders"][0]
        cls.body = {"restaurant_id": cls.restaurant["id"], "total": 24900}

    def test_concurrent_retries(self):
        barrier = Barrier(12)

        def submit(_):
            barrier.wait(timeout=10)
            return request("/api/orders", self.body, self.owner, "checkout-race")

        with ThreadPoolExecutor(max_workers=12) as pool:
            responses = list(pool.map(submit, range(12)))
        self.assertCountEqual([status for status, _ in responses], [201] + [200] * 11)
        self.assertEqual(len({order["id"] for _, order in responses}), 1)
        status, mismatch = request("/api/orders", dict(self.body, total=25000), self.owner, "checkout-race")
        self.assertEqual((status, mismatch["error"]["code"]), (409, "conflict"))
        status, independent = request("/api/orders", self.body, self.other, "checkout-race")
        self.assertEqual(status, 201)
        self.assertNotEqual(independent["id"], responses[0][1]["id"])

    def test_delivery_coordinates_on_retry(self):
        body = dict(self.body, delivery_location={"lat": 26.123456789012345, "lng": 74.12345678901234})
        key = str(uuid4())
        first, order = request("/api/orders", body, self.owner, key)
        self.assertEqual(first, 201)
        self.assertEqual(request("/api/orders", body, self.owner, key), (200, order))
        changed = dict(body, delivery_location={"lat": 26.125, "lng": 74.125})
        self.assertEqual(request("/api/orders", changed, self.owner, key)[0], 409)

    def test_roles_and_ownership(self):
        status, order = request("/api/orders", self.body, self.owner, "roles")
        self.assertEqual(status, 201)
        self.assertEqual((order["status"], order["total"]), ("PLACED", 24900))
        path = "/api/orders/" + order["id"]
        for token in (self.owner, self.restaurant["token"]):
            self.assertEqual(request(path, token=token), (200, order))
        for token in (self.other, self.unrelated["token"], self.rider["token"]):
            self.assertEqual(request(path, token=token)[0], 404)
        for token in (self.rider["token"], self.restaurant["token"]):
            self.assertEqual(request("/api/orders", self.body, token, "wrong-role")[0], 403)
        self.assertEqual(self.rider["capacity"], 2)

    def test_invalid_requests(self):
        for token in (None, "invalid"):
            status, result = request("/api/orders", self.body, token, "auth")
            self.assertEqual((status, result["error"]["code"]), (401, "unauthorized"))
        for body, key, expected in [
            (self.body, None, 422),
            (dict(self.body, total=-1), "bad-total", 422),
            (dict(self.body, customer_id=str(uuid4())), "spoof", 422),
            (dict(self.body, restaurant_id=str(uuid4())), "unknown", 404),
            (dict(self.body, restaurant_id=self.rider["id"]), "not-restaurant", 404),
        ]:
            status, result = request("/api/orders", body, self.owner, key)
            self.assertEqual(status, expected)
            self.assertEqual(set(result["error"]), {"code", "message"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
