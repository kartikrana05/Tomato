import os

from fastapi import FastAPI
from fastapi.responses import FileResponse
from pathlib import Path

from app.errors import ApiError, install_error_handlers
from app.routes import actors, health, orders, payments, riders, tracking, support

app = FastAPI(
    title="Tomato Live", version="1.0.0",
    responses={422: {"model": ApiError}},
)
install_error_handlers(app)
app.include_router(health.router)
app.include_router(orders.router, responses={
    status: {"model": ApiError} for status in (401, 403, 404, 409)
})
app.include_router(payments.router, responses={
    status: {"model": ApiError} for status in (401, 404, 409)
})
if os.getenv("ENABLE_EVAL_ACTORS", "").lower() == "true":
    app.include_router(actors.router)

for router in (riders.router, tracking.router, support.router):
    app.include_router(router)


@app.get("/", include_in_schema=False)
def console():
    return FileResponse(Path(__file__).with_name("console.html"))
