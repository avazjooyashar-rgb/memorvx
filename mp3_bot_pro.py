import html
import logging
import os
import re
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
    full = ap.get_song_full(code)
    if not song or not full:
        await bot.send_message(chat_id, "❌ این آهنگ پیدا نشد یا حذف شده.")
        return
    file_id, title = song
    num, ch_id = full[3], full[4]
    ap.inc_download(code, chat_id)
    caption = f"🎵 <b>{html.escape(title)}</b>"
    if num:
        caption += f"\n🔢 کد: <b>{num}</b> · نسخه‌ی کامل"
    tag = html.escape(ap.channel_tag(ch_id))
    if tag:
        caption += f"\n\n📣 {tag}"
    await bot.send_audio(
        chat_id,
        file_id,
        caption=caption,
        parse_mode=ParseMode.HTML,
        reply_markup=ap.vote_keyboard(code),
    )


def demo_caption(title, num, tag):
    parts = [f"🎵 <b>{html.escape(title)}</b>"]
    if num:
        parts.append(f"🔢 کد: <b>{num}</b>")
    hint = "🎧 این فقط دموئه! نسخه‌ی کامل با کیفیت اصلی رو از دکمه‌ی زیر بگیر 👇"
    cap = "\n".join(parts) + f"\n\n<blockquote>{hint}</blockquote>"
    tag = html.escape(tag or "")
    if tag:
        cap += f"\n\n📣 {tag}"
    return cap


def demo_keyboard(code, bot_username):
    """دکمه‌های زیر پست دمو: دانلود، کانال، اشتراک‌گذاری. (ری‌اکشن‌ها خود تلگرامه، دکمه نیست.)"""
    full = ap.get_song_full(code)
    if not full:
        return None
    title, ch_id = full[1], full[4]
    ch = ap.get_channel(ch_id) if ch_id else ap.get_main_channel()
    link = f"https://t.me/{bot_username}?start={code}"
    rows = [[InlineKeyboardButton("📥 دریافت آهنگ کامل", url=link)]]
    second = []
    if ch and ch[3]:
        second.append(InlineKeyboardButton("📢 کانال ما", url=ch[3]))
    share = f"https://t.me/share/url?url={quote(link, safe='')}&text={quote(title)}"
    second.append(InlineKeyboardButton("🔗 اشتراک‌گذاری", url=share))
    rows.append(second)
    return InlineKeyboardMarkup(rows)


# ---------- کاربر ----------
async def deliver(update: Update, context: ContextTypes.DEFAULT_TYPE, code):
    user = update.effective_user
    missing, extras, _keys = await ap.check_requirements(context.bot, user.id, ap.song_channel(code))
    if not missing and not extras:
        await send_song(context.bot, user.id, code)
    else:
        await update.message.reply_text(
            ap.get_setting("join_text", ap.DEFAULT_JOIN),
            reply_markup=ap.join_keyboard(code, missing, extras),
        )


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
    await deliver(update, context, code)


async def check_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    uid = q.from_user.id
    if ap.is_banned(uid) and not ap.is_admin(uid):
        await q.answer("⛔️ دسترسی شما مسدوده", show_alert=True)
        return
    code = q.data.split(":", 1)[1]
    missing, extras, keys = await ap.check_requirements(context.bot, uid, ap.song_channel(code))
    if keys:  # اسپانسرهای فقط‌لینک: کاربر دیدشون و ادامه زد
        ap.sponsor_ack(uid, keys)
    if not missing:
        await q.answer("✅ عضویتت تایید شد")
        await q.message.delete()
        await send_song(context.bot, uid, code)
    else:
        await q.answer(f"❌ هنوز {len(missing)} مورد مونده!", show_alert=True)
        try:
            await q.message.edit_reply_markup(ap.join_keyboard(code, missing))
        except Exception:
            pass


async def vote_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """👍/👎 و شمارنده‌ی دانلود زیر آهنگ کامل."""
    q = update.callback_query
    try:
        _, code, val = q.data.split(":")
        val = int(val)
    except ValueError:
        await q.answer()
        return
    if val == 0:
        d = ap.scalar("SELECT downloads FROM songs WHERE code=?", (code,))
        await q.answer(f"📥 {d} بار دانلود شده")
        return
    res = ap.vote(code, q.from_user.id, val)
    await q.answer("✅ نظرت ثبت شد" if res else "نظرت پاک شد")
    try:
        await q.message.edit_reply_markup(ap.vote_keyboard(code))
    except Exception:
        pass


async def react_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """ری‌اکشن‌های زیر پست دمو تو کانال (هر کاربر می‌تونه چندتا بزنه)."""
    q = update.callback_query
    uid = q.from_user.id
    try:
        _, code, idx = q.data.split(":")
        idx = int(idx)
        assert 0 <= idx < len(ap.REACTIONS)
    except (ValueError, AssertionError):
        await q.answer()
        return
    if ap.is_banned(uid) and not ap.is_admin(uid):
        await q.answer("⛔️ دسترسی شما مسدوده", show_alert=True)
        return
    on = ap.toggle_reaction(code, uid, idx)
    await q.answer(f"{ap.REACTIONS[idx]} ثبت شد" if on else "ری‌اکشنت پس گرفته شد")
    kb = demo_keyboard(code, context.bot.username)
    if kb:
        try:
            await q.message.edit_reply_markup(kb)
        except Exception as e:
            log.debug("reaction edit skipped: %s", e)


# ---------- ادمین: آپلود آهنگ (کانال + کد) + دمو ----------
async def send_demo(bot, target, msg, media, name, default_perf, caption, kb):
    """دمو رو با اسم/خواننده‌ی خودمون تو کانال می‌ذاره (تگ‌های فایل اصلی نمایش داده نمی‌شن)."""
    if msg.voice:
        await bot.send_voice(target, media.file_id, caption=caption, parse_mode=ParseMode.HTML, reply_markup=kb)
        return
    title, perf = ap.split_name(name, default_perf)
    try:
        size = getattr(media, "file_size", None)
        if size and size > 20 * 1024 * 1024:
            raise ValueError("big file")
        f = await bot.get_file(media.file_id)
        data = bytes(await f.download_as_bytearray())
        ext = os.path.splitext(getattr(media, "file_name", None) or "")[1] or ".mp3"
        fname = (re.sub(r'[\\/:*?"<>|]', "", name).strip()[:60] or "demo") + ext
        await bot.send_audio(
            target, audio=data, filename=fname, title=title, performer=perf or None,
            duration=getattr(media, "duration", None),
            caption=caption, parse_mode=ParseMode.HTML, reply_markup=kb,
        )
    except Exception as e:
        log.warning("demo retag failed, sending original: %s", e)
        if msg.document:
            await bot.send_document(target, media.file_id, caption=caption, parse_mode=ParseMode.HTML, reply_markup=kb)
        else:
            await bot.send_audio(target, media.file_id, caption=caption, parse_mode=ParseMode.HTML, reply_markup=kb)


async def handle_audio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    uid = update.effective_user.id
    media = msg.audio or msg.voice or msg.document
    if not media:
        return
    if msg.document and not (msg.document.mime_type or "").startswith("audio"):
        return

    me = await context.bot.get_me()
    pending = context.user_data.get("pending")

    if pending:  # مرحله‌ی دمو
        code, title = pending
        full = ap.get_song_full(code)
        ch_id = full[4] if full else None
        ch = ap.get_channel(ch_id) if ch_id else ap.get_main_channel()
        if not ch:
            await msg.reply_text("کانال این آهنگ پیدا نشد. از /admin کانال رو اضافه کن.")
            return
        num = full[3] if full else None
        kb = demo_keyboard(code, me.username)
        tag = ap.channel_tag(ch[0])
        caption = demo_caption(title, num, tag)
        try:
            await send_demo(context.bot, ch[0], msg, media, title, tag, caption, kb)
        except Exception as e:
            await msg.reply_text(f"❌ ارسال به کانال نشد (ربات ادمین کانال هست؟):\n{e}")
            return
        context.user_data.pop("pending", None)
        await msg.reply_text(f"✅ دمو با دکمه و ری‌اکشن تو «{ch[1]}» منتشر شد.")
        return

    if msg.voice:
        await msg.reply_text("اول آهنگ کامل رو بفرست، بعد دمو.")
        return

    channels = ap.channels_for(uid)
    if not channels:
        if ap.is_owner(uid):
            await msg.reply_text("اول از /admin یه کانال اضافه کن.")
        else:
            await msg.reply_text("هنوز کانالی بهت اختصاص داده نشده. به مالک ربات بگو.")
        return

    # آهنگ کامل رسید: اسم آهنگ رو از ادمین می‌پرسیم (کپشن و تگ‌های فایل اصلی استفاده نمی‌شن)
    t = getattr(media, "title", None)
    p = getattr(media, "performer", None)
    fn = getattr(media, "file_name", None)
    raw = f"{p} - {t}" if p and t else (t or p or os.path.splitext(fn or "")[0])
    suggest = ap.clean_name(raw)
    context.user_data["draft"] = {
        "file_id": media.file_id,
        "suggest": suggest,
        "duration": getattr(media, "duration", None),
        "size": getattr(media, "file_size", None),
        "file_name": fn,
    }
    context.user_data["await"] = "song_name"
    kb = (
        InlineKeyboardMarkup([[InlineKeyboardButton(f"✅ همین: {ap.short(suggest, 28)}", callback_data="a:nm:use")]])
        if suggest
        else None
    )
    await msg.reply_text(
        "✅ آهنگ کامل رسید.\n\n✏️ اسم آهنگ چی باشه؟\nمثلاً: Vahid Moradi - Yare Jangi\n"
        "(اگه «خواننده - اسم» بنویسی، تو پلیر هم همین‌طوری نشون داده می‌شه)\n(/cancel برای لغو)",
        reply_markup=kb,
    )


async def private_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    user = update.effective_user
    admin = ap.is_admin(user.id)
    if admin:
        if await ap.handle_input(update, context):  # ورودی پنل / کانال / کد آهنگ
            return
        if not msg.text:
            await handle_audio(update, context)
            return
    if not msg.text or admin:
        return
    if ap.is_banned(user.id):
        await msg.reply_text("⛔️ دسترسی شما به ربات مسدود شده.")
        return
    await msg.reply_text(ap.get_setting("welcome_text", ap.DEFAULT_WELCOME))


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
    app.add_handler(CallbackQueryHandler(vote_cb, pattern=r"^v:"))
    app.add_handler(CallbackQueryHandler(react_cb, pattern=r"^r:"))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, private_message))
    app.run_polling()


if __name__ == "__main__":
    main()
