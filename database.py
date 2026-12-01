import aiosqlite

DB_PATH = "santa.db"

async def init_db():
    """Инициализация базы данных и создание таблиц при первом запуске"""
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
        await db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('budget', 'Не установлен')")
        await db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('draw_done', '0')")
        await db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('reveal_done', '0')")
        await db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('draw_time', '')")
        await db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES ('reveal_time', '')")
        await db.commit()

async def get_setting(key: str) -> str:
    """Получить значение настройки по ключу"""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT value FROM settings WHERE key = ?", (key,)) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else ""

async def set_setting(key: str, value: str):
    """Сохранить или обновить настройку"""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))
        await db.commit()

async def save_user(user_id: int, username: str, data: dict, consent: int):
    """Сохранить или обновить анкету участника"""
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

async def get_user(user_id: int):
    """Получить данные конкретного пользователя"""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT fio, group_code, wishlist, address, zodiac, target_id FROM users WHERE user_id = ?", (user_id,)) as cursor:
            return await cursor.fetchone()

async def get_target_info(target_id: int):
    """Получить данные подопечного"""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT fio, wishlist, address FROM users WHERE user_id = ?", (target_id,)) as cur2:
            return await cur2.fetchone()

async def get_all_users():
    """Получить список всех пользователей"""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT user_id, username, fio, group_code, target_id FROM users") as cursor:
            return await cursor.fetchall()

async def get_users_for_mailing():
    """Получить пользователей, подписанных на рассылку гороскопа"""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT user_id, zodiac FROM users WHERE consent_mailing = 1 AND zodiac IS NOT NULL") as cursor:
            return await cursor.fetchall()

async def get_users_for_draw():
    """Получить всех пользователей для проведения жеребьевки"""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT user_id, fio, group_code, wishlist, address FROM users") as cursor:
            return await cursor.fetchall()

async def save_target(santa_id: int, target_id: int):
    """Сохранить кому кто дарит подарок"""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE users SET target_id = ? WHERE user_id = ?", (target_id, santa_id))
        await db.commit()

async def get_reveal_list():
    """Получить данные для вскрытия карт"""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT user_id, fio, target_id FROM users") as cursor:
            return await cursor.fetchall()