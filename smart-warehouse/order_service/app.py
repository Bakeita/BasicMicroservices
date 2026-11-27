"""Order Service (Labs 2-6): master of orders. Calls Warehouse Service synchronously over REST.
Contract: openapi/order.yaml
"""
import json, logging, os, sqlite3, sys, threading, time, uuid
from datetime import datetime, timezone
import requests
from flask import Flask, g, jsonify, request

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DB_PATH", os.path.join(HERE, "orders.db"))
LOG_DIR = os.environ.get("LOG_DIR", os.path.join(HERE, "..", "logs"))
PORT = int(os.environ.get("PORT", "8001"))
WAREHOUSE_URL = os.environ.get("WAREHOUSE_URL", "http://127.0.0.1:8002")
WAREHOUSE_TOKEN = os.environ.get("WAREHOUSE_TOKEN", "ordersvc-secret-token")
WH_TIMEOUT = float(os.environ.get("WH_TIMEOUT", "2.0"))          # Lab 6: timeout (s)
WH_RETRIES = int(os.environ.get("WH_RETRIES", "3"))              # Lab 6: attempts
WH_RETRY_DELAY = float(os.environ.get("WH_RETRY_DELAY", "0.3"))  # Lab 6: pause between attempts (s)
CB_THRESHOLD = int(os.environ.get("CB_THRESHOLD", "3"))          # consecutive failures -> OPEN
CB_RESET = float(os.environ.get("CB_RESET", "10"))               # seconds in OPEN before a trial call

app = Flask(__name__)
app.json.ensure_ascii = False
app.json.sort_keys = False

# ---------------------------------------------------------------- logging
os.makedirs(LOG_DIR, exist_ok=True)
_logger = logging.getLogger("orders")
_logger.setLevel(logging.INFO)
_logger.handlers.clear()
for h in (logging.StreamHandler(sys.stdout), logging.FileHandler(os.path.join(LOG_DIR, "orders.log"), encoding="utf-8")):
    h.setFormatter(logging.Formatter("%(message)s"))
    _logger.addHandler(h)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def log(kind, **fields):
    rec = {"timestamp": now(), "service": "orders", "type": kind, "correlationId": getattr(g, "corr", None)}
    rec.update(fields)
    _logger.info(json.dumps(rec, ensure_ascii=False))


def db():
    if "db" not in g:
        con = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        g.db = con
    return g.db


@app.teardown_appcontext
def close_db(_):
    con = g.pop("db", None)
    if con is not None:
        con.close()


def audit(action, resource, result):
    try:
        db().execute("INSERT INTO audit_log(actor,action,resource,result,correlation_id,created_at) VALUES(?,?,?,?,?,?)",
                     ("client", action, resource, result, g.corr, now()))
    except sqlite3.Error:
        pass
    log("audit", actor="client", action=action, resource=resource, result=result)


def err(status, code, message, **extra):
    body = {"error": code, "message": message}
    body.update(extra)
    return jsonify(body), status


@app.before_request
def before():
    g.t0 = time.perf_counter()
    # Lab 5: correlationId is created HERE (Order Service) and propagated to Warehouse
    g.corr = request.headers.get("X-Correlation-Id") or str(uuid.uuid4())


@app.after_request
def after(resp):
    resp.headers["X-Correlation-Id"] = g.get("corr", "")
    if request.path != "/health":
        log("request", method=request.method, endpoint=request.path, status=resp.status_code,
            durationMs=round((time.perf_counter() - g.t0) * 1000, 2))
    return resp


@app.errorhandler(404)
def nf(_):
    return err(404, "NOT_FOUND", "Resource not found")


@app.errorhandler(405)
def mna(_):
    return err(405, "METHOD_NOT_ALLOWED", "Method not allowed")


@app.errorhandler(Exception)
def boom(e):
    log("business", event="UNHANDLED_ERROR", error=repr(e), level="ERROR")
    return err(500, "INTERNAL_ERROR", "Internal server error")


# ================================================================= resilient Warehouse client (Lab 6)
class WarehouseUnavailable(Exception):
    pass


class CircuitBreaker:
    CLOSED, OPEN, HALF_OPEN = "CLOSED", "OPEN", "HALF_OPEN"

    def __init__(self, threshold, reset_s):
        self.threshold, self.reset_s = threshold, reset_s
        self.state, self.failures, self.opened_at = self.CLOSED, 0, 0.0
        self._trial_taken = False
        self.lock = threading.Lock()

    def allow(self):
        with self.lock:
            if self.state == self.OPEN:
                if time.monotonic() - self.opened_at >= self.reset_s:
                    self.state, self._trial_taken = self.HALF_OPEN, False
                else:
                    return False
            if self.state == self.HALF_OPEN:
                if self._trial_taken:
                    return False            # only one trial request while half-open
                self._trial_taken = True
            return True

    def success(self):
        with self.lock:
            self.state, self.failures = self.CLOSED, 0

    def failure(self):
        with self.lock:
            self.failures += 1
            if self.state == self.HALF_OPEN or self.failures >= self.threshold:
                self.state, self.opened_at = self.OPEN, time.monotonic()


breaker = CircuitBreaker(CB_THRESHOLD, CB_RESET)


def integration_log(order_id, operation, attempt, request_body, response_body, status, outcome, ms):
    db().execute("INSERT INTO integration_log(order_id,correlation_id,operation,attempt,request,response,http_status,outcome,duration_ms,created_at)"
                 " VALUES(?,?,?,?,?,?,?,?,?,?)",
                 (order_id, g.corr, operation, attempt, json.dumps(request_body) if request_body is not None else None,
                  json.dumps(response_body, ensure_ascii=False) if response_body is not None else None,
                  status, outcome, round(ms, 2), now()))


def call_warehouse(order_id, operation, method, path, body=None):
    """Timeout + retry (only for transient failures) + circuit breaker.
    Returns (status_code, json). Raises WarehouseUnavailable.
    4xx answers are final business answers and are NEVER retried. Retrying POST /reservations is safe
    because Warehouse treats (orderId, productId) as idempotent."""
    headers = {"Authorization": f"Bearer {WAREHOUSE_TOKEN}", "X-Correlation-Id": g.corr}
    last = "unknown"
    for attempt in range(1, WH_RETRIES + 1):
        if not breaker.allow():
            integration_log(order_id, operation, attempt, body, None, None, "CIRCUIT_OPEN", 0)
            log("business", event="CIRCUIT_OPEN_FAST_FAIL", operation=operation, orderId=order_id)
            raise WarehouseUnavailable("circuit breaker is open")
        t = time.perf_counter()
        try:
            r = requests.request(method, WAREHOUSE_URL + path, json=body, headers=headers, timeout=WH_TIMEOUT)
        except requests.Timeout:
            outcome, last = "TIMEOUT", "timeout"
            integration_log(order_id, operation, attempt, body, None, None, outcome, (time.perf_counter() - t) * 1000)
        except requests.RequestException as e:
            outcome, last = "ERROR", type(e).__name__
            integration_log(order_id, operation, attempt, body, None, None, outcome, (time.perf_counter() - t) * 1000)
        else:
            ms = (time.perf_counter() - t) * 1000
            try:
                data = r.json()
            except ValueError:
                data = {"raw": r.text[:200]}
            if r.status_code >= 500:
                outcome, last = "HTTP_5XX", f"http {r.status_code}"
                integration_log(order_id, operation, attempt, body, data, r.status_code, outcome, ms)
            else:
                breaker.success()
                integration_log(order_id, operation, attempt, body, data, r.status_code,
                                "OK" if r.status_code < 400 else "REJECTED_BY_WAREHOUSE", ms)
                return r.status_code, data
        breaker.failure()
        log("business", event="WAREHOUSE_CALL_FAILED", operation=operation, attempt=attempt, reason=last,
            breaker=breaker.state)
        if attempt < WH_RETRIES and breaker.state != CircuitBreaker.OPEN:
            time.sleep(WH_RETRY_DELAY * attempt)        # linear back-off
        else:
            break
    raise WarehouseUnavailable(last)


# ================================================================= helpers
def order_json(oid):
    con = db()
    o = con.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
    if not o:
        return None
    items = con.execute("SELECT * FROM order_items WHERE order_id=? ORDER BY id", (oid,)).fetchall()
    return {"id": o["id"], "customerId": o["customer_id"], "status": o["status"], "totalAmount": o["total_amount"],
            "rejectReason": o["reject_reason"], "compensationPending": bool(o["compensation_pending"]),
            "createdAt": o["created_at"], "updatedAt": o["updated_at"],
            "items": [{"productId": i["product_id"], "productName": i["product_name"], "price": i["price"],
                       "quantity": i["quantity"], "reservationId": i["reservation_id"]} for i in items]}


def set_status(oid, status, reason=None, pending=None):
    con = db()
    con.execute("UPDATE orders SET status=?, reject_reason=COALESCE(?, reject_reason), updated_at=? WHERE id=?",
                (status, reason, now(), oid))
    if pending is not None:
        con.execute("UPDATE orders SET compensation_pending=? WHERE id=?", (1 if pending else 0, oid))
    log("business", event="ORDER_STATUS_CHANGED", orderId=oid, status=status, reason=reason)


def is_pos_int(v):
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def release_reservations(oid, only_ids=None):
    """Compensation: release every reservation of the order. Returns True when all releases succeeded."""
    ok = True
    for it in db().execute("SELECT * FROM order_items WHERE order_id=? AND reservation_id IS NOT NULL", (oid,)).fetchall():
        try:
            st, _ = call_warehouse(oid, "RELEASE", "POST", f"/reservations/{it['reservation_id']}/release")
            if st >= 400:
                ok = False
        except WarehouseUnavailable:
            ok = False
    return ok


def unavailable_response(oid, extra_status=None):
    body = {"error": "WAREHOUSE_UNAVAILABLE",
            "message": "Warehouse service is temporarily unavailable, please try again later",
            "orderId": oid}
    if extra_status:
        body["status"] = extra_status
    return jsonify(body), 503


# ================================================================= endpoints
@app.get("/health")
def health():
    return jsonify({"status": "UP", "service": "orders", "circuitBreaker": breaker.state})


@app.post("/orders")
def create_order():
    body = request.get_json(silent=True)
    problems = []
    if not isinstance(body, dict):
        problems.append("body must be a JSON object")
        body = {}
    if not is_pos_int(body.get("customerId")):
        problems.append("customerId must be a positive integer")
    items = body.get("items")
    if not isinstance(items, list) or not items:
        problems.append("items must be a non-empty array")
        items = []
    seen = set()
    for n, it in enumerate(items):
        if not isinstance(it, dict) or not is_pos_int(it.get("productId")) or not is_pos_int(it.get("quantity")):
            problems.append(f"items[{n}]: productId and quantity must be positive integers")
        elif it["productId"] in seen:
            problems.append(f"items[{n}]: duplicate productId {it['productId']}")
        else:
            seen.add(it["productId"])
    if not problems and not db().execute("SELECT 1 FROM customers WHERE id=?", (body["customerId"],)).fetchone():
        problems.append(f"customer {body['customerId']} does not exist")
    if problems:
        audit("CREATE_ORDER", "order", "REJECTED_VALIDATION")
        return err(400, "VALIDATION_ERROR", "Invalid order data", details=problems)

    con = db()
    ts = now()
    cur = con.execute("INSERT INTO orders(customer_id,status,total_amount,correlation_id,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                      (body["customerId"], "CREATED", 0, g.corr, ts, ts))
    oid = cur.lastrowid
    for it in items:
        con.execute("INSERT INTO order_items(order_id,product_id,quantity) VALUES(?,?,?)", (oid, it["productId"], it["quantity"]))
    log("business", event="ORDER_CREATED", orderId=oid, status="CREATED")

    # --- synchronous reservation, one call per line item (Lab 5)
    total = 0.0
    for it in con.execute("SELECT * FROM order_items WHERE order_id=? ORDER BY id", (oid,)).fetchall():
        try:
            st, data = call_warehouse(oid, "RESERVE", "POST", "/reservations",
                                      {"orderId": oid, "productId": it["product_id"], "quantity": it["quantity"]})
        except WarehouseUnavailable:
            # compensate whatever was already reserved, then reject the order
            ok = release_reservations(oid)
            set_status(oid, "REJECTED", "WAREHOUSE_UNAVAILABLE", pending=not ok)
            audit("CREATE_ORDER", f"order:{oid}", "WAREHOUSE_UNAVAILABLE")
            return unavailable_response(oid, "REJECTED")
        if st in (200, 201):
            con.execute("UPDATE order_items SET reservation_id=?, product_name=?, price=? WHERE id=?",
                        (data["id"], data["productName"], data["price"], it["id"]))
            total += data["price"] * it["quantity"]
            continue
        # business refusal (409 not enough stock, 404 unknown product, ...) -> REJECTED + compensate earlier lines
        if st == 409:
            reason = f"INSUFFICIENT_STOCK:product {it['product_id']} (available {data.get('available')})"
        elif st == 404:
            reason = f"UNKNOWN_PRODUCT:{it['product_id']}"
        else:
            reason = f"WAREHOUSE_ERROR_{st}"
        ok = release_reservations(oid)          # multi-line orders: free what was reserved before the failing line
        con.execute("UPDATE order_items SET reservation_id=NULL WHERE order_id=?", (oid,)) if ok else None
        set_status(oid, "REJECTED", reason, pending=not ok)
        audit("CREATE_ORDER", f"order:{oid}", "REJECTED")
        return jsonify(order_json(oid)), 201

    con.execute("UPDATE orders SET total_amount=? WHERE id=?", (round(total, 2), oid))
    set_status(oid, "CONFIRMED")
    audit("CREATE_ORDER", f"order:{oid}", "CONFIRMED")
    return jsonify(order_json(oid)), 201


@app.get("/orders/<int:oid>")
def get_order(oid):
    o = order_json(oid)
    if not o:
        return err(404, "ORDER_NOT_FOUND", f"Order {oid} not found")
    return jsonify(o)


@app.get("/orders")
def list_orders():
    q, args = "SELECT id FROM orders WHERE 1=1", []
    if request.args.get("status"):
        q += " AND status=?"
        args.append(request.args["status"])
    if request.args.get("customerId"):
        if not request.args["customerId"].isdigit():
            return err(400, "VALIDATION_ERROR", "customerId must be an integer")
        q += " AND customer_id=?"
        args.append(int(request.args["customerId"]))
    ids = [r["id"] for r in db().execute(q + " ORDER BY id", args).fetchall()]
    return jsonify([order_json(i) for i in ids])


def do_cancel(oid):
    o = db().execute("SELECT status FROM orders WHERE id=?", (oid,)).fetchone()
    if not o:
        return err(404, "ORDER_NOT_FOUND", f"Order {oid} not found")
    if o["status"] not in ("CREATED", "CONFIRMED"):
        audit("CANCEL_ORDER", f"order:{oid}", f"CONFLICT_{o['status']}")
        return err(409, "INVALID_TRANSITION", f"Order in status {o['status']} cannot be cancelled")
    if o["status"] == "CONFIRMED":
        # compensating operation (NOT an automatic rollback): release every reservation
        if not release_reservations(oid):
            audit("CANCEL_ORDER", f"order:{oid}", "COMPENSATION_FAILED")
            log("business", event="COMPENSATION_FAILED", orderId=oid)
            return unavailable_response(oid, o["status"])      # order stays CONFIRMED; cancel can be retried
    set_status(oid, "CANCELLED")
    audit("CANCEL_ORDER", f"order:{oid}", "OK")
    return jsonify(order_json(oid)), 200


@app.put("/orders/<int:oid>/cancel")
def cancel_order(oid):
    return do_cancel(oid)


@app.put("/orders/<int:oid>/status")
def change_status(oid):
    body = request.get_json(silent=True)
    allowed = {"CREATED", "CONFIRMED", "REJECTED", "CANCELLED", "DELIVERED"}
    if not isinstance(body, dict) or body.get("status") not in allowed:
        return err(400, "VALIDATION_ERROR", f"status must be one of {sorted(allowed)}")
    target = body["status"]
    o = db().execute("SELECT status FROM orders WHERE id=?", (oid,)).fetchone()
    if not o:
        return err(404, "ORDER_NOT_FOUND", f"Order {oid} not found")
    if target == "CANCELLED":
        return do_cancel(oid)
    if not (target == "DELIVERED" and o["status"] == "CONFIRMED"):
        audit("CHANGE_STATUS", f"order:{oid}", f"CONFLICT_{o['status']}_TO_{target}")
        return err(409, "INVALID_TRANSITION",
                   f"Transition {o['status']} -> {target} is not allowed (CONFIRMED/REJECTED are set by the system; "
                   f"manual: CONFIRMED->DELIVERED, any cancellable->CANCELLED)")
    # CONFIRMED -> DELIVERED: goods leave the warehouse, so confirm (deduct) every reservation
    for it in db().execute("SELECT * FROM order_items WHERE order_id=?", (oid,)).fetchall():
        try:
            st, _ = call_warehouse(oid, "CONFIRM", "POST", f"/reservations/{it['reservation_id']}/confirm")
        except WarehouseUnavailable:
            return unavailable_response(oid, o["status"])
        if st >= 400:
            return err(502, "WAREHOUSE_ERROR", f"Warehouse refused confirm (HTTP {st})", orderId=oid)
    set_status(oid, "DELIVERED")
    audit("CHANGE_STATUS", f"order:{oid}", "DELIVERED")
    return jsonify(order_json(oid)), 200


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=PORT, threaded=True)
