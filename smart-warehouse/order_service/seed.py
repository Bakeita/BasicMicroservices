"""Seed script for Order DB: python seed.py [--reset]"""
import os, sqlite3, sys

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.environ.get("DB_PATH", os.path.join(HERE, "orders.db"))

def main():
    if "--reset" in sys.argv and os.path.exists(DB):
        os.remove(DB)
    con = sqlite3.connect(DB)
    con.executescript(open(os.path.join(HERE, "schema.sql"), encoding="utf-8").read())
    if con.execute("SELECT COUNT(*) FROM customers").fetchone()[0] == 0:
        con.executemany("INSERT INTO customers(name,email) VALUES(?,?)",
                        [("Ivan Petrov", "ivan@example.com"), ("Anna Smirnova", "anna@example.com")])
        con.commit()
    print("orders db ready ->", DB)

if __name__ == "__main__":
    main()
