from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import text

from app.auth import Actor, CurrentActor
from app.db import engine
from app.routes.actors import Point

router = APIRouter(prefix="/api/riders", tags=["Riders"])


def require_rider(actor: Actor, rider_id: UUID):
    if actor.role != "rider" or actor.id != rider_id:
        raise HTTPException(403, "Rider token must match this rider")


@router.post("/{id}/location")
def ping(id: UUID, body: Point, actor: CurrentActor):
    require_rider(actor, id)
    with engine.begin() as db:
        seen = db.scalar(text("""
            INSERT INTO rider_locations(rider_id,position) VALUES (:id, ST_SetSRID(ST_MakePoint(:lng,:lat),4326))
            ON CONFLICT (rider_id) DO UPDATE SET position=excluded.position, seen_at=clock_timestamp()
            WHERE rider_locations.seen_at <= clock_timestamp()-interval '1 second'
            RETURNING seen_at
        """), {"id": id, **body.model_dump()})
        if not seen:
            raise HTTPException(429, "Send at most one ping per second", headers={"Retry-After":"1"})
    return {"seen_at":seen}


class Offer(BaseModel):
    offer_id: UUID
    order_id: UUID


@router.get("/{id}/offers")
def list_offers(id: UUID, actor: CurrentActor) -> dict[str,list[Offer]]:
    require_rider(actor, id)
    with engine.connect() as db:
        rows = db.execute(text("""
            SELECT id AS offer_id, order_id FROM offers WHERE rider_id=:id
            AND state='open' AND expires_at > clock_timestamp() ORDER BY expires_at
        """), {"id":id}).mappings()
        return {"offers":[Offer.model_validate(row) for row in rows]}


@router.post("/{id}/offers/{offerId}/accept")
def accept(id: UUID, offerId: UUID, actor: CurrentActor):
    require_rider(actor, id)
    with engine.begin() as db:
        p = {"rider":id,"offer":offerId}
        order = db.execute(text("""
            SELECT o.id,o.status,o.rider_id FROM orders o JOIN offers f ON f.order_id=o.id
            WHERE f.id=:offer AND f.rider_id=:rider FOR UPDATE OF o
        """), p).mappings().first()
        if not order:
            raise HTTPException(404,"Offer not found")
        capacity = db.scalar(text("SELECT capacity FROM actors WHERE id=:rider FOR UPDATE"),p)
        if order["status"] != "READY" or order["rider_id"]:
            raise HTTPException(409,"Order no longer available")
        load = db.scalar(text("""
            SELECT count(*) FROM orders WHERE rider_id=:rider AND status IN ('READY','PICKED_UP')
        """),p)
        if load >= capacity:
            raise HTTPException(409,"Rider at capacity")
        accepted = db.scalar(text("""
            UPDATE offers SET state='accepted' WHERE id=:offer AND state='open'
                AND expires_at > clock_timestamp() AND EXISTS (
                    SELECT 1 FROM rider_locations WHERE rider_id=:rider
                    AND seen_at > clock_timestamp()-interval '60 seconds'
                ) RETURNING order_id
        """),p)
        if not accepted:
            raise HTTPException(409,"Offer expired, closed, or rider offline")
        db.execute(text("UPDATE orders SET rider_id=:rider, dispatch_at=NULL WHERE id=:id"),dict(p,id=accepted))
        return {"order_id":accepted,"rider_id":id}
