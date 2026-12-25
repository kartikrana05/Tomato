"""Durable timer queue. All assignment writers lock the order before the rider."""
import logging
import time

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.db import engine

AVAILABLE = """
    SELECT a.id FROM actors a JOIN rider_locations l ON l.rider_id=a.id
    WHERE l.seen_at > clock_timestamp()-interval '60 seconds'
      AND ST_DWithin(l.position, :pickup, 5000)
      AND a.capacity > (
          SELECT count(*) FROM orders o WHERE o.rider_id=a.id AND o.status IN ('READY','PICKED_UP')
      ) + (
          SELECT count(*) FROM offers f WHERE f.rider_id=a.id AND f.state='open'
              AND f.expires_at > clock_timestamp()
      )
    ORDER BY (SELECT max(f.expires_at) FROM offers f WHERE f.order_id=:id AND f.rider_id=a.id)
             ASC NULLS FIRST, l.position <-> :pickup, a.id
    LIMIT 1 FOR UPDATE OF a SKIP LOCKED
"""


def dispatch_one():
    with engine.begin() as db:
        order = db.execute(text("""
            SELECT o.id, r.seed_location AS pickup FROM orders o JOIN actors r ON r.id=o.restaurant_id
            WHERE o.dispatch_at <= now() AND o.status='READY' AND o.rider_id IS NULL
            ORDER BY o.dispatch_at LIMIT 1 FOR UPDATE OF o SKIP LOCKED
        """)).mappings().first()
        if not order:
            return False
        params = dict(order)
        db.execute(text("UPDATE offers SET state='closed' WHERE order_id=:id AND state='open'"), params)
        rider = db.scalar(text(AVAILABLE), params)
        if rider:
            params["rider"] = rider
            due = db.scalar(text("""
                INSERT INTO offers(order_id,rider_id) VALUES (:id,:rider) RETURNING expires_at
            """), params)
            db.execute(text("UPDATE orders SET dispatch_at=:due WHERE id=:id"), dict(params, due=due))
        else:
            db.execute(text("UPDATE orders SET dispatch_at=now()+interval '1 second' WHERE id=:id"), params)
        return True


if __name__ == "__main__":
    while True:
        try:
            if not dispatch_one():
                time.sleep(0.15)
        except SQLAlchemyError:
            logging.exception("Dispatch transaction rolled back")
            time.sleep(1)
