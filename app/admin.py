"""Operator command: python -m app.admin"""
from sqlalchemy import text

from app.auth import Actor, issue_token
from app.db import engine


def main():
    with engine.begin() as db:
        actor_id = db.scalar(text("INSERT INTO actors (role) VALUES ('admin') RETURNING id"))
    print(issue_token(Actor(id=actor_id, role="admin")))


if __name__ == "__main__":
    main()
