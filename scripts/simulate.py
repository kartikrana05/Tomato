"""Drive the public HTTP contract with moving riders, payments, offers and deliveries."""
import argparse
import hmac
import http.client
import json
import math
import os
import random
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event, local
from urllib.parse import urlsplit
from uuid import uuid4


class Client:
    def __init__(self, base):
        self.target = urlsplit(base)
        self.connections = local()

    def call(self, path, body=None, actor=None, headers=None):
        headers = {"Content-Type":"application/json", **(headers or {})}
        if actor:
            headers["Authorization"] = "Bearer " + actor["token"]
        data = json.dumps(body).encode() if body is not None else None
        for attempt in range(2):
            connection = getattr(self.connections, "http", None)
            if connection is None:
                transport = http.client.HTTPSConnection if self.target.scheme=="https" else http.client.HTTPConnection
                connection = transport(self.target.hostname, self.target.port, timeout=15)
                self.connections.http = connection
            try:
                connection.request("POST" if data is not None else "GET",
                                   self.target.path.rstrip("/")+path, body=data, headers=headers)
                result = connection.getresponse()
                content = result.read()
            except (http.client.RemoteDisconnected, ConnectionResetError, BrokenPipeError):
                connection.close()
                self.connections.http = None
                if attempt or data is not None:
                    raise
                continue
            if result.status >= 400:
                raise RuntimeError(f"{path} HTTP {result.status} {content.decode()}")
            return json.loads(content)

    def close_connection(self):
        connection = getattr(self.connections, "http", None)
        if connection:
            connection.close()
            self.connections.http = None

    def pay(self, order):
        body = {"id":str(uuid4()),"type":"payment.succeeded","data":{"order_id":order["id"],"amount":order["total"]}}
        stamp = str(int(time.time()))
        key = os.getenv("PAYMENT_WEBHOOK_SECRET","whsec_aiopen_r2_test").encode()
        sig = hmac.digest(key,stamp.encode()+b"."+json.dumps(body).encode(),"sha256").hex()
        self.call("/api/payments/webhook",body,headers={"X-Signature":f"t={stamp},v1={sig}"})


def simulate(base, orders, riders, deadline, rate):
    client = Client(base)
    start = time.monotonic()
    # Isolate simultaneous simulator runs geographically.
    center = {"lat":random.uniform(-50,50),"lng":random.uniform(-150,150)}
    actors = client.call("/api/eval/actors",{"riders":riders,"restaurants":1,"customers":1,
                                            "near":center,"rider_capacity":2})
    customer, restaurant = actors["customers"][0], actors["restaurants"][0]
    fleet = list(enumerate(actors["riders"]))
    stop = Event()

    def ping(item):
        i, rider = item
        angle = i + (time.monotonic()-start)/60
        client.call(f"/api/riders/{rider['id']}/location",
                    {"lat":center["lat"]+0.002*math.cos(angle),"lng":center["lng"]+0.002*math.sin(angle)},rider)
        client.close_connection()

    def moving():
        with ThreadPoolExecutor(10) as writers:
            while not stop.wait(5):
                list(writers.map(ping,fleet))

    def prepare(index):
        time.sleep(max(0, start + index/rate - time.monotonic()))
        order = client.call("/api/orders",{"restaurant_id":restaurant["id"],"total":24900},
                            customer,{"Idempotency-Key":str(uuid4())})
        client.pay(order)
        for status in ("ACCEPTED","READY"):
            client.call(f"/api/orders/{order['id']}/status",{"status":status},restaurant)
        return order["id"]

    def deliver(item):
        _, rider = item
        path = f"/api/riders/{rider['id']}/offers"
        completed = []
        for offer in client.call(path,actor=rider)["offers"]:
            oid = offer["order_id"]
            if oid not in expected:
                continue
            client.call(f"{path}/{offer['offer_id']}/accept",{},rider)
            for status in ("PICKED_UP","DELIVERED"):
                client.call(f"/api/orders/{oid}/status",{"status":status},rider)
            completed.append(oid)
        return completed

    with ThreadPoolExecutor(16) as pool, ThreadPoolExecutor(1) as background:
        list(pool.map(ping,fleet))
        pings = background.submit(moving)
        try:
            expected = set()
            completed = []
            with ThreadPoolExecutor(12) as kitchen:
                pending = [kitchen.submit(prepare,i) for i in range(orders)]
                while len(completed)<orders and time.monotonic()-start < deadline:
                    finished = [future for future in pending if future.done()]
                    expected.update(future.result() for future in finished)
                    pending = [future for future in pending if future not in finished]
                    for batch in pool.map(deliver,fleet):
                        completed.extend(batch)
                    time.sleep(.25)
            elapsed = time.monotonic()-start
            assert len(completed)==len(set(completed))==orders and set(completed)==expected, (
                f"{len(completed)} of {orders} delivered")
            assert elapsed<=deadline, f"Deadline exceeded: {elapsed:.1f}s"
            print(f"{riders} moving riders, {orders} distinct orders delivered, {elapsed:.1f}s")
        finally:
            stop.set()
            pings.result()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--base",default="http://127.0.0.1:8000")
    p.add_argument("--orders",type=int,default=200)
    p.add_argument("--riders",type=int,default=100)
    p.add_argument("--deadline",type=int,default=120)
    p.add_argument("--rate",type=int,default=8,help="New orders per second")
    args = p.parse_args()
    simulate(args.base,args.orders,args.riders,args.deadline,args.rate)
