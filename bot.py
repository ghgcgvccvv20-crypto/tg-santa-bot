import asyncio
import logging
import os
import random
from datetime import datetime

from aiohttp import web, ClientSession
from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, FSInputFile
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from database import (
    DB_PATH,
    check_is_creator,
    get_setting,
    get_user,
    get_user_target_id,
    init_db,
    open_db,
    save_user,
    set_setting,
)

# =====================================================================
# НАСТРОЙКИ БОТА И СИСТЕМНЫЕ ПАРАМЕТРЫ
# =====================================================================
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
RENDER_URL = "https://tg-santa-bot.onrender.com"                # <-- Ссылка на ваш сервис на Render
if not BOT_TOKEN:
    raise RuntimeError("Set BOT_TOKEN in the environment before starting the bot.")
if not ADMIN_PASSWORD:
    raise RuntimeError("Set ADMIN_PASSWORD in the environment before starting the bot.")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(name)s - %(message)s"
)

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
scheduler = AsyncIOScheduler()

ZODIAC_SIGNS = [
    "♈️ Овен", "♉️ Телец", "♊️ Близнецы", "♋️ Рак",
    "♌️ Лев", "♍️ Дева", "♎️ Весы", "♏️ Скорпион",
    "♐️ Стрелец", "♑️ Козерог", "♒️ Водолей", "♓️ Рыбы"
]

HOROSCOPES_POOL = [
    "✨ Звезды шепчут: идеальный день для того, чтобы упаковать подарки и зарядиться праздничным настроением под чашку горячего какао.",
    "🎄 Вашему знаку сегодня улыбнется удача в выборе подарка для Тайного Санты — вы найдете именно то, о чем мечтали!",
    "🎁 Ожидайте приятных вестей от вашей группы. Кто-то уже готовит для вас особенный новогодний сюрприз.",
    "❄️ Отличный день для составления планов на новогоднюю ночь. Позвольте себе немного волшебства и отдыха.",
    "🌟 Праздничная энергия на пике! Звезды советуют отпустить все тревоги уходящего года и настроиться на позитив.",
    "🔮 Интуиция подскажет вам гениальную идею. Если вы еще не придумали вишлист — самое время его дополнить!",
    "🎉 Уютный вечер в кругу близких принесет море тепла. Ждите знаков внимания от вашего тайного дарителя!",
    "🍊 Мандариновое настроение захлестнет вас с головой! Прекрасный день для покупки сладостей и украшений.",
    "⭐ Зимнее чудо уже близко. Все загаданные желания, особенно связанные с подарками, имеют огромный шанс сбыться!"
]


# =====================================================================
# МАШИНА СОСТОЯНИЙ (FSM)
# =====================================================================
class RegStates(StatesGroup):
    waiting_fio = State()
    waiting_group_action = State()
    waiting_new_group_code = State()
    waiting_new_group_pin = State()
    waiting_join_group_code = State()
    waiting_join_group_pin = State()
    waiting_wishlist = State()
    waiting_address = State()
    waiting_zodiac = State()
    waiting_consent = State()


class AdminStates(StatesGroup):
    waiting_password = State()
    waiting_budget = State()
    waiting_draw_time = State()
    waiting_reveal_time = State()
    waiting_broadcast = State()
    waiting_db_file = State()


class GroupAdminStates(StatesGroup):
    waiting_broadcast = State()
    waiting_budget = State()
    waiting_draw_time = State()
    waiting_reveal_time = State()


class UserStates(StatesGroup):
    waiting_secret_file = State()


class EditProfileStates(StatesGroup):
    waiting_fio = State()
    waiting_wishlist = State()
    waiting_address = State()
    waiting_zodiac = State()
    waiting_consent = State()


# =====================================================================
# КЛАВИАТУРЫ И ИНТЕРФЕЙС
# =====================================================================
def main_menu_kb(is_group_creator: bool = False, is_registered: bool = False):
    kb = []
    if not is_registered:
        kb.append([InlineKeyboardButton(text="📝 Зарегистрироваться", callback_data="register")])
    kb.extend([
        [InlineKeyboardButton(text="👤 Моя анкета и подопечный", callback_data="my_info")],
        [InlineKeyboardButton(text="⭐ Мой гороскоп на сегодня", callback_data="my_today_horoscope")],
        [InlineKeyboardButton(text="💰 Узнать бюджет подарка", callback_data="show_budget")],
    ])
    if is_group_creator:
        kb.append([InlineKeyboardButton(text="👑 Управление моей группой", callback_data="group_admin_menu")])
    kb.append([InlineKeyboardButton(text="⚙️ Админ-панель создателя (0)", callback_data="admin_enter")])
    return InlineKeyboardMarkup(inline_keyboard=kb)


async def user_main_menu_kb(user_id: int):
    user = await get_user(user_id)
    return main_menu_kb(
        is_group_creator=await check_is_creator(user_id),
        is_registered=user is not None,
    )


def group_action_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Зарегистрировать новую группу", callback_data="group_create_new")],
        [InlineKeyboardButton(text="🔑 Вступить в существующую группу", callback_data="group_join_existing")],
        [InlineKeyboardButton(text="🔙 Назад в меню", callback_data="back_main")],
    ])


def group_admin_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👥 Участники моей группы", callback_data="g_admin_list")],
        [InlineKeyboardButton(text="💰 Установить бюджет группы", callback_data="g_admin_budget")],
        [InlineKeyboardButton(text="⏰ Таймеры группы (жеребьевка/вскрытие)", callback_data="g_admin_timers")],
        [InlineKeyboardButton(text="📢 Рассылка участникам моей группы", callback_data="g_admin_broadcast")],
        [InlineKeyboardButton(text="🎲 Провести жеребьевку группы сейчас", callback_data="g_admin_draw_now")],
        [InlineKeyboardButton(text="🎭 Вскрыть карты группы сейчас", callback_data="g_admin_reveal_now")],
        [InlineKeyboardButton(text="🗑 Удалить мою группу", callback_data="g_admin_delete")],
        [InlineKeyboardButton(text="🔙 В главное меню", callback_data="back_main")],
    ])


def admin_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👥 Список всех участников", callback_data="admin_list")],
        [InlineKeyboardButton(text="💰 Изменить лимит бюджета", callback_data="admin_budget")],
        [InlineKeyboardButton(text="📢 Рассылка ВСЕМ участникам", callback_data="admin_broadcast")],
        [InlineKeyboardButton(text="🎲 Провести жеребьевку сейчас", callback_data="admin_draw_now")],
        [InlineKeyboardButton(text="🎭 Вскрыть карты", callback_data="admin_reveal_now")],
        [InlineKeyboardButton(text="⏰ Настроить авто-таймеры", callback_data="admin_timers")],
        [InlineKeyboardButton(text="📥 Скачать бэкап базы", callback_data="admin_backup")],
        [InlineKeyboardButton(text="📤 Восстановить базу из файла", callback_data="admin_restore")],
        [InlineKeyboardButton(text="🔙 В главное меню", callback_data="back_main")],
    ])


def zodiac_kb():
    builder = []
    row = []
    for sign in ZODIAC_SIGNS:
        row.append(InlineKeyboardButton(text=sign, callback_data=f"zodiac_{sign}"))
        if len(row) == 2:
            builder.append(row)
            row = []
    if row:
        builder.append(row)
    builder.append([InlineKeyboardButton(text="🔙 Назад в меню", callback_data="back_main")])
    return InlineKeyboardMarkup(inline_keyboard=builder)


def consent_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Да, согласен(-на)", callback_data="consent_yes"),
            InlineKeyboardButton(text="❌ Отказаться", callback_data="consent_no")
        ],
        [InlineKeyboardButton(text="🔙 Назад в меню", callback_data="back_main")]
    ])


async def safe_edit_or_send(callback: types.CallbackQuery, text: str, reply_markup=None, parse_mode="HTML"):
    """Безопасно редактирует сообщение или отправляет новое при ошибке редактирования."""
    try:
        await callback.message.edit_text(text, reply_markup=reply_markup, parse_mode=parse_mode)
    except Exception:
        await callback.message.answer(text, reply_markup=reply_markup, parse_mode=parse_mode)


# =====================================================================
# ФОНОВЫЕ ЗАДАЧИ (ПИНГ И РАССЫЛКА)
# =====================================================================
async def self_ping():
    if not RENDER_URL or "onrender.com" not in RENDER_URL:
        return
    try:
        async with ClientSession() as session:
            async with session.get(RENDER_URL, timeout=10) as response:
                logging.info(f"Self-ping sent successfully, status: {response.status}")
    except Exception as e:
        logging.error(f"Self-ping error: {e}")


async def daily_horoscope_broadcast():
    today = datetime.now()
    if today.month == 1 and today.day > 2:
        return

    async with open_db() as db:
        async with db.execute("SELECT user_id, zodiac FROM users WHERE consent_mailing = 1 AND zodiac IS NOT NULL") as cursor:
            users = await cursor.fetchall()

    for user_id, zodiac in users:
        text = (
            f"🎄 <b>Новогодний гороскоп для знака {zodiac}</b>\n"
            f"📅 <i>{today.strftime('%d.%m.%Y')}</i>\n\n"
            f"{random.choice(HOROSCOPES_POOL)}\n\n"
            f"✨ <i>Хорошего дня и праздничного настроения!</i>"
        )
        try:
            await bot.send_message(user_id, text, parse_mode="HTML")
        except Exception as e:
            logging.error(f"Не удалось отправить гороскоп пользователю {user_id}: {e}")


# =====================================================================
# ЖЕРЕБЬЕВКА И ВСКРЫТИЕ ПОДАРКОВ (ГЛОБАЛЬНО И ДЛЯ ОТДЕЛЬНЫХ ГРУПП)
# =====================================================================
async def perform_group_draw(g_code: str) -> tuple[bool, str]:
    """Жеребьевка для конкретной группы"""
    async with open_db() as db:
        async with db.execute("SELECT user_id, fio, wishlist, address FROM users WHERE group_code = ?", (g_code,)) as cursor:
            g_users = await cursor.fetchall()

        if len(g_users) < 2:
            return False, f"В группе {g_code} недостаточно участников (нужно минимум 2)."

        async with db.execute("SELECT budget FROM groups_meta WHERE group_code = ?", (g_code,)) as cursor:
            brow = await cursor.fetchone()
            budget = brow[0] if brow and brow[0] else "Не установлен"

        user_ids = [u[0] for u in g_users]
        targets = user_ids.copy()
        user_map = {u[0]: u for u in g_users}

        for _ in range(100):
            random.shuffle(targets)
            if all(u != t for u, t in zip(user_ids, targets)):
                break
        else:
            targets = user_ids[1:] + user_ids[:1]

        for santa_id, target_id in zip(user_ids, targets):
            await db.execute("UPDATE users SET target_id = ? WHERE user_id = ?", (target_id, santa_id))
            target = user_map[target_id]
            text = (
                f"🎅 <b>Жеребьевка Тайного Санты состоялась!</b>\n"
                f"🏷 Группа: <code>{g_code}</code>\n\n"
                f"Ты даришь подарок участнику:\n"
                f"👤 <b>ФИО:</b> {target[1]}\n"
                f"🎁 <b>Пожелания:</b> {target[2]}\n"
                f"📦 <b>ПВЗ:</b> {target[3]}\n\n"
                f"💰 <b>Бюджет группы:</b> {budget}\n\n"
                f"🤫 Сохраняй интригу!"
            )
            try:
                await bot.send_message(santa_id, text, parse_mode="HTML")
            except Exception as e:
                logging.error(f"Ошибка отправки Санте {santa_id}: {e}")

        await db.execute("UPDATE groups_meta SET draw_done = 1 WHERE group_code = ?", (g_code,))
        await db.commit()

    return True, f"Жеребьевка для группы {g_code} успешно проведена!"


async def perform_group_reveal(g_code: str) -> tuple[bool, str]:
    """Вскрытие карт для конкретной группы"""
    async with open_db() as db:
        async with db.execute("SELECT user_id, fio, target_id FROM users WHERE group_code = ?", (g_code,)) as cursor:
            users = await cursor.fetchall()

    if not users or any(u[2] is None for u in users):
        return False, f"В группе {g_code} жеребьевка еще не проведена!"

    user_map = {u[0]: u[1] for u in users}
    lines = [f"🎭 <b>Вскрытие карт Тайного Санты для группы <code>{g_code}</code>!</b>\nВот кто кому дарил подарки:\n"]
    for u_id, fio, t_id in users:
        target_fio = user_map.get(t_id, "Неизвестно")
        lines.append(f"🎅 <b>{fio}</b> ➔ 🎁 <b>{target_fio}</b>")

    full_text = "\n".join(lines)
    for u_id, _, _ in users:
        try:
            await bot.send_message(u_id, full_text, parse_mode="HTML")
        except Exception as e:
            logging.error(f"Ошибка вскрытия для {u_id}: {e}")

    async with open_db() as db:
        await db.execute("UPDATE groups_meta SET reveal_done = 1 WHERE group_code = ?", (g_code,))
        await db.commit()

    return True, f"Карты для группы {g_code} успешно раскрыты!"


async def perform_draw() -> tuple[bool, str]:
    """Глобальная жеребьевка для всех групп сразу"""
    async with open_db() as db:
        async with db.execute("SELECT group_code FROM groups_meta") as cursor:
            g_rows = await cursor.fetchall()

    if not g_rows:
        return False, "Нет зарегистрированных групп."

    for (g_code,) in g_rows:
        await perform_group_draw(g_code)

    await set_setting("draw_done", "1")
    return True, "Глобальная жеребьевка успешно проведена по всем группам!"


async def perform_reveal() -> tuple[bool, str]:
    """Глобальное вскрытие карт для всех групп сразу"""
    async with open_db() as db:
        async with db.execute("SELECT group_code FROM groups_meta") as cursor:
            g_rows = await cursor.fetchall()

    for (g_code,) in g_rows:
        await perform_group_reveal(g_code)

    await set_setting("reveal_done", "1")
    return True, "Глобальное вскрытие карт успешно проведено!"


async def check_schedules():
    """Проверка таймеров (глобальных и персональных у каждой группы)"""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")

    draw_time = await get_setting("draw_time")
    draw_done = await get_setting("draw_done")
    if draw_time and draw_done == "0" and now_str >= draw_time:
        await perform_draw()

    reveal_time = await get_setting("reveal_time")
    reveal_done = await get_setting("reveal_done")
    if reveal_time and reveal_done == "0" and now_str >= reveal_time:
        await perform_reveal()

    async with open_db() as db:
        async with db.execute("SELECT group_code, draw_time, reveal_time, draw_done, reveal_done FROM groups_meta") as cursor:
            groups = await cursor.fetchall()

    for g_code, g_draw, g_reveal, g_ddone, g_rdone in groups:
        if g_draw and g_ddone == 0 and now_str >= g_draw:
            await perform_group_draw(g_code)
        if g_reveal and g_rdone == 0 and now_str >= g_reveal:
            await perform_group_reveal(g_code)


# =====================================================================
# ХЭНДЛЕРЫ ПОЛЬЗОВАТЕЛЕЙ
# =====================================================================
@dp.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "🎄 <b>Добро пожаловать в праздничную игру «Тайный Санта»!</b>\n\n"
        "Заполни анкету, создай свою группу с пин-кодом или вступи в уже существующую по коду.",
        reply_markup=await user_main_menu_kb(message.from_user.id),
        parse_mode="HTML"
    )


@dp.callback_query(F.data == "back_main")
async def cb_back_main(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    await safe_edit_or_send(
        callback,
        "🎄 <b>Главное меню «Тайного Санты»</b>",
        reply_markup=await user_main_menu_kb(callback.from_user.id),
        parse_mode="HTML"
    )
    await callback.answer()


@dp.callback_query(F.data == "show_budget")
async def cb_show_budget(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    async with open_db() as db:
        async with db.execute("SELECT group_code FROM users WHERE user_id = ?", (user_id,)) as cursor:
            row = await cursor.fetchone()

        budget = "Не установлен"
        if row and row[0]:
            async with db.execute("SELECT budget FROM groups_meta WHERE group_code = ?", (row[0],)) as cur2:
                brow = await cur2.fetchone()
                if brow and brow[0]:
                    budget = brow[0]
        if budget == "Не установлен" or not budget:
            budget = await get_setting("budget")

    await callback.answer(f"💰 Бюджет подарка для вашей группы: {budget}", show_alert=True)


# --- Персональный гороскоп участника ---
@dp.callback_query(F.data == "my_today_horoscope")
async def cb_my_today_horoscope(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    async with open_db() as db:
        async with db.execute("SELECT zodiac FROM users WHERE user_id = ?", (user_id,)) as cursor:
            row = await cursor.fetchone()

    if not row or not row[0]:
        await callback.answer("Вы еще не зарегистрированы или не выбрали знак зодиака!", show_alert=True)
        return

    zodiac = row[0]
    today = datetime.now()
    text = (
        f"⭐ <b>Ваш персональный гороскоп на сегодня</b>\n"
        f"♈️ Знак: <b>{zodiac}</b>\n"
        f"📅 <i>{today.strftime('%d.%m.%Y')}</i>\n\n"
        f"{random.choice(HOROSCOPES_POOL)}\n\n"
        f"✨ <i>Чудесного настроения!</i>"
    )
    await callback.message.answer(text, parse_mode="HTML")
    await callback.answer()


# --- Регистрация ---
@dp.callback_query(F.data == "register")
async def cb_register(callback: types.CallbackQuery, state: FSMContext):
    if await get_user(callback.from_user.id):
        await callback.answer("Вы уже зарегистрированы. Для изменения анкеты откройте раздел «Моя анкета».", show_alert=True)
        return

    await state.set_state(RegStates.waiting_fio)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад в меню", callback_data="back_main")]])
    await callback.message.answer("1️⃣ Введите ваши <b>Фамилию и Имя</b>:", reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@dp.message(RegStates.waiting_fio)
async def process_fio(message: types.Message, state: FSMContext):
    await state.update_data(fio=message.text.strip())
    await state.set_state(RegStates.waiting_group_action)
    await message.answer(
        "2️⃣ Выберите действие с группой:",
        reply_markup=group_action_kb(),
        parse_mode="HTML"
    )


@dp.callback_query(RegStates.waiting_group_action, F.data == "group_create_new")
async def cb_group_create_new(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(RegStates.waiting_new_group_code)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад в меню", callback_data="back_main")]])
    await safe_edit_or_send(
        callback,
        "📝 Введите <b>название (код) для вашей новой группы</b> (например, <code>офис2026</code>):",
        reply_markup=kb,
        parse_mode="HTML"
    )
    await callback.answer()


@dp.message(RegStates.waiting_new_group_code)
async def process_new_group_code(message: types.Message, state: FSMContext):
    g_code = message.text.strip()
    async with open_db() as db:
        async with db.execute("SELECT 1 FROM groups_meta WHERE group_code = ?", (g_code,)) as cursor:
            exists = await cursor.fetchone()

    if exists:
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад в меню", callback_data="back_main")]])
        await message.answer("❌ Группа с таким названием уже занята! Введите другое название:", reply_markup=kb)
        return

    await state.update_data(group_code=g_code)
    await state.set_state(RegStates.waiting_new_group_pin)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад в меню", callback_data="back_main")]])
    await message.answer(
        f"🔑 Установите <b>пин-код</b> для группы <code>{g_code}</code>:",
        reply_markup=kb,
        parse_mode="HTML"
    )


@dp.message(RegStates.waiting_new_group_pin)
async def process_new_group_pin(message: types.Message, state: FSMContext):
    pin = message.text.strip()
    data = await state.get_data()
    g_code = data["group_code"]
    user_id = message.from_user.id

    async with open_db() as db:
        await db.execute(
            "INSERT OR REPLACE INTO groups_meta (group_code, creator_id, pin_code) VALUES (?, ?, ?)",
            (g_code, user_id, pin)
        )
        await db.commit()

    await state.update_data(group_pin=pin)
    await state.set_state(RegStates.waiting_wishlist)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад в меню", callback_data="back_main")]])
    await message.answer(
        f"✅ Группа <b>{g_code}</b> успешно создана!\n\n3️⃣ Напишите ваш <b>вишлист</b>:",
        reply_markup=kb,
        parse_mode="HTML"
    )


@dp.callback_query(RegStates.waiting_group_action, F.data == "group_join_existing")
async def cb_group_join_existing(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(RegStates.waiting_join_group_code)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад в меню", callback_data="back_main")]])
    await safe_edit_or_send(
        callback,
        "🔑 Введите <b>название группы</b>, в которую хотите вступить:",
        reply_markup=kb,
        parse_mode="HTML"
    )
    await callback.answer()


@dp.message(RegStates.waiting_join_group_code)
async def process_join_group_code(message: types.Message, state: FSMContext):
    g_code = message.text.strip()
    async with open_db() as db:
        async with db.execute("SELECT pin_code FROM groups_meta WHERE group_code = ?", (g_code,)) as cursor:
            row = await cursor.fetchone()

    if not row:
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад в меню", callback_data="back_main")]])
        await message.answer("❌ Группа не найдена! Проверьте название:", reply_markup=kb)
        return

    await state.update_data(group_code=g_code, correct_pin=row[0])
    await state.set_state(RegStates.waiting_join_group_pin)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад в меню", callback_data="back_main")]])
    await message.answer(f"🔒 Введите <b>пин-код</b> для группы <code>{g_code}</code>:", reply_markup=kb, parse_mode="HTML")


@dp.message(RegStates.waiting_join_group_pin)
async def process_join_group_pin(message: types.Message, state: FSMContext):
    entered_pin = message.text.strip()
    data = await state.get_data()

    if entered_pin != data["correct_pin"]:
        kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад в меню", callback_data="back_main")]])
        await message.answer("❌ Неверный пин-код! Попробуйте снова:", reply_markup=kb)
        return

    await state.set_state(RegStates.waiting_wishlist)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад в меню", callback_data="back_main")]])
    await message.answer("✅ Пин-код верный!\n\n3️⃣ Напишите ваш <b>вишлист</b>:", reply_markup=kb, parse_mode="HTML")


@dp.message(RegStates.waiting_wishlist)
async def process_wishlist(message: types.Message, state: FSMContext):
    await state.update_data(wishlist=message.text.strip())
    await state.set_state(RegStates.waiting_address)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад в меню", callback_data="back_main")]])
    await message.answer("4️⃣ Укажите <b>адрес пункта выдачи</b>:", reply_markup=kb, parse_mode="HTML")


@dp.message(RegStates.waiting_address)
async def process_address(message: types.Message, state: FSMContext):
    await state.update_data(address=message.text.strip())
    await state.set_state(RegStates.waiting_zodiac)
    await message.answer("5️⃣ Выберите ваш <b>знак зодиака</b>:", reply_markup=zodiac_kb(), parse_mode="HTML")


@dp.callback_query(RegStates.waiting_zodiac, F.data.startswith("zodiac_"))
async def process_zodiac(callback: types.CallbackQuery, state: FSMContext):
    zodiac = callback.data.split("_", 1)[1]
    await state.update_data(zodiac=zodiac)
    await state.set_state(RegStates.waiting_consent)
    await safe_edit_or_send(
        callback,
        f"Вы выбрали знак: <b>{zodiac}</b>\n\n6️⃣ Хотите получать <b>ежедневный новогодний гороскоп</b>?",
        reply_markup=consent_kb(),
        parse_mode="HTML"
    )
    await callback.answer()


@dp.callback_query(RegStates.waiting_consent, F.data.startswith("consent_"))
async def process_consent(callback: types.CallbackQuery, state: FSMContext):
    consent = 1 if callback.data == "consent_yes" else 0
    data = await state.get_data()
    user_id = callback.from_user.id
    username = callback.from_user.username or ""
    g_code = data.get("group_code")

    if not g_code:
        await state.clear()
        await safe_edit_or_send(
            callback,
            "⚠️ Сессия регистрации сбросилась. Пожалуйста, начните регистрацию заново.",
            reply_markup=await user_main_menu_kb(user_id),
            parse_mode="HTML"
        )
        await callback.answer()
        return

    await save_user(user_id, username, data, consent)

    await state.clear()
    await safe_edit_or_send(
        callback,
        "✅ <b>Анкета сохранена!</b>\nВы в группе: <code>" + g_code + "</code>.",
        reply_markup=await user_main_menu_kb(user_id),
        parse_mode="HTML"
    )
    await callback.answer()


@dp.callback_query(F.data == "my_info")
async def cb_my_info(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    user_id = callback.from_user.id
    async with open_db() as db:
        async with db.execute("SELECT fio, group_code, wishlist, address, zodiac, target_id FROM users WHERE user_id = ?", (user_id,)) as cursor:
            row = await cursor.fetchone()

        if not row:
            kb = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="📝 Начать регистрацию", callback_data="register")],
                [InlineKeyboardButton(text="🔙 Назад в меню", callback_data="back_main")],
            ])
            await safe_edit_or_send(
                callback,
                "Вы еще не зарегистрированы. Нажмите кнопку ниже, чтобы заполнить анкету.",
                reply_markup=kb,
            )
            await callback.answer()
            return

        text = (
            f"📋 <b>Ваша анкета:</b>\n"
            f"👤 <b>ФИО:</b> {row[0]}\n"
            f"🏷 <b>Группа:</b> {row[1]}\n"
            f"🎁 <b>Вишлист:</b> {row[2]}\n"
            f"📦 <b>ПВЗ:</b> {row[3]}\n"
            f"♈️ <b>Знак зодиака:</b> {row[4]}\n"
        )

        if row[5]:
            async with db.execute(
                "SELECT fio, wishlist, address FROM users WHERE user_id = ? AND group_code = ?",
                (row[5], row[1]),
            ) as cur2:
                target = await cur2.fetchone()
            if target:
                text += (
                    f"\n🎅 <b>Ваш подопечный:</b>\n"
                    f"👤 <b>ФИО:</b> {target[0]}\n"
                    f"🎁 <b>Вишлист:</b> {target[1]}\n"
                    f"📦 <b>Адрес ПВЗ:</b> {target[2]}"
                )
        else:
            text += "\n⏳ <i>Жеребьевка еще не проводилась.</i>"

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📝 Изменить анкету", callback_data="profile_edit")],
        [InlineKeyboardButton(text="📎 Отправить файл подопечному", callback_data="secret_file_start")],
        [InlineKeyboardButton(text="🔙 Назад в меню", callback_data="back_main")],
    ])
    await safe_edit_or_send(callback, text, reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@dp.callback_query(F.data == "profile_edit")
async def cb_profile_edit(callback: types.CallbackQuery, state: FSMContext):
    user = await get_user(callback.from_user.id)
    if not user:
        await callback.answer("Сначала зарегистрируйтесь.", show_alert=True)
        return

    await state.clear()
    await state.update_data(group_code=user[1])
    await state.set_state(EditProfileStates.waiting_fio)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Отмена", callback_data="back_main")],
    ])
    await safe_edit_or_send(
        callback,
        "Введите новые <b>Фамилию и Имя</b>:",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await callback.answer()


@dp.message(EditProfileStates.waiting_fio)
async def process_edit_fio(message: types.Message, state: FSMContext):
    await state.update_data(fio=message.text.strip())
    await state.set_state(EditProfileStates.waiting_wishlist)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Отмена", callback_data="back_main")],
    ])
    await message.answer("Напишите новый <b>вишлист</b>:", reply_markup=kb, parse_mode="HTML")


@dp.message(EditProfileStates.waiting_wishlist)
async def process_edit_wishlist(message: types.Message, state: FSMContext):
    await state.update_data(wishlist=message.text.strip())
    await state.set_state(EditProfileStates.waiting_address)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Отмена", callback_data="back_main")],
    ])
    await message.answer("Укажите новый <b>адрес пункта выдачи</b>:", reply_markup=kb, parse_mode="HTML")


@dp.message(EditProfileStates.waiting_address)
async def process_edit_address(message: types.Message, state: FSMContext):
    await state.update_data(address=message.text.strip())
    await state.set_state(EditProfileStates.waiting_zodiac)
    await message.answer("Выберите ваш знак зодиака:", reply_markup=zodiac_kb(), parse_mode="HTML")


@dp.callback_query(EditProfileStates.waiting_zodiac, F.data.startswith("zodiac_"))
async def process_edit_zodiac(callback: types.CallbackQuery, state: FSMContext):
    zodiac = callback.data.split("_", 1)[1]
    await state.update_data(zodiac=zodiac)
    await state.set_state(EditProfileStates.waiting_consent)
    await safe_edit_or_send(
        callback,
        f"Вы выбрали знак: <b>{zodiac}</b>\n\nХотите получать <b>ежедневный новогодний гороскоп</b>?",
        reply_markup=consent_kb(),
        parse_mode="HTML",
    )
    await callback.answer()


@dp.callback_query(EditProfileStates.waiting_consent, F.data.startswith("consent_"))
async def process_edit_consent(callback: types.CallbackQuery, state: FSMContext):
    consent = 1 if callback.data == "consent_yes" else 0
    data = await state.get_data()
    await save_user(
        callback.from_user.id,
        callback.from_user.username or "",
        data,
        consent,
    )
    await state.clear()
    await safe_edit_or_send(
        callback,
        "✅ <b>Анкета обновлена!</b>",
        reply_markup=await user_main_menu_kb(callback.from_user.id),
        parse_mode="HTML",
    )
    await callback.answer()


@dp.callback_query(F.data == "secret_file_start")
async def cb_secret_file_start(callback: types.CallbackQuery, state: FSMContext):
    target_id = await get_user_target_id(callback.from_user.id)
    if not target_id:
        await callback.answer("Жеребьевка еще не проведена или подопечный больше не в вашей группе.", show_alert=True)
        return

    await state.set_state(UserStates.waiting_secret_file)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Отмена", callback_data="back_main")],
    ])
    await safe_edit_or_send(
        callback,
        "📎 Пришлите файл, фото, видео или аудио — я передам его вашему подопечному анонимно.\n"
        "Не указывайте свое имя в подписи или самом файле.",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await callback.answer()


@dp.message(UserStates.waiting_secret_file)
async def process_secret_file(message: types.Message, state: FSMContext):
    if not any((message.document, message.photo, message.video, message.audio,
                message.animation, message.voice, message.video_note)):
        await message.answer("Пришлите файл или медиафайл. Для отмены нажмите кнопку «Отмена».")
        return

    target_id = await get_user_target_id(message.from_user.id)
    if not target_id:
        await state.clear()
        await message.answer("Не удалось найти вашего подопечного. Отправка отменена.")
        return

    try:
        await bot.copy_message(
            chat_id=target_id,
            from_chat_id=message.chat.id,
            message_id=message.message_id,
        )
    except Exception:
        logging.exception("Не удалось анонимно передать файл от пользователя %s", message.from_user.id)
        await message.answer("Не удалось передать файл. Попробуйте отправить его еще раз или отмените.")
        return

    await state.clear()
    await message.answer("✅ Файл передан подопечному без указания отправителя.")


# =====================================================================
# МЕНЮ СОЗДАТЕЛЯ ОТДЕЛЬНОЙ ГРУППЫ
# =====================================================================
@dp.callback_query(F.data == "group_admin_menu")
async def cb_group_admin_menu(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    user_id = callback.from_user.id
    async with open_db() as db:
        async with db.execute("SELECT group_code, pin_code, budget, draw_time, reveal_time FROM groups_meta WHERE creator_id = ?", (user_id,)) as cursor:
            row = await cursor.fetchone()
    if not row:
        await callback.answer("Вы не создатель группы.", show_alert=True)
        return

    g_code, pin, budget, d_time, r_time = row
    await safe_edit_or_send(
        callback,
        f"👑 <b>Управление вашей группой:</b> <code>{g_code}</code>\n"
        f"🔑 Пин-код: <code>{pin}</code>\n"
        f"💰 Бюджет: <code>{budget}</code>\n"
        f"⏰ Жеребьевка: <code>{d_time or 'не задано'}</code>\n"
        f"⏰ Вскрытие: <code>{r_time or 'не задано'}</code>",
        reply_markup=group_admin_kb(),
        parse_mode="HTML"
    )
    await callback.answer()


@dp.callback_query(F.data == "g_admin_list")
async def cb_g_admin_list(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    async with open_db() as db:
        async with db.execute("SELECT group_code FROM groups_meta WHERE creator_id = ?", (user_id,)) as cursor:
            g_row = await cursor.fetchone()
        if not g_row:
            await callback.answer("Группа не найдена.", show_alert=True)
            return
        g_code = g_row[0]

        async with db.execute("SELECT user_id, username, fio, target_id FROM users WHERE group_code = ?", (g_code,)) as cursor:
            users = await cursor.fetchall()

    lines = [f"👥 <b>Участники группы <code>{g_code}</code> ({len(users)}):</b>\n"]
    for i, (_, uname, fio, _) in enumerate(users, 1):
        tag = f"(@{uname})" if uname else ""
        lines.append(f"{i}. <b>{fio}</b> {tag}")

    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="group_admin_menu")]])
    await safe_edit_or_send(callback, "\n".join(lines), reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@dp.callback_query(F.data == "g_admin_budget")
async def cb_g_admin_budget(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(GroupAdminStates.waiting_budget)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="group_admin_menu")]])
    await safe_edit_or_send(
        callback,
        "💰 Введите новый лимит бюджета для вашей группы (например: <code>до 1500 руб.</code>):",
        reply_markup=kb,
        parse_mode="HTML"
    )
    await callback.answer()


@dp.message(GroupAdminStates.waiting_budget)
async def process_g_admin_budget(message: types.Message, state: FSMContext):
    new_budget = message.text.strip()
    user_id = message.from_user.id
    await state.clear()

    async with open_db() as db:
        async with db.execute("SELECT group_code FROM groups_meta WHERE creator_id = ?", (user_id,)) as cursor:
            g_row = await cursor.fetchone()
        if not g_row:
            await message.answer("Ошибка: группа не найдена.")
            return
        g_code = g_row[0]
        await db.execute("UPDATE groups_meta SET budget = ? WHERE group_code = ?", (new_budget, g_code))
        await db.commit()

    await message.answer(f"✅ Бюджет для группы <b>{g_code}</b> успешно обновлен: {new_budget}", reply_markup=await user_main_menu_kb(user_id), parse_mode="HTML")


@dp.callback_query(F.data == "g_admin_timers")
async def cb_g_admin_timers(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(GroupAdminStates.waiting_draw_time)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="group_admin_menu")]])
    await safe_edit_or_send(
        callback,
        "⏰ Введите дату и время жеребьевки <b>для вашей группы</b> в формате <code>ГГГГ-ММ-ДД ЧЧ:ММ</code> (или напишите <code>пропустить</code>):",
        reply_markup=kb,
        parse_mode="HTML"
    )
    await callback.answer()


@dp.message(GroupAdminStates.waiting_draw_time)
async def process_g_draw_time(message: types.Message, state: FSMContext):
    val = message.text.strip()
    user_id = message.from_user.id
    async with open_db() as db:
        async with db.execute("SELECT group_code FROM groups_meta WHERE creator_id = ?", (user_id,)) as cursor:
            g_row = await cursor.fetchone()
        if g_row and val.lower() != "пропустить":
            await db.execute("UPDATE groups_meta SET draw_time = ?, draw_done = 0 WHERE group_code = ?", (val, g_row[0]))
            await db.commit()

    await state.set_state(GroupAdminStates.waiting_reveal_time)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Назад", callback_data="group_admin_menu")],
    ])
    await message.answer(
        "Теперь введите дату и время <b>вскрытия карт для вашей группы</b> "
        "в формате <code>ГГГГ-ММ-ДД ЧЧ:ММ</code> (или <code>пропустить</code>):",
        reply_markup=kb,
        parse_mode="HTML",
    )


@dp.message(GroupAdminStates.waiting_reveal_time)
async def process_g_reveal_time(message: types.Message, state: FSMContext):
    val = message.text.strip()
    user_id = message.from_user.id
    async with open_db() as db:
        async with db.execute("SELECT group_code FROM groups_meta WHERE creator_id = ?", (user_id,)) as cursor:
            g_row = await cursor.fetchone()
        if g_row and val.lower() != "пропустить":
            await db.execute("UPDATE groups_meta SET reveal_time = ?, reveal_done = 0 WHERE group_code = ?", (val, g_row[0]))
            await db.commit()

    await state.clear()
    await message.answer("✅ Персональные таймеры вашей группы успешно сохранены!", reply_markup=await user_main_menu_kb(user_id))


@dp.callback_query(F.data == "g_admin_broadcast")
async def cb_g_admin_broadcast(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(GroupAdminStates.waiting_broadcast)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="group_admin_menu")]])
    await safe_edit_or_send(
        callback,
        "📢 Введите текст сообщения для рассылки участникам <b>только вашей группы</b>:",
        reply_markup=kb,
        parse_mode="HTML"
    )
    await callback.answer()


@dp.message(GroupAdminStates.waiting_broadcast)
async def process_g_broadcast(message: types.Message, state: FSMContext):
    text = message.text
    user_id = message.from_user.id
    await state.clear()

    async with open_db() as db:
        async with db.execute("SELECT group_code FROM groups_meta WHERE creator_id = ?", (user_id,)) as cursor:
            g_row = await cursor.fetchone()
        if not g_row:
            await message.answer("Ошибка: группа не найдена.")
            return
        g_code = g_row[0]

        async with db.execute("SELECT user_id FROM users WHERE group_code = ?", (g_code,)) as cursor:
            users = await cursor.fetchall()

    success = 0
    for (u_id,) in users:
        try:
            await bot.send_message(u_id, f"📢 <b>Сообщение от создателя группы {g_code}:</b>\n\n{text}", parse_mode="HTML")
            success += 1
        except Exception as e:
            logging.error(f"Ошибка рассылки группы для {u_id}: {e}")

    await message.answer(f"✅ Рассылка по группе завершена! Получили: {success} участников.", reply_markup=await user_main_menu_kb(user_id))


@dp.callback_query(F.data == "g_admin_draw_now")
async def cb_g_admin_draw_now(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    async with open_db() as db:
        async with db.execute("SELECT group_code FROM groups_meta WHERE creator_id = ?", (user_id,)) as cursor:
            g_row = await cursor.fetchone()
    if not g_row:
        await callback.answer("Группа не найдена.", show_alert=True)
        return
    _, msg = await perform_group_draw(g_row[0])
    await callback.answer(msg, show_alert=True)


@dp.callback_query(F.data == "g_admin_reveal_now")
async def cb_g_admin_reveal_now(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    async with open_db() as db:
        async with db.execute("SELECT group_code FROM groups_meta WHERE creator_id = ?", (user_id,)) as cursor:
            g_row = await cursor.fetchone()
    if not g_row:
        await callback.answer("Группа не найдена.", show_alert=True)
        return
    _, msg = await perform_group_reveal(g_row[0])
    await callback.answer(msg, show_alert=True)


@dp.callback_query(F.data == "g_admin_delete")
async def cb_g_admin_delete(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    async with open_db() as db:
        async with db.execute("SELECT group_code FROM groups_meta WHERE creator_id = ?", (user_id,)) as cursor:
            g_row = await cursor.fetchone()
        if not g_row:
            await callback.answer("Вы не создатель группы.", show_alert=True)
            return
        g_code = g_row[0]

        async with db.execute("SELECT user_id FROM users WHERE group_code = ?", (g_code,)) as cursor:
            group_users = await cursor.fetchall()

        await db.execute("DELETE FROM groups_meta WHERE group_code = ?", (g_code,))
        await db.execute("DELETE FROM users WHERE group_code = ?", (g_code,))
        await db.commit()

    for (u_id,) in group_users:
        try:
            await bot.send_message(u_id, f"⚠️ Группа <b>{g_code}</b> была удалена ее создателем.", parse_mode="HTML")
        except Exception:
            pass

    await safe_edit_or_send(
        callback,
        f"🗑 Группа <b>{g_code}</b> и ее участники успешно удалены!",
        reply_markup=await user_main_menu_kb(user_id),
        parse_mode="HTML"
    )
    await callback.answer()


# =====================================================================
# СУПЕР-АДМИН ПАНЕЛЬ СОЗДАТЕЛЯ БОТА (9892)
# =====================================================================
@dp.callback_query(F.data == "admin_enter")
async def cb_admin_enter(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_password)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад в меню", callback_data="back_main")]])
    await safe_edit_or_send(callback, "🔐 Введите <b>секретный код создателя бота</b>:", reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@dp.message(AdminStates.waiting_password)
async def process_admin_password(message: types.Message, state: FSMContext):
    if ADMIN_PASSWORD and message.text.strip() == ADMIN_PASSWORD:
        await state.clear()
        await message.answer("⚙️ <b>Панель создателя бота успешно открыта</b>", reply_markup=admin_kb(), parse_mode="HTML")
    else:
        await message.answer("❌ <b>Неверный код!</b>", reply_markup=await user_main_menu_kb(message.from_user.id), parse_mode="HTML")
        await state.clear()


@dp.callback_query(F.data == "admin_list")
async def cb_admin_list(callback: types.CallbackQuery):
    async with open_db() as db:
        async with db.execute("SELECT user_id, username, fio, group_code, target_id FROM users") as cursor:
            users = await cursor.fetchall()

    if not users:
        await callback.answer("Пока никто не зарегистрировался.", show_alert=True)
        return

    lines = [f"👥 <b>Всего участников в боте: {len(users)}</b>\n"]
    for i, (_, uname, fio, gcode, _) in enumerate(users, 1):
        tag = f"(@{uname})" if uname else ""
        lines.append(f"{i}. <b>{fio}</b> [Группа: <code>{gcode}</code>] {tag}")

    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="admin_enter_back")]])
    await safe_edit_or_send(callback, "\n".join(lines), reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@dp.callback_query(F.data == "admin_budget")
async def cb_admin_budget(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_budget)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="admin_enter_back")]])
    await safe_edit_or_send(callback, "💰 Введите новый глобальный лимит бюджета:", reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@dp.callback_query(F.data == "admin_enter_back")
async def cb_admin_enter_back(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    await safe_edit_or_send(callback, "⚙️ <b>Панель создателя бота успешно открыта</b>", reply_markup=admin_kb(), parse_mode="HTML")
    await callback.answer()


@dp.message(AdminStates.waiting_budget)
async def process_admin_budget(message: types.Message, state: FSMContext):
    await set_setting("budget", message.text.strip())
    await state.clear()
    await message.answer(f"✅ Глобальный бюджет обновлен: <b>{message.text.strip()}</b>", reply_markup=admin_kb(), parse_mode="HTML")


@dp.callback_query(F.data == "admin_broadcast")
async def cb_admin_broadcast(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_broadcast)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="admin_enter_back")]])
    await safe_edit_or_send(callback, "📢 Введите текст рассылки для <b>абсолютно всех участников</b>:", reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@dp.message(AdminStates.waiting_broadcast)
async def process_admin_broadcast(message: types.Message, state: FSMContext):
    text = message.text
    await state.clear()
    async with open_db() as db:
        async with db.execute("SELECT user_id FROM users") as cursor:
            users = await cursor.fetchall()

    success = 0
    for (u_id,) in users:
        try:
            await bot.send_message(u_id, f"📢 <b>Сообщение от создателя бота:</b>\n\n{text}", parse_mode="HTML")
            success += 1
        except Exception as e:
            logging.error(f"Ошибка рассылки для {u_id}: {e}")

    await message.answer(f"✅ Рассылка завершена! Получили: {success} участников.", reply_markup=admin_kb(), parse_mode="HTML")


@dp.callback_query(F.data == "admin_draw_now")
async def cb_admin_draw_now(callback: types.CallbackQuery):
    _, msg = await perform_draw()
    await callback.answer(msg, show_alert=True)


@dp.callback_query(F.data == "admin_reveal_now")
async def cb_admin_reveal_now(callback: types.CallbackQuery):
    _, msg = await perform_reveal()
    await callback.answer(msg, show_alert=True)


@dp.callback_query(F.data == "admin_timers")
async def cb_admin_timers(callback: types.CallbackQuery, state: FSMContext):
    d_time = await get_setting("draw_time") or "не задано"
    r_time = await get_setting("reveal_time") or "не задано"
    await state.set_state(AdminStates.waiting_draw_time)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="admin_enter_back")]])
    await safe_edit_or_send(
        callback,
        f"⏰ <b>Глобальные таймеры (UTC):</b>\n• Жеребьевка: <code>{d_time}</code>\n• Вскрытие: <code>{r_time}</code>\n\nВведите дату и время жеребьевки в формате <code>ГГГГ-ММ-ДД ЧЧ:ММ</code>:",
        reply_markup=kb,
        parse_mode="HTML"
    )
    await callback.answer()


@dp.message(AdminStates.waiting_draw_time)
async def process_draw_time(message: types.Message, state: FSMContext):
    val = message.text.strip()
    if val.lower() != "пропустить":
        await set_setting("draw_time", val)
        await set_setting("draw_done", "0")
    await state.set_state(AdminStates.waiting_reveal_time)
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Назад", callback_data="admin_enter_back")],
    ])
    await message.answer(
        "Теперь введите дату и время вскрытия карт "
        "в формате <code>ГГГГ-ММ-ДД ЧЧ:ММ</code> (или напишите <code>пропустить</code>):",
        reply_markup=kb,
        parse_mode="HTML",
    )


@dp.message(AdminStates.waiting_reveal_time)
async def process_reveal_time(message: types.Message, state: FSMContext):
    val = message.text.strip()
    if val.lower() != "пропустить":
        await set_setting("reveal_time", val)
        await set_setting("reveal_done", "0")
    await state.clear()
    await message.answer("✅ Таймеры сохранены!", reply_markup=admin_kb())


@dp.callback_query(F.data == "admin_backup")
async def cb_admin_backup(callback: types.CallbackQuery):
    if os.path.exists(DB_PATH):
        await callback.message.answer_document(FSInputFile(DB_PATH), caption="📦 Резервная копия базы данных.")
    await callback.answer()


@dp.callback_query(F.data == "admin_restore")
async def cb_admin_restore(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_db_file)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="admin_enter_back")]])
    await safe_edit_or_send(callback, "📤 Отправьте файл <code>santa.db</code> для восстановления:", reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@dp.message(AdminStates.waiting_db_file, F.document)
async def process_restore_file(message: types.Message, state: FSMContext):
    file = await bot.get_file(message.document.file_id)
    await bot.download_file(file.file_path, DB_PATH)
    await init_db()
    await state.clear()
    await message.answer("✅ База данных восстановлена!", reply_markup=admin_kb())


# =====================================================================
# ВЕБ-СЕРВЕР ДЛЯ RENDER
# =====================================================================
async def handle_ping(request):
    return web.Response(text="Santa Bot is alive and running!")


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", handle_ping)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()
    logging.info(f"Web server started on port {port}")


# =====================================================================
# ТОЧКА ВХОДА
# =====================================================================
async def main():
    await init_db()

    scheduler.add_job(check_schedules, "interval", minutes=1)
    scheduler.add_job(daily_horoscope_broadcast, "cron", hour=9, minute=0)
    scheduler.add_job(self_ping, "interval", minutes=4)
    scheduler.start()

    await start_web_server()
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
