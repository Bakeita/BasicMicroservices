"""Warehouse Service (Labs 4-6): master of products, prices, stock and reservations.
Flask + sqlite3. Contract-first: see openapi/warehouse.yaml.
"""
import json, logging, os, sqlite3, sys, time, uuid
from datetime import datetime, timezone
from flask import Flask, g, jsonify, request

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DB_PATH", os.path.join(HERE, "warehouse.db"))
LOG_DIR = os.environ.get("LOG_DIR", os.path.join(HERE, "..", "logs"))
PORT = int(os.environ.get("PORT", "8002"))
# Lab 6: service-to-service auth. token -> caller name
TOKENS = {os.environ.get("ORDER_SERVICE_TOKEN", "ordersvc-secret-token"): "order-service"}

app = Flask(__name__)
app.json.ensure_ascii = False
app.json.sort_keys = False

# ---------------------------------------------------------------- logging (Lab 4)
os.makedirs(LOG_DIR, exist_ok=True)
_logger = logging.getLogger("warehouse")
_logger.setLevel(logging.INFO)
_logger.handlers.clear()
for h in (logging.StreamHandler(sys.stdout), logging.FileHandler(os.path.join(LOG_DIR, "warehouse.log"), encoding="utf-8")):
    h.setFormatter(logging.Formatter("%(message)s"))
    _logger.addHandler(h)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def log(kind, **fields):
    """Structured JSON log line. kind: request | business | audit"""
    rec = {"timestamp": now(), "service": "warehouse", "type": kind,
           "correlationId": getattr(g, "corr", None)}
    rec.update(fields)
    _logger.info(json.dumps(rec, ensure_ascii=False))


# ---------------------------------------------------------------- db
def db():
    if "db" not in g:
        con = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)  # manual transactions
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
                     (getattr(g, "actor", None), action, resource, result, g.corr, now()))
    except sqlite3.Error:
        pass
    log("audit", actor=getattr(g, "actor", None), action=action, resource=resource, result=result)


def err(status, code, message, **extra):
    body = {"error": code, "message": message}
    body.update(extra)
    return jsonify(body), status


# ---------------------------------------------------------------- hooks: correlation id, auth, request log
@app.before_request
def before():
    g.t0 = time.perf_counter()
    g.corr = request.headers.get("X-Correlation-Id") or str(uuid.uuid4())
    g.actor = None
    if request.path == "/health":
        return None
    auth = request.headers.get("Authorization", "")
    token = auth[7:].strip() if auth.startswith("Bearer ") else None
    if token not in TOKENS:                                  # Lab 6: reject unauthenticated calls
        audit(f"{request.method} {request.path}", request.path, "DENIED_UNAUTHENTICATED")
        return err(401, "UNAUTHORIZED", "Missing or invalid Bearer token")
    g.actor = TOKENS[token]
    return None


@app.after_request
def after(resp):
    resp.headers["X-Correlation-Id"] = g.get("corr", "")
    if request.path != "/health":
        log("request", method=request.method, endpoint=request.path, status=resp.status_code,
            durationMs=round((time.perf_counter() - g.t0) * 1000, 2), actor=g.get("actor"))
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


# ---------------------------------------------------------------- helpers
def product_json(r):
    return {"id": r["id"], "name": r["name"], "price": r["price"], "quantity": r["quantity"],
            "reserved": r["reserved"], "available": r["quantity"] - r["reserved"]}


def reservation_json(r, product=None):
    p = product or db().execute("SELECT name, price FROM products WHERE id=?", (r["product_id"],)).fetchone()
    return {"id": r["id"], "orderId": r["order_id"], "productId": r["product_id"],
            "productName": p["name"], "price": p["price"], "quantity": r["quantity"],
            "status": r["status"], "createdAt": r["created_at"], "updatedAt": r["updated_at"]}


def is_pos_int(v):
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


# ---------------------------------------------------------------- endpoints
@app.get("/health")
def health():
    return jsonify({"status": "UP", "service": "warehouse"})


@app.get("/products")
def list_products():
    rows = db().execute("SELECT * FROM products ORDER BY id").fetchall()
    audit("LIST_PRODUCTS", "/products", "OK")
    return jsonify([product_json(r) for r in rows])


@app.get("/products/<int:pid>")
def get_product(pid):
    r = db().execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
    if not r:
        audit("GET_PRODUCT", f"product:{pid}", "NOT_FOUND")
        return err(404, "PRODUCT_NOT_FOUND", f"Product {pid} not found")
    return jsonify(product_json(r))


@app.post("/reservations")
def reserve():
    body = request.get_json(silent=True)
    if not isinstance(body, dict) or not all(is_pos_int(body.get(k)) for k in ("orderId", "productId", "quantity")):
        audit("RESERVE", "reservation", "REJECTED_VALIDATION")
        return err(400, "VALIDATION_ERROR", "orderId, productId and quantity must be positive integers")
    oid, pid, qty = body["orderId"], body["productId"], body["quantity"]
    con = db()
    con.execute("BEGIN IMMEDIATE")          # serialises writers: no oversell on concurrent requests
    try:
        live = con.execute("SELECT * FROM reservations WHERE order_id=? AND product_id=? AND status IN ('RESERVED','CONFIRMED')",
                           (oid, pid)).fetchone()
        if live:                             # idempotent replay (retry after timeout)
            con.execute("COMMIT")
            log("business", event="RESERVE_REPLAY", orderId=oid, productId=pid, reservationId=live["id"])
            return jsonify(reservation_json(live)), 200
        p = con.execute("SELECT * FROM products WHERE id=?", (pid,)).fetchone()
        if not p:
            con.execute("ROLLBACK")
            audit("RESERVE", f"order:{oid}/product:{pid}", "PRODUCT_NOT_FOUND")
            return err(404, "PRODUCT_NOT_FOUND", f"Product {pid} not found")
        available = p["quantity"] - p["reserved"]
        if qty > available:
            con.execute("ROLLBACK")
            log("business", event="RESERVE_REFUSED_INSUFFICIENT_STOCK", orderId=oid, productId=pid,
                requested=qty, available=available)
            audit("RESERVE", f"order:{oid}/product:{pid}", "INSUFFICIENT_STOCK")
            return err(409, "INSUFFICIENT_STOCK", f"Only {available} item(s) available",
                       productId=pid, requested=qty, available=available)
        ts = now()
        con.execute("UPDATE products SET reserved = reserved + ? WHERE id=?", (qty, pid))
        cur = con.execute("INSERT INTO reservations(order_id,product_id,quantity,status,created_at,updated_at) VALUES(?,?,?,?,?,?)",
                          (oid, pid, qty, "RESERVED", ts, ts))
        rid = cur.lastrowid
        con.execute("INSERT INTO stock_log(product_id,reservation_id,operation,quantity,correlation_id,created_at) VALUES(?,?,?,?,?,?)",
                    (pid, rid, "RESERVE", qty, g.corr, ts))
        con.execute("COMMIT")
    except sqlite3.Error:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    log("business", event="RESERVE_CREATED", orderId=oid, productId=pid, quantity=qty, reservationId=rid)
    audit("RESERVE", f"reservation:{rid}", "OK")
    r = con.execute("SELECT * FROM reservations WHERE id=?", (rid,)).fetchone()
    return jsonify(reservation_json(r, p)), 201


def _transition(rid, target):
    """release / confirm. Idempotent when already in target state; 409 on conflicting state."""
    con = db()
    con.execute("BEGIN IMMEDIATE")
    try:
        r = con.execute("SELECT * FROM reservations WHERE id=?", (rid,)).fetchone()
        if not r:
            con.execute("ROLLBACK")
            audit(target, f"reservation:{rid}", "NOT_FOUND")
            return err(404, "RESERVATION_NOT_FOUND", f"Reservation {rid} not found")
        if r["status"] == target:
            con.execute("COMMIT")
            return jsonify(reservation_json(r)), 200
        if r["status"] != "RESERVED":
            con.execute("ROLLBACK")
            audit(target, f"reservation:{rid}", f"CONFLICT_{r['status']}")
            return err(409, "INVALID_STATE", f"Reservation is {r['status']}, cannot become {target}")
        ts = now()
        if target == "RELEASED":
            con.execute("UPDATE products SET reserved = reserved - ? WHERE id=?", (r["quantity"], r["product_id"]))
            op = "RELEASE"
        else:   # CONFIRMED: goods physically leave the warehouse
            con.execute("UPDATE products SET reserved = reserved - ?, quantity = quantity - ? WHERE id=?",
                        (r["quantity"], r["quantity"], r["product_id"]))
            op = "DEDUCT"
        con.execute("UPDATE reservations SET status=?, updated_at=? WHERE id=?", (target, ts, rid))
        con.execute("INSERT INTO stock_log(product_id,reservation_id,operation,quantity,correlation_id,created_at) VALUES(?,?,?,?,?,?)",
                    (r["product_id"], rid, op, r["quantity"], g.corr, ts))
        con.execute("COMMIT")
    except sqlite3.Error:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    log("business", event="RESERVATION_RELEASED" if target == "RELEASED" else "STOCK_DEDUCTED",
        reservationId=rid, orderId=r["order_id"], productId=r["product_id"], quantity=r["quantity"])
    audit(target, f"reservation:{rid}", "OK")
    return jsonify(reservation_json(con.execute("SELECT * FROM reservations WHERE id=?", (rid,)).fetchone())), 200


@app.post("/reservations/<int:rid>/release")
def release(rid):
    return _transition(rid, "RELEASED")


@app.post("/reservations/<int:rid>/confirm")
def confirm(rid):
    return _transition(rid, "CONFIRMED")


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=PORT, threaded=True)
