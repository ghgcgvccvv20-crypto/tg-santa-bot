import asyncio
import html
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
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
RENDER_URL = os.environ.get("RENDER_URL", "https://tg-santa-bot.onrender.com")
DB_PATH = os.environ.get("SANTA_DB_PATH", "santa.db")

RAW_BACKUP_CHAT_ID = os.environ.get("BACKUP_CHAT_ID", "").strip()
if RAW_BACKUP_CHAT_ID.lstrip("-").isdigit():
    BACKUP_CHAT_ID: int | str | None = int(RAW_BACKUP_CHAT_ID)
else:
    BACKUP_CHAT_ID = RAW_BACKUP_CHAT_ID or None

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

backup_lock = asyncio.Lock()
backup_dirty = False
backup_debounce_task: asyncio.Task | None = None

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
# БАЗА ДАННЫХ И ОБЛАЧНОЕ СОХРАНЕНИЕ / ВОССТАНОВЛЕНИЕ
# =====================================================================
def open_db():
    """Открывает соединение с SQLite с защитой от блокировок."""
    return aiosqlite.connect(DB_PATH, timeout=30.0)


def is_valid_sqlite_file(path: str) -> bool:
    if not os.path.exists(path) or os.path.getsize(path) < 100:
        return False
    try:
        with open(path, "rb") as f:
            return f.read(16) == b"SQLite format 3\x00"
    except OSError:
        return False


def remove_db_files():
    for suffix in ("", "-wal", "-shm"):
        p = f"{DB_PATH}{suffix}"
        if os.path.exists(p):
            os.remove(p)


async def create_db_snapshot(snapshot_path: str):
    """Создает консистентную копию живой БД (включая WAL-журнал)."""
    if os.path.exists(snapshot_path):
        os.remove(snapshot_path)
    async with open_db() as src:
        async with aiosqlite.connect(snapshot_path) as dst:
            await src.backup(dst)


async def force_backup_now(force: bool = False) -> tuple[bool, str]:
    """Принудительно сохраняет базу в закрепленное сообщение Telegram."""
    global backup_dirty

    if not BACKUP_CHAT_ID:
        return False, "BACKUP_CHAT_ID не задан в переменных окружения."
    if not os.path.exists(DB_PATH):
        return False, "Файл базы данных еще не создан."
    if not force and not backup_dirty:
        return True, "Изменений нет."

    async with backup_lock:
        if not force and not backup_dirty:
            return True, "Изменений нет."

        snapshot_path = f"{DB_PATH}.snapshot"
        try:
            await create_db_snapshot(snapshot_path)

            old_pinned_id = None
            try:
                chat = await bot.get_chat(BACKUP_CHAT_ID)
                if isinstance(chat.pinned_message, types.Message):
                    old_pinned_id = chat.pinned_message.message_id
            except Exception as e:
                logging.warning(f"Не удалось проверить старый закреп в BACKUP_CHAT_ID: {e}")

            msg = await bot.send_document(
                chat_id=BACKUP_CHAT_ID,
                document=FSInputFile(snapshot_path, filename="santa.db"),
                caption=f"☁️ Авто-бэкап БД\n🕒 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
                disable_notification=True,
            )

            await bot.pin_chat_message(
                chat_id=BACKUP_CHAT_ID,
                message_id=msg.message_id,
                disable_notification=True,
            )

            if old_pinned_id and old_pinned_id != msg.message_id:
                try:
                    await bot.delete_message(chat_id=BACKUP_CHAT_ID, message_id=old_pinned_id)
                except Exception:
                    pass

            backup_dirty = False
            logging.info("Облачный бэкап базы данных успешно сохранен в Telegram.")
            return True, "Бэкап успешно сохранен в облако Telegram!"
        except Exception as e:
            logging.exception(f"Ошибка при сохранении облачного бэкапа: {e}")
            return False, f"Ошибка сохранения бэкапа: {e}"
        finally:
            if os.path.exists(snapshot_path):
                try:
                    os.remove(snapshot_path)
                except OSError:
                    pass


async def _debounced_backup_worker():
    await asyncio.sleep(2)
    await force_backup_now(force=False)


def trigger_backup():
    """Помечает БД измененной и планирует быструю отправку бэкапа."""
    global backup_dirty, backup_debounce_task
    backup_dirty = True
    if not BACKUP_CHAT_ID:
        return

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    if backup_debounce_task and not backup_debounce_task.done():
        backup_debounce_task.cancel()
    backup_debounce_task = loop.create_task(_debounced_backup_worker())


async def periodic_backup_check():
    if backup_dirty:
        await force_backup_now(force=False)


async def is_local_db_empty() -> bool:
    if not os.path.exists(DB_PATH):
        return True
    try:
        async with open_db() as db:
            async with db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='users'"
            ) as cursor:
                if not await cursor.fetchone():
                    return True
            async with db.execute("SELECT COUNT(*) FROM users") as cursor:
                users_cnt = (await cursor.fetchone())[0]
            async with db.execute("SELECT COUNT(*) FROM groups_meta") as cursor:
                groups_cnt = (await cursor.fetchone())[0]
            return users_cnt == 0 and groups_cnt == 0
    except Exception:
        return True


async def restore_db_from_telegram() -> bool:
    """Восстанавливает БД из закрепленного файла в Telegram при старте сервера."""
    if not BACKUP_CHAT_ID:
        logging.warning("BACKUP_CHAT_ID не задан: авто-восстановление при перезапуске Render отключено.")
        return False

    if not await is_local_db_empty():
        logging.info("Локальная база уже содержит данные, восстановление не требуется.")
        return False

    tmp_path = f"{DB_PATH}.restore"
    try:
        chat = await bot.get_chat(BACKUP_CHAT_ID)
        pinned = chat.pinned_message
        if not isinstance(pinned, types.Message) or not pinned.document:
            logging.info("В BACKUP_CHAT_ID нет закрепленного файла резервной копии.")
            return False

        tg_file = await bot.get_file(pinned.document.file_id)
        await bot.download_file(tg_file.file_path, destination=tmp_path)

        if not is_valid_sqlite_file(tmp_path):
            logging.error("Скачанный из Telegram файл не является корректной базой SQLite.")
            return False

        remove_db_files()
        os.replace(tmp_path, DB_PATH)
        logging.info("✅ База данных успешно восстановлена из облачного бэкапа Telegram!")
        return True
    except Exception as e:
        logging.exception(f"Не удалось восстановить БД из Telegram: {e}")
        return False
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


async def init_db():
    """Инициализация базы данных и создание таблиц при первом запуске"""
    async with open_db() as db:
        await db.execute("PRAGMA journal_mode=WAL;")
        await db.execute("PRAGMA synchronous=NORMAL;")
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
            CREATE TABLE IF NOT EXISTS groups_meta (
                group_code TEXT PRIMARY KEY,
                creator_id INTEGER,
                pin_code TEXT,
                budget TEXT DEFAULT 'Не установлен',
                draw_time TEXT DEFAULT '',
                reveal_time TEXT DEFAULT '',
                draw_done INTEGER DEFAULT 0,
                reveal_done INTEGER DEFAULT 0
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)

        async with db.execute("PRAGMA table_info(groups_meta)") as cursor:
            existing_cols = {row[1] for row in await cursor.fetchall()}

        migrations = [
            ("pin_code", "ALTER TABLE groups_meta ADD COLUMN pin_code TEXT"),
            ("budget", "ALTER TABLE groups_meta ADD COLUMN budget TEXT DEFAULT 'Не установлен'"),
            ("draw_time", "ALTER TABLE groups_meta ADD COLUMN draw_time TEXT DEFAULT ''"),
            ("reveal_time", "ALTER TABLE groups_meta ADD COLUMN reveal_time TEXT DEFAULT ''"),
            ("draw_done", "ALTER TABLE groups_meta ADD COLUMN draw_done INTEGER DEFAULT 0"),
            ("reveal_done", "ALTER TABLE groups_meta ADD COLUMN reveal_done INTEGER DEFAULT 0"),
        ]
        for col_name, sql in migrations:
            if col_name not in existing_cols:
                await db.execute(sql)

        await db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('budget', 'Не установлен')")
        await db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('draw_done', '0')")
        await db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('reveal_done', '0')")
        await db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('draw_time', '')")
        await db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('reveal_time', '')")
        await db.commit()


async def get_setting(key: str) -> str:
    async with open_db() as db:
        async with db.execute("SELECT value FROM settings WHERE key = ?", (key,)) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else ""


async def set_setting(key: str, value: str):
    async with open_db() as db:
        await db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))
        await db.commit()
    trigger_backup()


async def register_user_initial(user_id: int, username: str, fio: str):
    """Первичная регистрация пользователя — сохраняем только имя."""
    async with open_db() as db:
        await db.execute("""
            INSERT INTO users (user_id, username, fio, group_code, wishlist, address, zodiac, consent_mailing)
            VALUES (?, ?, ?, NULL, '', '', NULL, 0)
            ON CONFLICT(user_id) DO UPDATE SET
                username=excluded.username,
                fio=excluded.fio
        """, (user_id, username, fio))
        await db.commit()
    trigger_backup()


async def update_user_field(user_id: int, username: str, field: str, value):
    """Обновление отдельного поля анкеты."""
    allowed_fields = {"fio", "group_code", "wishlist", "address", "zodiac", "consent_mailing"}
    if field not in allowed_fields:
        raise ValueError(f"Unsupported field: {field}")

    async with open_db() as db:
        if field == "group_code":
            await db.execute(
                """
                UPDATE users
                SET username = ?,
                    group_code = ?,
                    target_id = CASE
                        WHEN group_code IS NOT ? THEN NULL
                        ELSE target_id
                    END
                WHERE user_id = ?
                """,
                (username, value, value, user_id),
            )
        else:
            await db.execute(
                f"UPDATE users SET username = ?, {field} = ? WHERE user_id = ?",
                (username, value, user_id),
            )
        await db.commit()
    trigger_backup()


async def update_user_zodiac_and_consent(user_id: int, username: str, zodiac: str, consent: int):
    async with open_db() as db:
        await db.execute(
            "UPDATE users SET username = ?, zodiac = ?, consent_mailing = ? WHERE user_id = ?",
            (username, zodiac, consent, user_id),
        )
        await db.commit()
    trigger_backup()


async def get_user(user_id: int):
    async with open_db() as db:
        async with db.execute(
            "SELECT fio, group_code, wishlist, address, zodiac, target_id FROM users WHERE user_id = ?",
            (user_id,),
        ) as cursor:
            return await cursor.fetchone()


async def get_user_target_id(user_id: int):
    async with open_db() as db:
        async with db.execute(
            """
            SELECT target.user_id
            FROM users AS santa
            JOIN users AS target
              ON target.user_id = santa.target_id
             AND target.group_code = santa.group_code
            WHERE santa.user_id = ?
               AND target.user_id <> santa.user_id
            """,
            (user_id,),
        ) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else None


async def check_is_creator(user_id: int) -> bool:
    async with open_db() as db:
        async with db.execute(
            "SELECT 1 FROM groups_meta WHERE creator_id = ?",
            (user_id,),
        ) as cursor:
            return await cursor.fetchone() is not None


# =====================================================================
# МАШИНА СОСТОЯНИЙ (FSM)
# =====================================================================
class RegStates(StatesGroup):
    waiting_fio = State()


class ProfileStates(StatesGroup):
    waiting_fio = State()
    waiting_new_group_code = State()
    waiting_new_group_pin = State()
    waiting_join_group_code = State()
    waiting_join_group_pin = State()
    waiting_address = State()
    waiting_wishlist = State()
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


# =====================================================================
# КЛАВИАТУРЫ И ИНТЕРФЕЙС
# =====================================================================
def main_menu_kb(is_group_creator: bool = False, is_registered: bool = True):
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


def profile_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🏷 Группа (создать / вступить)", callback_data="profile_group")],
        [InlineKeyboardButton(text="📦 Указать / изменить ПВЗ", callback_data="profile_address")],
        [InlineKeyboardButton(text="♈️ Выбрать знак зодиака", callback_data="profile_zodiac")],
        [InlineKeyboardButton(text="🎁 Указать / изменить вишлист", callback_data="profile_wishlist")],
        [InlineKeyboardButton(text="✏️ Изменить имя", callback_data="profile_fio")],
        [InlineKeyboardButton(text="📎 Отправить файл подопечному", callback_data="secret_file_start")],
        [InlineKeyboardButton(text="🔙 Назад в меню", callback_data="back_main")],
    ])


def back_to_profile_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🔙 Назад в анкету", callback_data="my_info")],
    ])


def profile_group_action_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Создать новую группу", callback_data="profile_group_create")],
        [InlineKeyboardButton(text="🔑 Вступить в существующую группу", callback_data="profile_group_join")],
        [InlineKeyboardButton(text="🔙 Назад в анкету", callback_data="my_info")],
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
        [InlineKeyboardButton(text="☁️ Сохранить бэкап в облако", callback_data="admin_cloud_backup")],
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
    builder.append([InlineKeyboardButton(text="🔙 Назад в анкету", callback_data="my_info")])
    return InlineKeyboardMarkup(inline_keyboard=builder)


def consent_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="✅ Да, согласен(-на)", callback_data="consent_yes"),
            InlineKeyboardButton(text="❌ Отказаться", callback_data="consent_no")
        ],
        [InlineKeyboardButton(text="🔙 Назад в анкету", callback_data="my_info")]
    ])


async def safe_edit_or_send(callback: types.CallbackQuery, text: str, reply_markup=None, parse_mode="HTML"):
    """Безопасно редактирует сообщение или отправляет новое при ошибке редактирования."""
    try:
        await callback.message.edit_text(text, reply_markup=reply_markup, parse_mode=parse_mode)
    except Exception:
        await callback.message.answer(text, reply_markup=reply_markup, parse_mode=parse_mode)


async def build_profile_text(user_id: int) -> str | None:
    async with open_db() as db:
        async with db.execute(
            "SELECT fio, group_code, wishlist, address, zodiac, target_id FROM users WHERE user_id = ?",
            (user_id,),
        ) as cursor:
            row = await cursor.fetchone()

        if not row:
            return None

        fio, group_code, wishlist, address, zodiac, target_id = row
        text = (
            f"📋 <b>Ваша анкета:</b>\n"
            f"👤 <b>Имя:</b> {html.escape(fio or 'не указано')}\n"
            f"🏷 <b>Группа:</b> {html.escape(group_code) if group_code else '<i>не выбрана</i>'}\n"
            f"📦 <b>ПВЗ:</b> {html.escape(address) if address else '<i>не указан</i>'}\n"
            f"🎁 <b>Вишлист:</b> {html.escape(wishlist) if wishlist else '<i>не указан</i>'}\n"
            f"♈️ <b>Знак зодиака:</b> {html.escape(zodiac) if zodiac else '<i>не выбран</i>'}\n"
        )

        if target_id and group_code:
            async with db.execute(
                "SELECT fio, wishlist, address FROM users WHERE user_id = ? AND group_code = ?",
                (target_id, group_code),
            ) as cur2:
                target = await cur2.fetchone()
            if target:
                text += (
                    f"\n🎅 <b>Ваш подопечный:</b>\n"
                    f"👤 <b>Имя:</b> {html.escape(target[0] or 'не указано')}\n"
                    f"🎁 <b>Вишлист:</b> {html.escape(target[1] or 'не указан')}\n"
                    f"📦 <b>Адрес ПВЗ:</b> {html.escape(target[2] or 'не указан')}"
                )
        elif not group_code:
            text += "\nℹ️ <i>Создайте группу или вступите в существующую, чтобы участвовать в жеребьевке.</i>"
        else:
            text += "\n⏳ <i>Жеребьевка еще не проводилась.</i>"

        return text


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
        async with db.execute(
            "SELECT user_id, zodiac FROM users WHERE consent_mailing = 1 AND zodiac IS NOT NULL AND zodiac != ''"
        ) as cursor:
            users = await cursor.fetchall()

    for user_id, zodiac in users:
        text = (
            f"🎄 <b>Новогодний гороскоп для знака {html.escape(zodiac)}</b>\n"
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
                f"🏷 Группа: <code>{html.escape(g_code)}</code>\n\n"
                f"Ты даришь подарок участнику:\n"
                f"👤 <b>Имя:</b> {html.escape(target[1] or 'не указано')}\n"
                f"🎁 <b>Пожелания:</b> {html.escape(target[2] or 'не указаны')}\n"
                f"📦 <b>ПВЗ:</b> {html.escape(target[3] or 'не указан')}\n\n"
                f"💰 <b>Бюджет группы:</b> {html.escape(budget)}\n\n"
                f"🤫 Сохраняй интригу!"
            )
            try:
                await bot.send_message(santa_id, text, parse_mode="HTML")
            except Exception as e:
                logging.error(f"Ошибка отправки Санте {santa_id}: {e}")

        await db.execute("UPDATE groups_meta SET draw_done = 1 WHERE group_code = ?", (g_code,))
        await db.commit()

    await force_backup_now(force=True)
    return True, f"Жеребьевка для группы {g_code} успешно проведена!"


async def perform_group_reveal(g_code: str) -> tuple[bool, str]:
    """Вскрытие карт для конкретной группы"""
    async with open_db() as db:
        async with db.execute("SELECT user_id, fio, target_id FROM users WHERE group_code = ?", (g_code,)) as cursor:
            users = await cursor.fetchall()

    if not users or any(u[2] is None for u in users):
        return False, f"В группе {g_code} жеребьевка еще не проведена!"

    user_map = {u[0]: u[1] for u in users}
    lines = [f"🎭 <b>Вскрытие карт Тайного Санты для группы <code>{html.escape(g_code)}</code>!</b>\nВот кто кому дарил подарки:\n"]
    for u_id, fio, t_id in users:
        target_fio = user_map.get(t_id, "Неизвестно")
        lines.append(f"🎅 <b>{html.escape(fio or '')}</b> ➔ 🎁 <b>{html.escape(target_fio or '')}</b>")

    full_text = "\n".join(lines)
    for u_id, _, _ in users:
        try:
            await bot.send_message(u_id, full_text, parse_mode="HTML")
        except Exception as e:
            logging.error(f"Ошибка вскрытия для {u_id}: {e}")

    async with open_db() as db:
        await db.execute("UPDATE groups_meta SET reveal_done = 1 WHERE group_code = ?", (g_code,))
        await db.commit()

    await force_backup_now(force=True)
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
    await force_backup_now(force=True)
    return True, "Глобальная жеребьевка успешно проведена по всем группам!"


async def perform_reveal() -> tuple[bool, str]:
    """Глобальное вскрытие карт для всех групп сразу"""
    async with open_db() as db:
        async with db.execute("SELECT group_code FROM groups_meta") as cursor:
            g_rows = await cursor.fetchall()

    for (g_code,) in g_rows:
        await perform_group_reveal(g_code)

    await set_setting("reveal_done", "1")
    await force_backup_now(force=True)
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
# ВХОД В БОТ И ПЕРВИЧНАЯ РЕГИСТРАЦИЯ (ТОЛЬКО ИМЯ)
# =====================================================================
@dp.message(Command("start"))
async def cmd_start(message: types.Message, state: FSMContext):
    await state.clear()
    user = await get_user(message.from_user.id)

    if not user:
        await state.set_state(RegStates.waiting_fio)
        await message.answer(
            "🎄 <b>Добро пожаловать в игру «Тайный Санта»!</b>\n\n"
            "Для начала пройдите быструю регистрацию.\n"
            "Введите ваше <b>Имя</b>:",
            parse_mode="HTML",
        )
        return

    await message.answer(
        "🎄 <b>Главное меню «Тайного Санты»</b>\n\n"
        "Заполнить ПВЗ, выбрать знак зодиака и создать или вступить в группу можно в разделе «👤 Моя анкета и подопечный».",
        reply_markup=await user_main_menu_kb(message.from_user.id),
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "register")
async def cb_register(callback: types.CallbackQuery, state: FSMContext):
    if await get_user(callback.from_user.id):
        await callback.answer("Вы уже зарегистрированы!", show_alert=True)
        return

    await state.set_state(RegStates.waiting_fio)
    await callback.message.answer("Введите ваше <b>Имя</b>:", parse_mode="HTML")
    await callback.answer()


@dp.message(RegStates.waiting_fio, F.text)
async def process_initial_fio(message: types.Message, state: FSMContext):
    fio = message.text.strip()
    user_id = message.from_user.id
    username = message.from_user.username or ""

    await register_user_initial(user_id, username, fio)
    await state.clear()

    await message.answer(
        f"✅ Приятно познакомиться, <b>{html.escape(fio)}</b>!\n\n"
        "🎄 <b>Главное меню «Тайного Санты»</b>\n"
        "Теперь откройте «👤 Моя анкета и подопечный», чтобы указать ПВЗ, знак зодиака и вступить в группу или создать свою.",
        reply_markup=await user_main_menu_kb(user_id),
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "back_main")
async def cb_back_main(callback: types.CallbackQuery, state: FSMContext):
    user = await get_user(callback.from_user.id)
    if not user:
        await state.set_state(RegStates.waiting_fio)
        await safe_edit_or_send(
            callback,
            "🎄 Для начала введите ваше <b>Имя</b>:",
            parse_mode="HTML",
        )
        await callback.answer()
        return

    await state.clear()
    await safe_edit_or_send(
        callback,
        "🎄 <b>Главное меню «Тайного Санты»</b>",
        reply_markup=await user_main_menu_kb(callback.from_user.id),
        parse_mode="HTML",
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


@dp.callback_query(F.data == "my_today_horoscope")
async def cb_my_today_horoscope(callback: types.CallbackQuery):
    user_id = callback.from_user.id
    async with open_db() as db:
        async with db.execute("SELECT zodiac FROM users WHERE user_id = ?", (user_id,)) as cursor:
            row = await cursor.fetchone()

    if not row or not row[0]:
        await callback.answer("Сначала выберите знак зодиака в разделе «Моя анкета и подопечный»!", show_alert=True)
        return

    zodiac = row[0]
    today = datetime.now()
    text = (
        f"⭐ <b>Ваш персональный гороскоп на сегодня</b>\n"
        f"♈️ Знак: <b>{html.escape(zodiac)}</b>\n"
        f"📅 <i>{today.strftime('%d.%m.%Y')}</i>\n\n"
        f"{random.choice(HOROSCOPES_POOL)}\n\n"
        f"✨ <i>Чудесного настроения!</i>"
    )
    await callback.message.answer(text, parse_mode="HTML")
    await callback.answer()


# =====================================================================
# МОЯ АНКЕТА И ПОДОПЕЧНЫЙ (ГРУППА, ПВЗ, ЗНАК ЗОДИАКА, ВИШЛИСТ, ИМЯ)
# =====================================================================
@dp.callback_query(F.data == "my_info")
async def cb_my_info(callback: types.CallbackQuery, state: FSMContext):
    await state.clear()
    user_id = callback.from_user.id
    text = await build_profile_text(user_id)

    if not text:
        await state.set_state(RegStates.waiting_fio)
        await safe_edit_or_send(
            callback,
            "Вы еще не зарегистрированы. Введите ваше <b>Имя</b>:",
            parse_mode="HTML",
        )
        await callback.answer()
        return

    await safe_edit_or_send(callback, text, reply_markup=profile_kb(), parse_mode="HTML")
    await callback.answer()


@dp.callback_query(F.data == "profile_group")
async def cb_profile_group(callback: types.CallbackQuery, state: FSMContext):
    if not await get_user(callback.from_user.id):
        await state.set_state(RegStates.waiting_fio)
        await safe_edit_or_send(callback, "Сначала введите ваше <b>Имя</b>:", parse_mode="HTML")
        await callback.answer()
        return

    await state.clear()
    await safe_edit_or_send(
        callback,
        "🏷 <b>Группа</b>\nВыберите, хотите ли вы создать новую группу или вступить в уже существующую:",
        reply_markup=profile_group_action_kb(),
        parse_mode="HTML",
    )
    await callback.answer()


@dp.callback_query(F.data == "profile_group_create")
async def cb_profile_group_create(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(ProfileStates.waiting_new_group_code)
    await safe_edit_or_send(
        callback,
        "📝 Введите <b>название (код) для вашей новой группы</b> (например, <code>офис2026</code>):",
        reply_markup=back_to_profile_kb(),
        parse_mode="HTML",
    )
    await callback.answer()


@dp.message(ProfileStates.waiting_new_group_code, F.text)
async def process_profile_new_group_code(message: types.Message, state: FSMContext):
    g_code = message.text.strip()
    async with open_db() as db:
        async with db.execute("SELECT 1 FROM groups_meta WHERE group_code = ?", (g_code,)) as cursor:
            exists = await cursor.fetchone()

    if exists:
        await message.answer(
            "❌ Группа с таким названием уже занята! Введите другое название:",
            reply_markup=back_to_profile_kb(),
        )
        return

    await state.update_data(group_code=g_code)
    await state.set_state(ProfileStates.waiting_new_group_pin)
    await message.answer(
        f"🔑 Установите <b>пин-код</b> для группы <code>{html.escape(g_code)}</code>:",
        reply_markup=back_to_profile_kb(),
        parse_mode="HTML",
    )


@dp.message(ProfileStates.waiting_new_group_pin, F.text)
async def process_profile_new_group_pin(message: types.Message, state: FSMContext):
    pin = message.text.strip()
    data = await state.get_data()
    g_code = data["group_code"]
    user_id = message.from_user.id
    username = message.from_user.username or ""

    async with open_db() as db:
        await db.execute(
            "INSERT OR REPLACE INTO groups_meta (group_code, creator_id, pin_code) VALUES (?, ?, ?)",
            (g_code, user_id, pin),
        )
        await db.commit()

    await update_user_field(user_id, username, "group_code", g_code)
    await state.clear()

    profile_text = await build_profile_text(user_id)
    await message.answer(
        f"✅ Группа <b>{html.escape(g_code)}</b> создана, вы в неё добавлены!\n\n{profile_text}",
        reply_markup=profile_kb(),
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "profile_group_join")
async def cb_profile_group_join(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(ProfileStates.waiting_join_group_code)
    await safe_edit_or_send(
        callback,
        "🔑 Введите <b>название группы</b>, в которую хотите вступить:",
        reply_markup=back_to_profile_kb(),
        parse_mode="HTML",
    )
    await callback.answer()


@dp.message(ProfileStates.waiting_join_group_code, F.text)
async def process_profile_join_group_code(message: types.Message, state: FSMContext):
    g_code = message.text.strip()
    async with open_db() as db:
        async with db.execute("SELECT pin_code FROM groups_meta WHERE group_code = ?", (g_code,)) as cursor:
            row = await cursor.fetchone()

    if not row:
        await message.answer(
            "❌ Группа не найдена! Проверьте название и введите снова:",
            reply_markup=back_to_profile_kb(),
        )
        return

    await state.update_data(group_code=g_code, correct_pin=row[0])
    await state.set_state(ProfileStates.waiting_join_group_pin)
    await message.answer(
        f"🔒 Введите <b>пин-код</b> для группы <code>{html.escape(g_code)}</code>:",
        reply_markup=back_to_profile_kb(),
        parse_mode="HTML",
    )


@dp.message(ProfileStates.waiting_join_group_pin, F.text)
async def process_profile_join_group_pin(message: types.Message, state: FSMContext):
    entered_pin = message.text.strip()
    data = await state.get_data()

    if entered_pin != data["correct_pin"]:
        await message.answer(
            "❌ Неверный пин-код! Попробуйте снова:",
            reply_markup=back_to_profile_kb(),
        )
        return

    g_code = data["group_code"]
    user_id = message.from_user.id
    username = message.from_user.username or ""

    await update_user_field(user_id, username, "group_code", g_code)
    await state.clear()

    profile_text = await build_profile_text(user_id)
    await message.answer(
        f"✅ Вы успешно вступили в группу <code>{html.escape(g_code)}</code>!\n\n{profile_text}",
        reply_markup=profile_kb(),
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "profile_address")
async def cb_profile_address(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(ProfileStates.waiting_address)
    await safe_edit_or_send(
        callback,
        "📦 Укажите <b>адрес пункта выдачи (ПВЗ)</b>:",
        reply_markup=back_to_profile_kb(),
        parse_mode="HTML",
    )
    await callback.answer()


@dp.message(ProfileStates.waiting_address, F.text)
async def process_profile_address(message: types.Message, state: FSMContext):
    user_id = message.from_user.id
    await update_user_field(user_id, message.from_user.username or "", "address", message.text.strip())
    await state.clear()

    profile_text = await build_profile_text(user_id)
    await message.answer(
        f"✅ Адрес ПВЗ сохранён!\n\n{profile_text}",
        reply_markup=profile_kb(),
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "profile_wishlist")
async def cb_profile_wishlist(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(ProfileStates.waiting_wishlist)
    await safe_edit_or_send(
        callback,
        "🎁 Напишите ваш <b>вишлист</b> (пожелания к подарку):",
        reply_markup=back_to_profile_kb(),
        parse_mode="HTML",
    )
    await callback.answer()


@dp.message(ProfileStates.waiting_wishlist, F.text)
async def process_profile_wishlist(message: types.Message, state: FSMContext):
    user_id = message.from_user.id
    await update_user_field(user_id, message.from_user.username or "", "wishlist", message.text.strip())
    await state.clear()

    profile_text = await build_profile_text(user_id)
    await message.answer(
        f"✅ Вишлист сохранён!\n\n{profile_text}",
        reply_markup=profile_kb(),
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "profile_fio")
async def cb_profile_fio(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(ProfileStates.waiting_fio)
    await safe_edit_or_send(
        callback,
        "✏️ Введите ваше <b>Имя</b>:",
        reply_markup=back_to_profile_kb(),
        parse_mode="HTML",
    )
    await callback.answer()


@dp.message(ProfileStates.waiting_fio, F.text)
async def process_profile_fio(message: types.Message, state: FSMContext):
    user_id = message.from_user.id
    await update_user_field(user_id, message.from_user.username or "", "fio", message.text.strip())
    await state.clear()

    profile_text = await build_profile_text(user_id)
    await message.answer(
        f"✅ Имя обновлено!\n\n{profile_text}",
        reply_markup=profile_kb(),
        parse_mode="HTML",
    )


@dp.callback_query(F.data == "profile_zodiac")
async def cb_profile_zodiac(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(ProfileStates.waiting_zodiac)
    await safe_edit_or_send(
        callback,
        "♈️ Выберите ваш <b>знак зодиака</b>:",
        reply_markup=zodiac_kb(),
        parse_mode="HTML",
    )
    await callback.answer()


@dp.callback_query(ProfileStates.waiting_zodiac, F.data.startswith("zodiac_"))
async def process_profile_zodiac(callback: types.CallbackQuery, state: FSMContext):
    zodiac = callback.data.split("_", 1)[1]
    await state.update_data(zodiac=zodiac)
    await state.set_state(ProfileStates.waiting_consent)
    await safe_edit_or_send(
        callback,
        f"Вы выбрали знак: <b>{html.escape(zodiac)}</b>\n\nХотите получать <b>ежедневный новогодний гороскоп</b>?",
        reply_markup=consent_kb(),
        parse_mode="HTML",
    )
    await callback.answer()


@dp.callback_query(ProfileStates.waiting_consent, F.data.startswith("consent_"))
async def process_profile_consent(callback: types.CallbackQuery, state: FSMContext):
    consent = 1 if callback.data == "consent_yes" else 0
    data = await state.get_data()
    zodiac = data.get("zodiac")
    user_id = callback.from_user.id

    if not zodiac:
        await state.clear()
        await safe_edit_or_send(
            callback,
            "⚠️ Сессия сбросилась. Выберите знак зодиака снова.",
            reply_markup=profile_kb(),
            parse_mode="HTML",
        )
        await callback.answer()
        return

    await update_user_zodiac_and_consent(
        user_id,
        callback.from_user.username or "",
        zodiac,
        consent,
    )
    await state.clear()

    profile_text = await build_profile_text(user_id)
    await safe_edit_or_send(
        callback,
        f"✅ Знак зодиака сохранён!\n\n{profile_text}",
        reply_markup=profile_kb(),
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
        [InlineKeyboardButton(text="🔙 Отмена", callback_data="my_info")],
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
        f"👑 <b>Управление вашей группой:</b> <code>{html.escape(g_code)}</code>\n"
        f"🔑 Пин-код: <code>{html.escape(pin or '')}</code>\n"
        f"💰 Бюджет: <code>{html.escape(budget or '')}</code>\n"
        f"⏰ Жеребьевка: <code>{html.escape(d_time or 'не задано')}</code>\n"
        f"⏰ Вскрытие: <code>{html.escape(r_time or 'не задано')}</code>",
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

    lines = [f"👥 <b>Участники группы <code>{html.escape(g_code)}</code> ({len(users)}):</b>\n"]
    for i, (_, uname, fio, _) in enumerate(users, 1):
        tag = f"(@{html.escape(uname)})" if uname else ""
        lines.append(f"{i}. <b>{html.escape(fio or '')}</b> {tag}")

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


@dp.message(GroupAdminStates.waiting_budget, F.text)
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

    trigger_backup()
    await message.answer(
        f"✅ Бюджет для группы <b>{html.escape(g_code)}</b> успешно обновлен: {html.escape(new_budget)}",
        reply_markup=await user_main_menu_kb(user_id),
        parse_mode="HTML",
    )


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


@dp.message(GroupAdminStates.waiting_draw_time, F.text)
async def process_g_draw_time(message: types.Message, state: FSMContext):
    val = message.text.strip()
    user_id = message.from_user.id
    async with open_db() as db:
        async with db.execute("SELECT group_code FROM groups_meta WHERE creator_id = ?", (user_id,)) as cursor:
            g_row = await cursor.fetchone()
        if g_row and val.lower() != "пропустить":
            await db.execute("UPDATE groups_meta SET draw_time = ?, draw_done = 0 WHERE group_code = ?", (val, g_row[0]))
            await db.commit()
            trigger_backup()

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


@dp.message(GroupAdminStates.waiting_reveal_time, F.text)
async def process_g_reveal_time(message: types.Message, state: FSMContext):
    val = message.text.strip()
    user_id = message.from_user.id
    async with open_db() as db:
        async with db.execute("SELECT group_code FROM groups_meta WHERE creator_id = ?", (user_id,)) as cursor:
            g_row = await cursor.fetchone()
        if g_row and val.lower() != "пропустить":
            await db.execute("UPDATE groups_meta SET reveal_time = ?, reveal_done = 0 WHERE group_code = ?", (val, g_row[0]))
            await db.commit()
            trigger_backup()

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


@dp.message(GroupAdminStates.waiting_broadcast, F.text)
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
            await bot.send_message(u_id, f"📢 <b>Сообщение от создателя группы {html.escape(g_code)}:</b>\n\n{html.escape(text)}", parse_mode="HTML")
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
        await db.execute("UPDATE users SET group_code = NULL, target_id = NULL WHERE group_code = ?", (g_code,))
        await db.commit()

    await force_backup_now(force=True)

    for (u_id,) in group_users:
        try:
            await bot.send_message(u_id, f"⚠️ Группа <b>{html.escape(g_code)}</b> была удалена ее создателем.", parse_mode="HTML")
        except Exception:
            pass

    await safe_edit_or_send(
        callback,
        f"🗑 Группа <b>{html.escape(g_code)}</b> успешно удалена!",
        reply_markup=await user_main_menu_kb(user_id),
        parse_mode="HTML"
    )
    await callback.answer()


# =====================================================================
# СУПЕР-АДМИН ПАНЕЛЬ СОЗДАТЕЛЯ БОТА
# =====================================================================
@dp.callback_query(F.data == "admin_enter")
async def cb_admin_enter(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_password)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад в меню", callback_data="back_main")]])
    await safe_edit_or_send(callback, "🔐 Введите <b>секретный код создателя бота</b>:", reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@dp.message(AdminStates.waiting_password, F.text)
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
        tag = f"(@{html.escape(uname)})" if uname else ""
        g_label = html.escape(gcode) if gcode else "без группы"
        lines.append(f"{i}. <b>{html.escape(fio or '')}</b> [Группа: <code>{g_label}</code>] {tag}")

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


@dp.message(AdminStates.waiting_budget, F.text)
async def process_admin_budget(message: types.Message, state: FSMContext):
    val = message.text.strip()
    await set_setting("budget", val)
    await state.clear()
    await message.answer(f"✅ Глобальный бюджет обновлен: <b>{html.escape(val)}</b>", reply_markup=admin_kb(), parse_mode="HTML")


@dp.callback_query(F.data == "admin_broadcast")
async def cb_admin_broadcast(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_broadcast)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="admin_enter_back")]])
    await safe_edit_or_send(callback, "📢 Введите текст рассылки для <b>абсолютно всех участников</b>:", reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@dp.message(AdminStates.waiting_broadcast, F.text)
async def process_admin_broadcast(message: types.Message, state: FSMContext):
    text = message.text
    await state.clear()
    async with open_db() as db:
        async with db.execute("SELECT user_id FROM users") as cursor:
            users = await cursor.fetchall()

    success = 0
    for (u_id,) in users:
        try:
            await bot.send_message(u_id, f"📢 <b>Сообщение от создателя бота:</b>\n\n{html.escape(text)}", parse_mode="HTML")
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
        f"⏰ <b>Глобальные таймеры (UTC):</b>\n• Жеребьевка: <code>{html.escape(d_time)}</code>\n• Вскрытие: <code>{html.escape(r_time)}</code>\n\nВведите дату и время жеребьевки в формате <code>ГГГГ-ММ-ДД ЧЧ:ММ</code>:",
        reply_markup=kb,
        parse_mode="HTML"
    )
    await callback.answer()


@dp.message(AdminStates.waiting_draw_time, F.text)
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


@dp.message(AdminStates.waiting_reveal_time, F.text)
async def process_reveal_time(message: types.Message, state: FSMContext):
    val = message.text.strip()
    if val.lower() != "пропустить":
        await set_setting("reveal_time", val)
        await set_setting("reveal_done", "0")
    await state.clear()
    await message.answer("✅ Таймеры сохранены!", reply_markup=admin_kb())


@dp.callback_query(F.data == "admin_cloud_backup")
async def cb_admin_cloud_backup(callback: types.CallbackQuery):
    _, msg = await force_backup_now(force=True)
    await callback.answer(msg, show_alert=True)


@dp.callback_query(F.data == "admin_backup")
async def cb_admin_backup(callback: types.CallbackQuery):
    if os.path.exists(DB_PATH):
        snapshot_path = f"{DB_PATH}.manual_snapshot"
        try:
            await create_db_snapshot(snapshot_path)
            await callback.message.answer_document(
                FSInputFile(snapshot_path, filename="santa.db"),
                caption="📦 Резервная копия базы данных.",
            )
        finally:
            if os.path.exists(snapshot_path):
                os.remove(snapshot_path)
    await callback.answer()


@dp.callback_query(F.data == "admin_restore")
async def cb_admin_restore(callback: types.CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_db_file)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="admin_enter_back")]])
    await safe_edit_or_send(callback, "📤 Отправьте файл <code>santa.db</code> для восстановления:", reply_markup=kb, parse_mode="HTML")
    await callback.answer()


@dp.message(AdminStates.waiting_db_file, F.document)
async def process_restore_file(message: types.Message, state: FSMContext):
    tmp_path = f"{DB_PATH}.manual_restore"
    try:
        file = await bot.get_file(message.document.file_id)
        await bot.download_file(file.file_path, tmp_path)
        if not is_valid_sqlite_file(tmp_path):
            await message.answer("❌ Файл не является корректной базой данных SQLite.")
            return
        remove_db_files()
        os.replace(tmp_path, DB_PATH)
        await init_db()
        await force_backup_now(force=True)
        await state.clear()
        await message.answer("✅ База данных восстановлена и сохранена в облако!", reply_markup=admin_kb())
    finally:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)


# =====================================================================
# ВЕБ-СЕРВЕР ДЛЯ RENDER И ЗАВЕРШЕНИЕ РАБОТЫ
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
    return runner


@dp.shutdown()
async def on_shutdown():
    """Принудительное сохранение данных при остановке/перезапуске сервера."""
    global backup_debounce_task
    logging.info("Получен сигнал остановки: выполняю принудительное сохранение БД...")
    if backup_debounce_task and not backup_debounce_task.done():
        backup_debounce_task.cancel()
    await force_backup_now(force=True)


# =====================================================================
# ТОЧКА ВХОДА
# =====================================================================
async def main():
    global backup_dirty

    await restore_db_from_telegram()
    await init_db()
    backup_dirty = False

    scheduler.add_job(check_schedules, "interval", minutes=1)
    scheduler.add_job(daily_horoscope_broadcast, "cron", hour=9, minute=0)
    scheduler.add_job(self_ping, "interval", minutes=4)
    scheduler.add_job(periodic_backup_check, "interval", minutes=2)
    scheduler.start()

    runner = await start_web_server()
    try:
        await bot.delete_webhook(drop_pending_updates=True)
        await dp.start_polling(bot, tasks_shutdown_timeout=15)
    finally:
        if scheduler.running:
            scheduler.shutdown(wait=False)
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())