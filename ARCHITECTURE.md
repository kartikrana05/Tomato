# Tomato Live architecture

```mermaid
flowchart LR
    Console[Console / evaluators] -->|HTTP + bearer JWT| API[Uvicorn + FastAPI]
    Provider[Mock provider] -->|Signed webhook| API
    DB -->|Due orders| Worker[Supabase Cron or local worker]
    Worker -->|Transactional offers and retries| DB
    API -->|SSE snapshots| Console
    API -->|Pooled SQL connection| DB[(PostgreSQL + PostGIS)]
    Migration[Alembic startup job] -->|Enable PostGIS and record revision| DB
```

## Request flow

Uvicorn receives the HTTP request. FastAPI selects the handler registered for its method and path. The health handler borrows a connection from the SQLAlchemy engine and asks PostgreSQL for its PostGIS version. The connection returns to the pool when the handler leaves the with-block. FastAPI uses the Health model for the success response and the OpenAPI schema.

## Data model

Phase 1 stores the schema revision in alembic_version. PostGIS supplies geographic types and functions for later rider-location work. Phase 2 adds actors and orders.

## Decisions

- A real database query makes health checks sensitive to database outages. Each probe briefly occupies a connection.
- The synchronous handler is short and runs in FastAPI's thread pool. The engine allows five concurrent database connections per API process. A busy pool can make a request wait up to three seconds for a connection.
- Migrations run once before API startup in Compose. This adds a startup step and gives future schema changes a reproducible order.
- The local PostGIS image targets AMD64. Docker Desktop can emulate it on Apple Silicon, which can slow startup. Local timings do not establish production capacity.

## Order creation

An actor has a UUID, a role, a seed location for evaluation fixtures, and a capacity for riders. An order references its customer and restaurant. Its initial state is PLACED. The JWT identifies the customer. FastAPI validates the input model and the handler confirms the target actor is a restaurant before inserting.

PostgreSQL enforces a unique pair of customer ID and idempotency key. In the default READ COMMITTED isolation level a competing insert waits for the first transaction. If the first transaction rolls back, the waiting request can insert. If it commits, ON CONFLICT DO NOTHING returns no row. A new SELECT then sees the committed order and compares its immutable creation fields. A match returns the order, a mismatch returns 409.

Signed roles keep authorization checks simple. Tokens expire after 24 hours and individual tokens have no early revocation mechanism in Phase 2. Order reads filter by actor ownership in the database.

## Payment and restaurant acceptance

The mock provider and API share a dedicated webhook secret. The verification dependency reads FastAPI's cached request bytes, checks timestamp freshness, and compares the provider's HMAC with a locally computed HMAC. The handler checks the amount against the order total in paise.

The mock contract supports one successful full payment per order. The order row holds the provider event ID and payment time. A unique constraint on the event ID also prevents it from paying a different order. This design would need a payment ledger to support multiple partial payments or refunds.

Payment recording and order transitions each lock the same order row with SELECT FOR UPDATE. The transaction that acquires it second sees the committed result of the first. A database check requires a payment timestamp in every fulfillment state. Cancellation preserves payment facts. The nullable rider reference allows fulfillment routes to check assignment before pickup. The offer acceptance transaction populates this reference.

## Dispatch under concurrency

In production, Supabase Cron invokes a private, invoker-rights SQL function once per second. Each invocation processes up to 64 orders in one short transaction. In Compose, the Python worker calls the same function with a batch size of one. The private schema keeps dispatch outside the exposed API. PostgreSQL runs the hosted worker even while FastAPI Cloud has zero replicas.

The queue is a partial index on orders.dispatch_at. READY and its due time commit together. Workers claim one due order at a time with FOR UPDATE SKIP LOCKED. A crash rolls back the claim and its writes. When no rider is available the job is due again one second later. Issuing an offer sets the job's next due time to the offer's stored deadline.

Candidate lookup uses ST_DWithin on indexed geography and distance ordering within 5 km. It counts live assignments and outstanding offers against capacity. Each new rider in the eligible set gets a turn in nearest-first order. Once all have been tried, the least recently offered rider is eligible again. Competing workers skip a locked rider. This can offer to a slightly farther rider while a closer one is being reserved.

Acceptance locks the order first and then the rider. A fresh count while holding the rider lock prevents simultaneous accepts for different orders from exceeding capacity. An order has a single rider field and a unique accepted offer. The offer update checks expiry against the database wall clock after acquiring locks. A delayed worker cannot extend a deadline. Completing or cancelling an order removes it from the active load count.

## Locations and tracking

One row per rider contains a point and a server timestamp. Each valid ping replaces that row. Storage grows with fleet size and the GiST index supports radius searches. Online status is determined at read time. A conditional upsert rate limits a rider to one write per second. The expected five-second cadence has headroom. High index churn and a database write per ping are the cost of keeping one authoritative store.

Each SSE client receives a snapshot immediately, then polls the database once per second and sends changed snapshots and idle heartbeats. The connection holds no database session between snapshots. This can coalesce rapid intermediate states and database reads grow with subscriber count. For larger fan-out, use an event broker and reconnect snapshots. ETA uses straight-line distance, an effective speed of 5 m/s and a one-minute pickup allowance. It is a rough estimate without road routing or traffic information.

## Grounded support

The classifier scores the two supported intents using word counts with Laplace smoothing. The tracking tool checks the caller's identity in SQL. The delay tool classifies the observed stage, expired offers or stale rider telemetry. Templates render the facts and the response exposes the actual tool calls and category. This is a small local intent model with a narrow English vocabulary. Unknown causes remain unknown. It cannot establish a missed promise without a promised delivery timestamp.

## Walkthrough rehearsal

1. Follow READY from the status transaction to the due-order index, then through dispatch_batch and the accept endpoint. Explain which lock protects the order and which lock protects the capacity count.
2. Compare the worker timer with the acceptance deadline check. Demonstrate the expired-offer test with the worker scheduled late.
3. Trace one rider ping from an authenticated route to its indexed location row, then to a tracking snapshot. Explain why an offline rider can still have a stored last position.
