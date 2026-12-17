"""
Звʼязок із живою людиною і робота власника:
- «Покликати менеджера»: питання клієнта приходять менеджеру, відповідь — назад клієнту через бота;
- список замовлень і зміна статусу (клієнт отримує сповіщення).
"""
import time
from html import escape

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder

import ai
import db
from common import (ADMIN_IDS, BTN_CART, BTN_CATALOG, BTN_INFO, BTN_MANAGER, BTN_ORDERS, TZ, cart_summary, main_menu, money,
                    notify_admins, user_label)
from config import SHOP

router = Router()
ADMIN = F.from_user.id.in_(ADMIN_IDS)

LIVE_MINUTES = 60
_live: dict[int, float] = {}   # user_id -> до якого часу розмова з менеджером


class AdminReply(StatesGroup):
    text = State()


# ---------- розмова з менеджером ----------

def in_live(user_id: int) -> bool:
    return _live.get(user_id, 0) > time.time()


def end_live_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="↩️ Повернутися до бота", callback_data="mgr:end")
    return kb.as_markup()


def reply_kb(user_id: int):
    kb = InlineKeyboardBuilder()
    kb.button(text="💬 Відповісти", callback_data=f"adm:r:{user_id}")
    return kb.as_markup()


async def call_manager(message: Message, user, bot: Bot, question: str = ""):
    """Передає розмову менеджеру з коротким підсумком: що питав клієнт і що в кошику."""
    _live[user.id] = time.time() + LIVE_MINUTES * 60
    parts = [f"🙋 <b>Клієнт кличе менеджера</b>\n{user_label(user)}"]
    history = ai.history_text(user.id)
    if history:
        parts.append(f"\n<b>Розмова з ботом:</b>\n{escape(history[-1500:])}")
    if question:
        parts.append(f"\n<b>Питання:</b> {escape(question)}")
    cart = cart_summary(user.id)
    if cart:
        parts.append(f"\n🛒 {escape(cart)}")
    await notify_admins(bot, "\n".join(parts), reply_markup=reply_kb(user.id))
    await message.answer(f"Передав менеджеру 🙌 Він відповість тут, у цьому чаті "
                         f"({SHOP['hours']}).\n\nМожете одразу дописати деталі — повідомлення "
                         f"побачить менеджер.", reply_markup=end_live_kb())


@router.message(F.text == BTN_MANAGER)
async def manager_btn(message: Message, state: FSMContext, bot: Bot):
    await state.clear()
    await call_manager(message, message.from_user, bot)


@router.callback_query(F.data == "mgr")
async def manager_cb(call: CallbackQuery, bot: Bot):
    await call.answer()
    await call_manager(call.message, call.from_user, bot)


@router.callback_query(F.data == "mgr:end")
async def end_live(call: CallbackQuery):
    _live.pop(call.from_user.id, None)
    await call.answer()
    await call.message.answer("Добре, знову відповідаю я — бот-консультант 🤖 Напишіть, що шукаєте.",
                              reply_markup=main_menu(call.from_user.id))


async def forward_to_manager(message: Message, bot: Bot):
    """Повідомлення клієнта під час розмови з менеджером."""
    _live[message.from_user.id] = time.time() + LIVE_MINUTES * 60
    await notify_admins(bot, f"💬 {user_label(message.from_user)}:\n{escape(message.text)}",
                        reply_markup=reply_kb(message.from_user.id))
    await message.answer("Передав менеджеру ✅", reply_markup=end_live_kb())


@router.callback_query(ADMIN, F.data.startswith("adm:r:"))
async def admin_reply_start(call: CallbackQuery, state: FSMContext):
    await state.set_state(AdminReply.text)
    await state.update_data(target=int(call.data.split(":")[2]))
    await call.answer()
    await call.message.answer("Напишіть відповідь — я перешлю її клієнту. /cancel — скасувати.")


@router.message(ADMIN, AdminReply.text, Command("cancel"))
async def admin_reply_cancel(message: Message, state: FSMContext):
    await state.clear()
    await message.answer("Скасовано.", reply_markup=main_menu(message.from_user.id))


MENU = {BTN_CART, BTN_CATALOG, BTN_INFO, BTN_MANAGER, BTN_ORDERS}


@router.message(ADMIN, AdminReply.text, F.text, ~F.text.in_(MENU), ~F.text.startswith("/"))
async def admin_reply_send(message: Message, state: FSMContext, bot: Bot):
    target = (await state.get_data())["target"]
    await state.clear()
    try:
        await bot.send_message(target, f"💬 <b>Менеджер {escape(SHOP['name'])}:</b>\n{escape(message.text)}",
                               reply_markup=end_live_kb())
        _live[target] = time.time() + LIVE_MINUTES * 60
        await message.answer("Надіслано клієнту ✅", reply_markup=main_menu(message.from_user.id))
    except Exception:
        await message.answer("Не вдалося надіслати: клієнт, мабуть, заблокував бота.")


# ---------- замовлення (для власника) ----------

CLIENT_NOTICE = {
    "confirmed": "✅ Замовлення №{id} підтверджено! Готуємо до відправки.",
    "sent": "📦 Замовлення №{id} відправлено Новою поштою. Номер ТТН менеджер надішле тут.",
    "cancelled": "Замовлення №{id} скасовано. Якщо це помилка — натисніть «🙋 Менеджер».",
}


def order_admin_kb(order: dict):
    kb = InlineKeyboardBuilder()
    if order["status"] == "new":
        kb.button(text="✅ Підтвердити", callback_data=f"ord:{order['id']}:confirmed")
    if order["status"] in ("new", "confirmed"):
        kb.button(text="📦 Відправлено", callback_data=f"ord:{order['id']}:sent")
        kb.button(text="❌ Скасувати", callback_data=f"ord:{order['id']}:cancelled")
    kb.button(text="💬 Написати клієнту", callback_data=f"adm:r:{order['user_id']}")
    kb.adjust(2)
    return kb.as_markup()


def order_card(o: dict) -> str:
    from shop import order_details
    when = o["created_at"].astimezone(TZ).strftime("%d.%m %H:%M")
    who = f" (@{o['username']})" if o["username"] else ""
    return (f"<b>Замовлення №{o['id']}</b> · {db.STATUSES[o['status']]}\n{when}{who}\n\n" + order_details(o))


@router.message(Command("myid"))
async def my_id(message: Message):
    await message.answer(f"Ваш Telegram id: <code>{message.from_user.id}</code>\n"
                         f"Впишіть його в ADMIN_IDS у файлі .env, щоб отримувати замовлення.")


@router.message(ADMIN, F.text == BTN_ORDERS)
@router.message(ADMIN, Command("orders"))
async def orders_list(message: Message, state: FSMContext):
    await state.clear()
    orders = db.recent_orders(15)
    if not orders:
        await message.answer("Замовлень поки немає.")
        return
    open_sum = sum(o["total"] for o in orders if o["status"] in ("new", "confirmed"))
    lines = ["📦 <b>Останні замовлення</b>", ""]
    kb = InlineKeyboardBuilder()
    for o in orders:
        lines.append(f"№{o['id']} · {db.STATUSES[o['status']]} · {escape(o['name'])} · {money(o['total'])}")
        kb.button(text=f"№{o['id']}", callback_data=f"ord:{o['id']}:show")
    kb.adjust(5)
    lines += ["", f"В роботі на суму: <b>{money(open_sum)}</b>", "Натисніть номер, щоб відкрити."]
    await message.answer("\n".join(lines), reply_markup=kb.as_markup())


@router.callback_query(ADMIN, F.data.startswith("ord:"))
async def order_action(call: CallbackQuery, bot: Bot):
    _, oid, action = call.data.split(":")
    o = db.get_order(int(oid))
    if not o:
        await call.answer("Замовлення не знайдено", show_alert=True)
        return
    if action == "show":
        await call.message.answer(order_card(o), reply_markup=order_admin_kb(o))
        await call.answer()
        return
    if action not in CLIENT_NOTICE or o["status"] in ("sent", "cancelled"):
        await call.answer("Статус уже змінено")
        return
    db.set_status(o["id"], action)
    o = db.get_order(o["id"])
    await call.message.edit_text(order_card(o), reply_markup=order_admin_kb(o))
    await call.answer(db.STATUSES[action])
    try:
        notice = CLIENT_NOTICE[action].format(id=o["id"])
        if action == "confirmed" and o["payment"] == "card":
            notice += "\nРеквізити для оплати менеджер надішле тут, у чаті."
        await bot.send_message(o["user_id"], notice)
    except Exception:
        await call.message.answer("⚠️ Клієнт не отримав сповіщення (заблокував бота).")
