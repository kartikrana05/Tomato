"""Durable timer queue. All assignment writers lock the order before the rider."""
import logging
import time

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.db import engine

def dispatch_one():
    with engine.begin() as db:
        return db.scalar(text("SELECT tomato_worker.dispatch_batch(1)")) == 1


if __name__ == "__main__":
    while True:
        try:
            if not dispatch_one():
                time.sleep(0.15)
        except SQLAlchemyError:
            logging.exception("Dispatch transaction rolled back")
            time.sleep(1)
