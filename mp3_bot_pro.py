import html
import logging
import os
from pathlib import Path
from urllib.parse import quote

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import admin_panel as ap

# ================== تنظیمات (از فایل .env خونده می‌شه) ==================
BASE = Path(__file__).resolve().parent


def load_env():
    env = {}
    p = BASE / ".env"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    return env


ENV = load_env()
# مقدارهای پیش‌فرض (برای تست). اگه فایل .env باشه همون اولویت داره.
DEFAULT_TOKEN = "9028464634:AAFVq9zHHUrSdwLVNCW93QTF40_piMHR_pQ"
DEFAULT_ADMIN_IDS = {691651240}
DEFAULT_CHANNELS = ["@memorvx"]

BOT_TOKEN = ENV.get("BOT_TOKEN") or os.environ.get("BOT_TOKEN") or DEFAULT_TOKEN
OWNER_IDS = {int(x) for x in ENV.get("ADMIN_IDS", "").replace(" ", "").split(",") if x.isdigit()} or DEFAULT_ADMIN_IDS
SEED_CHANNELS = [x.strip() for x in ENV.get("SEED_CHANNELS", "").split(",") if x.strip()] or DEFAULT_CHANNELS
DB_PATH = str(BASE / "songs.db")
# ========================================================================

logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("mp3bot")

ap.configure(DB_PATH, OWNER_IDS)


async def send_song(bot, chat_id, code):
    song = ap.get_song(code)
    if not song:
        await bot.send_message(chat_id, "❌ این آهنگ پیدا نشد یا حذف شده.")
        return
    file_id, title = song
    tag = html.escape(ap.main_tag())
    caption = f"🎵 <b>{html.escape(title)}</b>" + (f"\n\n📣 {tag}" if tag else "")
    await bot.send_audio(chat_id, file_id, caption=caption, parse_mode=ParseMode.HTML)
    ap.inc_download(code, chat_id)


def demo_caption(title):
    t = html.escape(title)
    tag = html.escape(ap.main_tag())
    cap = (
        f"🎵 <b>{t}</b>\n\n"
        "<blockquote>🎧 این فقط دموئه! نسخه‌ی کامل با کیفیت اصلی رو از دکمه‌ی زیر بگیر 👇</blockquote>"
    )
    if tag:
        cap += f"\n\n📣 {tag}"
    return cap


def demo_keyboard(link, title, main):
    rows = [[InlineKeyboardButton("📥 دریافت آهنگ کامل", url=link)]]
    second = []
    if main and main[3]:
        second.append(InlineKeyboardButton("📢 کانال ما", url=main[3]))
    share = f"https://t.me/share/url?url={quote(link, safe='')}&text={quote(title)}"
    second.append(InlineKeyboardButton("🔗 اشتراک‌گذاری", url=share))
    rows.append(second)
    return InlineKeyboardMarkup(rows)


# ---------- کاربر ----------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if ap.is_banned(user.id) and not ap.is_admin(user.id):
        await update.message.reply_text("⛔️ دسترسی شما به ربات مسدود شده.")
        return
    ap.track_user(user)

    if not context.args:
        text = ap.get_setting("welcome_text", ap.DEFAULT_WELCOME)
        if ap.is_admin(user.id):
            text += "\n\n🛠 داشبورد مدیریت: /admin"
        await update.message.reply_text(text)
        return

    code = context.args[0]
    if not ap.get_song(code):
        await update.message.reply_text("❌ این آهنگ پیدا نشد.")
        return

    missing, extras = await ap.check_requirements(context.bot, user.id)
    if not missing:
        await send_song(context.bot, user.id, code)
    else:
        await update.message.reply_text(
            ap.get_setting("join_text", ap.DEFAULT_JOIN),
            reply_markup=ap.join_keyboard(code, missing, extras),
        )


async def check_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    uid = q.from_user.id
    if ap.is_banned(uid) and not ap.is_admin(uid):
        await q.answer("⛔️ دسترسی شما مسدوده", show_alert=True)
        return
    code = q.data.split(":", 1)[1]
    missing, extras = await ap.check_requirements(context.bot, uid)
    if not missing:
        await q.answer("✅ عضویتت تایید شد")
        await q.message.delete()
        await send_song(context.bot, uid, code)
    else:
        await q.answer(f"❌ هنوز {len(missing)} مورد مونده!", show_alert=True)
        try:
            await q.message.edit_reply_markup(ap.join_keyboard(code, missing, extras))
        except Exception:
            pass


# ---------- ادمین: آپلود آهنگ + دمو ----------
async def handle_audio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    media = msg.audio or msg.voice or msg.document
    if not media:
        return
    if msg.document and not (msg.document.mime_type or "").startswith("audio"):
        return

    me = await context.bot.get_me()
    pending = context.user_data.get("pending")

    if pending:
        code, title = pending
        main = ap.get_main_channel()
        if not main:
            await msg.reply_text("اول از /admin یه کانال اضافه کن تا دمو توش پست بشه.")
            return
        link = f"https://t.me/{me.username}?start={code}"
        kb = demo_keyboard(link, title, main)
        caption = demo_caption(title)
        target = main[0]
        try:
            if msg.voice:
                await context.bot.send_voice(target, media.file_id, caption=caption, parse_mode=ParseMode.HTML, reply_markup=kb)
            elif msg.document:
                await context.bot.send_document(target, media.file_id, caption=caption, parse_mode=ParseMode.HTML, reply_markup=kb)
            else:
                await context.bot.send_audio(target, media.file_id, caption=caption, parse_mode=ParseMode.HTML, reply_markup=kb)
        except Exception as e:
            await msg.reply_text(f"❌ ارسال به کانال نشد (ربات ادمین کانال هست؟):\n{e}")
            return
        context.user_data.pop("pending", None)
        await msg.reply_text("✅ دمو با دکمه تو کانال منتشر شد.")
        return

    if msg.voice:
        await msg.reply_text("اول آهنگ کامل رو بفرست، بعد دمو.")
        return

    title = getattr(media, "title", None) or getattr(media, "file_name", None) or "آهنگ"
    performer = getattr(media, "performer", None)
    if performer:
        title = f"{performer} - {title}"

    code = ap.add_song(media.file_id, title)
    context.user_data["pending"] = (code, title)
    link = f"https://t.me/{me.username}?start={code}"
    await msg.reply_text(
        f"✅ آهنگ کامل ذخیره شد: {title}\n\n"
        f"🔗 {link}\n\n"
        "حالا دموی آهنگ رو بفرست تا با دکمه تو کانال بذارم.\n"
        "اگه نمی‌خوای دمو بذاری: /cancel"
    )


async def admin_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not ap.is_admin(update.effective_user.id):
        return
    if await ap.handle_input(update, context):  # ورودی پنل (کانال، ربات، ادمین، ...)
        return
    await handle_audio(update, context)


async def post_init(app: Application):
    await ap.seed_channels(app.bot, SEED_CHANNELS)


def main():
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN تو فایل .env تنظیم نشده.")
    if not OWNER_IDS:
        log.warning("ADMIN_IDS تو فایل .env خالیه؛ هیچ مالکی تعریف نشده.")
    ap.init_db()
    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start))
    ap.register(app)
    app.add_handler(CallbackQueryHandler(check_cb, pattern=r"^check:"))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, admin_message))
    app.run_polling()


if __name__ == "__main__":
    main()
