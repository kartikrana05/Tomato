"""Exercise real-time rollover on the public contract. No requests during the timeout."""
import argparse
import random
import time
from uuid import uuid4

from simulate import Client


def check(base):
    client = Client(base)
    point = {"lat": random.uniform(-40, 40), "lng": random.uniform(-130, 130)}
    actors = client.call("/api/eval/actors", {
        "near": point, "customers": 1, "restaurants": 1, "riders": 2, "rider_capacity": 1,
    })
    customer, shop = actors["customers"][0], actors["restaurants"][0]
    first, second = actors["riders"]
    order = client.call("/api/orders", {"restaurant_id": shop["id"], "total": 24900}, customer,
                        {"Idempotency-Key": str(uuid4())})
    oid = order["id"]
    status_path = f"/api/orders/{oid}/status"
    client.pay(order)
    client.call(status_path, {"status": "ACCEPTED"}, shop)
    for rider, offset in [(first, .001), (second, .005)]:
        client.call(f"/api/riders/{rider['id']}/location", dict(point, lng=point["lng"]+offset), rider)
    client.call(status_path, {"status": "READY"}, shop)

    def offers(rider):
        return [o for o in client.call(f"/api/riders/{rider['id']}/offers", actor=rider)["offers"]
                if o["order_id"] == oid]

    def accept(rider, offer):
        return client.call(f"/api/riders/{rider['id']}/offers/{offer['offer_id']}/accept", {}, rider)

    deadline = time.monotonic() + 8
    while not (original := offers(first)):
        if time.monotonic() > deadline:
            raise AssertionError("Nearest rider did not receive the first offer")
        time.sleep(.25)
    assert not offers(second), "Second rider received a simultaneous offer"
    print(f"Order {oid}: nearest rider received {original[0]['offer_id']}. Waiting 33s.", flush=True)
    time.sleep(33)
    replacement = offers(second)
    assert len(replacement) == 1 and not offers(first), "Expected one replacement and no old offer"
    try:
        accept(first, original[0])
    except RuntimeError as exc:
        if "HTTP 409" not in str(exc):
            raise
    else:
        raise AssertionError("Expired acceptance succeeded")
    assigned = accept(second, replacement[0])
    assert assigned["rider_id"] == second["id"]
    for status in ("PICKED_UP", "DELIVERED"):
        client.call(status_path, {"status": status}, second)
    assert client.call(f"/api/orders/{oid}", actor=customer)["status"] == "DELIVERED"
    print(f"Replacement {replacement[0]['offer_id']}: late accept 409, second rider assigned, DELIVERED.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:8000")
    check(parser.parse_args().base)
