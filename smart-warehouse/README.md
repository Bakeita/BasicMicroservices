# Smart Warehouse & Orders — reference solution (Labs 1–6)

Two Flask services with separate SQLite DBs. Python 3.10+, `pip install -r requirements.txt` (flask, requests).

```bash
pip install -r requirements.txt
python warehouse_service/seed.py && python order_service/seed.py
python warehouse_service/app.py &      # :8002
python order_service/app.py &          # :8001
python tests/run_scenarios.py          # self-contained end-to-end check (uses temp DBs and its own processes)
```
Try: `curl -XPOST localhost:8001/orders -H 'Content-Type: application/json' -d '{"customerId":1,"items":[{"productId":2,"quantity":3}]}'`

| Lab | Where |
|---|---|
| 1 Design | `docs/REPORT.md` §1, `docs/diagrams/*.png` |
| 2 Order Service | `order_service/` (`schema.sql`, `seed.py`, `app.py`) |
| 3 Contract + Postman | `openapi/order.yaml`, `postman/Order_Service_API.postman_collection.json` |
| 4 Warehouse + logs | `warehouse_service/`, `openapi/warehouse.yaml`, `postman/Warehouse_Service_API...`, `logs/` |
| 5 Integration | `order_service/app.py` (`create_order`, `do_cancel`), `integration_log`, `postman/Full_Scenarios...` folders 1–3 |
| 6 Resilience + security | `call_warehouse`, `CircuitBreaker`, Bearer check in Warehouse, audit logs, Full_Scenarios folders 4–5 |

Config via env vars: `WH_TIMEOUT, WH_RETRIES, WH_RETRY_DELAY, CB_THRESHOLD, CB_RESET, WAREHOUSE_TOKEN / ORDER_SERVICE_TOKEN, PORT, DB_PATH, LOG_DIR`.
Note: the repo is the *final* state; Labs 2–4 are its earlier subsets (labs are cumulative).
