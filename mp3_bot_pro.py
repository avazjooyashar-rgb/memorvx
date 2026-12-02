import asyncio
import html
import logging
import os
import re
import tempfile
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
    tag = html.escape(ap.channel_footer(ch_id))
    if tag:
        caption += f"\n\n📣 {tag}"
    await bot.send_audio(
        chat_id,
        file_id,
        caption=caption,
        parse_mode=ParseMode.HTML,
        reply_markup=ap.vote_keyboard(code),
    )


def demo_caption(title, num, tag, hint=None):
    parts = [f"🎵 <b>{html.escape(title)}</b>"]
    if num:
        parts.append(f"🔢 کد: <b>{num}</b>")
    cap = "\n".join(parts)
    if hint:
        cap += f"\n\n<blockquote>{html.escape(hint)}</blockquote>"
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


async def _run(*args):
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    out, err = await proc.communicate()
    return proc.returncode, out.decode(errors="ignore"), err.decode(errors="ignore")


async def make_clip(data, start=None, length=30):
    """۳۰ ثانیه از آهنگ برش می‌زنه (۱۲۸kbps، با فید، بدون تگ و کاور). -> (bytes, duration)"""
    with tempfile.TemporaryDirectory() as td:
        src, dst = os.path.join(td, "in"), os.path.join(td, "out.mp3")
        with open(src, "wb") as f:
            f.write(data)
        rc, out, err = await _run(
            "ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", src
        )
        if rc != 0:
            raise RuntimeError("فایل صوتی قابل خوندن نیست")
        dur = float(out.strip() or 0)
        if dur < 8:
            raise RuntimeError("آهنگ خیلی کوتاهه")
        if start is None:  # خودکار: حدود یک‌سوم آهنگ
            start = min(dur * 0.33, max(0.0, dur - length)) if dur > length + 5 else 0.0
        start = max(0.0, min(start, dur - 5))
        ln = min(float(length), dur - start)
        fade_out = max(0.0, ln - 1.0)
        rc, _, err = await _run(
            "ffmpeg", "-y", "-ss", f"{start:.2f}", "-t", f"{ln:.2f}", "-i", src,
            "-vn", "-map_metadata", "-1",
            "-af", f"afade=t=in:st=0:d=0.5,afade=t=out:st={fade_out:.2f}:d=1",
            "-c:a", "libmp3lame", "-b:a", "128k", dst,
        )
        if rc != 0:
            raise RuntimeError("ffmpeg خطا داد: " + err[-150:])
        with open(dst, "rb") as f:
            return f.read(), ln


def parse_time(text):
    """'1:05' یا '65' -> ثانیه (یا None)"""
    t = ap.norm_digits((text or "").strip())
    m = re.fullmatch(r"(?:(\d{1,3}):)?(\d{1,2})(?:\.\d+)?", t) if ":" in t else re.fullmatch(r"(\d{1,4})", t)
    if not m:
        return None
    if ":" in t:
        return int(m.group(1) or 0) * 60 + int(m.group(2))
    return int(m.group(1))


async def make_and_post_clip(context, chat_id, uid, code, start):
    bot = context.bot
    song, full = ap.get_song(code), ap.get_song_full(code)
    if not song or not full:
        await bot.send_message(chat_id, "این آهنگ پیدا نشد.")
        return
    title, num, ch_id = full[1], full[3], full[4]
    ch = ap.get_channel(ch_id) if ch_id else ap.get_main_channel()
    if not ch:
        await bot.send_message(chat_id, "کانال این آهنگ پیدا نشد.")
        return
    try:
        f = await bot.get_file(song[0])
        data = bytes(await f.download_as_bytearray())
    except Exception as e:
        await bot.send_message(chat_id, f"⚠️ فایل رو نتونستم دانلود کنم ({e}). دمو رو خودت بفرست.")
        return
    try:
        clip, ln = await make_clip(data, start)
    except FileNotFoundError:
        await bot.send_message(chat_id, "⚠️ ffmpeg روی سرور نصب نیست: apt install -y ffmpeg")
        return
    except Exception as e:
        await bot.send_message(chat_id, f"⚠️ برش نشد: {e}\nدمو رو خودت بفرست.")
        return
    me = await bot.get_me()
    tag = ap.channel_footer(ch[0])
    caption = demo_caption(title, num, tag, ap.channel_hint(ch[0]))
    t, perf = ap.split_name(title, ap.channel_tag(ch[0]))
    fname = (re.sub(r'[\\/:*?"<>|]', "", title).strip()[:60] or "demo") + ".mp3"
    try:
        await bot.send_audio(
            ch[0], audio=clip, filename=fname, title=t, performer=perf or None, duration=int(ln),
            caption=caption, parse_mode=ParseMode.HTML, reply_markup=demo_keyboard(code, me.username),
        )
    except Exception as e:
        await bot.send_message(chat_id, f"❌ ارسال به کانال نشد (ربات ادمین کانال هست؟):\n{e}")
        return
    context.user_data.pop("pending", None)
    await bot.send_message(chat_id, f"✅ دموی {int(ln)} ثانیه‌ای ساخته شد و تو «{ch[1]}» منتشر شد.")


async def clip_cb(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    uid = q.from_user.id
    parts = q.data.split(":")  # c:cut:<code>  |  c:go:<code>
    if len(parts) < 3 or not ap.is_admin(uid):
        await q.answer()
        return
    act, code = parts[1], parts[2]
    if not ap.can_song(uid, code):
        await q.answer("این آهنگ برای کانال تو نیست", show_alert=True)
        return
    await q.answer()
    if act == "cut":
        context.user_data["await"] = "clip_start"
        context.user_data["clip_for"] = code
        await q.edit_message_text(
            "✂️ از کجای آهنگ شروع کنم؟ زمان رو بفرست (مثلاً 1:05) یا «خودکار» رو بزن.",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("🤖 خودکار (حدود یک‌سوم آهنگ)", callback_data=f"c:go:{code}")]]
            ),
        )
    elif act == "go":
        context.user_data.pop("await", None)
        context.user_data.pop("clip_for", None)
        await q.edit_message_text("⏳ در حال ساخت دمو…")
        await make_and_post_clip(context, q.message.chat_id, uid, code, None)


async def handle_clip_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    start = parse_time(msg.text)
    code = context.user_data.get("clip_for")
    if start is None or not code or not ap.can_song(update.effective_user.id, code):
        await msg.reply_text("زمان رو مثل 1:05 یا 65 (ثانیه) بفرست. (/cancel برای لغو)")
        return
    context.user_data.pop("await", None)
    context.user_data.pop("clip_for", None)
    await msg.reply_text("⏳ در حال ساخت دمو…")
    await make_and_post_clip(context, msg.chat_id, update.effective_user.id, code, float(start))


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
        tag = ap.channel_footer(ch[0])
        caption = demo_caption(title, num, tag, ap.channel_hint(ch[0]))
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
        if context.user_data.get("await") == "clip_start" and msg.text:
            await handle_clip_start(update, context)
            return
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
    app.add_handler(CallbackQueryHandler(clip_cb, pattern=r"^c:"))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & ~filters.COMMAND, private_message))
    app.run_polling()


if __name__ == "__main__":
    main()
