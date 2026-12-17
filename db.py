"""
База даних (SQLite): кошики клієнтів і замовлення.
"""
import json
import os
import sqlite3
from datetime import datetime, timezone

DB_PATH = os.path.join(os.path.dirname(__file__), "shop.db")

STATUSES = {
    "new": "🆕 Нове",
    "confirmed": "✅ Підтверджено",
    "sent": "📦 Відправлено",
    "cancelled": "❌ Скасовано",
}


def _conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    return c


def init():
    with _conn() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS cart (
            user_id INTEGER NOT NULL,
            product_id TEXT NOT NULL,
            qty INTEGER NOT NULL,
            PRIMARY KEY (user_id, product_id)
        );
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            username TEXT,
            name TEXT, phone TEXT, city TEXT, branch TEXT, payment TEXT,
            items TEXT NOT NULL,
            total INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'new',
            created_at TEXT NOT NULL
        );
        """)


# ---------- кошик ----------

def cart_items(user_id: int) -> dict[str, int]:
    with _conn() as c:
        rows = c.execute("SELECT product_id, qty FROM cart WHERE user_id=? ORDER BY rowid", (user_id,))
        return {r["product_id"]: r["qty"] for r in rows}


def cart_set(user_id: int, product_id: str, qty: int):
    with _conn() as c:
        if qty <= 0:
            c.execute("DELETE FROM cart WHERE user_id=? AND product_id=?", (user_id, product_id))
        else:
            c.execute("INSERT INTO cart (user_id, product_id, qty) VALUES (?,?,?) "
                      "ON CONFLICT(user_id, product_id) DO UPDATE SET qty=excluded.qty",
                      (user_id, product_id, qty))


def cart_clear(user_id: int):
    with _conn() as c:
        c.execute("DELETE FROM cart WHERE user_id=?", (user_id,))


# ---------- замовлення ----------

def add_order(user_id: int, username: str | None, info: dict, items: list[dict], total: int) -> int:
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO orders (user_id, username, name, phone, city, branch, payment, items, total, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (user_id, username, info["name"], info["phone"], info["city"], info["branch"], info["payment"],
             json.dumps(items, ensure_ascii=False), total, datetime.now(timezone.utc).isoformat()))
        return cur.lastrowid


def _row(r) -> dict | None:
    if r is None:
        return None
    d = dict(r)
    d["items"] = json.loads(d["items"])
    d["created_at"] = datetime.fromisoformat(d["created_at"])
    return d


def get_order(order_id: int) -> dict | None:
    with _conn() as c:
        return _row(c.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone())


def recent_orders(limit: int = 10, only_open: bool = False) -> list[dict]:
    q = "SELECT * FROM orders"
    if only_open:
        q += " WHERE status IN ('new', 'confirmed')"
    with _conn() as c:
        return [_row(r) for r in c.execute(q + " ORDER BY id DESC LIMIT ?", (limit,))]


def last_order(user_id: int) -> dict | None:
    with _conn() as c:
        return _row(c.execute("SELECT * FROM orders WHERE user_id=? ORDER BY id DESC LIMIT 1",
                              (user_id,)).fetchone())


def set_status(order_id: int, status: str):
    with _conn() as c:
        c.execute("UPDATE orders SET status=? WHERE id=?", (status, order_id))
