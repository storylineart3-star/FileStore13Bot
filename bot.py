import os
import logging
import sqlite3
import random
import string
from datetime import datetime
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, filters, ContextTypes

# Configuration
TOKEN = os.getenv("TOKEN", "your_bot_token_here")
STORAGE_CHAT_ID = int(os.getenv("STORAGE_CHAT_ID", "0"))
ADMIN_IDS = [int(id) for id in os.getenv("ADMIN_IDS", "").split(",") if id]

DB_FILE = "files.db"

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# ---------- Database helpers ----------
def init_db():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_id INTEGER UNIQUE,
            username TEXT,
            first_name TEXT,
            last_name TEXT,
            joined_at TIMESTAMP
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            unique_code TEXT UNIQUE,
            storage_chat_id INTEGER,
            storage_message_id INTEGER,
            file_name TEXT,
            file_size INTEGER,
            file_type TEXT,
            user_id INTEGER,
            created_at TIMESTAMP,
            retrieval_count INTEGER DEFAULT 0
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS file_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_id INTEGER,
            user_id INTEGER,
            requested_at TIMESTAMP
        )
    """)
    conn.commit()
    conn.close()

def get_or_create_user(telegram_id, username=None, first_name=None, last_name=None):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT id FROM users WHERE telegram_id = ?", (telegram_id,))
    row = c.fetchone()
    if row:
        user_id = row[0]
        c.execute("UPDATE users SET last_active = ? WHERE id = ?", (datetime.utcnow(), user_id))
        conn.commit()
    else:
        c.execute("""
            INSERT INTO users (telegram_id, username, first_name, last_name, joined_at)
            VALUES (?, ?, ?, ?, ?)
        """, (telegram_id, username, first_name, last_name, datetime.utcnow()))
        user_id = c.lastrowid
        conn.commit()
    conn.close()
    return user_id

def store_file(unique_code, storage_chat_id, storage_message_id, file_name, file_size, file_type, user_id):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("""
        INSERT INTO files (unique_code, storage_chat_id, storage_message_id, file_name, file_size, file_type, user_id, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (unique_code, storage_chat_id, storage_message_id, file_name, file_size, file_type, user_id, datetime.utcnow()))
    conn.commit()
    conn.close()

def get_file_by_code(unique_code):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT id, storage_chat_id, storage_message_id FROM files WHERE unique_code = ?", (unique_code,))
    row = c.fetchone()
    conn.close()
    return row  # (file_id, storage_chat_id, storage_message_id) or None

def increment_retrieval_count(file_id):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("UPDATE files SET retrieval_count = retrieval_count + 1 WHERE id = ?", (file_id,))
    conn.commit()
    conn.close()

def log_file_request(file_id, user_id):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("INSERT INTO file_requests (file_id, user_id, requested_at) VALUES (?, ?, ?)",
              (file_id, user_id, datetime.utcnow()))
    conn.commit()
    conn.close()

def get_all_users():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT telegram_id FROM users")
    users = [row[0] for row in c.fetchall()]
    conn.close()
    return users

def get_stats():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    total_users = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    total_files = c.execute("SELECT COUNT(*) FROM files").fetchone()[0]
    total_retrievals = c.execute("SELECT SUM(retrieval_count) FROM files").fetchone()[0] or 0
    conn.close()
    return total_users, total_files, total_retrievals

# ---------- Bot Handlers ----------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    args = context.args
    if args and args[0].startswith("file_"):
        code = args[0][5:]  # remove "file_"
        file_info = get_file_by_code(code)
        if file_info is None:
            await update.message.reply_text("Invalid or expired file link.")
            return
        file_id, storage_chat_id, storage_msg_id = file_info
        db_user_id = get_or_create_user(user.id, user.username, user.first_name, user.last_name)
        try:
            await context.bot.forward_message(
                chat_id=update.effective_chat.id,
                from_chat_id=storage_chat_id,
                message_id=storage_msg_id
            )
            increment_retrieval_count(file_id)
            log_file_request(file_id, db_user_id)
        except Exception as e:
            logger.error(f"Forward failed: {e}")
            await update.message.reply_text("Failed to retrieve file. It may have been deleted.")
    else:
        await update.message.reply_text(
            "Welcome! Send me a file and I'll give you a shareable link.\n"
            "You can share the link anywhere, and when clicked, I'll send the file."
        )

async def handle_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    message = update.effective_message

    # Identify file type
    file_obj = None
    file_type = None
    file_name = None
    file_size = None

    if message.document:
        file_obj = message.document
        file_type = "document"
        file_name = file_obj.file_name
        file_size = file_obj.file_size
    elif message.photo:
        file_obj = message.photo[-1]
        file_type = "photo"
        file_name = f"photo_{file_obj.file_unique_id}.jpg"
        file_size = file_obj.file_size
    elif message.video:
        file_obj = message.video
        file_type = "video"
        file_name = file_obj.file_name
        file_size = file_obj.file_size
    elif message.audio:
        file_obj = message.audio
        file_type = "audio"
        file_name = file_obj.file_name
        file_size = file_obj.file_size
    elif message.voice:
        file_obj = message.voice
        file_type = "voice"
        file_name = f"voice_{file_obj.file_unique_id}.ogg"
        file_size = file_obj.file_size
    else:
        await message.reply_text("Please send a file (document, photo, video, audio, voice).")
        return

    # Forward to storage group
    try:
        forwarded = await message.forward(chat_id=STORAGE_CHAT_ID)
    except Exception as e:
        logger.error(f"Forward failed: {e}")
        await message.reply_text("Failed to store the file. Please try again later.")
        return

    # Generate unique code (6 alphanumeric characters)
    code = ''.join(random.choices(string.ascii_letters + string.digits, k=6))

    db_user_id = get_or_create_user(user.id, user.username, user.first_name, user.last_name)
    store_file(code, forwarded.chat_id, forwarded.message_id, file_name, file_size, file_type, db_user_id)

    bot_username = context.bot.username
    deep_link = f"https://t.me/{bot_username}?start=file_{code}"

    await message.reply_text(
        f"File stored! Share this link:\n\n{deep_link}\n\n"
        f"Anyone who clicks it will receive the file directly from me."
    )

async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMIN_IDS:
        await update.message.reply_text("You are not authorized to view stats.")
        return
    total_users, total_files, total_retrievals = get_stats()
    await update.message.reply_text(
        f"📊 **Bot Statistics**\n"
        f"👥 Total users: {total_users}\n"
        f"📁 Total files: {total_files}\n"
        f"🔁 Total retrievals: {total_retrievals}",
        parse_mode="Markdown"
    )

async def broadcast_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMIN_IDS:
        await update.message.reply_text("You are not authorized to broadcast.")
        return
    if not context.args:
        await update.message.reply_text("Usage: /broadcast <message>")
        return
    message_text = " ".join(context.args)
    users = get_all_users()
    success = 0
    fail = 0
    for uid in users:
        try:
            await context.bot.send_message(chat_id=uid, text=message_text)
            success += 1
        except Exception as e:
            logger.error(f"Failed to send to {uid}: {e}")
            fail += 1
    await update.message.reply_text(f"Broadcast sent: {success} success, {fail} failed.")

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Commands:\n"
        "/start - Start the bot\n"
        "/help - Show this help\n"
        "/stats - Show bot statistics (admin only)\n"
        "/broadcast <msg> - Send a message to all users (admin only)\n"
        "Just send me a file to get a shareable link."
    )

# ---------- Main ----------
def main():
    init_db()
    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("stats", stats_command))
    app.add_handler(CommandHandler("broadcast", broadcast_command))
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, handle_file))

    # Run polling (works on fps.ms)
    app.run_polling()

if __name__ == "__main__":
    main()
