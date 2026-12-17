"""
Спільне для всіх частин бота: кнопки меню, адміни, форматування товарів і кошика.
"""
import logging
import os
from html import escape
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, KeyboardButton, ReplyKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder
from dotenv import load_dotenv

import catalog
import db
from config import FREE_DELIVERY_FROM

load_dotenv(override=True)  # налаштування з .env важливіші за змінні терміналу

TZ = ZoneInfo("Europe/Kyiv")

# Telegram id власника/менеджерів через кому в .env: ADMIN_IDS=123456789,987654321
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x}

BTN_CATALOG = "🛍 Каталог"
BTN_CART = "🛒 Кошик"
BTN_INFO = "🚚 Доставка й оплата"
BTN_MANAGER = "🙋 Менеджер"
BTN_ORDERS = "📦 Замовлення"


def is_admin(user_id: int) -> bool:
    return user_id in ADMIN_IDS


def main_menu(user_id: int) -> ReplyKeyboardMarkup:
    rows = [[KeyboardButton(text=BTN_CATALOG), KeyboardButton(text=BTN_CART)],
            [KeyboardButton(text=BTN_INFO), KeyboardButton(text=BTN_MANAGER)]]
    if is_admin(user_id):
        rows.append([KeyboardButton(text=BTN_ORDERS)])
    return ReplyKeyboardMarkup(keyboard=rows, resize_keyboard=True,
                               input_field_placeholder="Напишіть, що шукаєте…")


def money(n: int) -> str:
    return f"{n:,}".replace(",", " ") + " грн"


def product_card(p: catalog.Product) -> str:
    stock = "✅ Є в наявності" if p.available else "⏳ Немає в наявності"
    lines = [f"<b>{escape(p.name)}</b>", f"{escape(p.brand)} · {escape(p.category)}", "",
             f"💰 <b>{money(p.price)}</b>", stock]
    if p.compatible:
        lines.append(f"📱 Підходить: {escape(p.compatible)}")
    if p.description:
        lines += ["", escape(p.description)]
    return "\n".join(lines)


def cart_lines(user_id: int) -> tuple[list[dict], int]:
    """Позиції кошика з актуальними цінами з каталогу. Зниклі з каталогу товари прибирає."""
    items, total = [], 0
    for pid, qty in db.cart_items(user_id).items():
        p = catalog.get(pid)
        if not p:
            db.cart_set(user_id, pid, 0)
            continue
        items.append({"id": pid, "name": p.short(), "price": p.price, "qty": qty, "available": p.available})
        total += p.price * qty
    return items, total


def cart_summary(user_id: int) -> str:
    """Коротко для AI та менеджера."""
    items, total = cart_lines(user_id)
    if not items:
        return ""
    return "; ".join(f"{i['name']} ×{i['qty']}" for i in items) + f" — разом {money(total)}"


def delivery_note(total: int) -> str:
    if total >= FREE_DELIVERY_FROM:
        return "🚚 Доставка: <b>безкоштовно</b>"
    return (f"🚚 Доставка: за тарифами Нової пошти "
            f"(безкоштовно від {money(FREE_DELIVERY_FROM)}, ще {money(FREE_DELIVERY_FROM - total)})")


def items_text(items: list[dict]) -> str:
    return "\n".join(f"• {escape(i['name'])} × {i['qty']} — {money(i['price'] * i['qty'])}" for i in items)


def user_label(user) -> str:
    name = escape(user.full_name or "клієнт")
    return f"{name} (@{user.username})" if user.username else name


def products_keyboard(products: list[catalog.Product]) -> InlineKeyboardBuilder:
    """Кнопка на всю ширину для кожного товару: ціна й назва, натиск відкриває картку з «У кошик»."""
    kb = InlineKeyboardBuilder()
    for p in products:
        mark = "" if p.available else " · немає"
        kb.row(InlineKeyboardButton(text=f"{money(p.price)} · {p.name}{mark}", callback_data=f"p:{p.id}"))
    return kb


async def notify_admins(bot: Bot, text: str, reply_markup=None):
    for admin_id in ADMIN_IDS:
        try:
            await bot.send_message(admin_id, text, reply_markup=reply_markup)
        except Exception as e:
            logging.warning("Не вдалося написати адміну %s: %r", admin_id, e)
