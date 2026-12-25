import hmac
import os
import re
import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.db import engine

router = APIRouter(prefix="/api/payments", tags=["Payments"])
webhook_secret = os.environ["PAYMENT_WEBHOOK_SECRET"].encode()
if not webhook_secret:
    raise ValueError("PAYMENT_WEBHOOK_SECRET must be set")


class PaymentData(BaseModel):
    order_id: UUID
    amount: int = Field(strict=True, gt=0, le=2147483647, description="Paid amount in paise")


class PaymentEvent(BaseModel):
    id: str = Field(min_length=1, max_length=255, pattern=r"^[!-~]+$")
    type: Literal["payment.succeeded"]
    data: PaymentData


class PaymentReceipt(BaseModel):
    order_id: UUID
    payment_status: Literal["paid"]


async def verify_signature(
    request: Request, x_signature: Annotated[str | None, Header()] = None,
) -> None:
    match = re.fullmatch(r"t=([0-9]{1,12}),v1=([0-9a-fA-F]{64})", x_signature or "")
    if not match or len(request.headers.getlist("x-signature")) != 1:
        raise HTTPException(401, "Invalid payment signature")
    timestamp, supplied = match.groups()
    if abs(int(time.time()) - int(timestamp)) > 300:
        raise HTTPException(401, "Payment signature timestamp outside the five-minute window")
    message = timestamp.encode("ascii") + b"." + await request.body()
    expected = hmac.digest(webhook_secret, message, "sha256")
    if not hmac.compare_digest(expected, bytes.fromhex(supplied)):
        raise HTTPException(401, "Invalid payment signature")


@router.post("/webhook", dependencies=[Depends(verify_signature)])
def record_payment(event: PaymentEvent) -> PaymentReceipt:
    """Record one full payment. Replayed events and second payments return 409."""
    with engine.begin() as db:
        params = {"id": event.data.order_id, "event_id": event.id}
        order = db.execute(text("""
            SELECT total, payment_event_id FROM orders WHERE id = :id FOR UPDATE
        """), params).mappings().one_or_none()
        if order is None:
            raise HTTPException(404, "Order not found")
        if order["total"] != event.data.amount:
            raise HTTPException(409, "Payment amount does not match order total")
        if order["payment_event_id"] is not None:
            raise HTTPException(409, "Order payment already recorded")
        try:
            db.execute(text("""
                UPDATE orders SET payment_event_id = :event_id, paid_at = now() WHERE id = :id
            """), params)
        except IntegrityError as exc:
            if exc.orig.diag.constraint_name == "orders_payment_event_unique":
                raise HTTPException(409, "Payment event ID already recorded") from None
            raise
    return PaymentReceipt(order_id=event.data.order_id, payment_status="paid")
