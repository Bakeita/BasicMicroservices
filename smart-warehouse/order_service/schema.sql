-- Order Service DB (master of orders)
CREATE TABLE IF NOT EXISTS customers (
    id    INTEGER PRIMARY KEY AUTOINCREMENT,
    name  TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS orders (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id          INTEGER NOT NULL REFERENCES customers(id),
    status               TEXT NOT NULL CHECK (status IN ('CREATED','CONFIRMED','REJECTED','CANCELLED','DELIVERED')),
    total_amount         REAL NOT NULL DEFAULT 0,
    reject_reason        TEXT,
    compensation_pending INTEGER NOT NULL DEFAULT 0,
    correlation_id       TEXT,
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS order_items (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id       INTEGER NOT NULL REFERENCES orders(id),
    product_id     INTEGER NOT NULL,      -- id in Warehouse DB: plain number, NO cross-DB foreign key
    product_name   TEXT,                  -- snapshot, filled from the warehouse answer
    price          REAL,                  -- snapshot (master of price = Warehouse)
    quantity       INTEGER NOT NULL CHECK (quantity > 0),
    reservation_id INTEGER                -- needed for compensation (release by reservation id)
);
CREATE TABLE IF NOT EXISTS integration_log (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id       INTEGER,
    correlation_id TEXT,
    operation      TEXT NOT NULL,         -- RESERVE / RELEASE / CONFIRM
    attempt        INTEGER NOT NULL DEFAULT 1,
    request        TEXT,
    response       TEXT,
    http_status    INTEGER,
    outcome        TEXT NOT NULL,         -- OK / REJECTED_BY_WAREHOUSE / TIMEOUT / ERROR / HTTP_5XX / CIRCUIT_OPEN
    duration_ms    REAL,
    created_at     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    actor          TEXT,
    action         TEXT NOT NULL,
    resource       TEXT,
    result         TEXT NOT NULL,
    correlation_id TEXT,
    created_at     TEXT NOT NULL
);
