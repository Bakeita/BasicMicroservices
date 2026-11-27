"""End-to-end verification of all six labs. Starts both services on temp DBs, runs scenarios, prints PASS/FAIL.
Usage: python tests/run_scenarios.py
"""
import concurrent.futures as cf, os, shutil, sqlite3, subprocess, sys, tempfile, time
import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = tempfile.mkdtemp(prefix="sw_")
LOGS = os.path.join(ROOT, "logs")
shutil.rmtree(LOGS, ignore_errors=True)
OS_URL, WH_URL = "http://127.0.0.1:8001", "http://127.0.0.1:8002"
TOKEN = "ordersvc-secret-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
ENV = dict(os.environ, LOG_DIR=LOGS, WH_TIMEOUT="1.0", WH_RETRIES="3", WH_RETRY_DELAY="0.1", CB_THRESHOLD="3", CB_RESET="2")
WH_DB, OS_DB = os.path.join(TMP, "w.db"), os.path.join(TMP, "o.db")
procs = {}
results = []


def start(name):
    env = dict(ENV, DB_PATH=WH_DB if name == "wh" else OS_DB)
    d = "warehouse_service" if name == "wh" else "order_service"
    procs[name] = subprocess.Popen([sys.executable, os.path.join(ROOT, d, "app.py")], env=env,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    url = (WH_URL if name == "wh" else OS_URL) + "/health"
    for _ in range(50):
        try:
            requests.get(url, timeout=0.5)
            return
        except requests.RequestException:
            time.sleep(0.1)
    raise RuntimeError("service did not start: " + name)


def stop(name):
    procs[name].terminate()
    procs[name].wait()


def check(name, cond, info=""):
    results.append(cond)
    print(("  PASS  " if cond else "  FAIL  ") + name + (f"   [{info}]" if info and not cond else ""))


def product(pid):
    return requests.get(f"{WH_URL}/products/{pid}", headers=AUTH).json()


def order(cid, items, **kw):
    return requests.post(f"{OS_URL}/orders", json={"customerId": cid, "items": items}, **kw)


def main():
    env = dict(ENV)
    subprocess.check_call([sys.executable, os.path.join(ROOT, "warehouse_service", "seed.py"), "--reset"], env=dict(env, DB_PATH=WH_DB), stdout=subprocess.DEVNULL)
    subprocess.check_call([sys.executable, os.path.join(ROOT, "order_service", "seed.py"), "--reset"], env=dict(env, DB_PATH=OS_DB), stdout=subprocess.DEVNULL)
    start("wh"); start("os")
    try:
        print("\n== Scenario A: successful order (Lab 5)")
        before = product(2)
        r = order(1, [{"productId": 2, "quantity": 5}], headers={"X-Correlation-Id": "demo-corr-A"})
        o = r.json()
        check("201 and CONFIRMED", r.status_code == 201 and o["status"] == "CONFIRMED", o)
        check("total = price * qty from Warehouse (master of price)", o["totalAmount"] == 5 * 1990.0, o)
        after = product(2)
        check("available -5, reserved +5", after["available"] == before["available"] - 5 and after["reserved"] == before["reserved"] + 5, after)
        check("GET /orders/{id} returns the same order", requests.get(f"{OS_URL}/orders/{o['id']}").json()["status"] == "CONFIRMED")
        A = o["id"]

        print("\n== Scenario B: insufficient stock -> REJECTED, nothing reserved")
        before = product(5)
        o = order(1, [{"productId": 5, "quantity": 2}]).json()
        check("REJECTED with reason", o["status"] == "REJECTED" and o["rejectReason"].startswith("INSUFFICIENT_STOCK"), o)
        check("stock unchanged", product(5) == before)

        print("\n== Scenario C: cancel confirmed order -> release (compensation)")
        r = requests.put(f"{OS_URL}/orders/{A}/cancel")
        check("200 CANCELLED", r.status_code == 200 and r.json()["status"] == "CANCELLED", r.text)
        check("stock returned", product(2)["reserved"] == 0 and product(2)["available"] == 50)
        check("cancelling again -> 409", requests.put(f"{OS_URL}/orders/{A}/cancel").status_code == 409)

        print("\n== Scenario D: multi-line order, 2nd line fails -> 1st line released")
        o = order(2, [{"productId": 1, "quantity": 2}, {"productId": 5, "quantity": 9}]).json()
        check("REJECTED", o["status"] == "REJECTED", o)
        check("laptop reservation rolled back by compensation", product(1)["reserved"] == 0 and not o["compensationPending"], product(1))

        print("\n== Scenario E: delivery -> confirm -> stock deducted")
        o = order(2, [{"productId": 4, "quantity": 1}]).json()
        r = requests.put(f"{OS_URL}/orders/{o['id']}/status", json={"status": "DELIVERED"})
        p = product(4)
        check("DELIVERED, quantity 3->2, reserved 0", r.json()["status"] == "DELIVERED" and p["quantity"] == 2 and p["reserved"] == 0, p)
        check("invalid transition DELIVERED->CONFIRMED -> 409", requests.put(f"{OS_URL}/orders/{o['id']}/status", json={"status": "CONFIRMED"}).status_code == 409)

        print("\n== Scenario F: validation and errors (Labs 3, 6)")
        check("quantity 0 -> 400", order(1, [{"productId": 1, "quantity": 0}]).status_code == 400)
        check("empty items -> 400", order(1, []).status_code == 400)
        check("unknown customer -> 400", order(99, [{"productId": 1, "quantity": 1}]).status_code == 400)
        check("duplicate product lines -> 400", order(1, [{"productId": 1, "quantity": 1}, {"productId": 1, "quantity": 1}]).status_code == 400)
        check("unknown order -> 404", requests.get(f"{OS_URL}/orders/9999").status_code == 404)
        check("bad status value -> 400", requests.put(f"{OS_URL}/orders/{A}/status", json={"status": "FLYING"}).status_code == 400)
        check("warehouse: no token -> 401", requests.get(f"{WH_URL}/products").status_code == 401)
        check("warehouse: wrong token -> 401", requests.get(f"{WH_URL}/products", headers={"Authorization": "Bearer nope"}).status_code == 401)
        check("warehouse: qty<=0 -> 400", requests.post(f"{WH_URL}/reservations", headers=AUTH, json={"orderId": 1, "productId": 1, "quantity": -3}).status_code == 400)
        check("warehouse: unknown product -> 404", requests.get(f"{WH_URL}/products/777", headers=AUTH).status_code == 404)

        print("\n== Scenario G: idempotent reserve + no oversell under concurrency (Warehouse)")
        body = {"orderId": 500, "productId": 2, "quantity": 3}
        r1 = requests.post(f"{WH_URL}/reservations", headers=AUTH, json=body)
        r2 = requests.post(f"{WH_URL}/reservations", headers=AUTH, json=body)
        check("replay returns same reservation (201 then 200)", (r1.status_code, r2.status_code) == (201, 200) and r1.json()["id"] == r2.json()["id"])
        check("replay did not double-reserve", product(2)["reserved"] == 3)
        requests.post(f"{WH_URL}/reservations/{r1.json()['id']}/release", headers=AUTH)
        before = product(5)  # headset: 1 available
        def race(i):
            return requests.post(f"{WH_URL}/reservations", headers=AUTH, json={"orderId": 1000 + i, "productId": 5, "quantity": 1}).status_code
        with cf.ThreadPoolExecutor(8) as ex:
            codes = list(ex.map(race, range(8)))
        check("8 parallel requests for the last unit: exactly one 201", codes.count(201) == 1 and codes.count(409) == 7, codes)
        check("reserved never exceeds quantity", product(5)["reserved"] == 1)

        print("\n== Scenario H: correlationId across both services + integration_log (Lab 5)")
        time.sleep(0.2)
        olog = open(os.path.join(LOGS, "orders.log"), encoding="utf-8").read()
        wlog = open(os.path.join(LOGS, "warehouse.log"), encoding="utf-8").read()
        check("demo-corr-A in Order logs", "demo-corr-A" in olog)
        check("demo-corr-A in Warehouse logs", "demo-corr-A" in wlog)
        con = sqlite3.connect(OS_DB)
        n = con.execute("SELECT COUNT(*) FROM integration_log WHERE correlation_id='demo-corr-A' AND outcome='OK'").fetchone()[0]
        check("integration_log has the call with request/response/status/duration", n >= 1)
        check("request log has timestamp/endpoint/status/duration", '"durationMs"' in wlog and '"endpoint"' in wlog and '"status"' in wlog and '"timestamp"' in wlog)
        check("business events logged (reserve, refusal, deduct)", all(k in wlog for k in ("RESERVE_CREATED", "RESERVE_REFUSED_INSUFFICIENT_STOCK", "STOCK_DEDUCTED")))
        wcon = sqlite3.connect(WH_DB)
        ops = {r[0] for r in wcon.execute("SELECT DISTINCT operation FROM stock_log")}
        check("stock_log has RESERVE, RELEASE, DEDUCT", ops == {"RESERVE", "RELEASE", "DEDUCT"}, ops)
        check("audit_log records denied (no token) calls", wcon.execute("SELECT COUNT(*) FROM audit_log WHERE result='DENIED_UNAUTHENTICATED'").fetchone()[0] >= 2)

        print("\n== Scenario I: Warehouse outage -> retry -> circuit breaker -> fallback -> recovery (Lab 6)")
        stop("wh")
        t = time.perf_counter(); r = order(1, [{"productId": 2, "quantity": 1}]); first = time.perf_counter() - t
        check("1st call: 503 after retries, order REJECTED", r.status_code == 503 and r.json()["error"] == "WAREHOUSE_UNAVAILABLE" and r.json()["status"] == "REJECTED", r.text)
        attempts = con.execute("SELECT COUNT(*) FROM integration_log WHERE order_id=? AND operation='RESERVE'", (r.json()["orderId"],)).fetchone()[0]
        check("retry happened (3 attempts logged)", attempts == 3, attempts)
        check("breaker is OPEN", requests.get(f"{OS_URL}/health").json()["circuitBreaker"] == "OPEN")
        t = time.perf_counter(); r = order(1, [{"productId": 2, "quantity": 1}]); fast = time.perf_counter() - t
        check("2nd call fails immediately with clear message", r.status_code == 503 and "temporarily unavailable" in r.json()["message"] and fast < 0.3, f"{fast:.3f}s")
        start("wh"); time.sleep(2.2)            # CB_RESET=2s -> half-open
        r = order(1, [{"productId": 2, "quantity": 1}])
        check("after recovery the half-open trial succeeds and breaker CLOSES", r.status_code == 201 and r.json()["status"] == "CONFIRMED" and
              requests.get(f"{OS_URL}/health").json()["circuitBreaker"] == "CLOSED", r.text)
        check("4xx (insufficient stock) is NOT retried", order(1, [{"productId": 5, "quantity": 5}]).json()["status"] == "REJECTED" and
              con.execute("SELECT MAX(attempt) FROM integration_log WHERE outcome='REJECTED_BY_WAREHOUSE'").fetchone()[0] == 1)
    finally:
        for n in list(procs):
            stop(n)
        shutil.rmtree(TMP, ignore_errors=True)
    ok = sum(results)
    print(f"\nRESULT: {ok}/{len(results)} checks passed")
    sys.exit(0 if ok == len(results) else 1)


if __name__ == "__main__":
    main()
