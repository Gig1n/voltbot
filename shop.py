"""
Магазин кнопками: каталог → картка товару → кошик → оформлення замовлення.
"""
import re
from html import escape

from aiogram import Bot, F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (CallbackQuery, InlineKeyboardButton, KeyboardButton, Message,
                           ReplyKeyboardMarkup)
from aiogram.utils.keyboard import InlineKeyboardBuilder

import catalog
import db
from common import (BTN_CART, BTN_CATALOG, cart_lines, delivery_note, items_text, main_menu, money,
                    notify_admins, product_card, products_keyboard, user_label)
from config import PAYMENTS

router = Router()


class Checkout(StatesGroup):
    reuse = State()
    name = State()
    phone = State()
    city = State()
    branch = State()
    payment = State()
    confirm = State()


# ---------- каталог ----------

def categories_keyboard():
    kb = InlineKeyboardBuilder()
    for i, cat in enumerate(catalog.categories()):
        count = len(catalog.in_category(cat))
        kb.button(text=f"{cat} ({count})", callback_data=f"cat:{i}")
    kb.adjust(2)
    return kb.as_markup()


CATALOG_TEXT = ("🛍 <b>Каталог</b>\nОберіть категорію.\n\n"
                "Або просто напишіть, що шукаєте — наприклад, <i>«чохол на iPhone 15»</i>.")


@router.message(F.text == BTN_CATALOG)
async def show_catalog(message: Message, state: FSMContext):
    await state.clear()
    await catalog.refresh()
    await message.answer(CATALOG_TEXT, reply_markup=categories_keyboard())


@router.callback_query(F.data == "cats")
async def back_to_catalog(call: CallbackQuery):
    await call.message.edit_text(CATALOG_TEXT, reply_markup=categories_keyboard())
    await call.answer()


@router.callback_query(F.data.startswith("cat:"))
async def show_category(call: CallbackQuery):
    await catalog.refresh()
    cats = catalog.categories()
    idx = int(call.data.split(":")[1])
    if idx >= len(cats):
        await call.answer("Каталог оновився, оберіть ще раз")
        await call.message.edit_text(CATALOG_TEXT, reply_markup=categories_keyboard())
        return
    products = catalog.in_category(cats[idx])
    kb = products_keyboard(products)
    kb.row(InlineKeyboardButton(text="← Усі категорії", callback_data="cats"))
    await call.message.edit_text(f"<b>{escape(cats[idx])}</b>\nНатисніть на товар, щоб побачити деталі й додати в кошик.", reply_markup=kb.as_markup())
    await call.answer()


@router.callback_query(F.data.startswith("p:"))
async def show_product(call: CallbackQuery):
    p = catalog.get(call.data[2:])
    if not p:
        await call.answer("Цього товару вже немає в каталозі", show_alert=True)
        return
    kb = InlineKeyboardBuilder()
    if p.available:
        kb.button(text="🛒 У кошик", callback_data=f"add:{p.id}")
    cats = catalog.categories()
    if p.category in cats:
        kb.button(text=f"← {p.category}", callback_data=f"cat:{cats.index(p.category)}")
    kb.adjust(1)
    await call.message.answer(product_card(p), reply_markup=kb.as_markup())
    await call.answer()


# ---------- кошик ----------

def cart_view(user_id: int):
    items, total = cart_lines(user_id)
    if not items:
        return "🛒 Кошик порожній.\n\nЗазирніть у каталог або напишіть, що шукаєте.", None
    lines = ["🛒 <b>Ваш кошик</b>", ""]
    for i in items:
        warn = " ⚠️ немає в наявності" if not i["available"] else ""
        lines.append(f"• {escape(i['name'])} × {i['qty']} — {money(i['price'] * i['qty'])}{warn}")
    lines += ["", f"Разом: <b>{money(total)}</b>", delivery_note(total)]
    kb = InlineKeyboardBuilder()
    for i in items:
        # назва — окремою кнопкою на всю ширину, щоб не обрізалась; під нею − і +
        kb.row(InlineKeyboardButton(text=f"{catalog.get(i['id']).name} · {i['qty']} шт.",
                                    callback_data=f"p:{i['id']}"))
        kb.row(InlineKeyboardButton(text="− 1", callback_data=f"dec:{i['id']}"),
               InlineKeyboardButton(text="+ 1", callback_data=f"inc:{i['id']}"))
    kb.row(InlineKeyboardButton(text="✅ Оформити замовлення", callback_data="co"))
    kb.row(InlineKeyboardButton(text="🗑 Очистити", callback_data="clr"))
    return "\n".join(lines), kb.as_markup()


@router.message(F.text == BTN_CART)
async def show_cart(message: Message, state: FSMContext):
    await state.clear()
    await catalog.refresh()
    text, kb = cart_view(message.from_user.id)
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data == "cart")
async def show_cart_cb(call: CallbackQuery):
    text, kb = cart_view(call.from_user.id)
    await call.message.answer(text, reply_markup=kb)
    await call.answer()


def add_to_cart(user_id: int, pid: str) -> str:
    """Додає 1 шт. Повертає коротке повідомлення для клієнта."""
    p = catalog.get(pid)
    if not p:
        return "Цього товару вже немає в каталозі"
    if not p.available:
        return "На жаль, зараз немає в наявності"
    qty = db.cart_items(user_id).get(pid, 0)
    if qty >= p.stock:
        return f"У наявності лише {p.stock} шт."
    db.cart_set(user_id, pid, qty + 1)
    return f"Додано в кошик ✅ ({qty + 1} шт.)"


@router.callback_query(F.data.startswith("add:"))
async def add_cb(call: CallbackQuery):
    result = add_to_cart(call.from_user.id, call.data[4:])
    await call.answer(result)
    if result.startswith("Додано"):
        kb = InlineKeyboardBuilder()
        kb.button(text="🛒 Перейти в кошик", callback_data="cart")
        kb.button(text="✅ Оформити", callback_data="co")
        p = catalog.get(call.data[4:])
        await call.message.answer(f"«{escape(p.name)}» у кошику. Продовжуйте вибір або оформлюйте.",
                                  reply_markup=kb.as_markup())


@router.callback_query(F.data.regexp(r"^(inc|dec):"))
async def change_qty(call: CallbackQuery):
    action, pid = call.data.split(":", 1)
    uid = call.from_user.id
    if action == "inc":
        result = add_to_cart(uid, pid)
        if not result.startswith("Додано"):
            await call.answer(result)
            return
    else:
        db.cart_set(uid, pid, db.cart_items(uid).get(pid, 0) - 1)
    text, kb = cart_view(uid)
    await call.message.edit_text(text, reply_markup=kb)
    await call.answer()


@router.callback_query(F.data == "clr")
async def clear_cart(call: CallbackQuery):
    db.cart_clear(call.from_user.id)
    text, kb = cart_view(call.from_user.id)
    await call.message.edit_text(text, reply_markup=kb)
    await call.answer("Кошик очищено")


# ---------- оформлення ----------

PHONE_KB = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="📱 Надіслати мій номер", request_contact=True)]],
                               resize_keyboard=True, one_time_keyboard=True)


def summary_text(user_id: int, info: dict) -> str:
    items, total = cart_lines(user_id)
    return (f"<b>Перевірте замовлення</b>\n\n{items_text(items)}\n\nРазом: <b>{money(total)}</b>\n"
            f"{delivery_note(total)}\n\n"
            f"👤 {escape(info['name'])}, {escape(info['phone'])}\n"
            f"📍 {escape(info['city'])}, Нова пошта: {escape(info['branch'])}\n"
            f"💳 {PAYMENTS[info['payment']]}")


def confirm_kb():
    kb = InlineKeyboardBuilder()
    kb.button(text="✅ Підтвердити замовлення", callback_data="co:ok")
    kb.button(text="✏️ Змінити дані", callback_data="co:edit")
    kb.button(text="❌ Скасувати", callback_data="co:cancel")
    kb.adjust(1)
    return kb.as_markup()


async def start_checkout(message: Message, user_id: int, state: FSMContext):
    """Запускає оформлення. Викликається з кнопки і з AI («оформлюю»)."""
    await state.clear()
    await catalog.refresh()
    items, _ = cart_lines(user_id)
    if not items:
        await message.answer("Кошик порожній — спершу додайте товар 🙂", reply_markup=main_menu(user_id))
        return
    missing = [i["name"] for i in items if not i["available"]]
    if missing:
        await message.answer("Цих товарів зараз немає в наявності, приберіть їх із кошика:\n• "
                             + "\n• ".join(escape(m) for m in missing))
        return
    last = db.last_order(user_id)
    if last:
        info = {k: last[k] for k in ("name", "phone", "city", "branch")}
        await state.update_data(info=info)
        await state.set_state(Checkout.reuse)
        kb = InlineKeyboardBuilder()
        kb.button(text="✅ Так, ці дані", callback_data="co:reuse")
        kb.button(text="✏️ Ввести нові", callback_data="co:edit")
        kb.adjust(1)
        await message.answer(f"Оформлюємо на ті самі дані, що минулого разу?\n\n"
                             f"👤 {escape(info['name'])}, {escape(info['phone'])}\n"
                             f"📍 {escape(info['city'])}, Нова пошта: {escape(info['branch'])}",
                             reply_markup=kb.as_markup())
        return
    await ask_name(message, state)


async def ask_name(message: Message, state: FSMContext):
    await state.set_state(Checkout.name)
    await message.answer("Оформлюємо 📝\n\nЯк вас звати? (імʼя та прізвище для Нової пошти)")


@router.callback_query(F.data == "co")
async def checkout_cb(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await start_checkout(call.message, call.from_user.id, state)


@router.callback_query(F.data == "co:edit")
async def checkout_edit(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await ask_name(call.message, state)


@router.callback_query(Checkout.reuse, F.data == "co:reuse")
async def checkout_reuse(call: CallbackQuery, state: FSMContext):
    await call.answer()
    await ask_payment(call.message, state)


@router.message(Checkout.name, F.text)
async def got_name(message: Message, state: FSMContext):
    name = message.text.strip()
    if len(name) < 3 or len(name) > 60 or any(ch.isdigit() or ch in "/?@" for ch in name):
        await message.answer("Напишіть, будь ласка, імʼя та прізвище, наприклад: <i>Олена Коваль</i>")
        return
    data = await state.get_data()
    await state.update_data(info={**data.get("info", {}), "name": name})
    await state.set_state(Checkout.phone)
    await message.answer("Номер телефону для Нової пошти? Натисніть кнопку або напишіть вручну.",
                         reply_markup=PHONE_KB)


def normalize_phone(text: str) -> str | None:
    digits = re.sub(r"\D", "", text)
    if len(digits) == 10 and digits.startswith("0"):
        digits = "38" + digits
    if len(digits) == 12 and digits.startswith("380"):
        return "+" + digits
    if 10 <= len(digits) <= 13:
        return "+" + digits
    return None


@router.message(Checkout.phone, F.contact | F.text)
async def got_phone(message: Message, state: FSMContext):
    raw = message.contact.phone_number if message.contact else message.text
    phone = normalize_phone(raw)
    if not phone:
        await message.answer("Не схоже на номер 🤔 Напишіть, наприклад: <i>067 123 45 67</i>")
        return
    data = await state.get_data()
    await state.update_data(info={**data["info"], "phone": phone})
    await state.set_state(Checkout.city)
    await message.answer("Місто або населений пункт доставки?", reply_markup=main_menu(message.from_user.id))


VOWELS = set("аеєиіїоуюяыэёaeiouy")
CONSONANT_RUN = re.compile(r"[бвгґджзйклмнпрстфхцчшщbcdfghjklmnpqrstvwxz]{5,}")


def looks_like_place(text: str) -> bool:
    """Груба перевірка, що це схоже на назву населеного пункту, а не випадковий набір літер."""
    if not 2 <= len(text) <= 60 or not re.fullmatch(r"[\w\s.,'ʼ’()-]+", text) or re.search(r"\d{3,}", text):
        return False
    letters = [ch for ch in text.lower() if ch.isalpha() and ch not in "ьъ"]
    if len(letters) < 2:
        return False
    vowel_share = sum(ch in VOWELS for ch in letters) / len(letters)
    return vowel_share >= 0.2 and not CONSONANT_RUN.search(text.lower().replace("ь", ""))


@router.message(Checkout.city, F.text)
async def got_city(message: Message, state: FSMContext):
    city = message.text.strip()
    if not looks_like_place(city):
        await message.answer("Напишіть назву міста, наприклад: <i>Львів</i>")
        return
    data = await state.get_data()
    await state.update_data(info={**data["info"], "city": city})
    await state.set_state(Checkout.branch)
    await message.answer("Номер відділення або поштомату Нової пошти?\nНаприклад: <i>12</i> або <i>поштомат 5643</i>")


@router.message(Checkout.branch, F.text)
async def got_branch(message: Message, state: FSMContext):
    branch = message.text.strip()
    if not re.search(r"\d", branch) or len(branch) > 80:
        await message.answer("Вкажіть номер відділення, наприклад: <i>12</i>")
        return
    if branch.isdigit():
        branch = f"№{branch}"
    data = await state.get_data()
    await state.update_data(info={**data["info"], "branch": branch})
    await ask_payment(message, state)


async def ask_payment(message: Message, state: FSMContext):
    await state.set_state(Checkout.payment)
    kb = InlineKeyboardBuilder()
    for key, label in PAYMENTS.items():
        kb.button(text=label, callback_data=f"pay:{key}")
    kb.adjust(1)
    await message.answer("Як зручніше оплатити?", reply_markup=kb.as_markup())


@router.callback_query(Checkout.payment, F.data.startswith("pay:"))
async def got_payment(call: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    info = {**data["info"], "payment": call.data[4:]}
    await state.update_data(info=info)
    await state.set_state(Checkout.confirm)
    await call.message.edit_text(summary_text(call.from_user.id, info), reply_markup=confirm_kb())
    await call.answer()


@router.callback_query(Checkout.confirm, F.data == "co:ok")
async def confirm_order(call: CallbackQuery, state: FSMContext, bot: Bot):
    uid = call.from_user.id
    await catalog.refresh()
    items, total = cart_lines(uid)
    if not items or any(not i["available"] for i in items):
        await state.clear()
        await call.answer("Кошик змінився — перевірте його ще раз", show_alert=True)
        return
    info = (await state.get_data())["info"]
    order_id = db.add_order(uid, call.from_user.username, info,
                            [{k: i[k] for k in ("id", "name", "price", "qty")} for i in items], total)
    db.cart_clear(uid)
    await state.clear()
    await call.message.edit_text(summary_text_done(order_id, items, total, info))
    await call.message.answer("Дякуємо! Менеджер підтвердить замовлення найближчим часом 🙌",
                              reply_markup=main_menu(uid))
    await call.answer()

    from support import order_admin_kb  # тут, щоб уникнути циклічного імпорту
    order = db.get_order(order_id)
    await notify_admins(bot, f"🆕 <b>Нове замовлення №{order_id}</b>\n"
                             f"від {user_label(call.from_user)}\n\n" + order_details(order),
                        reply_markup=order_admin_kb(order))


def summary_text_done(order_id: int, items, total, info) -> str:
    return (f"✅ <b>Замовлення №{order_id} прийнято</b>\n\n{items_text(items)}\n\nРазом: <b>{money(total)}</b>\n"
            f"📍 {escape(info['city'])}, Нова пошта: {escape(info['branch'])}\n💳 {PAYMENTS[info['payment']]}")


def order_details(o: dict) -> str:
    return (f"{items_text(o['items'])}\n\nРазом: <b>{money(o['total'])}</b>\n\n"
            f"👤 {escape(o['name'])}, {escape(o['phone'])}\n"
            f"📍 {escape(o['city'])}, НП {escape(o['branch'])}\n"
            f"💳 {PAYMENTS.get(o['payment'], o['payment'])}")


@router.callback_query(F.data == "co:cancel")
async def cancel_checkout(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.message.edit_text("Оформлення скасовано. Товари лишилися в кошику 🛒")
    await call.answer()


@router.message(StateFilter(Checkout.reuse, Checkout.payment, Checkout.confirm))
async def press_buttons(message: Message):
    await message.answer("Оберіть, будь ласка, варіант кнопкою вище 👆 "
                         "Або натисніть «🛒 Кошик», щоб вийти з оформлення.")
