"""Generates Postman v2.1 collections (run: python build_collections.py)."""
import json, os
HERE = os.path.dirname(os.path.abspath(__file__))
SCHEMA = "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"


def req(name, method, path, tests, body=None, auth=False, headers=None, examples=None, base="{{baseUrl}}"):
    hdr = [{"key": "Content-Type", "value": "application/json"}] if body is not None else []
    hdr += [{"key": k, "value": v} for k, v in (headers or {}).items()]
    r = {"method": method, "header": hdr, "url": {"raw": base + path, "host": [base], "path": [p for p in path.split("/") if p]}}
    if auth:
        r["auth"] = {"type": "bearer", "bearer": [{"key": "token", "value": "{{token}}", "type": "string"}]}
    if body is not None:
        r["body"] = {"mode": "raw", "raw": json.dumps(body, indent=2), "options": {"raw": {"language": "json"}}}
    item = {"name": name, "request": r,
            "event": [{"listen": "test", "script": {"type": "text/javascript", "exec": tests}}]}
    if examples:
        item["response"] = [{"name": n, "originalRequest": r, "status": s, "code": c, "header": [{"key": "Content-Type", "value": "application/json"}],
                             "body": json.dumps(b, indent=2)} for n, s, c, b in examples]
    return item


def status_test(code, extra=()):
    return [f'pm.test("status is {code}", () => pm.response.to.have.status({code}));'] + list(extra)


def coll(name, variables, items, desc=""):
    return {"info": {"name": name, "description": desc, "schema": SCHEMA},
            "variable": [{"key": k, "value": v} for k, v in variables.items()], "item": items}


ORDER_SHAPE = ['const o = pm.response.json();',
               'pm.test("Order has required fields", () => { pm.expect(o).to.include.keys("id","customerId","status","totalAmount","items"); });',
               'pm.test("status is a known value", () => pm.expect(["CREATED","CONFIRMED","REJECTED","CANCELLED","DELIVERED"]).to.include(o.status));',
               'pm.test("items have productId and quantity", () => o.items.forEach(i => { pm.expect(i.productId).to.be.a("number"); pm.expect(i.quantity).to.be.a("number"); }));']
ERR_SHAPE = ['pm.test("error body has error + message", () => { const e = pm.response.json(); pm.expect(e).to.include.keys("error","message"); });']

ex_order = {"id": 1, "customerId": 1, "status": "CONFIRMED", "totalAmount": 9950.0, "rejectReason": None, "compensationPending": False,
            "items": [{"productId": 2, "productName": "Wireless mouse", "price": 1990.0, "quantity": 5, "reservationId": 1}]}

order_items = [
    req("Create order (success)", "POST", "/orders",
        status_test(201, ORDER_SHAPE + ['pm.collectionVariables.set("orderId", pm.response.json().id);',
                                        'pm.test("CONFIRMED", () => pm.expect(pm.response.json().status).to.eql("CONFIRMED"));']),
        {"customerId": 1, "items": [{"productId": 2, "quantity": 5}]},
        examples=[("201 CONFIRMED", "Created", 201, ex_order)]),
    req("Create order (invalid: quantity 0)", "POST", "/orders", status_test(400, ERR_SHAPE),
        {"customerId": 1, "items": [{"productId": 2, "quantity": 0}]},
        examples=[("400 validation", "Bad Request", 400, {"error": "VALIDATION_ERROR", "message": "Invalid order data",
                                                          "details": ["items[0]: productId and quantity must be positive integers"]})]),
    req("Get order by id", "GET", "/orders/{{orderId}}", status_test(200, ORDER_SHAPE)),
    req("Get order (not found)", "GET", "/orders/999999", status_test(404, ERR_SHAPE),
        examples=[("404", "Not Found", 404, {"error": "ORDER_NOT_FOUND", "message": "Order 999999 not found"})]),
    req("List orders", "GET", "/orders", status_test(200, ['pm.test("is array", () => pm.expect(pm.response.json()).to.be.an("array"));'])),
    req("Change status -> DELIVERED", "PUT", "/orders/{{orderId}}/status", status_test(200, ['pm.test("DELIVERED", () => pm.expect(pm.response.json().status).to.eql("DELIVERED"));']),
        {"status": "DELIVERED"}),
    req("Change status (invalid value)", "PUT", "/orders/{{orderId}}/status", status_test(400, ERR_SHAPE), {"status": "FLYING"}),
    req("Change status (not allowed: DELIVERED -> CONFIRMED)", "PUT", "/orders/{{orderId}}/status", status_test(409, ERR_SHAPE), {"status": "CONFIRMED"}),
    req("Create order to cancel", "POST", "/orders",
        status_test(201, ['pm.collectionVariables.set("orderId", pm.response.json().id);']), {"customerId": 1, "items": [{"productId": 2, "quantity": 1}]}),
    req("Cancel order", "PUT", "/orders/{{orderId}}/cancel",
        status_test(200, ['pm.test("CANCELLED", () => pm.expect(pm.response.json().status).to.eql("CANCELLED"));'])),
    req("Cancel order (already cancelled)", "PUT", "/orders/{{orderId}}/cancel", status_test(409, ERR_SHAPE)),
    req("Cancel order (not found)", "PUT", "/orders/999999/cancel", status_test(404, ERR_SHAPE)),
]
wh_items = [
    req("List products", "GET", "/products", status_test(200, ['pm.test("each has available = quantity - reserved", () => pm.response.json().forEach(p => pm.expect(p.available).to.eql(p.quantity - p.reserved)));']), auth=True),
    req("Get product", "GET", "/products/2", status_test(200, ['pm.collectionVariables.set("stockBefore", pm.response.json().available);']), auth=True),
    req("Get product (not found)", "GET", "/products/777", status_test(404, ERR_SHAPE), auth=True),
    req("Reserve (success)", "POST", "/reservations",
        status_test(201, ['const r = pm.response.json(); pm.collectionVariables.set("reservationId", r.id);',
                          'pm.test("status RESERVED", () => pm.expect(r.status).to.eql("RESERVED"));']),
        {"orderId": 9001, "productId": 2, "quantity": 4}, auth=True),
    req("Product after reserve", "GET", "/products/2", status_test(200, [
        'pm.test("available decreased by 4", () => pm.expect(pm.response.json().available).to.eql(pm.collectionVariables.get("stockBefore") - 4));']), auth=True),
    req("Reserve (replay is idempotent)", "POST", "/reservations", status_test(200, [
        'pm.test("same reservation id", () => pm.expect(pm.response.json().id).to.eql(Number(pm.collectionVariables.get("reservationId"))));']),
        {"orderId": 9001, "productId": 2, "quantity": 4}, auth=True),
    req("Reserve (insufficient stock)", "POST", "/reservations", status_test(409, ['pm.test("reports available", () => pm.expect(pm.response.json()).to.have.property("available"));']),
        {"orderId": 9002, "productId": 5, "quantity": 999}, auth=True,
        examples=[("409", "Conflict", 409, {"error": "INSUFFICIENT_STOCK", "message": "Only 1 item(s) available", "productId": 5, "requested": 999, "available": 1})]),
    req("Reserve (invalid quantity)", "POST", "/reservations", status_test(400, ERR_SHAPE), {"orderId": 9003, "productId": 2, "quantity": -1}, auth=True),
    req("Reserve (no token)", "POST", "/reservations", status_test(401, ERR_SHAPE), {"orderId": 9004, "productId": 2, "quantity": 1}),
    req("Release reservation", "POST", "/reservations/{{reservationId}}/release", status_test(200, [
        'pm.test("RELEASED", () => pm.expect(pm.response.json().status).to.eql("RELEASED"));']), auth=True),
    req("Confirm after release (conflict)", "POST", "/reservations/{{reservationId}}/confirm", status_test(409, ERR_SHAPE), auth=True),
    req("Reserve again + confirm", "POST", "/reservations", status_test(201, ['pm.collectionVariables.set("reservationId", pm.response.json().id);']),
        {"orderId": 9005, "productId": 2, "quantity": 1}, auth=True),
    req("Confirm reservation (deduct)", "POST", "/reservations/{{reservationId}}/confirm", status_test(200, [
        'pm.test("CONFIRMED", () => pm.expect(pm.response.json().status).to.eql("CONFIRMED"));']), auth=True),
    req("Release unknown reservation", "POST", "/reservations/999999/release", status_test(404, ERR_SHAPE), auth=True),
]
scen = [
    {"name": "1. Success", "item": [
        req("Stock before", "GET", "/products/1", status_test(200, ['pm.collectionVariables.set("before", pm.response.json().available);']), auth=True, base="{{warehouseUrl}}"),
        req("Create order (2 laptops)", "POST", "/orders", status_test(201, [
            'const o = pm.response.json(); pm.collectionVariables.set("orderId", o.id);',
            'pm.test("CONFIRMED", () => pm.expect(o.status).to.eql("CONFIRMED"));']),
            {"customerId": 1, "items": [{"productId": 1, "quantity": 2}]}, headers={"X-Correlation-Id": "postman-success"}, base="{{orderUrl}}"),
        req("Stock after", "GET", "/products/1", status_test(200, [
            'pm.test("available -2", () => pm.expect(pm.response.json().available).to.eql(pm.collectionVariables.get("before") - 2));']), auth=True, base="{{warehouseUrl}}")]},
    {"name": "2. Insufficient stock", "item": [
        req("Create order (10 headsets)", "POST", "/orders", status_test(201, [
            'const o = pm.response.json();',
            'pm.test("REJECTED", () => pm.expect(o.status).to.eql("REJECTED"));',
            'pm.test("reason mentions stock", () => pm.expect(o.rejectReason).to.include("INSUFFICIENT_STOCK"));']),
            {"customerId": 1, "items": [{"productId": 5, "quantity": 10}]}, headers={"X-Correlation-Id": "postman-shortage"}, base="{{orderUrl}}")]},
    {"name": "3. Cancel confirmed order", "item": [
        req("Cancel order from scenario 1", "PUT", "/orders/{{orderId}}/cancel", status_test(200, [
            'pm.test("CANCELLED", () => pm.expect(pm.response.json().status).to.eql("CANCELLED"));']), headers={"X-Correlation-Id": "postman-cancel"}, base="{{orderUrl}}"),
        req("Stock restored", "GET", "/products/1", status_test(200, [
            'pm.test("available back to initial", () => pm.expect(pm.response.json().available).to.eql(pm.collectionVariables.get("before")));']), auth=True, base="{{warehouseUrl}}")]},
    {"name": "4. Security and validation", "item": [
        req("Warehouse without token", "GET", "/products", status_test(401), base="{{warehouseUrl}}"),
        req("Warehouse wrong token", "GET", "/products", status_test(401), headers={"Authorization": "Bearer wrong"}, base="{{warehouseUrl}}"),
        req("Order with invalid data", "POST", "/orders", status_test(400), {"customerId": 1, "items": []}, base="{{orderUrl}}")]},
    {"name": "5. Resilience (manual: stop Warehouse first)", "item": [
        req("Order while Warehouse is DOWN (1st: retries, then breaker opens)", "POST", "/orders", status_test(503, [
            'pm.test("clear message", () => pm.expect(pm.response.json().message).to.include("temporarily unavailable"));']),
            {"customerId": 1, "items": [{"productId": 2, "quantity": 1}]}, base="{{orderUrl}}"),
        req("Order again (breaker OPEN -> immediate fallback)", "POST", "/orders", status_test(503, [
            'pm.test("fast fail", () => pm.expect(pm.response.responseTime).to.be.below(300));']),
            {"customerId": 1, "items": [{"productId": 2, "quantity": 1}]}, base="{{orderUrl}}")]},
]
out = {
    "Order_Service_API.postman_collection.json": coll("Order Service API", {"baseUrl": "http://127.0.0.1:8001", "orderId": ""}, order_items,
        "Lab 3. Run in Collection Runner: start Order+Warehouse first (python tests/run_scenarios.py shows the same checks)."),
    "Warehouse_Service_API.postman_collection.json": coll("Warehouse Service API", {"baseUrl": "http://127.0.0.1:8002", "token": "ordersvc-secret-token", "reservationId": "", "stockBefore": ""}, wh_items,
        "Lab 4. Bearer token is the service-to-service API key."),
    "Full_Scenarios.postman_collection.json": coll("Smart Warehouse - full scenarios", {"orderUrl": "http://127.0.0.1:8001", "warehouseUrl": "http://127.0.0.1:8002",
        "token": "ordersvc-secret-token", "orderId": "", "before": ""}, scen, "Labs 5-6. Run folders 1-4 in order; folder 5 needs the Warehouse process stopped."),
}
for fn, c in out.items():
    json.dump(c, open(os.path.join(HERE, fn), "w", encoding="utf-8"), indent=2, ensure_ascii=False)
    print("written", fn, sum(len(i.get("item", [i])) for i in c["item"]), "items")
