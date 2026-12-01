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
        # Таблица для метаданных групп (создатель, пин-код, бюджет, таймеры)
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

# ================= ФУНКЦИИ ДЛЯ РАБОТЫ С ГРУППАМИ (ДОБАВЛЕНО) =================

async def check_is_creator(user_id: int) -> bool:
    """Проверить, является ли пользователь создателем какой-либо группы"""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT 1 FROM groups_meta WHERE creator_id = ?", (user_id,)) as cursor:
            return await cursor.fetchone() is not None

async def create_group_meta(group_code: str, creator_id: int, pin_code: str):
    """Зарегистрировать новую группу с пин-кодом"""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "INSERT OR REPLACE INTO groups_meta (group_code, creator_id, pin_code) VALUES (?, ?, ?)",
            (group_code, creator_id, pin_code)
        )
        await db.commit()

async def get_group_pin(group_code: str):
    """Получить пин-код группы"""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT pin_code FROM groups_meta WHERE group_code = ?", (group_code,)) as cursor:
            row = await cursor.fetchone()
            return row[0] if row else None

async def get_group_by_creator(creator_id: int):
    """Получить данные группы по ID ее создателя"""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT group_code, pin_code, budget, draw_time, reveal_time FROM groups_meta WHERE creator_id = ?", (creator_id,)) as cursor:
            return await cursor.fetchone()

async def get_group_users(group_code: str):
    """Получить всех участников конкретной группы"""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT user_id, username, fio, target_id FROM users WHERE group_code = ?", (group_code,)) as cursor:
            return await cursor.fetchall()

async def update_group_budget(group_code: str, budget: str):
    """Обновить бюджет конкретной группы"""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE groups_meta SET budget = ? WHERE group_code = ?", (budget, group_code))
        await db.commit()

async def update_group_timers(group_code: str, draw_time: str, reveal_time: str):
    """Обновить персональные таймеры группы"""
    async with aiosqlite.connect(DB_PATH) as db:
        if draw_time:
            await db.execute("UPDATE groups_meta SET draw_time = ?, draw_done = 0 WHERE group_code = ?", (draw_time, group_code))
        if reveal_time:
            await db.execute("UPDATE groups_meta SET reveal_time = ?, reveal_done = 0 WHERE group_code = ?", (reveal_time, group_code))
        await db.commit()

async def delete_group_data(group_code: str):
    """Удалить группу и всех ее участников"""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT user_id FROM users WHERE group_code = ?", (group_code,)) as cursor:
            users = await cursor.fetchall()
        await db.execute("DELETE FROM groups_meta WHERE group_code = ?", (group_code,))
        await db.execute("DELETE FROM users WHERE group_code = ?", (group_code,))
        await db.commit()
        return users

async def get_all_groups_meta():
    """Получить все метаданные групп для планировщика таймеров"""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT group_code, draw_time, reveal_time, draw_done, reveal_done FROM groups_meta") as cursor:
            return await cursor.fetchall()

async def mark_group_draw_done(group_code: str):
    """Отметить жеребьевку группы выполненной"""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE groups_meta SET draw_done = 1 WHERE group_code = ?", (group_code,))
        await db.commit()

async def mark_group_reveal_done(group_code: str):
    """Отметить вскрытие группы выполненным"""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE groups_meta SET reveal_done = 1 WHERE group_code = ?", (group_code,))
        await db.commit()

async def get_group_budget(group_code: str):
    """Получить бюджет группы"""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT budget FROM groups_meta WHERE group_code = ?", (group_code,)) as cursor:
            row = await cursor.fetchone()
            return row[0] if row and row[0] else None