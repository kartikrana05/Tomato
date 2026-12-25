import asyncio
import json
import math
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool
from sqlalchemy import text

from app.auth import Actor, CurrentActor
from app.db import engine

router = APIRouter(tags=["Tracking"])


def get_order_tracking(order_id: UUID, actor: Actor):
    with engine.connect() as db:
        row = db.execute(text("""
            SELECT o.id, o.status, o.rider_id, o.paid_at IS NOT NULL AS paid,
                o.status_at, l.seen_at, ST_X(l.position::geometry) AS lng,
                ST_Y(l.position::geometry) AS lat,
                l.seen_at > now()-interval '60 seconds' AS online,
                ST_Distance(l.position, r.seed_location) AS to_pickup,
                ST_Distance(r.seed_location, coalesce(o.delivery_point,c.seed_location)) AS route,
                ST_Distance(l.position,coalesce(o.delivery_point,c.seed_location)) AS to_customer,
                (SELECT count(*) FROM offers f WHERE f.order_id=o.id AND f.state!='accepted'
                    AND f.expires_at<=now()) AS expired_offers
            FROM orders o JOIN actors c ON c.id=o.customer_id JOIN actors r ON r.id=o.restaurant_id
            LEFT JOIN rider_locations l ON l.rider_id=o.rider_id
            WHERE o.id=:id AND (:role='admin' OR (:role='customer' AND o.customer_id=:actor))
        """), {"id":order_id, "role":actor.role, "actor":actor.id}).mappings().first()
    if not row:
        raise HTTPException(404,"Order not found")
    active = row["status"] in ("READY","PICKED_UP") and row["rider_id"] is not None
    eta = None
    if active and row["online"] and row["to_customer"] is not None:
        # Average effective speed 5 m/s. Allow one minute for pickup handoff.
        eta = math.ceil(row["to_customer"]/5) if row["status"]=="PICKED_UP" else math.ceil(
            (row["to_pickup"]+row["route"])/5 + 60)
    if row["status"]=="DELIVERED":
        eta = 0
    return {"order_id":str(order_id), "status":row["status"], "paid":row["paid"],
            "status_at":row["status_at"].isoformat(), "rider_id":str(row["rider_id"]) if row["rider_id"] else None,
            "location":{"lat":row["lat"], "lng":row["lng"], "seen_at":row["seen_at"].isoformat(),
                        "online":bool(row["online"])} if active and row["seen_at"] else None,
            "eta_seconds":eta,"expired_offers":row["expired_offers"]}


@router.get("/api/orders/{id}/track", response_class=StreamingResponse,
            responses={200:{"content":{"text/event-stream":{}}}})
async def track(id: UUID, actor: CurrentActor, request: Request):
    initial = await run_in_threadpool(get_order_tracking, id, actor)

    async def events():
        snapshot = initial
        last = None
        ticks = 0
        while not await request.is_disconnected():
            if last != snapshot:
                yield "event: tracking\ndata: " + json.dumps(snapshot) + "\n\n"
                last = snapshot
            elif ticks % 15 == 0:
                yield ": heartbeat\n\n"
            if snapshot["status"] in ("CANCELLED","DELIVERED"):
                return
            await asyncio.sleep(1)
            ticks += 1
            snapshot = await run_in_threadpool(get_order_tracking, id, actor)

    return StreamingResponse(events(),media_type="text/event-stream",
                             headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})
