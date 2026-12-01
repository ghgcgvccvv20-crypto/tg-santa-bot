import asyncio
import logging
import os
import random
from datetime import datetime

import aiosqlite
from aiohttp import web, ClientSession
from aiogram import Bot, Dispatcher, F, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, FSInputFile
from apscheduler.schedulers.asyncio import AsyncIOScheduler

# =====================================================================
# НАСТРОЙКИ БОТА И СИСТЕМНЫЕ ПАРАМЕТРЫ
# =====================================================================
BOT_TOKEN = "9194771069:AAH29ictycBEGNc3hwyIj19DcvLawuCeR1o"  # <-- Обязательно укажите ваш токен от BotFather!
ADMIN_PASSWORD = "9892"                                 # <-- Секретный код для доступа в админ-панель
RENDER_URL = "https://tg-santa-bot.onrender.com"        # <-- Ссылка на ваш сервис на Render для само-пинга
DB_PATH = "santa.db"                                    # <-- Путь к локальному файлу базы данных SQLite

# Настройка системы логирования для отслеживания работы бота в реальном времени
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(name)s - %(message)s"
)

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
scheduler = AsyncIOScheduler()

# Список знаков зодиака для выбора при регистрации
ZODIAC_SIGNS = [
    "♈️ Овен", "♉️ Телец", "♊️ Близнецы", "♋️ Рак",
    "♌️ Лев", "♍️ Дева", "♎️ Весы", "♏️ Скорпион",
    "♐️ Стрелец", "♑️ Козерог", "♒️ Водолей", "♓️ Рыбы"
]

# Пул праздничных новогодних гороскопов для ежедневной утренней рассылки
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
# СОСТОЯНИЯ МАШИНЫ СОСТОЯНИЙ (FSM) ДЛЯ ПОЛЬЗОВАТЕЛЕЙ И АДМИНА
# =====================================================================
class RegStates(StatesGroup):
    waiting_fio = State()
    waiting_group_code = State()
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


# =====================================================================
# РАБОТА С БАЗОЙ ДАННЫХ (SQLite)
# =====================================================================
async def init_db():
    """Инициализация базы данных и создание таблиц участников и настроек"""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                fio TEXT,
                group_code TEXT,
                wishlist TEXT,
                address TEXT,
                zodiac TEXT,
                consent_mailing INTEGER DEFAULT 1,
                target_id INTEGER
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)
        # Установка базовых дефолтных значений в настройки
        await db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('budget', 'Не установлен')")
        await db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('draw_done', '0')")
        await db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('reveal_done', '0')")
        await db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('draw_time', '')")
        await db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('reveal_time', '')")
        await db.commit()


async def get_setting(key: str) -> str:
    """Вспомогательная функция для получения настроек системы"""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT value FROM settings WHERE key = ?", (key,)) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else ""


async def set_setting(key: str, value: str):
    """Вспомогательная функция для сохранения настроек системы"""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))
        await db.commit()


# =====================================================================
# КЛАВИАТУРЫ И ИНТЕРФЕЙС
# =====================================================================
def main_menu_kb():
    """Главная клавиатура бота для участников"""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="📝 Регистрация / Изменить анкету", callback_data="register")],
        [InlineKeyboardButton(text="👤 Моя анкета и подопечный", callback_data="my_info")],
        [InlineKeyboardButton(text="💰 Узнать бюджет подарка", callback_data="show_budget")],
        [InlineKeyboardButton(text="⚙️ Админ-панель", callback_data="admin_enter")],
    ])


def admin_kb():
    """Панель управления администратора"""
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="👥 Список участников", callback_data="admin_list")],
        [InlineKeyboardButton(text="💰 Изменить лимит бюджета", callback_data="admin_budget")],
        [InlineKeyboardButton(text="📢 Рассылка всем участникам", callback_data="admin_broadcast")],
        [InlineKeyboardButton(text="🎲 Провести жеребьевку сейчас", callback_data="admin_draw_now")],
        [InlineKeyboardButton(text="🎭 Вскрыть карты (кто кому дарит)", callback_data="admin_reveal_now")],
        [InlineKeyboardButton(text="⏰ Настроить авто-таймеры", callback_data="admin_timers")],
        [InlineKeyboardButton(text="📥 Скачать бэкап базы", callback_data="admin_backup")],
        [InlineKeyboardButton(text="📤 Восстановить базу из файла", callback_data="admin_restore")],
        [InlineKeyboardButton(text="🔙 В главное меню", callback_data="back_main")],
    ])


def zodiac_kb():
    """Клавиатура выбора знака зодиака сеткой 2х6"""
    builder = []
    row = []
    for sign in ZODIAC_SIGNS:
        row.append(InlineKeyboardButton(text=sign, callback_data=f"zodiac_{sign}"))
        if len(row) == 2:
            builder.append(row)
            row = []
    if row:
        builder.append(row)
    return InlineKeyboardMarkup(inline_keyboard=builder)


def consent_kb():
    """Клавиатура согласия на получение ежедневного утреннего гороскопа"""
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Да, согласен(-на)", callback_data="consent_yes"),
            InlineKeyboardButton(text="❌ Отказаться", callback_data="consent_no")
        ]
    ])


# =====================================================================
# ФОНОВЫЕ ЗАДАЧИ (ПИНГ И РАССЫЛКИ)
# =====================================================================
async def self_ping():
    """Функция предотвращения засыпания бота на бесплатном тарифе Render (каждые 4 минуты)"""
    if not RENDER_URL or "onrender.com" not in RENDER_URL:
        return
    try:
        async with ClientSession() as session:
            async with session.get(RENDER_URL, timeout=10) as response:
                logging.info(f"Self-ping sent successfully, status: {response.status}")
    except Exception as e:
        logging.error(f"Self-ping error: {e}")


async def daily_horoscope_broadcast():
    """Автоматическая утренняя рассылка новогоднего гороскопа по знакам зодиака до 2 января"""
    today = datetime.now()
    if today.month == 1 and today.day > 2:
        return

    async with aiosqlite.connect(DB_PATH) as db:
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
# ЛОГИКА ЖЕРЕБЬЕВКИ И ВСКРЫТИЯ ПОДАРКОВ ПО ГРУППАМ
# =====================================================================
async def perform_draw() -> tuple[bool, str]:
    """Проведение умной жеребьевки внутри каждой отдельной группы без самовыпаданий"""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT user_id, fio, group_code, wishlist, address FROM users") as cursor:
            users = await cursor.fetchall()

        if len(users) < 2:
            return False, "Недостаточно участников для жеребьевки (нужно минимум 2 на весь проект)."

        # Разделяем участников по их уникальным кодам групп
        groups = {}
        for u in users:
            g_code = u[2] or "default"
            groups.setdefault(g_code, []).append(u)

        user_map = {u[0]: u for u in users}
        budget = await get_setting("budget")
        total_paired = 0

        for g_code, g_users in groups.items():
            if len(g_users) < 2:
                continue  # В группе должно быть хотя бы 2 человека
            
            user_ids = [u[0] for u in g_users]
            targets = user_ids.copy()

            # Перемешиваем получателей до тех пор, пока никто не подарит подарок самому себе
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
                    f"🎁 <b>Пожелания (вишлист):</b> {target[3]}\n"
                    f"📦 <b>Адрес ПВЗ:</b> {target[4]}\n\n"
                    f"💰 <b>Рекомендуемый бюджет:</b> {budget}\n\n"
                    f"🤫 Сохраняй интригу до дня вскрытия!"
                )
                try:
                    await bot.send_message(santa_id, text, parse_mode="HTML")
                except Exception as e:
                    logging.error(f"Не удалось отправить сообщение Санте {santa_id}: {e}")
                total_paired += 1

        await db.commit()
    
    if total_paired == 0:
        return False, "В группах должно быть не менее 2 участников для проведения жеребьевки!"

    await set_setting("draw_done", "1")
    return True, "Жеребьевка успешно проведена во всех группах!"


async def perform_reveal() -> tuple[bool, str]:
    """Раскрытие карт: рассылка итоговой таблицы всем участникам"""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT user_id, fio, target_id FROM users") as cursor:
            users = await cursor.fetchall()

    if not users or any(u[2] is None for u in users):
        return False, "Жеребьевка еще не проведена или завершена не для всех!"

    user_map = {u[0]: u[1] for u in users}
    lines = ["🎭 <b>Вскрытие карт Тайного Санты!</b>\nВот кто кому готовил замечательные подарки:\n"]
    for u_id, fio, t_id in users:
        target_fio = user_map.get(t_id, "Неизвестно")
        lines.append(f"🎅 <b>{fio}</b> ➔ 🎁 <b>{target_fio}</b>")

    full_text = "\n".join(lines)
    for u_id, _, _ in users:
        try:
            await bot.send_message(u_id, full_text, parse_mode="HTML")
        except Exception as e:
            logging.error(f"Ошибка отправки вскрытия пользователю {u_id}: {e}")

    await set_setting("reveal_done", "1")
    return True, "Карты успешно раскрыты!"


async def check_schedules():
    """Проверка срабатывания автоматических таймеров по расписанию"""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    
    draw_time = await get_setting("draw_time")
    draw_done = await get_setting("draw_done")
    if draw_time and draw_done == "0" and now_str >= draw_time:
        await perform_draw()

    reveal_time = await get_setting("reveal_time")
    reveal_done = await get_setting("reveal_done")
    if reveal_time and reveal_done == "0" and now_str >= reveal_time:
        await perform_reveal()


# =====================================================================
# ОБРАБОТЧИКИ КОМАНД И СООБЩЕНИЙ ПОЛЬЗОВАТЕЛЕЙ
# =====================================================================
@dp.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext):
    """Стартовое приветствие и главное меню"""
    await state.clear()
    await message.answer(
        "🎄 <b>Добро пожаловать в праздничную игру «Тайный Санта»!</b>\n\n"
        "Заполни свою анкету, укажи секретный код группы, чтобы играть со своими людьми, "
        "добавь пожелания, выбери знак зодиака для ежедневного гороскопа и укажи адрес пункта выдачи.",
        reply_markup=main_menu_kb(),
        parse_mode="HTML"
    )


@dp.callback_query(F.data == "back_main")
async def cb_back_main(callback: types.CallbackQuery, state: FSMContext):
    """Возврат в главное меню из любого раздела"""
    await state.clear()
    await callback.message.edit_text(
        "🎄 <b>Главное меню «Тайного Санты»</b>",
        reply_markup=main_menu_kb(),
        parse_mode="HTML"
    )
    await callback.answer()


@dp.callback_query(F.data == "show_budget")
async def cb_show_budget(callback: types.CallbackQuery):
    """Быстрый показ текущего лимита бюджета подарка"""
    budget = await get_setting("budget")
    await callback.answer(f"💰 Бюджет подарка: {budget}", show_alert=True)


# --- Цепочка регистрации участника ---
@dp.callback_query(F.data == "register")
async def cb_register(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(RegStates.waiting_fio)
    await callback.message.answer("1️⃣ Введите ваши <b>Фамилию и Имя</b>:", parse_mode="HTML")
    await callback.answer()


@dp.message(RegStates.waiting_fio)
async def process_fio(message: types.Message, state: FSMContext):
    await state.update_data(fio=message.text.strip())
    await state.set_state(RegStates.waiting_group_code)
    await message.answer(
        "2️⃣ Введите <b>код вашей группы</b> (например, <code>офис2026</code> или <code>семья</code>). "
        "Система проведет жеребьевку внутри вашей группы, чтобы вы не попали к чужим людям:",
        parse_mode="HTML"
    )


@dp.message(RegStates.waiting_group_code)
async def process_group_code(message: types.Message, state: FSMContext):
    await state.update_data(group_code=message.text.strip())
    await state.set_state(RegStates.waiting_wishlist)
    await message.answer("3️⃣ Напишите ваш <b>вишлист</b> (пожелания к подарку, увлечения, размеры или то, чего дарить не стоит):", parse_mode="HTML")


@dp.message(RegStates.waiting_wishlist)
async def process_wishlist(message: types.Message, state: FSMContext):
    await state.update_data(wishlist=message.text.strip())
    await state.set_state(RegStates.waiting_address)
    await message.answer("4️⃣ Укажите <b>адрес пункта выдачи</b> (Ozon, Wildberries или Яндекс Маркет) и ваш номер телефона для получения заказа:", parse_mode="HTML")


@dp.message(RegStates.waiting_address)
async def process_address(message: types.Message, state: FSMContext):
    await state.update_data(address=message.text.strip())
    await state.set_state(RegStates.waiting_zodiac)
    await message.answer("5️⃣ Выберите ваш <b>знак зодиака</b> (нужен для новогоднего ежедневного гороскопа):", reply_markup=zodiac_kb(), parse_mode="HTML")


@dp.callback_query(RegStates.waiting_zodiac, F.data.startswith("zodiac_"))
async def process_zodiac(callback: types.CallbackQuery, state: FSMContext):
    zodiac = callback.data.split("_", 1)[1]
    await state.update_data(zodiac=zodiac)
    await state.set_state(RegStates.waiting_consent)
    await callback.message.edit_text(
        f"Вы выбрали знак: <b>{zodiac}</b>\n\n"
        "6️⃣ Хотите ли вы получать <b>ежедневный новогодний гороскоп</b> в утренней рассылке (до 2 января)?",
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

    # Сохранение участника в базу данных
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO users (user_id, username, fio, group_code, wishlist, address, zodiac, consent_mailing)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                username=excluded.username,
                fio=excluded.fio,
                group_code=excluded.group_code,
                wishlist=excluded.wishlist,
                address=excluded.address,
                zodiac=excluded.zodiac,
                consent_mailing=excluded.consent_mailing
        """, (user_id, username, data["fio"], data["group_code"], data["wishlist"], data["address"], data["zodiac"], consent))
        await db.commit()

    await state.clear()
    await callback.message.edit_text(
        "✅ <b>Анкета успешно сохранена!</b>\n"
        f"Вы зарегистрированы в группе: <code>{data['group_code']}</code>.\n\n"
        "Ожидайте проведения жеребьевки организатором.",
        reply_markup=main_menu_kb(),
        parse_mode="HTML"
    )


@dp.callback_query(F.data == "my_info")
async def cb_my_info(callback: types.CallbackQuery):
    """Просмотр своей анкеты и информации о подопечном"""
    user_id = callback.from_user.id
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT fio, group_code, wishlist, address, zodiac, target_id FROM users WHERE user_id = ?", (user_id,)) as cursor:
            row = await cursor.fetchone()

        if not row:
            await callback.answer("Вы еще не зарегистрированы в игре! Нажмите «Регистрация».", show_alert=True)
            return

        text = (
            f"📋 <b>Ваша анкета участника:</b>\n"
            f"👤 <b>ФИО:</b> {row[0]}\n"
            f"🏷 <b>Группа:</b> {row[1]}\n"
            f"🎁 <b>Вишлист:</b> {row[2]}\n"
            f"📦 <b>Пункт выдачи:</b> {row[3]}\n"
            f"♈️ <b>Знак зодиака:</b> {row[4]}\n"
        )

        if row[5]:
            async with db.execute("SELECT fio, wishlist, address FROM users WHERE user_id = ?", (row[5],)) as cur2:
                target = await cur2.fetchone()
            if target:
                text += (
                    f"\n🎅 <b>Ваш подопечный (кому вы дарите подарок):</b>\n"
                    f"👤 <b>ФИО:</b> {target[0]}\n"
                    f"🎁 <b>Вишлист:</b> {target[1]}\n"
                    f"📦 <b>Адрес ПВЗ:</b> {target[2]}"
                )
        else:
            text += "\n⏳ <i>Жеребьевка в вашей группе еще не проводилась.</i>"

    await callback.message.answer(text, parse_mode="HTML")
    await callback.answer()


# =====================================================================
# АДМИН-ПАНЕЛЬ С ЗАЩИТОЙ ПАРОЛЕМ 9892
# =====================================================================
@dp.callback_query(F.data == "admin_enter")
async def cb_admin_enter(callback: types.CallbackQuery, state: FSMContext):
    """Запрос секретного пароля администратора"""
    await state.set_state(AdminStates.waiting_password)
    await callback.message.edit_text(
        "🔐 Введите <b>секретный код администратора</b>:",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Отмена", callback_data="back_main")]]),
        parse_mode="HTML"
    )
    await callback.answer()


@dp.message(AdminStates.waiting_password)
async def process_admin_password(message: types.Message, state: FSMContext):
    """Проверка введенного пароля (9892)"""
    if message.text.strip() == ADMIN_PASSWORD:
        await state.clear()
        await message.answer("⚙️ <b>Панель администратора успешно открыта</b>", reply_markup=admin_kb(), parse_mode="HTML")
    else:
        await message.answer("❌ <b>Неверный код!</b> Доступ в панель управления запрещен.", reply_markup=main_menu_kb(), parse_mode="HTML")
        await state.clear()


@dp.callback_query(F.data == "admin_list")
async def cb_admin_list(callback: types.CallbackQuery):
    """Просмотр списка всех зарегистрированных участников"""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT user_id, username, fio, group_code, target_id FROM users") as cursor:
            users = await cursor.fetchall()

    if not users:
        await callback.answer("Пока никто не зарегистрировался.", show_alert=True)
        return

    user_map = {u[0]: u[2] for u in users}
    lines = [f"👥 <b>Зарегистрировано участников: {len(users)}</b>\n"]
    for i, (uid, uname, fio, gcode, tid) in enumerate(users, 1):
        tag = f"(@{uname})" if uname else ""
        target_str = f" ➔ дарит: <i>{user_map.get(tid)}</i>" if tid else ""
        lines.append(f"{i}. <b>{fio}</b> [Группа: <code>{gcode}</code>] {tag}{target_str}")

    await callback.message.answer("\n".join(lines), parse_mode="HTML")
    await callback.answer()


@dp.callback_query(F.data == "admin_budget")
async def cb_admin_budget(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_budget)
    await callback.message.answer("💰 Введите новый лимит бюджета (например: <code>до 2000 руб.</code>):", parse_mode="HTML")
    await callback.answer()


@dp.message(AdminStates.waiting_budget)
async def process_admin_budget(message: types.Message, state: FSMContext):
    await set_setting("budget", message.text.strip())
    await state.clear()
    await message.answer(f"✅ Бюджет успешно обновлен: <b>{message.text.strip()}</b>", reply_markup=admin_kb(), parse_mode="HTML")


@dp.callback_query(F.data == "admin_broadcast")
async def cb_admin_broadcast(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_broadcast)
    await callback.message.answer("📢 Введите текст сообщения для отправки абсолютно всем участникам:", parse_mode="HTML")
    await callback.answer()


@dp.message(AdminStates.waiting_broadcast)
async def process_admin_broadcast(message: types.Message, state: FSMContext):
    text = message.text
    await state.clear()

    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT user_id FROM users") as cursor:
            users = await cursor.fetchall()

    success = 0
    for (u_id,) in users:
        try:
            await bot.send_message(u_id, f"📢 <b>Сообщение от организатора:</b>\n\n{text}", parse_mode="HTML")
            success += 1
        except Exception as e:
            logging.error(f"Не удалось отправить рассылку пользователю {u_id}: {e}")

    await message.answer(f"✅ Рассылка завершена! Получили сообщение: {success} участников.", reply_markup=admin_kb(), parse_mode="HTML")


@dp.callback_query(F.data == "admin_draw_now")
async def cb_admin_draw_now(callback: types.CallbackQuery):
    ok, msg = await perform_draw()
    await callback.answer(msg, show_alert=True)


@dp.callback_query(F.data == "admin_reveal_now")
async def cb_admin_reveal_now(callback: types.CallbackQuery):
    ok, msg = await perform_reveal()
    await callback.answer(msg, show_alert=True)


@dp.callback_query(F.data == "admin_timers")
async def cb_admin_timers(callback: types.CallbackQuery, state: FSMContext):
    d_time = await get_setting("draw_time") or "не задано"
    r_time = await get_setting("reveal_time") or "не задано"
    await state.set_state(AdminStates.waiting_draw_time)
    await callback.message.answer(
        f"⏰ <b>Текущие авто-таймеры (время сервера UTC):</b>\n"
        f"• Жеребьевка: <code>{d_time}</code>\n"
        f"• Вскрытие: <code>{r_time}</code>\n\n"
        f"Введите дату и время <b>жеребьевки</b> в формате <code>ГГГГ-ММ-ДД ЧЧ:ММ</code> (например, <code>2026-12-20 15:00</code>) или напишите <code>пропустить</code>:",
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
    await message.answer(
        "Теперь введите дату и время <b>вскрытия карт</b> в формате <code>ГГГГ-ММ-ДД ЧЧ:ММ</code> (или напишите <code>пропустить</code>):",
        parse_mode="HTML"
    )


@dp.message(AdminStates.waiting_reveal_time)
async def process_reveal_time(message: types.Message, state: FSMContext):
    val = message.text.strip()
    if val.lower() != "пропустить":
        await set_setting("reveal_time", val)
        await set_setting("reveal_done", "0")
    await state.clear()
    await message.answer("✅ Автоматические таймеры успешно сохранены!", reply_markup=admin_kb())


@dp.callback_query(F.data == "admin_backup")
async def cb_admin_backup(callback: types.CallbackQuery):
    """Экспорт и скачивание файла базы данных"""
    if os.path.exists(DB_PATH):
        await callback.message.answer_document(
            FSInputFile(DB_PATH),
            caption="📦 Резервная копия базы данных. Сохраните этот файл."
        )
    await callback.answer()


@dp.callback_query(F.data == "admin_restore")
async def cb_admin_restore(callback: types.CallbackQuery, state: FSMContext):
    """Импорт и восстановление базы данных из файла"""
    await state.set_state(AdminStates.waiting_db_file)
    await callback.message.answer("📤 Отправьте мне файл <code>santa.db</code> для восстановления:", parse_mode="HTML")
    await callback.answer()


@dp.message(AdminStates.waiting_db_file, F.document)
async def process_restore_file(message: types.Message, state: FSMContext):
    file = await bot.get_file(message.document.file_id)
    await bot.download_file(file.file_path, DB_PATH)
    await state.clear()
    await message.answer("✅ База данных успешно восстановлена из файла!", reply_markup=admin_kb())


# =====================================================================
# ВЕБ-СЕРВЕР ДЛЯ RENDER (ОТКРЫТИЕ ПОРТА И ПИНГ)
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
# ТОЧКА ВХОДА И ЗАПУСК ПРИЛОЖЕНИЯ
# =====================================================================
async def main():
    # 1. Создаем таблицы в БД при старте
    await init_db()
    
    # 2. Настраиваем фоновые задачи планировщика
    scheduler.add_job(check_schedules, "interval", minutes=1)
    scheduler.add_job(daily_horoscope_broadcast, "cron", hour=9, minute=0)
    scheduler.add_job(self_ping, "interval", minutes=4)
    scheduler.start()
    
    # 3. Запускаем веб-сервер для Render
    await start_web_server()
    
    # 4. Очищаем зависшие апдейты и запускаем поллинг телеграм-бота
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())