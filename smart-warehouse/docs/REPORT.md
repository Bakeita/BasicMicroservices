# Smart Warehouse & Orders — project report (Labs 1–6)

## 1. Domain and architecture (Lab 1)
Customers place orders; a warehouse holds stock. The system is split into two services, each with **its own database** and no direct DB access to the other — only REST calls.

![architecture](diagrams/arch.png)

**Why two services, not a monolith**
- Different data and responsibility: *orders* (customers, lines, lifecycle) vs *stock* (products, prices, quantities, reservations).
- Different change and load profile: stock is updated by warehouse staff/systems and must be strictly consistent; orders are customer-facing.
- Independent deployment and failure isolation: a warehouse outage must not corrupt orders (this is exactly what Lab 6 handles).
- Clear ownership ("master system") per data kind, which a shared schema would blur.

**Master systems**
| Data | Master | Notes |
|---|---|---|
| Order, order lines, order status | Order Service | order_items keep a *snapshot* of name/price |
| Product, price, stock, reservations | Warehouse Service | Order Service never writes them, only asks via API |

**ER diagrams:** `diagrams/er_order.png`, `diagrams/er_wh.png`. `reservations.order_id` and `order_items.product_id/reservation_id` are plain numbers — there are **no cross-database foreign keys**.

**Order status model (resolves the "УТОЧНИТЬ" note):**
`CREATED → CONFIRMED | REJECTED | CANCELLED`, `CONFIRMED → CANCELLED | DELIVERED`; `REJECTED`, `CANCELLED`, `DELIVERED` are terminal. CONFIRMED/REJECTED are set only by integration logic; anything else gives 409.

**Scenarios** (diagrams `seq_create.png`, `seq_cancel.png`):
1. *Create*: validate → store order CREATED → `POST /reservations` per line → all OK ⇒ CONFIRMED (total from warehouse prices); any refusal ⇒ release lines already reserved ⇒ REJECTED with reason.
2. *Cancel*: only CREATED/CONFIRMED; each reservation is released (`POST /reservations/{id}/release`), then CANCELLED.
3. *Deliver*: CONFIRMED → DELIVERED calls `confirm` for each reservation: stock is physically deducted (closes the gap that `confirm` was otherwise never called).

![create](diagrams/seq_create.png)
![cancel](diagrams/seq_cancel.png)

## 2. Order Service (Lab 2) and contract (Lab 3)
Flask + SQLite. Five endpoints (`POST /orders`, `GET /orders/{id}`, `GET /orders`, `PUT /orders/{id}/status`, `PUT /orders/{id}/cancel`). The code is already aligned with `openapi/order.yaml`; codes: 201 created, 200 ok, 400 validation, 404 not found, plus 409 (illegal transition) and 503 (warehouse unavailable) which the source did not specify. Postman: `postman/Order_Service_API.postman_collection.json` (variables `baseUrl`, `orderId`; status/structure tests; examples).

Decision for the open question "where do name/price come from": **from the warehouse** (it is the master of price); the client sends only `productId` and `quantity`.

## 3. Warehouse Service (Lab 4)
`GET /products`, `GET /products/{id}`, `POST /reservations`, `POST /reservations/{id}/release`, `POST /reservations/{id}/confirm`; contract `openapi/warehouse.yaml`; seed script with different stock (incl. 1, 3 and 0 units).
- `available = quantity − reserved`. Reserve: `reserved += n`; release: `reserved −= n`; confirm: `reserved −= n` and `quantity −= n`. Every change is written to `stock_log` (RESERVE / RELEASE / DEDUCT).
- Not enough stock → **409**, nothing changes. Writes run in `BEGIN IMMEDIATE` transactions, so concurrent requests cannot oversell (tested: 8 parallel requests for the last unit → exactly one succeeds).
- **Logging** (both services): one JSON line per request (`timestamp, endpoint, status, durationMs`) and per business event (`RESERVE_CREATED`, `STOCK_DEDUCTED`, `RESERVE_REFUSED_INSUFFICIENT_STOCK`, …), distinguished by `type`. Files in `logs/`.

## 4. Integration and consistency (Lab 5)
- Synchronous call per order line; outcomes CONFIRMED / REJECTED.
- **Compensation**: cancel ⇒ release. It is an *explicit compensating operation* (simplified saga), **not** an automatic rollback — a local DB transaction cannot span two services.
- **correlationId** is created in Order Service (or taken from `X-Correlation-Id`), sent to Warehouse, and written into every log line and `stock_log`.
- **integration_log** (Order DB): one row per attempt with request, response, HTTP status, outcome and `duration_ms`.
- Open points resolved: reservation ids are stored in `order_items.reservation_id`; multi-line orders release earlier reservations when a later line fails (scenario D).

Known limitation (discussion topic): if Order Service crashes after Warehouse replied but before the status update, a reservation can be orphaned; a periodic reconciliation job (not implemented) would handle it. If a compensation fails, the order gets `compensationPending=true`; a failed *cancel* leaves the order CONFIRMED and returns 503, so the cancel can simply be retried (release is idempotent).

## 5. Resilience and security (Lab 6)
| Mechanism | Implementation |
|---|---|
| Timeout | `WH_TIMEOUT` (default 2 s) on every warehouse call |
| Retry | 3 attempts, linear back-off, **only** for timeout / connection errors / 5xx. Never for 4xx (e.g. insufficient stock) |
| Circuit breaker | opens after 3 consecutive failures; while OPEN the warehouse is not called and the client gets an immediate 503 "temporarily unavailable"; after `CB_RESET` s one trial call (HALF_OPEN) closes or re-opens it |
| Idempotency | retrying a `POST` is dangerous after a timeout; Warehouse treats `(orderId, productId)` as idempotent, so a replay returns the existing reservation (200) instead of reserving twice |
| Service auth | static Bearer token Order → Warehouse; 401 otherwise. (This is *authentication* of a service, not authorisation.) |
| Validation | both APIs: quantity > 0, required fields, types; 400 |
| Audit log | table + log line in both services: actor, action, resource, result, time — successful and denied requests |

Order status when the warehouse is unavailable during creation: `REJECTED` (reason `WAREHOUSE_UNAVAILABLE`), response 503 containing `orderId`.

## 6. Verification
`python tests/run_scenarios.py` starts both services on temporary DBs and runs 40 checks: success, shortage, cancel/compensation, multi-line rollback, delivery/deduction, validation, 401s, idempotent replay, concurrency, correlationId in both logs, integration_log, stock_log, audit_log, outage → retry → breaker → fallback → recovery. Result: **40/40 passed**.
