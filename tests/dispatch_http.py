"""Integration checks for a local Compose stack with the evaluation hook enabled."""
import json
import random
import subprocess
import time
import unittest
from urllib.request import Request, urlopen
from uuid import UUID, uuid4

from phase2_http import request
from phase3_http import payment_body, race, webhook


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.point = {"lat":random.uniform(-45,45),"lng":random.uniform(-150,150)}
        code, actors = request("/api/eval/actors",{"riders":3,"restaurants":1,"customers":2,
                                                "rider_capacity":2,"near":self.point})
        self.assertEqual(code,200)
        self.riders = actors["riders"]
        self.shop = actors["restaurants"][0]
        self.customer, self.other = actors["customers"]

    def ping(self,rider,offset=0):
        return request(f"/api/riders/{rider['id']}/location",
                       dict(self.point,lng=self.point["lng"]+offset),rider["token"])

    def ready(self):
        code, order = request("/api/orders",{"restaurant_id":self.shop["id"],"total":24900,
                             "delivery_location":dict(self.point,lng=self.point["lng"]+.02)},
                             self.customer["token"],str(uuid4()))
        self.assertEqual(code,201)
        oid = order["id"]
        self.assertEqual(webhook(payment_body(oid))[0],200)
        for status in ("ACCEPTED","READY"):
            self.assertEqual(request(f"/api/orders/{oid}/status",{"status":status},self.shop["token"])[0],200)
        return oid

    def offer(self,rider,order,timeout=6):
        end = time.monotonic()+timeout
        while time.monotonic()<end:
            code, result = request(f"/api/riders/{rider['id']}/offers",token=rider["token"])
            self.assertEqual(code,200)
            for offer in result["offers"]:
                if offer["order_id"]==order:
                    return offer["offer_id"]
            time.sleep(.12)
        self.fail("Offer did not arrive")

    def accept(self,rider,offer):
        return request(f"/api/riders/{rider['id']}/offers/{offer}/accept",{},rider["token"])

    def sql(self,stmt):
        return subprocess.check_output(["docker","compose","exec","-T","db","psql","-At",
                                        "-v","ON_ERROR_STOP=1","-U","tomato","-c",stmt],text=True).strip()

    def test_capacity_and_concurrent_accept(self):
        rider = self.riders[0]
        self.assertEqual(self.ping(rider)[0],200)
        orders = [self.ready(),self.ready()]
        offers = [self.offer(rider,o) for o in orders]
        # Recreate the hard case: capacity changed after both offers were sent.
        self.sql(f"UPDATE actors SET capacity=1 WHERE id='{UUID(rider['id'])}'")
        calls = [lambda offer=o:self.accept(rider,offer) for o in offers]*4
        self.assertCountEqual(race(*calls),[200]+[409]*7)
        self.assertEqual(self.sql(f"SELECT count(*) FROM orders WHERE rider_id='{UUID(rider['id'])}'"),"1")

    def test_expiry_and_distance(self):
        nearest,second,offline = self.riders
        for rider,offset in [(nearest,.001),(second,.005),(offline,0)]:
            self.assertEqual(self.ping(rider,offset)[0],200)
        self.sql(f"UPDATE rider_locations SET seen_at=now()-interval '61 seconds' WHERE rider_id='{UUID(offline['id'])}'")
        oid = self.ready()
        first = self.offer(nearest,oid)
        next_offer = self.offer(second,oid,timeout=36)
        self.assertEqual(race(lambda:self.accept(nearest,first), lambda:self.accept(second,next_offer)), [409,200])

    def test_late_accept_before_worker_and_radius(self):
        rider=self.riders[0]
        self.assertEqual(self.ping(rider,.2)[0],200)
        oid=self.ready()
        time.sleep(1.2)
        self.assertEqual(request(f"/api/riders/{rider['id']}/offers",token=rider["token"])[1]["offers"],[])
        self.assertEqual(self.ping(rider)[0],200)
        offer=self.offer(rider,oid)
        # Due timer is delayed while the offer is already past its absolute deadline.
        self.sql(f"""BEGIN; UPDATE orders SET dispatch_at=now()+interval '10 seconds' WHERE id='{UUID(oid)}';
                 UPDATE offers SET expires_at=now()-interval '1 second' WHERE id='{UUID(offer)}'; COMMIT""")
        self.assertEqual(self.accept(rider,offer)[0],409)

    def test_tracking_and_support(self):
        rider = self.riders[0]
        oid = self.ready()
        url = f"/api/orders/{oid}/track"
        self.assertEqual(request(url,token=self.other["token"])[0],404)
        def ask(who,question):
            return request("/api/support/ask",{"order_id":oid,"question":question},who["token"])
        self.assertEqual(ask(self.other,"where is my order?")[0],404)
        self.assertEqual(ask(self.customer,"why is it late?")[1]["delay_reason"],"awaiting_rider")
        self.assertEqual(self.ping(rider)[0],200)
        self.assertEqual(self.ping(rider)[0],429)
        self.assertEqual(self.accept(rider,self.offer(rider,oid))[0],200)
        req = Request("http://127.0.0.1:8000"+url, headers={"Authorization":"Bearer "+self.customer["token"]})
        with urlopen(req,timeout=8) as stream:
            def snapshot():
                for line in stream:
                    if line.startswith(b"data:"):
                        return json.loads(line[5:])
                self.fail("Tracking stream ended early")
            initial=snapshot()
            self.assertEqual(initial["status"],"READY")
            self.assertIsNotNone(initial["eta_seconds"])
            request(f"/api/orders/{oid}/status",{"status":"PICKED_UP"},rider["token"])
            pickup=snapshot()
            time.sleep(1.05)
            self.assertEqual(self.ping(rider,.01)[0],200)
            moving=snapshot()
            self.assertLess(moving["eta_seconds"],pickup["eta_seconds"])
            request(f"/api/orders/{oid}/status",{"status":"DELIVERED"},rider["token"])
            self.assertEqual(snapshot()["status"],"DELIVERED")
        self.assertIn("DELIVERED",ask(self.customer,"where is my order?")[1]["answer"])


if __name__=="__main__":
    unittest.main(verbosity=2)
