"""
VoltLab — Telegram-бот інтернет-магазину гаджетів з AI-консультантом.
Запуск: python bot.py
"""
import asyncio
import logging
import os
import re
from html import escape

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message

import ai
import catalog
import db
import shop
import support
from common import BTN_INFO, cart_summary, main_menu, products_keyboard
from config import RULES, SHOP

base = Router()   # команди й довідка — мають пріоритет над усім
chat = Router()   # вільний текст — AI-консультант


# ---------- старт і довідка ----------

WELCOME = (f"Вітаю в <b>{SHOP['name']}</b> ⚡️\n{SHOP['about']}\n\n"
           "Я — бот-консультант. Пишіть звичайними словами, наприклад:\n"
           "• <i>потрібен чохол і скло на iPhone 15</i>\n"
           "• <i>навушники з шумодавом до 4000</i>\n"
           "• <i>яка зарядка підійде до Samsung A55?</i>\n"
           "• <i>скільки йде доставка у Львів?</i>\n\n"
           "Або дивіться каталог кнопками нижче 👇")


@base.message(CommandStart())
@base.message(Command("help"))
async def start(message: Message, state: FSMContext):
    await state.clear()
    await catalog.refresh()
    await message.answer(WELCOME, reply_markup=main_menu(message.from_user.id))


@base.message(F.text == BTN_INFO)
async def info(message: Message, state: FSMContext):
    await state.clear()
    rules = "\n".join(f"• {escape(line.strip())}" for line in RULES.strip().splitlines() if line.strip())
    await message.answer(f"🚚 <b>Доставка, оплата, гарантія</b>\n\n{rules}\n\n"
                         f"Питання? Натисніть «🙋 Менеджер» або просто напишіть мені.")


# ---------- вільний текст: AI-консультант ----------

SYNONYMS = {
    "айфон": "iphone", "iphone": "iphone", "самсунг": "samsung", "галакс": "galaxy", "сяомі": "xiaomi",
    "ксіомі": "xiaomi", "редмі": "redmi", "чехол": "чохол", "чохл": "чохол", "шнур": "кабель",
    "провід": "кабель", "провод": "кабель", "зарядн": "заряд", "павер": "павербанк", "повербанк": "павербанк",
    "навуш": "навушн", "наушн": "навушн", "годинн": "годинник",
}


def local_search(text: str) -> list[catalog.Product]:
    """Простий пошук без AI: якщо Gemini недоступний, бот усе одно щось знайде."""
    words = re.findall(r"[\w']+", text.lower())
    terms = set()
    for w in words:
        for key, value in SYNONYMS.items():
            if w.startswith(key):
                w = value
        if len(w) >= 3 or w.isdigit():
            terms.add(w[:6])
    scored = []
    for p in catalog.all_products():
        hay = f"{p.name} {p.category} {p.brand} {p.compatible}".lower()
        score = sum(1 for t in terms if t in hay)
        if score:
            scored.append((score, p.available, p))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [p for _, _, p in scored[:4]]


GREETING = re.compile(r"^\s*(привіт\w*|прив|вітаю|добр\w+ (день|ранок|вечір|вечора|ранку)|доброго дня|hello|hi|хай|"
                      r"здравствуй\w*|здрасте|салют|дякую\w*|спасибі|спасибо|ок|окей|добре)[\s!.,)👋🙂]*$", re.I)


async def answer_without_ai(wait: Message, text: str):
    if GREETING.match(text):
        # на привітання й «дякую» відповідаємо по-людськи навіть без AI
        await wait.edit_text("Вітаю! 👋 Напишіть, що шукаєте — наприклад, «чохол на iPhone 15» "
                             "чи «навушники до 2000», — або відкрийте каталог кнопкою нижче.")
        return
    found = local_search(text)
    if found:
        kb = products_keyboard(found)
        kb.row(InlineKeyboardButton(text="🙋 Запитати менеджера", callback_data="mgr"))
        await wait.edit_text("Ось товари з каталогу, схожі на ваш запит 👇\n"
                             "Якщо це не те, що ви шукали, запитайте менеджера або спробуйте "
                             "написати інакше.", reply_markup=kb.as_markup())
    else:
        kb = products_keyboard([])
        kb.row(InlineKeyboardButton(text="🛍 Каталог", callback_data="cats_new"),
               InlineKeyboardButton(text="🙋 Менеджер", callback_data="mgr"))
        await wait.edit_text("Не впевнений, що правильно зрозумів 🤔 Подивіться каталог "
                             "або покличте менеджера.", reply_markup=kb.as_markup())


@chat.callback_query(F.data == "cats_new")
async def catalog_new(call: CallbackQuery):
    await call.answer()
    await call.message.answer(shop.CATALOG_TEXT, reply_markup=shop.categories_keyboard())


@chat.message(StateFilter(None), F.text)
async def free_text(message: Message, state: FSMContext, bot: Bot):
    uid = message.from_user.id
    if support.in_live(uid):
        await support.forward_to_manager(message, bot)
        return

    wait = await message.answer("🤖 Секунду, підбираю…")
    await catalog.refresh()
    if not ai.allowed(uid):
        await answer_without_ai(wait, message.text)
        return
    answer = await ai.ask(uid, message.text, cart_summary(uid))
    if answer is None:
        await answer_without_ai(wait, message.text)
        return

    notes = []
    if answer.intent in ("add", "order"):
        in_cart = db.cart_items(uid)
        for pid in answer.products:
            if pid not in in_cart:
                result = shop.add_to_cart(uid, pid)
                notes.append(f"🛒 {escape(catalog.get(pid).name)}: {result}")

    products = [catalog.get(pid) for pid in answer.products]
    kb = products_keyboard(products if answer.intent == "answer" else [])
    text = escape(answer.reply) or "Ось що можу запропонувати 👇"
    if notes:
        text += "\n\n" + "\n".join(notes)
    if answer.intent == "manager":
        kb.row(InlineKeyboardButton(text="🙋 Покликати менеджера", callback_data="mgr"))
    if answer.intent == "add" and db.cart_items(uid):
        kb.row(InlineKeyboardButton(text="🛒 Кошик", callback_data="cart"),
               InlineKeyboardButton(text="✅ Оформити", callback_data="co"))
    if answer.intent == "order":
        # одразу переходимо до оформлення, без зайвого повідомлення
        if notes:
            await wait.edit_text("\n".join(notes))
        else:
            await wait.delete()
        await shop.start_checkout(message, uid, state)
        return
    await wait.edit_text(text, reply_markup=kb.as_markup())


@chat.message(StateFilter(None))
async def not_text(message: Message):
    await message.answer("Я розумію текстові повідомлення 🙂 Напишіть, що шукаєте, "
                         "або оберіть розділ у меню.", reply_markup=main_menu(message.from_user.id))


@chat.callback_query()
async def stale_button(call: CallbackQuery):
    await call.answer("Ця кнопка вже неактивна. Почніть знову з меню 👇")


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    token = os.getenv("BOT_TOKEN")
    if not token or "BotFather" in token:
        raise SystemExit("Немає BOT_TOKEN: створіть файл .env за зразком .env.example")
    db.init()
    await catalog.refresh(force=True)
    if not ai.enabled():
        logging.warning("GEMINI_API_KEY не задано — бот працює без AI (кнопки й простий пошук)")

    bot = Bot(token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage())
    dp.include_routers(base, support.router, shop.router, chat)
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
