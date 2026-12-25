"""Local intent classifier selects a read-only tool. All reported facts come from PostgreSQL."""
import math
import re
from collections import Counter
from uuid import UUID

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.auth import CurrentActor
from app.routes.tracking import get_order_tracking

router = APIRouter(tags=["Support"])


class Question(BaseModel):
    order_id: UUID
    question: str = Field(min_length=1, max_length=1000)


def classify_delay_reason(facts):
    status = facts["status"]
    if status == "PLACED":
        return "awaiting_restaurant" if facts["paid"] else "awaiting_payment"
    if status == "ACCEPTED":
        return "preparing_food"
    if status == "READY" and not facts["rider_id"]:
        return "expired_offers" if facts["expired_offers"] else "awaiting_rider"
    if facts["location"] and not facts["location"]["online"]:
        return "rider_offline"
    return "unknown"


REASONS = {
    "awaiting_restaurant":"Payment is recorded. The restaurant has yet to accept.",
    "awaiting_payment":"Payment confirmation is pending.",
    "preparing_food":"The restaurant accepted the order and has yet to mark it ready.",
    "expired_offers":"Rider offers expired before an assignment was made.",
    "awaiting_rider":"The food is ready and dispatch is waiting for a rider.",
    "rider_offline":"The assigned rider's last location is more than a minute old.",
    "unknown":"There is no recorded evidence of a cause for delay.",
}

# A two-intent multinomial naive Bayes model; training examples are visible for the walkthrough.
EXAMPLES = {
    "get_order_tracking":"where is my order track location status eta arrival when will my food arrive rider position",
    "classify_delay_reason":"why is it late delayed delay delays taking so long slow reason stuck waiting overdue",
}
COUNTS = {name:Counter(words.split()) for name,words in EXAMPLES.items()}
VOCAB = set().union(*COUNTS.values())


def choose_tool(question):
    tokens = [word for word in re.findall(r"[a-z]+",question.lower()) if word in VOCAB]
    def score(name):
        counts = COUNTS[name]
        return sum(math.log((counts[word]+1)/(counts.total()+len(VOCAB))) for word in tokens)
    return max(COUNTS, key=score)


@router.post("/api/support/ask")
def ask(body: Question, actor: CurrentActor):
    tool = choose_tool(body.question)
    facts = get_order_tracking(body.order_id,actor)
    calls = ["get_order_tracking"]
    answer = f"Order status: {facts['status']}."
    reason = None
    if tool == "classify_delay_reason":
        reason = classify_delay_reason(facts)
        calls.append(tool)
        answer += " " + REASONS[reason]
    elif facts["status"] == "DELIVERED":
        answer += " Delivery is complete."
    elif facts["status"] == "CANCELLED":
        answer += " Tracking has ended."
    else:
        location = facts["location"]
        if location:
            answer += f" Last rider location: {location['lat']:.5f}, {location['lng']:.5f}."
        if facts["eta_seconds"] is None:
            answer += " A delivery ETA is currently unavailable."
        else:
            answer += f" Estimated time remaining: {math.ceil(facts['eta_seconds']/60)} min."
    return {"answer":answer,"tool_calls":calls,"delay_reason":reason,"order":facts}
