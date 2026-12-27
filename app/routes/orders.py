from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from app.auth import CurrentActor
from app.db import engine
from app.routes.actors import Point

router = APIRouter(prefix="/api/orders", tags=["Orders"])


class NewOrder(BaseModel):
    model_config = ConfigDict(extra="forbid")
    delivery_location: Point | None = None
    restaurant_id: UUID
    total: int = Field(gt=0, le=2147483647, strict=True, description="Total in paise")


class Order(BaseModel):
    rider_id: UUID | None = None
    id: UUID
    status: str
    total: int


@router.post("", status_code=201, responses={200: {"model": Order, "description": "Matching retry"}})
def create_order(
    body: NewOrder, actor: CurrentActor, response: Response,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", pattern=r"^[!-~]{1,128}$")],
) -> Order:
    """Place an order. Reuse a key for retries of the same checkout."""
    if actor.role != "customer":
        raise HTTPException(403, "Customer role required")
    params = {**body.model_dump(), "customer_id": actor.id, "key": idempotency_key}
    with engine.begin() as db:
        destination = body.delivery_location
        params.update(lat=destination.lat if destination else None, lng=destination.lng if destination else None)
        restaurant = db.scalar(text("""
            SELECT id FROM actors WHERE id = :restaurant_id AND role = 'restaurant'
        """), params)
        if restaurant is None:
            raise HTTPException(404, "Restaurant not found")
        row = db.execute(text("""
            INSERT INTO orders (customer_id, restaurant_id, total, idempotency_key, delivery_point)
            VALUES (:customer_id, :restaurant_id, :total, :key, ST_SetSRID(ST_MakePoint(:lng,:lat),4326))
            ON CONFLICT (customer_id, idempotency_key) DO NOTHING
            RETURNING id, status, total
        """), params).mappings().one_or_none()
        if row is None:
            # READ COMMITTED gives this statement a fresh view after a competing insert commits.
            row = db.execute(text("""
                SELECT id, status, total, rider_id, restaurant_id,
                       ST_AsEWKB(delivery_point::geometry) IS NOT DISTINCT FROM
                       ST_AsEWKB(ST_SetSRID(ST_MakePoint(:lng,:lat),4326)::geography::geometry)
                           AS same_destination
                FROM orders
                WHERE customer_id = :customer_id AND idempotency_key = :key
            """), params).mappings().one()
            if (row["restaurant_id"] != body.restaurant_id or row["total"] != body.total
                    or not row["same_destination"]):
                raise HTTPException(409, "Idempotency key already used for a different order")
            response.status_code = 200
        return Order.model_validate(row)


@router.get("/{id}")
def get_order(id: UUID, actor: CurrentActor) -> Order:
    """Look up an order as its customer, its restaurant, or an admin."""
    with engine.connect() as db:
        row = db.execute(text("""
            SELECT id, status, total, rider_id FROM orders WHERE id = :id AND (
                :role = 'admin'
                OR (:role = 'customer' AND customer_id = :actor_id)
                OR (:role = 'restaurant' AND restaurant_id = :actor_id)
                OR (:role = 'rider' AND rider_id = :actor_id)
            )
        """), {"id": id, "role": actor.role, "actor_id": actor.id}).mappings().one_or_none()
    if row is None:
        raise HTTPException(404, "Order not found")
    return Order.model_validate(row)


class StatusChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["PLACED", "ACCEPTED", "READY", "PICKED_UP", "DELIVERED", "CANCELLED"]


# Each key is the requested status. The values are legal starting statuses.
ALLOWED_FROM = {
    "ACCEPTED": {"PLACED"},
    "READY": {"ACCEPTED"},
    "PICKED_UP": {"READY"},
    "DELIVERED": {"PICKED_UP"},
    "CANCELLED": {"PLACED", "ACCEPTED", "READY"},
}


@router.post("/{id}/status")
def change_status(id: UUID, body: StatusChange, actor: CurrentActor) -> Order:
    """Advance one step, or cancel before pickup. Customers can cancel only while PLACED."""
    with engine.begin() as db:
        row = db.execute(text("""
            SELECT status, total, paid_at, rider_id FROM orders WHERE id = :id AND (
                :role = 'admin'
                OR (:role = 'customer' AND customer_id = :actor_id)
                OR (:role = 'restaurant' AND restaurant_id = :actor_id)
                OR (:role = 'rider' AND rider_id = :actor_id)
            ) FOR UPDATE
        """), {"id": id, "role": actor.role, "actor_id": actor.id}).mappings().one_or_none()
        if row is None:
            raise HTTPException(404, "Order not found")

        permitted = {
            "customer": {"CANCELLED"},
            "restaurant": {"ACCEPTED", "READY", "CANCELLED"},
            "rider": {"PICKED_UP", "DELIVERED"},
        }
        target = body.status
        if actor.role != "admin" and target not in permitted[actor.role]:
            raise HTTPException(403, "Role cannot make this status change")
        if row["status"] not in ALLOWED_FROM.get(target, set()):
            raise HTTPException(409, "Illegal order status transition")
        if actor.role == "customer" and row["status"] != "PLACED":
            raise HTTPException(409, "Customer cancellation closes after acceptance")
        if target == "ACCEPTED" and row["paid_at"] is None:
            raise HTTPException(409, "Payment required before acceptance")

        if target == "PICKED_UP" and row["rider_id"] is None:
            raise HTTPException(409, "Assign a rider before pickup")

        db.execute(text("""
            UPDATE orders SET status=:status, status_at=clock_timestamp(),
                dispatch_at=CASE WHEN :status='READY' THEN clock_timestamp() END WHERE id=:id
        """), {"id": id, "status": target})
        if target == "CANCELLED":
            db.execute(text("UPDATE offers SET state='closed' WHERE order_id=:id AND state='open'"), {"id":id})
        return Order(id=id, status=target, total=row["total"], rider_id=row["rider_id"])
