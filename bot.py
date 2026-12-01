import asyncio
import logging
import random
from datetime import datetime
import aiosqlite
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from apscheduler.schedulers.asyncio import AsyncIOScheduler

# --- КОНФИГУРАЦИЯ ---
BOT_TOKEN = "9194771069:AAH29ictycBEGNc3hwyIj19DcvLawuCeR1o"
ADMIN_ID = 5854033550
DB_NAME = "santa.db"

logging.basicConfig(level=logging.INFO)
bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()
router = Router()
scheduler = AsyncIOScheduler()

# --- СОСТОЯНИЯ (FSM) ---
class RegState(StatesGroup):
    name = State()
    wishlist = State()
    address = State()

class AdminState(StatesGroup):
    budget = State()
    draw_date = State()
    reveal_date = State()

# --- РАБОТА С БАЗОЙ ДАННЫХ ---
async def init_db():
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                name TEXT,
                wishlist TEXT,
                address TEXT,
                target_id INTEGER
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                budget TEXT DEFAULT 'Не задан',
                draw_date TEXT DEFAULT 'Не задана',
                reveal_date TEXT DEFAULT 'Не задана',
                is_drawn INTEGER DEFAULT 0
            )
        """)
        await db.execute("INSERT OR IGNORE INTO settings (id) VALUES (1)")
        await db.commit()

# --- КЛАВИАТУРЫ ---
def get_main_kb(user_id: int, is_registered: bool):
    buttons = []
    if not is_registered:
        buttons.append([InlineKeyboardButton(text="🎅 Зарегистрироваться", callback_data="reg_start")])
    else:
        buttons.append([InlineKeyboardButton(text="✏️ Изменить мои данные", callback_data="reg_start")])
        buttons.append([InlineKeyboardButton(text="🎁 Кому я дарю?", callback_data="my_target")])
    
    buttons.append([InlineKeyboardButton(text="ℹ️ Правила, бюджет и даты", callback_data="info")])
    
    if user_id == ADMIN_ID:
        buttons.append([InlineKeyboardButton(text="⚙️ Админ-панель", callback_data="admin_panel")])
        
    return InlineKeyboardMarkup(inline_keyboard=buttons)

def get_admin_kb():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="💰 Указать лимит подарка", callback_data="set_budget")],
        [InlineKeyboardButton(text="📅 Дата авто-жеребьевки", callback_data="set_draw_date")],
        [InlineKeyboardButton(text="🎉 Дата авто-вскрытия", callback_data="set_reveal_date")],
        [InlineKeyboardButton(text="🎲 Запустить жеребьевку СЕЙЧАС", callback_data="run_draw_now")],
        [InlineKeyboardButton(text="🎭 Провести вскрытие СЕЙЧАС", callback_data="run_reveal_now")],
        [InlineKeyboardButton(text="👥 Список участников", callback_data="list_users")],
        [InlineKeyboardButton(text="🔙 В главное меню", callback_data="main_menu")]
    ])

# --- ЛОГИКА ЖЕРЕБЬЕВКИ И ВСКРЫТИЯ ---
async def perform_draw():
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT is_drawn FROM settings WHERE id = 1") as cursor:
            row = await cursor.fetchone()
            if row and row[0] == 1:
                return False, "Жеребьевка уже была проведена!"

        async with db.execute("SELECT user_id, name, wishlist, address FROM users") as cursor:
            users = await cursor.fetchall()

        if len(users) < 2:
            return False, "Недостаточно участников (нужно минимум 2)."

        shuffled = list(users)
        random.shuffle(shuffled)
        
        n = len(shuffled)
        for i in range(n):
            santa = shuffled[i]
            recipient = shuffled[(i + 1) % n]
            await db.execute("UPDATE users SET target_id = ? WHERE user_id = ?", (recipient[0], santa[0]))
            
            try:
                text = (
                    f"🎅 <b>Жеребьевка Тайного Санты состоялась!</b>\n\n"
                    f"Ты даришь подарок участнику: <b>{recipient[1]}</b>\n"
                    f"🎁 <b>Пожелания:</b> {recipient[2]}\n"
                    f"📍 <b>Адрес ПВЗ:</b> {recipient[3]}"
                )
                await bot.send_message(santa[0], text, parse_mode="HTML")
            except Exception as e:
                logging.error(f"Не удалось отправить сообщение {santa[0]}: {e}")

        await db.execute("UPDATE settings SET is_drawn = 1 WHERE id = 1")
        await db.commit()
        return True, f"Жеребьевка успешно проведена среди {n} участников!"

async def perform_reveal():
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT is_drawn FROM settings WHERE id = 1") as cursor:
            row = await cursor.fetchone()
            if not row or row[0] == 0:
                return False, "Сначала нужно провести жеребьевку!"

        async with db.execute("""
            SELECT u1.user_id, u1.name, u2.name 
            FROM users u1 
            JOIN users u2 ON u1.target_id = u2.user_id
        """) as cursor:
            pairs = await cursor.fetchall()

        reveal_text = "🎉 <b>ВСКРЫТИЕ КАРТ! КТО КОМУ БЫЛ ТАЙНЫМ САНТОЙ:</b>\n\n"
        for _, santa_name, recipient_name in pairs:
            reveal_text += f"🎅 <b>{santa_name}</b> ➡️ 🎁 <b>{recipient_name}</b>\n"

        for user_id, _, _ in pairs:
            try:
                await bot.send_message(user_id, reveal_text, parse_mode="HTML")
            except Exception as e:
                logging.error(f"Ошибка рассылки вскрытия {user_id}: {e}")

        return True, "Итоги вскрытия разосланы всем участникам!"

# --- ПЛАНИРОВЩИК ЗАДАЧ ---
async def check_schedules():
    now_str = datetime.now().strftime("%d.%m.%Y %H:%M")
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT draw_date, reveal_date, is_drawn FROM settings WHERE id = 1") as cursor:
            row = await cursor.fetchone()
            if not row:
                return
            draw_date, reveal_date, is_drawn = row

    if draw_date == now_str and is_drawn == 0:
        success, msg = await perform_draw()
        await bot.send_message(ADMIN_ID, f"🤖 Авто-запуск жеребьевки: {msg}")

    if reveal_date == now_str and is_drawn == 1:
        success, msg = await perform_reveal()
        await bot.send_message(ADMIN_ID, f"🤖 Авто-запуск вскрытия: {msg}")

# --- ХЭНДЛЕРЫ ПОЛЬЗОВАТЕЛЕЙ ---
@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    await state.clear()
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT name FROM users WHERE user_id = ?", (message.from_user.id,)) as cursor:
            user = await cursor.fetchone()
    
    is_reg = user is not None
    greeting = f"Привет, {user[0]}! Ты в игре." if is_reg else "Привет! Добро пожаловать в Тайного Санту 🎅"
    await message.answer(greeting, reply_markup=get_main_kb(message.from_user.id, is_reg))

@router.callback_query(F.data == "main_menu")
async def cb_main_menu(callback: CallbackQuery, state: FSMContext):
    await state.clear()
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT name FROM users WHERE user_id = ?", (callback.from_user.id,)) as cursor:
            user = await cursor.fetchone()
    is_reg = user is not None
    await callback.message.edit_text("Главное меню:", reply_markup=get_main_kb(callback.from_user.id, is_reg))

@router.callback_query(F.data == "info")
async def cb_info(callback: CallbackQuery):
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT budget, draw_date, reveal_date FROM settings WHERE id = 1") as cursor:
            budget, draw_date, reveal_date = await cursor.fetchone()
            
    text = (
        f"ℹ️ <b>Информация об игре:</b>\n\n"
        f"💰 <b>Лимит на подарок:</b> {budget}\n"
        f"🎲 <b>Дата жеребьевки:</b> {draw_date}\n"
        f"🎭 <b>Дата вскрытия (узнаем кто кому дарил):</b> {reveal_date}"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="main_menu")]])
    await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")

@router.callback_query(F.data == "reg_start")
async def cb_reg_start(callback: CallbackQuery, state: FSMContext):
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT is_drawn FROM settings WHERE id = 1") as cursor:
            is_drawn = (await cursor.fetchone())[0]
    if is_drawn == 1:
        await callback.answer("Жеребьевка уже прошла, регистрация закрыта!", show_alert=True)
        return

    await state.set_state(RegState.name)
    await callback.message.edit_text("1/3. Введите ваши <b>ФИО</b> или <b>Имя и Отчество</b>:", parse_mode="HTML")

@router.message(RegState.name)
async def process_name(message: Message, state: FSMContext):
    await state.update_data(name=message.text)
    await state.set_state(RegState.wishlist)
    await message.answer("2/3. Напишите ваши примерные <b>хотелки</b> (или что точно не стоит дарить):", parse_mode="HTML")

@router.message(RegState.wishlist)
async def process_wishlist(message: Message, state: FSMContext):
    await state.update_data(wishlist=message.text)
    await state.set_state(RegState.address)
    await message.answer("3/3. Укажите <b>адрес ПВЗ</b> (Ozon, Wildberries или Яндекс.Маркет):", parse_mode="HTML")

@router.message(RegState.address)
async def process_address(message: Message, state: FSMContext):
    data = await state.get_data()
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("""
            INSERT INTO users (user_id, username, name, wishlist, address)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                name=excluded.name,
                wishlist=excluded.wishlist,
                address=excluded.address
        """, (message.from_user.id, message.from_user.username, data['name'], data['wishlist'], message.text))
        await db.commit()
    
    await state.clear()
    await message.answer(
        "✅ Данные успешно сохранены! Ждем жеребьевки.",
        reply_markup=get_main_kb(message.from_user.id, True)
    )

@router.callback_query(F.data == "my_target")
async def cb_my_target(callback: CallbackQuery):
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT target_id FROM users WHERE user_id = ?", (callback.from_user.id,)) as cursor:
            row = await cursor.fetchone()
            
        if not row or not row[0]:
            await callback.answer("Жеребьевка еще не проводилась!", show_alert=True)
            return
            
        async with db.execute("SELECT name, wishlist, address FROM users WHERE user_id = ?", (row[0],)) as cursor:
            target = await cursor.fetchone()

    text = (
        f"🎁 <b>Ваш получатель:</b> {target[0]}\n\n"
        f"📝 <b>Хотелки:</b> {target[1]}\n"
        f"📍 <b>Адрес ПВЗ:</b> {target[2]}"
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="main_menu")]])
    await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")

# --- АДМИН-ПАНЕЛЬ ---
@router.callback_query(F.data == "admin_panel")
async def cb_admin(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return
    await callback.message.edit_text("⚙️ <b>Панель администратора</b>", reply_markup=get_admin_kb(), parse_mode="HTML")

@router.callback_query(F.data == "set_budget")
async def cb_set_budget(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminState.budget)
    await callback.message.edit_text("Введите лимит суммы на подарок (например: <code>1500 - 2000 руб.</code>):", parse_mode="HTML")

@router.message(AdminState.budget)
async def process_budget(message: Message, state: FSMContext):
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("UPDATE settings SET budget = ? WHERE id = 1", (message.text,))
        await db.commit()
    await state.clear()
    await message.answer("✅ Лимит обновлен!", reply_markup=get_admin_kb())

@router.callback_query(F.data == "set_draw_date")
async def cb_set_draw_date(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminState.draw_date)
    await callback.message.edit_text("Введите дату и время авто-жеребьевки в формате <code>ДД.ММ.ГГГГ ЧЧ:ММ</code>\n(например: <code>15.12.2026 18:00</code>):", parse_mode="HTML")

@router.message(AdminState.draw_date)
async def process_draw_date(message: Message, state: FSMContext):
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("UPDATE settings SET draw_date = ? WHERE id = 1", (message.text.strip(),))
        await db.commit()
    await state.clear()
    await message.answer("✅ Дата жеребьевки сохранена!", reply_markup=get_admin_kb())

@router.callback_query(F.data == "set_reveal_date")
async def cb_set_reveal_date(callback: CallbackQuery, state: FSMContext):
    await state.set_state(AdminState.reveal_date)
    await callback.message.edit_text("Введите дату и время авто-вскрытия в формате <code>ДД.ММ.ГГГГ ЧЧ:ММ</code>\n(например: <code>31.12.2026 20:00</code>):", parse_mode="HTML")

@router.message(AdminState.reveal_date)
async def process_reveal_date(message: Message, state: FSMContext):
    async with aiosqlite.connect(DB_NAME) as db:
        await db.execute("UPDATE settings SET reveal_date = ? WHERE id = 1", (message.text.strip(),))
        await db.commit()
    await state.clear()
    await message.answer("✅ Дата вскрытия сохранена!", reply_markup=get_admin_kb())

@router.callback_query(F.data == "run_draw_now")
async def cb_run_draw(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return
    success, msg = await perform_draw()
    await callback.answer(msg, show_alert=True)

@router.callback_query(F.data == "run_reveal_now")
async def cb_run_reveal(callback: CallbackQuery):
    if callback.from_user.id != ADMIN_ID:
        return
    success, msg = await perform_reveal()
    await callback.answer(msg, show_alert=True)

@router.callback_query(F.data == "list_users")
async def cb_list_users(callback: CallbackQuery):
    async with aiosqlite.connect(DB_NAME) as db:
        async with db.execute("SELECT name, username FROM users") as cursor:
            users = await cursor.fetchall()
            
    if not users:
        text = "Пока никто не зарегистрировался."
    else:
        text = "👥 <b>Зарегистрированные участники:</b>\n\n" + "\n".join(
            [f"• {u[0]} (@{u[1] or 'без ника'})" for u in users]
        )
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад", callback_data="admin_panel")]])
    await callback.message.edit_text(text, reply_markup=kb, parse_mode="HTML")

# --- ЗАПУСК ---
async def main():
    await init_db()
    dp.include_router(router)
    scheduler.add_job(check_schedules, "interval", minutes=1)
    scheduler.start()
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())