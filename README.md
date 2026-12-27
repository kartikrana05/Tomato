# Tomato Live

Tomato Live dispatches paid food orders to nearby riders and streams their position and ETA to customers. FastAPI serves the API, PostgreSQL/PostGIS stores orders and positions, and a separate worker processes a durable dispatch queue.

Open the [test console](http://127.0.0.1:8000/) and click **Run full demo** to place, pay for, cook, assign and deliver a test order. The demo verifies an idempotent retry, unpaid acceptance rejection, rider assignment, a delivered SSE event and the grounded support response. Use **Run one step** to advance the checkout manually. The console is optional for evaluation. The console uses real API calls and connects to the authenticated SSE stream. For individual requests use [Swagger UI](http://127.0.0.1:8000/docs).

Expand **Preview test actor cURL** to see the fixture payload before sending it. The request log shows the actual method, path and status. Open a row to copy its cURL, including the headers and JSON body. The latest location ping includes the sent coordinates. Copied commands can contain test tokens, and captured payment signatures expire after five minutes.

## Run locally

Install Docker with Compose. On a fresh checkout, run:

```sh
cp .env.example .env
python3 -c 'import secrets; print("JWT_SECRET=" + secrets.token_hex(32))' >> .env
docker compose up -d --build
```

The database password in the example is for local development. The database stores its data in a named volume and accepts connections inside the Compose network. The API listens on the host's loopback interface.

Open [interactive docs](http://127.0.0.1:8000/docs). Expand **GET /health**, click **Try it out**, then **Execute**. A working database returns HTTP 200 and the following JSON.

```json
{"status":"ok","database":"ready"}
```

The [OpenAPI schema](http://127.0.0.1:8000/openapi.json) describes the same route for automated clients. A failed database check returns HTTP 503.

## Startup order

Compose starts PostgreSQL, waits for its health check, runs `alembic upgrade head` in a temporary container, then starts Uvicorn. The migration records its revision in PostgreSQL. Subsequent starts can safely run the migration command again. Run `docker compose ps -a` to see the migration container's exit code and the API container's state. Stop the project with `docker compose down` to retain its database volume.

## Try an order in Swagger UI

1. Open [the local docs](http://127.0.0.1:8000/docs). Execute `POST /api/eval/actors` with the following body.

   ```json
   {"riders":1,"restaurants":1,"customers":1,"near":{"lat":28.6,"lng":77.2},"rider_capacity":2}
   ```

2. Copy the customer's token into **Authorize** and click **Authorize**. Enter just the token. Swagger supplies the Bearer prefix.
3. Execute `POST /api/orders` with header `Idempotency-Key` set to `pizza-1` and the following body, substituting the restaurant ID from step 1.

   ```json
   {"restaurant_id":"<restaurant UUID>","total":24900}
   ```

4. The first request returns 201 and a `PLACED` order. Execute the same request again for 200 and the same order ID. Change the total while keeping the key to see 409. Paste the order ID into `GET /api/orders/{id}` to read it.

Amounts are integer paise. The mock checkout supplies the total. A real checkout would calculate it from server-owned menu prices. Each new checkout needs a fresh key. Keys are scoped to a customer and retained for the order's lifetime.

## Test identities and roles

The local environment enables the public evaluation hook with `ENABLE_EVAL_ACTORS=true`. Without this flag the route is absent. The hook provisions test customers, restaurants, and riders with 24-hour tokens. To mint a local admin for testing, run `docker compose exec api python -m app.admin` and use its output in Swagger. Treat tokens as credentials. Changing the signing secret invalidates previously issued tokens.

Customers can create and read their own orders. A restaurant can read orders sent to it. Admins can read every order. Riders can read and advance orders assigned to them. Unauthorized lookups return 404 to avoid revealing someone else's order.

## Pay for an order and send it to the kitchen

1. Create an order as above. In Swagger authorize with its restaurant token, then execute `POST /api/orders/{id}/status` with `{"status":"ACCEPTED"}`. An unpaid order returns 409.
2. Run the local mock provider with that order's UUID and integer total in paise:

   ```sh
   python3 scripts/mock_payment.py ORDER_UUID 24900 --event-id pizza-payment-1
   ```

   Choose a fresh event ID for each payment. The first delivery returns 200. Repeating the command returns 409. The provider defaults to the challenge's published test credential. If you use a custom `PAYMENT_WEBHOOK_SECRET`, set it for both Compose and the script. Existing Phase 2 installations should add the corresponding line from `.env.example` to their local `.env` before rebuilding.
3. Repeat the restaurant acceptance. It now returns 200. Request `{"status":"READY"}` to mark the food ready.

`POST /api/payments/webhook` accepts `{"id":"evt-123","type":"payment.succeeded","data":{"order_id":"ORDER_UUID","amount":24900}}`. The provider sets `X-Signature: t=<unix seconds>,v1=<hex HMAC-SHA256>` over the timestamp, a period, and the exact request body bytes. Invalid signatures and timestamps more than five minutes from server time return 401. An unknown order returns 404. Amount mismatches, duplicate event IDs, and second payments on a paid order return 409. A late genuine payment on a cancelled order is recorded for reconciliation. Its status stays CANCELLED. Refunds are outside the mock provider contract.

| Move | Authorized actor |
|---|---|
| PLACED → ACCEPTED | Owning restaurant or admin, after full payment |
| ACCEPTED → READY | Owning restaurant or admin |
| READY → PICKED_UP → DELIVERED | Assigned rider or admin, one step per request. Pickup requires an assignment. |
| PLACED → CANCELLED | Owning customer, owning restaurant, or admin |
| ACCEPTED or READY → CANCELLED | Owning restaurant or admin |

DELIVERED and CANCELLED are terminal. Marking an order READY schedules a durable job in the same transaction.

## Dispatch, tracking and support contract

Use the bearer token returned by the evaluation hook. Send the first location immediately and then one every five seconds. Actor creation stores the fixture coordinates. A rider becomes eligible on its first ping.

| Endpoint | Body or result |
|---|---|
| `POST /api/riders/{id}/location` | Rider sends `{"lat":28.60,"lng":77.20}`. Upserts its latest point. A second ping inside one second returns 429 with Retry-After. |
| `GET /api/riders/{id}/offers` | Rider sees current, unexpired offers under `offers`, each with `offer_id` and `order_id`. |
| `POST /api/riders/{id}/offers/{offerId}/accept` | Rider sends an empty body. Success returns order and rider IDs. A late or conflicting acceptance returns 409. |
| `GET /api/orders/{id}/track` | Customer or admin receives SSE events named `tracking` with status, last position, online flag and `eta_seconds`. A fresh connection starts with the current snapshot. |
| `POST /api/support/ask` | Customer or admin sends `{"order_id":"ORDER_UUID","question":"why is it late?"}`. Returns answer, tool calls, order facts and a delay category for operations. |

An optional `delivery_location` object on order creation supplies the destination. The customer's seeded coordinates are the default. ETA uses distance to pickup and destination, or just the destination after pickup. Missing or stale pings give an unknown ETA. Delivered orders report zero.

To watch the stream from a terminal, substitute a real order ID and its customer's token:

```sh
curl -N -H "Authorization: Bearer $CUSTOMER_TOKEN" "$BASE/api/orders/$ORDER_ID/track"
```

## Feature status and checks

| Brief | Local implementation and verification |
|---|---|
| M1–M2 | Four JWT roles, validation, common error shape, scoped reads, idempotent creates, authorized state changes and cancellation. Phase 2 and 3 HTTP suites. |
| M3–M4 | GiST spatial index, 60-second freshness, 5 km radius, 30-second offers, durable workers, order and rider locks. Dispatch suite checks distance, timeout, capacity and parallel acceptance. |
| M5 | Bearer-authenticated SSE, live location, changing ETA and terminal status tested on the same open connection. |
| M6 | Signature, freshness, exact amount, duplicate events and unpaid acceptance covered by the webhook suite. |
| M7 | A local two-intent naive Bayes classifier chooses read-only support tools. Results are rendered from authorized order facts. The delay category describes the observed blocking stage. Traffic data and promised delivery times are unavailable. |
| G1–G2 | Race integration tests and a configurable simulator that places, pays, dispatches and delivers orders using moving riders. |
| Bonus | Per-rider location write rate limiting in PostgreSQL, shared across API instances. |
| Deployment | [Public API and demo](https://tomato-live.fastapicloud.dev/) on FastAPI Cloud. Supabase hosts PostGIS and the scheduled dispatch worker. |

From the project root with the local Compose stack running:

```sh
TEST_COMPOSE_FIXTURES=1 python3 -m unittest discover -s tests -p '*_http.py' -v
python3 scripts/simulate.py
python3 scripts/simulate.py --orders 300 --riders 100 --deadline 120
```

The simulator creates fresh fixtures, pings riders every five seconds, pays for orders and repeatedly accepts and completes offers. The dispatch tests seed an offline timestamp and a post-offer capacity change to make edge cases reproducible. One test waits through the real 30-second deadline. To test multiple workers use `docker compose up -d --scale worker=2`.

Local verification used two dispatch workers. The twelve integration tests passed. With 100 riders, the simulator delivered 200 distinct orders in 25.3 seconds and 300 in 38.0 seconds at eight new orders per second. Database checks found zero duplicate accepted assignments and zero riders above capacity. A browser run completed all eight console actions and observed DELIVERED on SSE. Hosted timings require a separate run.

## Hosting and submission

Build the Dockerfile. Provision persistent PostgreSQL with permission to enable PostGIS. Set `DATABASE_URL` for the migration, API and worker. Run `alembic upgrade head` once per release before starting the other processes. Start the web service using the image's default command, and a continuously running worker from the same image using `python -m app.dispatch`. Use a stable generated `JWT_SECRET`, enable `ENABLE_EVAL_ACTORS=true`, and configure the challenge's published mock value `PAYMENT_WEBHOOK_SECRET=whsec_aiopen_r2_test` on the API. Configure HTTPS and allow unbuffered SSE with an idle timeout longer than the 15-second heartbeat.

### FastAPI Cloud with Supabase

1. Create a Supabase Free project. Disable its Data API because Tomato connects directly to PostgreSQL. Enable PostGIS in the `extensions` schema. Make sure the database role's search path includes `extensions` after `public` so the migrations and queries resolve PostGIS types and functions. See [Supabase PostGIS](https://supabase.com/docs/guides/database/extensions/postgis) and [Data API settings](https://supabase.com/docs/guides/api/securing-your-api).
2. From Supabase **Connect**, copy the **Session pooler** PostgreSQL URI for IPv4 compatibility. Keep the real password in a secret store and use SSL (`sslmode=require`, or verified TLS with Supabase's CA). Use the same database URL for the API, worker and Alembic. From the project root with dependencies installed and `DATABASE_URL` exported, run `alembic upgrade head`. See [Supabase connection modes](https://supabase.com/docs/guides/database/connecting-to-postgres/pooling-and-limits).
3. On FastAPI Cloud, set the API variables listed above and deploy from the repository root with `fastapi deploy .` for a linked app, or pass `--app-id` for an unlinked app. Verify the hosted checkout and SSE before submitting. See [FastAPI Cloud deployment](https://fastapicloud.com/docs/fastapi-cloud-cli/deploy/) and [plan limits](https://fastapicloud.com/pricing/).

4. For hosted dispatch, apply `scripts/supabase_cron.sql` in the Supabase SQL editor after the migrations. It schedules the private `tomato_worker.dispatch_batch(64)` function every second. Each run claims up to 64 due orders. Named jobs can be reapplied safely. An hourly job keeps two hours of completed Tomato job history. Local Docker workers call the same function one order at a time.
5. Run **Run full demo** at the public URL. Run `python3 scripts/check_offer_expiry.py --base https://tomato-live.fastapicloud.dev` to check reassignment after 33 seconds with no test traffic. The script provisions a fresh order and two riders. To stop the scheduler before rolling back its migration, call `cron.unschedule('tomato-dispatch')` and `cron.unschedule('tomato-cron-cleanup')`.

Live verification: the browser demo reached DELIVERED through SSE and the support tool. In a separate two-rider test, the replacement offer was created 0.55 seconds after the first deadline. Late acceptance returned 409 and the second rider completed delivery.

Supabase Free can pause inactive projects. Check hosted availability through January 31. See [Supabase project pausing](https://supabase.com/docs/guides/platform/free-project-pausing).

The repository must be public and created after the unlock. Keep the hosted API, worker and database available through January 31. Verify the public root and /docs in incognito and run the simulator against the hosted URL with `--base` before submitting. Keep .env outside Git. Production credentials belong in the host's secret store.

## Three-line submission description

- Tomato Live takes a customer order from signed payment through restaurant preparation and delivery.
- A PostgreSQL queue offers ready orders to nearby online riders. Transactional locks enforce one assignment per order, rider capacity, and offer deadlines.
- Customers follow their rider through SSE and ask grounded support questions. The test console and moving-rider simulator exercise the same API.

## AI usage log

Codex implemented the FastAPI skeleton, migrations, routes, mock provider, queue worker, tracking, local support classifier, test console, simulator and tests. The support classifier runs locally with no model API key. Architecture notes document the locking order, deadline handling and write-path trade-offs.
