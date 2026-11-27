"""Seed script for Warehouse DB: python seed.py [--reset]"""
import os, sqlite3, sys

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.environ.get("DB_PATH", os.path.join(HERE, "warehouse.db"))

PRODUCTS = [  # name, price, quantity  (different stock levels, incl. very small ones)
    ("Laptop 14\"", 79990.0, 10),
    ("Wireless mouse", 1990.0, 50),
    ("Mechanical keyboard", 4990.0, 25),
    ("Monitor 27\"", 24990.0, 3),
    ("Headset", 6990.0, 1),
    ("Webcam (sold out)", 3490.0, 0),
]

def main():
    if "--reset" in sys.argv and os.path.exists(DB):
        os.remove(DB)
    con = sqlite3.connect(DB)
    con.executescript(open(os.path.join(HERE, "schema.sql"), encoding="utf-8").read())
    if con.execute("SELECT COUNT(*) FROM products").fetchone()[0] == 0:
        con.executemany("INSERT INTO products(name,price,quantity) VALUES(?,?,?)", PRODUCTS)
        con.commit()
    print("warehouse seeded:", con.execute("SELECT COUNT(*) FROM products").fetchone()[0], "products ->", DB)

if __name__ == "__main__":
    main()
