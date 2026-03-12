import os
import sqlite3
import logging
import asyncio
import re
from datetime import datetime, timedelta
from telegram import Update
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    filters, ContextTypes
)
from telegram.constants import ParseMode
from telegram.request import HTTPXRequest

logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)

DB_PATH = os.path.join(os.path.dirname(__file__), "stats.db")
URL_RE = re.compile(r'https?://\S+|www\.\S+')
DAYS = ["Пн","Вт","Ср","Чт","Пт","Сб","Вс"]

# ─── Настройки ─────────────────────────────────────────────────────────────────
# Укажи ID своей группы. Бот будет показывать статистику именно этой группы.
# Чтобы узнать ID — добавь бота в группу, напиши /chatid прямо в группе.
# Потом вставь число сюда и перезапусти бота.
TARGET_CHAT_ID = None  # например: -1001234567890

# ─── Database ──────────────────────────────────────────────────────────────────

def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.executescript("""
        CREATE TABLE IF NOT EXISTS messages (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id     INTEGER NOT NULL,
            user_id     INTEGER NOT NULL,
            username    TEXT,
            first_name  TEXT,
            date        TEXT NOT NULL,
            hour        INTEGER NOT NULL,
            weekday     INTEGER NOT NULL,
            msg_length  INTEGER NOT NULL,
            has_media   INTEGER DEFAULT 0,
            has_url     INTEGER DEFAULT 0,
            is_reply    INTEGER DEFAULT 0,
            word_count  INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS users (
            user_id     INTEGER NOT NULL,
            chat_id     INTEGER NOT NULL,
            username    TEXT,
            first_name  TEXT,
            last_seen   TEXT,
            join_date   TEXT,
            PRIMARY KEY (user_id, chat_id)
        );
        CREATE INDEX IF NOT EXISTS idx_messages_chat ON messages(chat_id);
        CREATE INDEX IF NOT EXISTS idx_messages_user ON messages(chat_id, user_id);
        CREATE INDEX IF NOT EXISTS idx_messages_date ON messages(chat_id, date);
    """)
    conn.commit()
    conn.close()

def get_conn():
    return sqlite3.connect(DB_PATH)

def record_message(update: Update):
    msg  = update.effective_message
    user = update.effective_user
    chat_id = update.effective_chat.id
    now  = datetime.utcnow()
    text = msg.text or msg.caption or ""
    has_media = int(bool(msg.photo or msg.video or msg.document or msg.audio or msg.voice))
    has_url   = int(bool(URL_RE.search(text)))
    is_reply  = int(bool(msg.reply_to_message))
    words     = len(text.split()) if text else 0
    conn = get_conn()
    c = conn.cursor()
    c.execute("""
        INSERT INTO messages (chat_id, user_id, username, first_name, date, hour, weekday,
                              msg_length, has_media, has_url, is_reply, word_count)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
    """, (chat_id, user.id, user.username or "", user.first_name or "",
          now.strftime("%Y-%m-%d"), now.hour, now.weekday(),
          len(text), has_media, has_url, is_reply, words))
    c.execute("""
        INSERT INTO users (user_id, chat_id, username, first_name, last_seen, join_date)
        VALUES (?,?,?,?,?,?)
        ON CONFLICT(user_id, chat_id) DO UPDATE SET
            username=excluded.username, first_name=excluded.first_name, last_seen=excluded.last_seen
    """, (user.id, chat_id, user.username or "", user.first_name or "",
          now.isoformat(), now.strftime("%Y-%m-%d")))
    conn.commit()
    conn.close()

# ─── Helpers ───────────────────────────────────────────────────────────────────

def name_of(uname, fname):
    return f"@{uname}" if uname else (fname or "Unknown")

def bar(value, max_val, width=12):
    if max_val == 0: return "░" * width
    filled = round(value / max_val * width)
    return "█" * filled + "░" * (width - filled)

def get_target_chat(ctx):
    """Возвращает chat_id группы для показа статистики."""
    global TARGET_CHAT_ID
    if TARGET_CHAT_ID:
        return TARGET_CHAT_ID
    # Если не задан — берём первый чат из БД
    conn = get_conn()
    row = conn.execute("SELECT DISTINCT chat_id FROM messages LIMIT 1").fetchone()
    conn.close()
    return row[0] if row else None

def only_private(func):
    """Декоратор — команда работает только в личке."""
    async def wrapper(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
        if update.effective_chat.type != "private":
            return  # в группе молчим
        return await func(update, ctx)
    return wrapper

# ─── Команда для получения ID чата (пишется в группе) ─────────────────────────

async def cmd_chatid(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type == "private":
        await update.message.reply_text(
            "Эту команду нужно написать *в группе*, чтобы узнать её ID.",
            parse_mode=ParseMode.MARKDOWN
        )
        return
    cid = update.effective_chat.id
    await update.message.reply_text(
        f"🆔 ID этого чата: `{cid}`\n\n"
        f"Напиши мне в личку эту цифру командой:\n`/setchat {cid}`",
        parse_mode=ParseMode.MARKDOWN
    )

async def cmd_setchat(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != "private":
        return
    global TARGET_CHAT_ID
    if not ctx.args:
        await update.message.reply_text("Использование: `/setchat -1001234567890`", parse_mode=ParseMode.MARKDOWN)
        return
    try:
        TARGET_CHAT_ID = int(ctx.args[0])
        await update.message.reply_text(
            f"✅ Готово! Теперь я показываю статистику чата `{TARGET_CHAT_ID}`\n\n"
            f"Попробуй /stats",
            parse_mode=ParseMode.MARKDOWN
        )
    except ValueError:
        await update.message.reply_text("❌ Неверный формат. Пример: `/setchat -1001234567890`", parse_mode=ParseMode.MARKDOWN)

# ─── Команды статистики (только в личке) ──────────────────────────────────────

@only_private
async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "👋 *Привет! Я бот-статистика.*\n\n"
        "Я слежу за активностью в твоей группе и показываю статистику здесь, в личке.\n\n"
        "📋 *Как начать:*\n"
        "1. Добавь меня в свою группу\n"
        "2. Напиши в группе `/chatid` — я скажу ID\n"
        "3. Отправь мне сюда `/setchat ID`\n\n"
        "📊 *Команды:*\n"
        "/stats — общая статистика\n"
        "/top — топ активных участников\n"
        "/me — моя статистика\n"
        "/activity — активность по часам и дням\n"
        "/content — типы контента\n"
        "/growth — рост за 14 дней\n",
        parse_mode=ParseMode.MARKDOWN
    )

@only_private
async def cmd_stats(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    chat_id = get_target_chat(ctx)
    if not chat_id:
        await update.message.reply_text("⚠️ Сначала добавь меня в группу и выполни /setchat")
        return
    conn = get_conn()
    c = conn.cursor()
    today     = datetime.utcnow().strftime("%Y-%m-%d")
    week_ago  = (datetime.utcnow() - timedelta(days=7)).strftime("%Y-%m-%d")
    month_ago = (datetime.utcnow() - timedelta(days=30)).strftime("%Y-%m-%d")
    def count(since):
        return c.execute("SELECT COUNT(*) FROM messages WHERE chat_id=? AND date>=?", (chat_id, since)).fetchone()[0]
    def uniq(since):
        return c.execute("SELECT COUNT(DISTINCT user_id) FROM messages WHERE chat_id=? AND date>=?", (chat_id, since)).fetchone()[0]
    total_msgs  = count("2000-01-01")
    total_users = c.execute("SELECT COUNT(*) FROM users WHERE chat_id=?", (chat_id,)).fetchone()[0]
    avg_len  = c.execute("SELECT AVG(msg_length) FROM messages WHERE chat_id=?", (chat_id,)).fetchone()[0] or 0
    avg_words= c.execute("SELECT AVG(word_count)  FROM messages WHERE chat_id=?", (chat_id,)).fetchone()[0] or 0
    conn.close()
    await update.message.reply_text(
        f"📊 *Статистика чата*\n\n"
        f"👥 Всего участников: *{total_users}*\n"
        f"💬 Всего сообщений: *{total_msgs}*\n\n"
        f"📅 *Сегодня:* {count(today)} сообщений\n"
        f"📅 *7 дней:* {count(week_ago)} сообщ · {uniq(week_ago)} авторов\n"
        f"📅 *30 дней:* {count(month_ago)} сообщ · {uniq(month_ago)} авторов\n\n"
        f"📝 Средняя длина: *{avg_len:.0f}* симв · *{avg_words:.1f}* слов",
        parse_mode=ParseMode.MARKDOWN
    )

@only_private
async def cmd_top(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    chat_id = get_target_chat(ctx)
    if not chat_id:
        await update.message.reply_text("⚠️ Сначала добавь меня в группу и выполни /setchat")
        return
    arg = ctx.args[0] if ctx.args else "7"
    if arg == "all":   since, label = "2000-01-01", "всё время"
    elif arg == "30":  since, label = (datetime.utcnow()-timedelta(days=30)).strftime("%Y-%m-%d"), "30 дней"
    else:              since, label = (datetime.utcnow()-timedelta(days=7)).strftime("%Y-%m-%d"),  "7 дней"
    conn = get_conn()
    rows = conn.execute("""
        SELECT user_id, username, first_name, COUNT(*) as cnt
        FROM messages WHERE chat_id=? AND date>=?
        GROUP BY user_id ORDER BY cnt DESC LIMIT 10
    """, (chat_id, since)).fetchall()
    conn.close()
    if not rows:
        await update.message.reply_text("Нет данных за выбранный период.")
        return
    max_cnt = rows[0][3]
    medals = ["🥇","🥈","🥉"] + ["▫️"]*7
    lines = [f"🏆 *Топ-10 активных* ({label})\n"]
    for i, (uid, uname, fname, cnt) in enumerate(rows):
        lines.append(f"{medals[i]} {name_of(uname,fname)}\n    {bar(cnt,max_cnt)} *{cnt}*")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)

@only_private
async def cmd_me(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    chat_id = get_target_chat(ctx)
    user_id = update.effective_user.id
    if not chat_id:
        await update.message.reply_text("⚠️ Сначала добавь меня в группу и выполни /setchat")
        return
    conn = get_conn()
    c = conn.cursor()
    total    = c.execute("SELECT COUNT(*) FROM messages WHERE chat_id=? AND user_id=?", (chat_id, user_id)).fetchone()[0]
    week_ago = (datetime.utcnow()-timedelta(days=7)).strftime("%Y-%m-%d")
    week_cnt = c.execute("SELECT COUNT(*) FROM messages WHERE chat_id=? AND user_id=? AND date>=?", (chat_id, user_id, week_ago)).fetchone()[0]
    rank_row = c.execute("""
        SELECT rank FROM (
            SELECT user_id, RANK() OVER (ORDER BY COUNT(*) DESC) as rank
            FROM messages WHERE chat_id=? GROUP BY user_id
        ) WHERE user_id=?
    """, (chat_id, user_id)).fetchone()
    rank     = rank_row[0] if rank_row else "—"
    avg_len  = c.execute("SELECT AVG(msg_length) FROM messages WHERE chat_id=? AND user_id=?", (chat_id, user_id)).fetchone()[0] or 0
    media    = c.execute("SELECT COUNT(*) FROM messages WHERE chat_id=? AND user_id=? AND has_media=1", (chat_id, user_id)).fetchone()[0]
    fh = c.execute("SELECT hour, COUNT(*) c FROM messages WHERE chat_id=? AND user_id=? GROUP BY hour ORDER BY c DESC LIMIT 1", (chat_id, user_id)).fetchone()
    fd = c.execute("SELECT weekday, COUNT(*) c FROM messages WHERE chat_id=? AND user_id=? GROUP BY weekday ORDER BY c DESC LIMIT 1", (chat_id, user_id)).fetchone()
    join = c.execute("SELECT join_date FROM users WHERE chat_id=? AND user_id=?", (chat_id, user_id)).fetchone()
    conn.close()
    uname = update.effective_user.username or ""
    fname = update.effective_user.first_name or ""
    await update.message.reply_text(
        f"👤 *Твоя статистика* — {name_of(uname, fname)}\n\n"
        f"💬 Всего сообщений: *{total}*\n"
        f"📅 За 7 дней: *{week_cnt}*\n"
        f"🏅 Место в рейтинге: *#{rank}*\n\n"
        f"📝 Средняя длина: *{avg_len:.0f}* симв\n"
        f"📎 Медиафайлов: *{media}*\n\n"
        f"⏰ Любимое время: *{f'{fh[0]:02d}:00' if fh else '—'}*\n"
        f"📆 Любимый день: *{DAYS[fd[0]] if fd else '—'}*\n"
        f"📌 В чате с: *{join[0] if join else '—'}*",
        parse_mode=ParseMode.MARKDOWN
    )

@only_private
async def cmd_activity(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    chat_id = get_target_chat(ctx)
    if not chat_id:
        await update.message.reply_text("⚠️ Сначала добавь меня в группу и выполни /setchat")
        return
    conn = get_conn()
    hour_map = {h: c for h, c in conn.execute("SELECT hour, COUNT(*) FROM messages WHERE chat_id=? GROUP BY hour", (chat_id,))}
    day_map  = {d: c for d, c in conn.execute("SELECT weekday, COUNT(*) FROM messages WHERE chat_id=? GROUP BY weekday", (chat_id,))}
    conn.close()
    max_h = max(hour_map.values(), default=1)
    max_d = max(day_map.values(),  default=1)
    lines = ["⏰ *Активность по часам (UTC):*\n"]
    for h in range(24):
        cnt = hour_map.get(h, 0)
        lines.append(f"`{h:02d}` {bar(cnt, max_h, 10)} {cnt}")
    lines.append("\n📅 *Активность по дням:*\n")
    for d in range(7):
        cnt = day_map.get(d, 0)
        lines.append(f"`{DAYS[d]}` {bar(cnt, max_d, 14)} {cnt}")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)

@only_private
async def cmd_content(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    chat_id = get_target_chat(ctx)
    if not chat_id:
        await update.message.reply_text("⚠️ Сначала добавь меня в группу и выполни /setchat")
        return
    conn = get_conn()
    total   = conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id=?", (chat_id,)).fetchone()[0] or 1
    media   = conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id=? AND has_media=1", (chat_id,)).fetchone()[0]
    urls    = conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id=? AND has_url=1",   (chat_id,)).fetchone()[0]
    replies = conn.execute("SELECT COUNT(*) FROM messages WHERE chat_id=? AND is_reply=1",  (chat_id,)).fetchone()[0]
    conn.close()
    pct = lambda n: f"{n/total*100:.1f}%"
    await update.message.reply_text(
        f"📦 *Контент чата*\n\n"
        f"💬 Всего: *{total}*\n\n"
        f"📝 Только текст:  *{total-media}* ({pct(total-media)})\n"
        f"🖼 С медиафайлом: *{media}* ({pct(media)})\n"
        f"🔗 Со ссылкой:    *{urls}* ({pct(urls)})\n"
        f"↩️ Ответы:        *{replies}* ({pct(replies)})",
        parse_mode=ParseMode.MARKDOWN
    )

@only_private
async def cmd_growth(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    chat_id = get_target_chat(ctx)
    if not chat_id:
        await update.message.reply_text("⚠️ Сначала добавь меня в группу и выполни /setchat")
        return
    since = (datetime.utcnow()-timedelta(days=14)).strftime("%Y-%m-%d")
    conn  = get_conn()
    rows  = conn.execute("""
        SELECT date, COUNT(DISTINCT user_id) FROM messages
        WHERE chat_id=? AND date>=? GROUP BY date ORDER BY date
    """, (chat_id, since)).fetchall()
    conn.close()
    if not rows:
        await update.message.reply_text("Мало данных.")
        return
    max_u = max(r[1] for r in rows) or 1
    lines = ["📈 *Активные участники (14 дней):*\n"]
    for date, cnt in rows:
        lines.append(f"`{date[5:]}` {bar(cnt, max_u, 14)} {cnt}")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)

# ─── Сборщик сообщений из группы ──────────────────────────────────────────────

async def on_message(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type == "private":
        return
    if not update.effective_user or update.effective_user.is_bot:
        return
    try:
        record_message(update)
    except Exception as e:
        logger.error(f"DB error: {e}")

# ─── Main ──────────────────────────────────────────────────────────────────────

async def main():
    token = "8749080575:AAE--S4UAoQMmhwvWhZLfTj-trnXM_yoKLM"
    init_db()
    request = HTTPXRequest(connect_timeout=30, read_timeout=30, write_timeout=30)
    app = Application.builder().token(token).request(request).build()

    app.add_handler(CommandHandler("start",    cmd_start))
    app.add_handler(CommandHandler("stats",    cmd_stats))
    app.add_handler(CommandHandler("top",      cmd_top))
    app.add_handler(CommandHandler("me",       cmd_me))
    app.add_handler(CommandHandler("activity", cmd_activity))
    app.add_handler(CommandHandler("content",  cmd_content))
    app.add_handler(CommandHandler("growth",   cmd_growth))
    app.add_handler(CommandHandler("chatid",   cmd_chatid))
    app.add_handler(CommandHandler("setchat",  cmd_setchat))

    app.add_handler(MessageHandler(
        filters.ChatType.GROUPS & (filters.TEXT | filters.PHOTO | filters.VIDEO |
         filters.Document.ALL | filters.AUDIO | filters.Sticker.ALL | filters.VOICE),
        on_message
    ))

    logger.info("Bot started!")
    await app.initialize()
    await app.updater.start_polling(allowed_updates=Update.ALL_TYPES)
    await app.start()
    print("✅ Бот запущен!")
    print("   Напиши боту в личку /start для инструкций")
    print("   Для остановки нажми Ctrl+C")

    try:
        await asyncio.Event().wait()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        await app.updater.stop()
        await app.stop()
        await app.shutdown()

if __name__ == "__main__":
    asyncio.run(main())
