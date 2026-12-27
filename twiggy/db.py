import json
import os
import sqlite3
import threading
from contextlib import contextmanager

from . import seed

SCHEMA = """
CREATE TABLE IF NOT EXISTS restaurants(id TEXT PRIMARY KEY, name TEXT, city TEXT, area TEXT, lat REAL, lng REAL,
  cuisines TEXT, rating REAL, is_open INT, description TEXT);
CREATE TABLE IF NOT EXISTS dishes(id TEXT PRIMARY KEY, restaurant_id TEXT REFERENCES restaurants, name TEXT, cuisine TEXT,
  is_veg INT, jain_friendly INT, spice INT, allergens TEXT, price INT, prep_mins INT, rating REAL);
CREATE INDEX IF NOT EXISTS dishes_r ON dishes(restaurant_id);
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, email TEXT UNIQUE, pw TEXT, name TEXT, address TEXT, city TEXT,
  lat REAL, lng REAL, diet TEXT, allergens TEXT, budget INT);
CREATE TABLE IF NOT EXISTS tokens(hash TEXT PRIMARY KEY, user_id INT REFERENCES users, expires REAL);
CREATE TABLE IF NOT EXISTS carts(user_id INT PRIMARY KEY, restaurant_id TEXT, constraints TEXT);
CREATE TABLE IF NOT EXISTS cart_items(user_id INT, dish_id TEXT, qty INT, PRIMARY KEY(user_id, dish_id));
CREATE TABLE IF NOT EXISTS confirmations(id TEXT PRIMARY KEY, user_id INT, fingerprint TEXT, expires REAL, used INT DEFAULT 0);
CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY, user_id INT, restaurant_id TEXT, items TEXT, total INT,
  status TEXT, created REAL, updated REAL, eta_mins INT);
CREATE TABLE IF NOT EXISTS opening_hours(restaurant_id TEXT PRIMARY KEY, opens INT, closes INT);
CREATE TABLE IF NOT EXISTS emergency_contacts(user_id INT PRIMARY KEY, name TEXT, phone TEXT);
CREATE TABLE IF NOT EXISTS dropoffs(order_id TEXT PRIMARY KEY, lat REAL, lng REAL, address TEXT);
"""


class DB:
    def __init__(self, path: str | None = None):
        self.conn = sqlite3.connect(path or os.getenv("DB_PATH", "twiggy.db"), check_same_thread=False,
                                    isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.conn.executescript(SCHEMA)
        if not self.one("SELECT 1 FROM restaurants LIMIT 1"):
            self._seed()

    def _seed(self):
        rs, ds = seed.load()
        with self.tx():
            for r in rs:
                self.run("INSERT INTO restaurants VALUES(?,?,?,?,?,?,?,?,?,?)",
                         r["id"], r["name"], r["city"], r["area"], r["lat"], r["lng"], json.dumps(r["cuisines"]),
                         r["rating"], int(r["is_open"]), r["description"])
                if r["hours"]:
                    self.run("INSERT INTO opening_hours VALUES(?,?,?)", r["id"], *r["hours"])
            for d in ds:
                self.run("INSERT INTO dishes VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                         d["id"], d["restaurant_id"], d["name"], d["cuisine"], int(d["is_veg"]), int(d["jain_friendly"]),
                         d["spice"], None if d["allergens"] is None else json.dumps(d["allergens"]),
                         d["price"], d["prep_mins"], d["rating"])

    @contextmanager
    def tx(self):
        with self.lock:
            if self.conn.in_transaction:
                yield
                return
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            self.conn.execute("COMMIT")

    def run(self, sql, *args):
        with self.lock:
            return self.conn.execute(sql, args)

    def one(self, sql, *args):
        with self.lock:
            row = self.conn.execute(sql, args).fetchone()
            return dict(row) if row else None

    def all(self, sql, *args):
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]
