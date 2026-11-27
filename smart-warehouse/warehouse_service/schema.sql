-- Warehouse Service DB (master of products, prices, stock, reservations)
CREATE TABLE IF NOT EXISTS products (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    name      TEXT    NOT NULL,
    price     REAL    NOT NULL CHECK (price >= 0),
    quantity  INTEGER NOT NULL CHECK (quantity >= 0),   -- physically on hand
    reserved  INTEGER NOT NULL DEFAULT 0 CHECK (reserved >= 0),
    CHECK (reserved <= quantity)                         -- available = quantity - reserved
);
CREATE TABLE IF NOT EXISTS reservations (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id   INTEGER NOT NULL,                         -- plain number: NO foreign key to the Order DB
    product_id INTEGER NOT NULL REFERENCES products(id),
    quantity   INTEGER NOT NULL CHECK (quantity > 0),
    status     TEXT    NOT NULL CHECK (status IN ('RESERVED','CONFIRMED','RELEASED')),
    created_at TEXT    NOT NULL,
    updated_at TEXT    NOT NULL
);
-- one live reservation per (order, product) -> makes POST /reservations idempotent (safe retries)
CREATE UNIQUE INDEX IF NOT EXISTS ux_res_live ON reservations(order_id, product_id)
    WHERE status IN ('RESERVED','CONFIRMED');
CREATE TABLE IF NOT EXISTS stock_log (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id     INTEGER NOT NULL REFERENCES products(id),
    reservation_id INTEGER REFERENCES reservations(id),
    operation      TEXT    NOT NULL CHECK (operation IN ('RESERVE','RELEASE','DEDUCT')),
    quantity       INTEGER NOT NULL,
    correlation_id TEXT,
    created_at     TEXT    NOT NULL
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
