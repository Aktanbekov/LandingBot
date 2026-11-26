"""
Telegram-бот: запись на бесплатную консультацию по поступлению за рубеж.

Что делает:
  1. Задаёт 8 коротких вопросов (почти все — кнопками).
  2. Сохраняет заявку в SQLite (leads.db). Состояние анкеты тоже в базе,
     поэтому перезапуск бота не сбрасывает людей посреди вопросов.
  3. Сразу присылает заявку вам (администратору) в Telegram. Если отправить
     не получилось, бот повторит попытку позже — заявка не потеряется.
  4. Запоминает источник: t.me/<bot>?start=ig_reel_05 → source = ig_reel_05.

Команды администратора (только для ADMIN_CHAT_ID):
  /leads  — последние 10 заявок
  /export — все заявки CSV-файлом (открывается в Excel / Google Sheets)
  /stats  — заявки за сегодня / 7 дней, по странам, температуре, источникам

Запуск: см. README.md
"""

import asyncio
import csv
import io
import logging
import os
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    BotCommandScopeDefault,
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)

from db import BISHKEK, Database, SQLiteStorage, to_local

# ---------------------------------------------------------------- настройки

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
ADMIN_CHAT_ID = os.environ.get("ADMIN_CHAT_ID", "").strip()
WHATSAPP_LINK = os.environ.get("WHATSAPP_LINK", "")
DB_PATH = Path(os.environ.get("DB_PATH", "leads.db"))
CONSULTANT_NAME = os.environ.get("CONSULTANT_NAME", "Актай")

ADMIN_ID = int(ADMIN_CHAT_ID) if re.fullmatch(r"-?\d+", ADMIN_CHAT_ID) else None

# ---------------------------------------------------------------- варианты ответов
# (код, текст на кнопке). Код уходит в callback_data и в базу, текст — людям.

ROLE = [
    ("self", "🎓 Я поступаю сам(а)"),
    ("parent", "👨‍👩‍👧 Я родитель"),
]
STAGE = [
    ("g9_10", "9–10 класс"),
    ("g11", "11 класс"),
    ("school_grad", "Окончил(а) школу"),
    ("college", "Учусь в колледже / вузе"),
    ("uni_grad", "Уже есть диплом вуза"),
]
COUNTRY = [
    ("usa", "🇺🇸 США"),
    ("canada", "🇨🇦 Канада"),
    ("europe", "🇪🇺 Европа"),
    ("asia", "🌏 Азия"),
    ("unsure", "🤔 Пока не решил(а)"),
]
START = [
    ("2027", "2027"),
    ("2028", "2028"),
    ("later", "Позже"),
    ("unsure", "Не знаю"),
]
ENGLISH = [
    ("cert", "📄 Есть IELTS / TOEFL / Duolingo"),
    ("learning", "📚 Учу, экзамен ещё не сдавал(а)"),
    ("beginner", "🔤 Начальный уровень"),
]
BUDGET = [
    ("lt10", "До $10 000"),
    ("10_20", "$10 000 – 20 000"),
    ("20_40", "$20 000 – 40 000"),
    ("40plus", "Больше $40 000"),
    ("scholarship", "Нужна стипендия / пока не знаем"),
]
TEMPERATURE = [
    ("hot", "🔥 Горячая"),
    ("warm", "👍 Тёплая"),
    ("cold", "❄️ Холодная"),
]

# ---------------------------------------------------------------- тексты

T_WELCOME = (
    "Здравствуйте! 👋\n\n"
    "Я помогу записаться на БЕСПЛАТНУЮ консультацию по поступлению "
    "в университеты США, Канады и других стран.\n\n"
    "Ответьте на 8 коротких вопросов — это займёт около минуты. "
    f"После этого {CONSULTANT_NAME} лично свяжется с вами."
)
T_NAME = "1/8. Как вас зовут?"
T_ROLE = "2/8. Кто заполняет заявку?"
T_STAGE = "3/8. На каком этапе учёбы сейчас студент?"
T_COUNTRY = "4/8. В какой стране хотите учиться?"
T_START = "5/8. Когда планируете начать учёбу?"
T_ENGLISH = "6/8. Какой уровень английского?"
T_ENGLISH_SCORE = "Напишите, какой экзамен и какой балл. Например: IELTS 6.5"
T_BUDGET = (
    "7/8. Для учебной визы нужно показать, что семья может оплатить "
    "учёбу и проживание за первый год.\n\n"
    "Какой бюджет в год рассматривает семья?"
)
T_PHONE = (
    "8/8. Оставьте номер телефона — по нему с вами свяжутся "
    "в Telegram или WhatsApp.\n\n"
    "Нажмите кнопку ниже 👇 или напишите номер вручную.\n\n"
    "🔒 Отправляя номер, вы соглашаетесь, что мы свяжемся с вами "
    "по поводу консультации."
)
T_PHONE_BAD = "Похоже, номер неполный. Напишите его вместе с кодом страны, например: +996 700 123 456"
T_USE_BUTTONS = "Пожалуйста, выберите вариант кнопкой выше 👆"
T_NAME_BAD = "Напишите, пожалуйста, ваше имя текстом 🙂"
T_FALLBACK = "Чтобы записаться на бесплатную консультацию, отправьте /start"
T_STALE = "Этот вопрос уже пройден. Чтобы начать заново — /start"


def t_done(name: str) -> str:
    text = (
        f"Спасибо, {name}! 🎉\n\n"
        "Заявка принята. "
        f"{CONSULTANT_NAME} свяжется с вами в течение 24 часов.\n\n"
        "Консультация бесплатная — университеты платят нам за студентов, "
        "поэтому для семьи подача документов ничего не стоит."
    )
    if WHATSAPP_LINK:
        text += f"\n\nУдобнее в WhatsApp? Напишите сюда: {WHATSAPP_LINK}"
    text += "\n\nЧтобы заполнить заявку заново — отправьте /start"
    return text


# ---------------------------------------------------------------- состояния


class Form(StatesGroup):
    name = State()
    role = State()
    stage = State()
    country = State()
    start = State()
    english = State()
    english_score = State()
    budget = State()
    phone = State()


# ---------------------------------------------------------------- помощники


def keyboard(prefix: str, options, cols: int = 1) -> InlineKeyboardMarkup:
    rows, row = [], []
    for code, text in options:
        row.append(InlineKeyboardButton(text=text, callback_data=f"{prefix}:{code}"))
        if len(row) == cols:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    return InlineKeyboardMarkup(inline_keyboard=rows)


def label(options, code: str) -> str:
    return dict(options).get(code, code)


PHONE_KB = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text="📱 Отправить мой номер", request_contact=True)]],
    resize_keyboard=True,
    one_time_keyboard=True,
)


def lead_temperature(data: dict) -> str:
    """Простая оценка: может ли семья реально поехать."""
    budget = data.get("budget")
    if budget in ("20_40", "40plus"):
        return "hot"
    if budget == "10_20":
        return "warm"
    return "cold"


def clean_source(raw: str | None) -> str:
    """Telegram пропускает в start только A-Z a-z 0-9 _ - (до 64 символов)."""
    if raw and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", raw):
        return raw
    return ""


def build_lead(data: dict, message: Message) -> dict:
    """Заявка с кодами вариантов (как в базе). Тексты подставляются при показе."""
    user = message.from_user
    return {
        "source": data.get("source", ""),
        "temperature": lead_temperature(data),
        "name": data.get("name", ""),
        "role": data.get("role", ""),
        "stage": data.get("stage", ""),
        "country": data.get("country", ""),
        "start": data.get("start", ""),
        "english": data.get("english", ""),
        "english_score": data.get("english_score", ""),
        "budget": data.get("budget", ""),
        "phone": data.get("phone", ""),
        "telegram": f"@{user.username}" if user and user.username else "",
        "telegram_id": str(user.id) if user else "",
    }


def telegram_contact(lead) -> str:
    if lead["telegram"]:
        return lead["telegram"]
    if lead["telegram_id"]:
        return f"tg://user?id={lead['telegram_id']}"
    return ""


def admin_text(lead, lead_id: int | None = None) -> str:
    title = f"🆕 Новая заявка #{lead_id}" if lead_id else "🆕 Новая заявка"
    lines = [
        f"{title} — {label(TEMPERATURE, lead['temperature'])}",
        "",
        f"Имя: {lead['name']}",
        f"Кто пишет: {label(ROLE, lead['role'])}",
        f"Этап: {label(STAGE, lead['stage'])}",
        f"Страна: {label(COUNTRY, lead['country'])}",
        f"Старт: {label(START, lead['start'])}",
        f"Английский: {label(ENGLISH, lead['english'])}"
        + (f" ({lead['english_score']})" if lead["english_score"] else ""),
        f"Бюджет: {label(BUDGET, lead['budget'])}",
        f"Телефон: {lead['phone']}",
    ]
    if telegram_contact(lead):
        lines.append(f"Telegram: {telegram_contact(lead)}")
    lines.append(f"Источник: {lead['source'] or '—'}")
    return "\n".join(lines)


async def notify_admin(bot: Bot, text: str) -> bool:
    if ADMIN_ID is None:
        return False
    try:
        await bot.send_message(ADMIN_ID, text)
        return True
    except Exception:
        # Без текста заявки: в логах не должно быть телефонов.
        logging.exception("Не удалось отправить заявку администратору")
        return False


async def resend_pending(bot: Bot, db: Database) -> None:
    """Каждые 5 минут досылает заявки, которые не дошли до админа."""
    while True:
        cutoff = (datetime.now(timezone.utc) - timedelta(minutes=2)).strftime("%Y-%m-%d %H:%M:%S")
        for row in db.unnotified(older_than=cutoff):
            text = "⏳ Заявка не была доставлена сразу — отправляю повторно.\n\n" + admin_text(row, row["id"])
            if await notify_admin(bot, text):
                db.mark_notified(row["id"])
            else:
                break  # Telegram недоступен — попробуем в следующий раз
        await asyncio.sleep(300)


# ---------------------------------------------------------------- админ-команды

admin_router = Router()  # фильтр по ADMIN_ID ставится в make_dispatcher()


@admin_router.message(Command("leads"))
async def cmd_leads(message: Message, db: Database):
    rows = db.last_leads(10)
    if not rows:
        await message.answer("Заявок пока нет.")
        return
    blocks = []
    for r in rows:
        when = to_local(r["created_at"]).strftime("%d.%m %H:%M")
        contact = " · ".join(x for x in (r["phone"], telegram_contact(r)) if x)
        blocks.append(
            f"#{r['id']} · {when} · {label(TEMPERATURE, r['temperature'])}\n"
            f"{r['name']} — {label(ROLE, r['role'])}\n"
            f"{label(COUNTRY, r['country'])} · {label(START, r['start'])} · {label(BUDGET, r['budget'])}\n"
            f"{contact}\n"
            f"Источник: {r['source'] or '—'}"
        )
    await message.answer("📋 Последние заявки (новые сверху)\n\n" + "\n\n".join(blocks))


@admin_router.message(Command("export"))
async def cmd_export(message: Message, db: Database):
    rows = db.all_leads()
    if not rows:
        await message.answer("Заявок пока нет.")
        return
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "id", "date", "source", "temperature", "name", "role", "stage", "country",
        "start", "english", "english_score", "budget", "phone", "telegram",
    ])
    for r in rows:
        writer.writerow([
            r["id"],
            to_local(r["created_at"]).strftime("%Y-%m-%d %H:%M"),
            r["source"],
            label(TEMPERATURE, r["temperature"]),
            r["name"],
            label(ROLE, r["role"]),
            label(STAGE, r["stage"]),
            label(COUNTRY, r["country"]),
            label(START, r["start"]),
            label(ENGLISH, r["english"]),
            r["english_score"],
            label(BUDGET, r["budget"]),
            r["phone"],
            telegram_contact(r),
        ])
    # utf-8-sig — чтобы Excel правильно показал кириллицу
    data = buf.getvalue().encode("utf-8-sig")
    filename = f"leads_{datetime.now(BISHKEK):%Y-%m-%d}.csv"
    await message.answer_document(BufferedInputFile(data, filename), caption=f"Всего заявок: {len(rows)}")


@admin_router.message(Command("stats"))
async def cmd_stats(message: Message, db: Database):
    s = db.stats()

    def section(title, pairs, options=None, empty="—"):
        lines = [title]
        for key, n in pairs:
            name = label(options, key) if options else key
            lines.append(f"  {name or empty} — {n}")
        return "\n".join(lines) if pairs else f"{title}\n  нет данных"

    await message.answer(
        "📊 Статистика (время Бишкека)\n\n"
        f"Сегодня: {s['today']}\n"
        f"За 7 дней: {s['week']}\n"
        f"Всего: {s['total']}\n\n"
        + section("По температуре:", s["temperature"], TEMPERATURE) + "\n\n"
        + section("По странам:", s["country"], COUNTRY) + "\n\n"
        + section("По источникам (топ-10):", s["source"], empty="без метки")
    )


# ---------------------------------------------------------------- анкета

router = Router()


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, command: CommandObject, db: Database):
    # Источник: из ссылки ?start=..., иначе из незаконченной анкеты,
    # иначе из прошлой заявки этого человека (чтобы /start заново не терял метку).
    previous = await state.get_data()
    source = (
        clean_source(command.args)
        or previous.get("source", "")
        or db.last_source(str(message.from_user.id))
    )
    await state.clear()
    await state.update_data(source=source)
    await message.answer(T_WELCOME, reply_markup=ReplyKeyboardRemove())
    await message.answer(T_NAME)
    await state.set_state(Form.name)


@router.message(Command("myid"))
async def cmd_myid(message: Message):
    await message.answer(f"Ваш chat id: {message.chat.id}")


@router.message(Form.name, F.text)
async def got_name(message: Message, state: FSMContext):
    name = message.text.strip()
    if not name or name.startswith("/") or len(name) > 60:
        await message.answer(T_NAME_BAD)
        return
    await state.update_data(name=name)
    await message.answer(T_ROLE, reply_markup=keyboard("role", ROLE))
    await state.set_state(Form.role)


async def _pick(cb: CallbackQuery, state: FSMContext, field: str, options, question: str):
    """Сохранить выбор, показать его под вопросом и убрать кнопки."""
    code = cb.data.split(":", 1)[1]
    await state.update_data(**{field: code})
    try:
        await cb.message.edit_text(f"{question}\n\n✅ {label(options, code)}")
    except TelegramBadRequest:
        pass  # сообщение уже изменено (двойное нажатие) — не страшно
    await cb.answer()
    return code


@router.callback_query(Form.role, F.data.startswith("role:"))
async def got_role(cb: CallbackQuery, state: FSMContext):
    await _pick(cb, state, "role", ROLE, T_ROLE)
    await cb.message.answer(T_STAGE, reply_markup=keyboard("stage", STAGE))
    await state.set_state(Form.stage)


@router.callback_query(Form.stage, F.data.startswith("stage:"))
async def got_stage(cb: CallbackQuery, state: FSMContext):
    await _pick(cb, state, "stage", STAGE, T_STAGE)
    await cb.message.answer(T_COUNTRY, reply_markup=keyboard("country", COUNTRY, cols=2))
    await state.set_state(Form.country)


@router.callback_query(Form.country, F.data.startswith("country:"))
async def got_country(cb: CallbackQuery, state: FSMContext):
    await _pick(cb, state, "country", COUNTRY, T_COUNTRY)
    await cb.message.answer(T_START, reply_markup=keyboard("start", START, cols=2))
    await state.set_state(Form.start)


@router.callback_query(Form.start, F.data.startswith("start:"))
async def got_start(cb: CallbackQuery, state: FSMContext):
    await _pick(cb, state, "start", START, T_START)
    await cb.message.answer(T_ENGLISH, reply_markup=keyboard("eng", ENGLISH))
    await state.set_state(Form.english)


@router.callback_query(Form.english, F.data.startswith("eng:"))
async def got_english(cb: CallbackQuery, state: FSMContext):
    code = await _pick(cb, state, "english", ENGLISH, T_ENGLISH)
    if code == "cert":
        await cb.message.answer(T_ENGLISH_SCORE)
        await state.set_state(Form.english_score)
    else:
        await cb.message.answer(T_BUDGET, reply_markup=keyboard("budget", BUDGET))
        await state.set_state(Form.budget)


@router.message(Form.english_score, F.text)
async def got_english_score(message: Message, state: FSMContext):
    await state.update_data(english_score=message.text.strip()[:60])
    await message.answer(T_BUDGET, reply_markup=keyboard("budget", BUDGET))
    await state.set_state(Form.budget)


@router.callback_query(Form.budget, F.data.startswith("budget:"))
async def got_budget(cb: CallbackQuery, state: FSMContext):
    await _pick(cb, state, "budget", BUDGET, T_BUDGET)
    await cb.message.answer(T_PHONE, reply_markup=PHONE_KB)
    await state.set_state(Form.phone)


@router.message(Form.phone, F.contact)
async def got_phone_contact(message: Message, state: FSMContext, bot: Bot, db: Database):
    phone = message.contact.phone_number
    if not phone.startswith("+"):
        phone = "+" + phone
    await finish(message, state, bot, db, phone)


@router.message(Form.phone, F.text)
async def got_phone_text(message: Message, state: FSMContext, bot: Bot, db: Database):
    digits = re.sub(r"\D", "", message.text)
    if len(digits) < 9 or len(digits) > 15:
        await message.answer(T_PHONE_BAD)
        return
    await finish(message, state, bot, db, message.text.strip())


async def finish(message: Message, state: FSMContext, bot: Bot, db: Database, phone: str):
    await state.update_data(phone=phone)
    data = await state.get_data()
    lead = build_lead(data, message)

    lead_id = None
    try:
        lead_id = db.add_lead(lead)
    except sqlite3.Error:
        logging.exception("Не удалось сохранить заявку в базу")

    text = admin_text(lead, lead_id)
    if lead_id is None:
        text = "⚠️ Заявка НЕ сохранилась в базе — сохраните её вручную!\n\n" + text
    if await notify_admin(bot, text) and lead_id is not None:
        db.mark_notified(lead_id)

    await message.answer(t_done(data.get("name", "")), reply_markup=ReplyKeyboardRemove())
    await state.clear()


# Текст там, где нужны кнопки
@router.message(Form.role)
@router.message(Form.stage)
@router.message(Form.country)
@router.message(Form.start)
@router.message(Form.english)
@router.message(Form.budget)
async def need_button(message: Message):
    await message.answer(T_USE_BUTTONS)


# Стикер / фото там, где нужен текст
@router.message(Form.name)
async def need_name(message: Message):
    await message.answer(T_NAME_BAD)


@router.message(Form.english_score)
async def need_score(message: Message):
    await message.answer(T_ENGLISH_SCORE)


@router.message(Form.phone)
async def need_phone(message: Message):
    await message.answer(T_PHONE_BAD)


# Нажатие на старую кнопку из прошлого вопроса
@router.callback_query()
async def stale_button(cb: CallbackQuery):
    await cb.answer(T_STALE, show_alert=False)


# Сообщение вне анкеты
@router.message()
async def fallback(message: Message):
    await message.answer(T_FALLBACK)


# ---------------------------------------------------------------- запуск


def make_dispatcher(db: Database) -> Dispatcher:
    # db передаётся во все обработчики аргументом `db`.
    dp = Dispatcher(storage=SQLiteStorage(db), db=db)
    if ADMIN_ID is not None:
        admin_router.message.filter(F.chat.id == ADMIN_ID)
        dp.include_router(admin_router)  # раньше анкеты, чтобы команды срабатывали всегда
    dp.include_router(router)
    dp.startup.register(on_startup)
    return dp


async def on_startup(bot: Bot, db: Database, dispatcher: Dispatcher):
    try:
        await bot.set_my_commands(
            [BotCommand(command="start", description="Записаться на консультацию")],
            scope=BotCommandScopeDefault(),
        )
        if ADMIN_ID is not None:
            await bot.set_my_commands(
                [
                    BotCommand(command="leads", description="Последние 10 заявок"),
                    BotCommand(command="stats", description="Статистика"),
                    BotCommand(command="export", description="Все заявки (CSV)"),
                    BotCommand(command="start", description="Пройти анкету"),
                ],
                scope=BotCommandScopeChat(chat_id=ADMIN_ID),
            )
    except Exception:
        logging.exception("Не удалось обновить меню команд")
    if ADMIN_ID is None:
        logging.warning("ADMIN_CHAT_ID не задан: заявки сохраняются, но не приходят вам в Telegram")
    else:
        # Ссылку на задачу храним в dispatcher, иначе её может удалить сборщик мусора.
        dispatcher["resend_task"] = asyncio.create_task(resend_pending(bot, db))


async def main():
    if not BOT_TOKEN:
        raise SystemExit("Укажите BOT_TOKEN (токен от @BotFather) в переменной окружения.")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    db = Database(DB_PATH)
    bot = Bot(token=BOT_TOKEN)
    dp = make_dispatcher(db)
    try:
        # Пропущенные за время перезапуска сообщения НЕ удаляем — бот их обработает.
        await dp.start_polling(bot)
    finally:
        db.close()


if __name__ == "__main__":
    asyncio.run(main())
