import logging
import secrets
import sqlite3

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from telegram.constants import ChatMemberStatus
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ================== تنظیمات ==================
BOT_TOKEN = "9028464634:AAFVq9zHHUrSdwLVNCW93QTF40_piMHR_pQ"
ADMIN_IDS = {691651240}          # آیدی عددی ادمین‌ها
# کانال‌های اجباری: (یوزرنیم یا آیدی عددی, لینک عضویت)
# ربات باید ادمین همه‌ی این کانال‌ها باشه
CHANNELS = [
    ("@channel_one", "https://t.me/channel_one"),
    ("@channel_two", "https://t.me/channel_two"),
    # کانال خصوصی: (-1001234567890, "https://t.me/+AbCdEfGh")
]
# ربات‌ها/لینک‌های اضافه: فقط نمایش داده می‌شن، تلگرام اجازه‌ی چک کردن استارت ربات رو نمی‌ده
EXTRA_LINKS = [
    ("🤖 ربات ما", "https://t.me/your_other_bot"),
]
CAPTION_TAG = "@channel_one"     # متنی که زیر آهنگ نوشته می‌شه
DB_PATH = "songs.db"
# ============================================

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("mp3bot")


# ---------- دیتابیس ----------
def db():
    return sqlite3.connect(DB_PATH)


def init_db():
    with db() as c:
        c.execute(
            """CREATE TABLE IF NOT EXISTS songs (
                code TEXT PRIMARY KEY,
                file_id TEXT NOT NULL,
                title TEXT,
                downloads INTEGER DEFAULT 0
            )"""
        )


def add_song(file_id, title):
    code = secrets.token_urlsafe(6)
    with db() as c:
        c.execute(
            "INSERT INTO songs (code, file_id, title) VALUES (?,?,?)",
            (code, file_id, title),
        )
    return code


def get_song(code):
    with db() as c:
        return c.execute(
            "SELECT file_id, title FROM songs WHERE code=?", (code,)
        ).fetchone()


def inc_download(code):
    with db() as c:
        c.execute("UPDATE songs SET downloads = downloads + 1 WHERE code=?", (code,))


# ---------- عضویت اجباری ----------
async def missing_channels(bot, user_id):
    """لیست کانال‌هایی که کاربر هنوز عضوشون نیست."""
    missing = []
    for chat, link in CHANNELS:
        try:
            m = await bot.get_chat_member(chat, user_id)
            ok = m.status in (
                ChatMemberStatus.MEMBER,
                ChatMemberStatus.ADMINISTRATOR,
                ChatMemberStatus.OWNER,
            )
        except Exception as e:
            log.warning("membership check failed for %s: %s", chat, e)
            ok = False
        if not ok:
            missing.append((chat, link))
    return missing


def join_keyboard(code, missing):
    rows = [
        [InlineKeyboardButton(f"📢 عضویت در کانال {i}", url=link)]
        for i, (_, link) in enumerate(missing, 1)
    ]
    rows += [[InlineKeyboardButton(t, url=u)] for t, u in EXTRA_LINKS]
    rows.append([InlineKeyboardButton("✅ عضو شدم", callback_data=f"check:{code}")])
    return InlineKeyboardMarkup(rows)


async def send_song(bot, chat_id, code):
    song = get_song(code)
    if not song:
        await bot.send_message(chat_id, "❌ این آهنگ پیدا نشد یا حذف شده.")
        return
    file_id, title = song
    await bot.send_audio(chat_id, file_id, caption=f"🎵 {title}\n\n{CAPTION_TAG}")
    inc_download(code)


# ---------- هندلرها ----------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not context.args:
        await update.message.reply_text(
            "سلام 👋\nبرای دریافت آهنگ، روی دکمه‌ی زیر پست‌های کانال بزن."
        )
        return

    code = context.args[0]
    if not get_song(code):
        await update.message.reply_text("❌ این آهنگ پیدا نشد.")
        return

    missing = await missing_channels(context.bot, user.id)
    if not missing:
        await send_song(context.bot, user.id, code)
    else:
        await update.message.reply_text(
            "برای دریافت آهنگ اول باید تو کانال‌های زیر عضو بشی 👇",
            reply_markup=join_keyboard(code, missing),
        )


async def check_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    code = q.data.split(":", 1)[1]
    missing = await missing_channels(context.bot, q.from_user.id)
    if not missing:
        await q.answer("✅ عضویتت تایید شد")
        await q.message.delete()
        await send_song(context.bot, q.from_user.id, code)
    else:
        await q.answer(
            f"❌ هنوز تو {len(missing)} کانال عضو نشدی!", show_alert=True
        )
        try:
            await q.message.edit_reply_markup(join_keyboard(code, missing))
        except Exception:
            pass  # تغییری نکرده، مهم نیست


async def admin_audio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """ادمین mp3 رو می‌فرسته، ربات لینک اختصاصی می‌ده."""
    if update.effective_user.id not in ADMIN_IDS:
        return
    msg = update.message
    media = msg.audio or msg.document
    if not media:
        return
    if msg.document and not (msg.document.mime_type or "").startswith("audio"):
        return

    title = getattr(media, "title", None) or getattr(media, "file_name", None) or "آهنگ"
    performer = getattr(media, "performer", None)
    if performer:
        title = f"{performer} - {title}"

    code = add_song(media.file_id, title)
    me = await context.bot.get_me()
    link = f"https://t.me/{me.username}?start={code}"
    await msg.reply_text(
        f"✅ ذخیره شد: {title}\n\n"
        f"🔗 لینک دکمه‌ی کانال:\n{link}\n\n"
        "این لینک رو زیر پست دمو توی کانال به‌عنوان دکمه‌ی شیشه‌ای بذار."
    )


async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMIN_IDS:
        return
    with db() as c:
        rows = c.execute(
            "SELECT title, downloads, code FROM songs ORDER BY rowid DESC LIMIT 20"
        ).fetchall()
    if not rows:
        await update.message.reply_text("هنوز آهنگی ثبت نشده.")
        return
    text = "\n".join(f"{t} — {d} دانلود — {c}" for t, d, c in rows)
    await update.message.reply_text(text)


def main():
    init_db()
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("stats", stats))
    app.add_handler(CallbackQueryHandler(check_cb, pattern=r"^check:"))
    app.add_handler(
        MessageHandler(
            (filters.AUDIO | filters.Document.AUDIO) & filters.ChatType.PRIVATE,
            admin_audio,
        )
    )
    app.run_polling()


if __name__ == "__main__":
    main()
