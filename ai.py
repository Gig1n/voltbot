"""
AI-консультант: відповідає клієнту за каталогом і правилами магазину (Gemini).

Модель отримує весь каталог і правила, а повертає:
- текст відповіді клієнту;
- id товарів, які варто показати картками;
- намір: просто відповідь, оформити замовлення чи покликати менеджера.
Ціни й наявність у картках бот бере з каталогу сам, а не з тексту моделі.
"""
import asyncio
import json
import logging
import os
import re
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field

import aiohttp

import catalog
from config import FREE_DELIVERY_FROM, RULES, SHOP

API_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
MAX_TEXT_LEN = 600
ATTEMPT_TIMEOUT_SEC = 8
HISTORY_TURNS = 8           # скільки останніх реплік памʼятати
LIMIT_PER_HOUR = 30         # захист ключа в публічному демо

_history: dict[int, deque] = defaultdict(lambda: deque(maxlen=HISTORY_TURNS))
_usage: dict[int, list[float]] = {}


@dataclass
class Answer:
    intent: str = "answer"          # answer / add / order / manager
    reply: str = ""
    products: list[str] = field(default_factory=list)


def enabled() -> bool:
    return bool(os.getenv("GEMINI_API_KEY"))


def allowed(user_id: int) -> bool:
    now = time.time()
    recent = [t for t in _usage.get(user_id, []) if now - t < 3600]
    ok = len(recent) < LIMIT_PER_HOUR
    if ok:
        recent.append(now)
    _usage[user_id] = recent
    return ok


def remember(user_id: int, role: str, text: str):
    _history[user_id].append((role, text[:500]))


def history_text(user_id: int) -> str:
    who = {"client": "Клієнт", "bot": "Консультант"}
    return "\n".join(f"{who[r]}: {t}" for r, t in _history[user_id])


def forget(user_id: int):
    _history.pop(user_id, None)


def _prompt(user_id: int, text: str, cart_text: str) -> str:
    return f"""Ти — онлайн-консультант інтернет-магазину {SHOP['name']} у Telegram.
{SHOP['about']} Графік менеджера: {SHOP['hours']}.

ПРАВИЛА МАГАЗИНУ:
{RULES}
Безкоштовна доставка від {FREE_DELIVERY_FROM} грн.

КАТАЛОГ (id у квадратних дужках):
{catalog.as_text()}

КОШИК КЛІЄНТА: {cart_text or "порожній"}

ІСТОРІЯ РОЗМОВИ:
{history_text(user_id) or "(початок розмови)"}

НОВЕ ПОВІДОМЛЕННЯ КЛІЄНТА: \"\"\"{text[:MAX_TEXT_LEN]}\"\"\"

Поверни ЛИШЕ JSON:
{{"intent": "answer" | "add" | "order" | "manager", "reply": "текст", "products": ["id", ...]}}

Як відповідати:
- Українською, коротко (до 4 речень), дружньо, на «ви». Без markdown і зірочок.
- Лише факти з каталогу й правил. Не вигадуй товарів, цін, знижок, акцій, термінів.
- Якщо товару немає в каталозі — скажи чесно й запропонуй найближчу заміну з каталогу, якщо вона є.
- Якщо товару немає в наявності — так і скажи, запропонуй схожий, що є.
- Сумісність перевіряй строго за полем «сумісність». Чохли й скло підходять ЛИШЕ моделям, названим там дослівно:
  iPhone 14 і iPhone 14 Pro, Galaxy A55 і A54 — різні моделі. Якщо для моделі клієнта чохла чи скла немає,
  чесно скажи це і запропонуй те, що підходить (зарядки, кабелі, навушники), або менеджера.
  Якщо клієнт не назвав модель телефона, а питає чохол чи скло — спершу уточни модель.
  НІКОЛИ не пропонуй чохол чи скло для іншої моделі як «заміну» — він фізично не підійде.
  Замість цього запропонуй універсальне: зарядку, кабель, павербанк, навушники — або менеджера.
- Не пиши в тексті id товарів (на кшталт [c01]) — їх бачить лише бот, клієнту вони незрозумілі.
- "products": 1–3 id товарів, які варто показати клієнту зараз (найкращі під запит). Порожньо, якщо не доречно.
- "intent": "add" — клієнт просить покласти конкретний товар у кошик («додайте», «давайте його», «беру цей»).
  Тоді в "products" — саме ті товари, які додати (з історії розмови, якщо він каже «його», «цей»).
  "order" — клієнт хоче оформити замовлення («оформлюю», «як замовити», «купую»). Якщо водночас називає товар,
  якого ще немає в кошику, поклади його id у "products".
  "manager" — просить живу людину, скаргу, повернення, щось, чого немає в правилах.
  Інакше — "answer".
- Для "add" і "order" не пиши, що товар уже в кошику, — бот сам додасть і повідомить. Пиши «додаю» або «оформлюємо».
- Якщо клієнт пише не про магазин — ввічливо поверни розмову до товарів."""


def _models() -> list[str]:
    """Основна модель і запасні: якщо одна перевантажена (503) чи мовчить, пробуємо наступну."""
    main = os.getenv("GEMINI_MODEL") or "gemini-3.1-flash-lite"
    backups = os.getenv("GEMINI_FALLBACK_MODEL") or "gemini-3.5-flash-lite,gemini-3.6-flash"
    models = [main] + [m.strip() for m in backups.split(",") if m.strip()]
    return list(dict.fromkeys(models))   # без повторів, порядок зберігається


async def _call_gemini(prompt: str) -> str:
    key = os.getenv("GEMINI_API_KEY")
    body = {"contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.3, "responseMimeType": "application/json"}}
    timeout = aiohttp.ClientTimeout(total=ATTEMPT_TIMEOUT_SEC)
    last_error = None
    for attempt, model in enumerate(_models(), start=1):
        try:
            async with aiohttp.ClientSession(timeout=timeout) as s:
                async with s.post(API_URL.format(model=model), json=body,
                                  headers={"x-goog-api-key": key}) as r:
                    data = await r.json(content_type=None)
                    if r.status == 200:
                        if attempt > 1:
                            logging.info("AI: відповіла запасна модель %s", model)
                        return data["candidates"][0]["content"]["parts"][0]["text"]
                    last_error = RuntimeError(f"Gemini {r.status}: {str(data)[:300]}")
                    logging.warning("AI: %s відповів %s", model, r.status)
                    if r.status not in (404, 429, 500, 502, 503, 504):
                        break
        except (asyncio.TimeoutError, aiohttp.ClientError) as e:
            last_error = e
            logging.warning("AI: %s не відповів (%s)", model, type(e).__name__)
    raise last_error or RuntimeError("Gemini не відповів")


def parse(raw_text: str) -> Answer:
    raw_text = raw_text.strip().removeprefix("```json").removeprefix("```").removesuffix("```")
    raw = json.loads(raw_text)
    if isinstance(raw, list) and raw:
        raw = raw[0]
    a = Answer()
    a.intent = raw.get("intent") if raw.get("intent") in ("answer", "add", "order", "manager") else "answer"
    reply = raw.get("reply")
    a.reply = reply.strip()[:1200] if isinstance(reply, str) else ""
    a.reply = re.sub(r"\s*\[[a-z]\d{2}\]", "", a.reply)   # про всяк випадок прибираємо службові id
    # лишаємо тільки ті id, які справді є в каталозі
    a.products = [p for p in (raw.get("products") or []) if isinstance(p, str) and catalog.get(p)][:3]
    return a


async def ask(user_id: int, text: str, cart_text: str) -> Answer | None:
    if not enabled():
        return None
    await catalog.refresh()
    prompt = _prompt(user_id, text, cart_text)
    answer = None
    for attempt in range(2):
        raw = ""
        try:
            raw = await _call_gemini(prompt)
            answer = parse(raw)
            if answer.reply or answer.products:
                break
            logging.warning("AI: порожня відповідь: %s", raw[:300])
        except Exception as e:
            logging.warning("AI: не вдалося відповісти (%r). Відповідь моделі: %s", e, raw[:300])
            answer = None
            if not raw:          # мережа/ключ — повтор уже був у _call_gemini
                break
    if answer is None or not (answer.reply or answer.products):
        return None
    remember(user_id, "client", text)
    if answer.reply:
        remember(user_id, "bot", answer.reply)
    return answer
