"""به mp3_bot.py قابلیت پست خودکار دمو با دکمه شیشه‌ای رو اضافه می‌کنه.
تنظیمات (توکن، ادمین، کانال) دست نمی‌خوره. دوبار اجرا هم مشکلی نداره."""
import re
import sys

PATH = "mp3_bot.py"
src = open(PATH, encoding="utf-8").read()

if 'user_data.get("pending")' in src:
    print("قبلاً اعمال شده، کاری نکردم.")
    sys.exit(0)

NEW_FUNC = '''async def admin_audio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # مرحله ۱: آهنگ کامل -> ذخیره + لینک. مرحله ۲: دمو -> پست خودکار تو کانال با دکمه
    if update.effective_user.id not in ADMIN_IDS:
        return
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
        link = f"https://t.me/{me.username}?start={code}"
        kb = InlineKeyboardMarkup(
            [[InlineKeyboardButton("📥 دریافت آهنگ کامل", url=link)]]
        )
        caption = f"🎵 {title}\\n\\n{CAPTION_TAG}"
        target = CHANNELS[0][0]
        try:
            if msg.voice:
                await context.bot.send_voice(target, media.file_id, caption=caption, reply_markup=kb)
            elif msg.document:
                await context.bot.send_document(target, media.file_id, caption=caption, reply_markup=kb)
            else:
                await context.bot.send_audio(target, media.file_id, caption=caption, reply_markup=kb)
        except Exception as e:
            await msg.reply_text(f"❌ ارسال به کانال نشد (ربات ادمین کانال هست؟):\\n{e}")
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

    code = add_song(media.file_id, title)
    context.user_data["pending"] = (code, title)
    link = f"https://t.me/{me.username}?start={code}"
    await msg.reply_text(
        f"✅ آهنگ کامل ذخیره شد: {title}\\n\\n"
        f"🔗 {link}\\n\\n"
        "حالا دموی آهنگ رو بفرست تا با دکمه تو کانال بذارم.\\n"
        "اگه نمی‌خوای دمو بذاری: /skip"
    )


async def skip(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMIN_IDS:
        return
    context.user_data.pop("pending", None)
    await update.message.reply_text("باشه، منتظر دمو نیستم.")


'''

# 1) جایگزینی تابع admin_audio
pat = re.compile(r"async def admin_audio\(.*?(?=async def stats)", re.S)
if not pat.search(src):
    sys.exit("تابع admin_audio پیدا نشد؛ فایل دستکاری شده؟")
src = pat.sub(lambda m: NEW_FUNC, src, count=1)

# 2) فیلتر پیام‌ها: صدای ویس هم قبول بشه
old_filter = "(filters.AUDIO | filters.Document.AUDIO) & filters.ChatType.PRIVATE"
if old_filter not in src:
    sys.exit("فیلتر هندلر پیدا نشد.")
src = src.replace(
    old_filter,
    "(filters.AUDIO | filters.VOICE | filters.Document.AUDIO) & filters.ChatType.PRIVATE",
)

# 3) هندلر /skip
anchor = 'app.add_handler(CommandHandler("stats", stats))'
if anchor not in src:
    sys.exit("محل ثبت هندلر پیدا نشد.")
src = src.replace(anchor, anchor + '\n    app.add_handler(CommandHandler("skip", skip))')

# 4) جلوگیری از چاپ توکن تو لاگ
if 'getLogger("httpx")' not in src:
    src = src.replace(
        'log = logging.getLogger("mp3bot")',
        'log = logging.getLogger("mp3bot")\nlogging.getLogger("httpx").setLevel(logging.WARNING)',
        1,
    )

open(PATH, "w", encoding="utf-8").write(src)
print("✅ اعمال شد.")
