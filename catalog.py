"""
Каталог товарів: Google Таблиця (опублікована як CSV) або локальний файл catalog.csv.
Власник змінює ціни й наявність у таблиці — бот підхоплює зміни за кілька хвилин.
"""
import csv
import io
import logging
import os
import time
from dataclasses import dataclass

import aiohttp

from config import CATALOG_REFRESH_SEC

LOCAL_FILE = os.path.join(os.path.dirname(__file__), "catalog.csv")

# Назви колонок у таблиці (можна українською або англійською)
COLUMNS = {
    "id": ["id", "код"],
    "category": ["категорія", "category"],
    "name": ["назва", "name"],
    "brand": ["бренд", "brand"],
    "price": ["ціна", "price"],
    "stock": ["наявність", "stock"],
    "compatible": ["сумісність", "compatible"],
    "description": ["опис", "description"],
}


@dataclass
class Product:
    id: str
    category: str
    name: str
    brand: str
    price: int
    stock: int
    compatible: str
    description: str

    @property
    def available(self) -> bool:
        return self.stock > 0

    def short(self) -> str:
        return f"{self.name} ({self.brand})"


_products: dict[str, Product] = {}
_loaded_at = 0.0


def _num(value) -> int:
    digits = "".join(ch for ch in str(value) if ch.isdigit())
    return int(digits) if digits else 0


def _parse(text: str) -> dict[str, Product]:
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    header = {h.strip().lower(): h for h in (reader.fieldnames or [])}

    def col(row, key):
        for name in COLUMNS[key]:
            if name in header:
                return (row.get(header[name]) or "").strip()
        return ""

    out = {}
    for row in reader:
        pid = col(row, "id")
        name = col(row, "name")
        if not pid or not name:
            continue
        price = _num(col(row, "price"))
        if price <= 0:
            # захист від помилок у таблиці: товар без ціни бот не показує
            logging.warning("Каталог: пропускаю «%s» (%s) — немає коректної ціни", name, pid)
            continue
        out[pid] = Product(pid, col(row, "category") or "Інше", name, col(row, "brand"),
                           price, _num(col(row, "stock")),
                           col(row, "compatible"), col(row, "description"))
    return out


async def refresh(force: bool = False):
    """Перечитує каталог, якщо минуло досить часу. При помилці лишає попередню версію."""
    global _products, _loaded_at
    if not force and _products and time.time() - _loaded_at < CATALOG_REFRESH_SEC:
        return
    url = os.getenv("CATALOG_URL")
    try:
        if url:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s:
                async with s.get(url) as r:
                    r.raise_for_status()
                    text = await r.text(encoding="utf-8")
        else:
            with open(LOCAL_FILE, encoding="utf-8") as f:
                text = f.read()
        parsed = _parse(text)
        if parsed:
            _products = parsed
            _loaded_at = time.time()
            logging.info("Каталог: %s товарів (%s)", len(parsed), "Google Таблиця" if url else "catalog.csv")
    except Exception as e:
        logging.warning("Каталог не оновився, працюю зі старою версією: %r", e)
        _loaded_at = time.time()  # не смикати таблицю на кожне повідомлення


def all_products() -> list[Product]:
    return list(_products.values())


def get(pid: str) -> Product | None:
    return _products.get(pid)


def categories() -> list[str]:
    seen = []
    for p in _products.values():
        if p.category not in seen:
            seen.append(p.category)
    return seen


def in_category(cat: str) -> list[Product]:
    return [p for p in _products.values() if p.category == cat]


def as_text() -> str:
    """Каталог одним текстом для AI: коротко, по рядку на товар."""
    lines = []
    for p in _products.values():
        stock = f"в наявності {p.stock} шт." if p.available else "немає в наявності"
        lines.append(f"[{p.id}] {p.category} | {p.name} | {p.brand} | {p.price} грн | {stock} | "
                     f"сумісність: {p.compatible} | {p.description}")
    return "\n".join(lines)
