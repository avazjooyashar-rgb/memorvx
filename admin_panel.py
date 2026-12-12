"""پنل مدیریت حرفه‌ای ربات mp3 (دستور /admin).
دیتابیس، عضویت اجباری (کانال + ربات)، آمار، آهنگ‌ها، ارسال همگانی، مسدودی، تنظیمات، بکاپ."""
import asyncio
import html
import io
import logging
import os
import re
import secrets
import sqlite3
import tempfile
import time

from mutagen.id3 import APIC, ID3, TALB, TIT2, TPE1
from mutagen.mp3 import MP3
from PIL import Image
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ChatMemberStatus
from telegram.error import BadRequest, Forbidden, RetryAfter
from telegram.ext import CallbackQueryHandler, CommandHandler

log = logging.getLogger("admin_panel")

DB_PATH = "songs.db"
OWNERS = set()

DEFAULT_WELCOME = "سلام 👋\nبرای دریافت آهنگ، روی دکمه‌ی زیر پست‌های کانال بزن."
DEFAULT_JOIN = "برای دریافت آهنگ اول باید تو کانال‌ها و ربات‌های زیر عضو بشی 👇"
PER_PAGE = 8


def configure(db_path, owners):
    global DB_PATH, OWNERS
    DB_PATH = db_path
    OWNERS = set(owners)


# ====================== دیتابیس ======================
def query(sql, params=(), fetch="all"):
    con = sqlite3.connect(DB_PATH)
    try:
        cur = con.execute(sql, params)
        res = cur.fetchall() if fetch == "all" else cur.fetchone() if fetch == "one" else None
        con.commit()
        return res
    finally:
        con.close()


def scalar(sql, params=()):
    row = query(sql, params, "one")
    return row[0] if row and row[0] is not None else 0


def now():
    return int(time.time())


def init_db():
    stmts = [
        """CREATE TABLE IF NOT EXISTS songs (
            code TEXT PRIMARY KEY, file_id TEXT NOT NULL, title TEXT,
            downloads INTEGER DEFAULT 0)""",
        """CREATE TABLE IF NOT EXISTS channels (
            chat_id INTEGER PRIMARY KEY, title TEXT, username TEXT, link TEXT,
            is_main INTEGER DEFAULT 0)""",
        """CREATE TABLE IF NOT EXISTS admins (user_id INTEGER PRIMARY KEY, name TEXT)""",
        """CREATE TABLE IF NOT EXISTS bots (
            username TEXT PRIMARY KEY, title TEXT, token TEXT, link TEXT)""",
        """CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY, name TEXT, username TEXT,
            joined_at INTEGER, last_seen INTEGER)""",
        """CREATE TABLE IF NOT EXISTS downloads (
            id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT, user_id INTEGER, ts INTEGER)""",
        """CREATE TABLE IF NOT EXISTS banned (user_id INTEGER PRIMARY KEY)""",
        """CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)""",
        """CREATE TABLE IF NOT EXISTS votes (
            code TEXT, user_id INTEGER, value INTEGER, PRIMARY KEY (code, user_id))""",
        """CREATE TABLE IF NOT EXISTS channel_prefs (
            chat_id INTEGER, key TEXT, value TEXT, PRIMARY KEY (chat_id, key))""",
        """CREATE TABLE IF NOT EXISTS admin_channels (
            user_id INTEGER, chat_id INTEGER, PRIMARY KEY (user_id, chat_id))""",
        """CREATE TABLE IF NOT EXISTS sponsor_channels (
            chat_id INTEGER PRIMARY KEY, title TEXT, username TEXT, link TEXT, scope INTEGER)""",
        """CREATE TABLE IF NOT EXISTS sponsor_ack (
            user_id INTEGER, key TEXT, PRIMARY KEY (user_id, key))""",
        """CREATE TABLE IF NOT EXISTS reactions (
            code TEXT, user_id INTEGER, emoji TEXT, PRIMARY KEY (code, user_id, emoji))""",
    ]
    for st in stmts:
        query(st, fetch=None)
    cols = [r[1] for r in query("PRAGMA table_info(songs)")]
    if "num" not in cols:
        query("ALTER TABLE songs ADD COLUMN num INTEGER", fetch=None)
    if "channel_id" not in cols:
        query("ALTER TABLE songs ADD COLUMN channel_id INTEGER", fetch=None)
    if "caption" not in cols:
        query("ALTER TABLE songs ADD COLUMN caption TEXT", fetch=None)
    if "label" not in cols:
        query("ALTER TABLE songs ADD COLUMN label TEXT", fetch=None)
    bcols = [r[1] for r in query("PRAGMA table_info(bots)")]
    if "chat_id" not in bcols:
        query("ALTER TABLE bots ADD COLUMN chat_id INTEGER", fetch=None)
    query("DROP INDEX IF EXISTS idx_songs_num", fetch=None)
    query("DROP INDEX IF EXISTS idx_songs_chan_num", fetch=None)  # کد آزاده، یکتا بودن لازم نیست
    backfill_song_channels()


# --- تنظیمات ---
def get_setting(key, default=None):
    row = query("SELECT value FROM settings WHERE key=?", (key,), "one")
    return row[0] if row else default


def set_setting(key, value):
    query(
        "INSERT INTO settings (key, value) VALUES (?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
        None,
    )


def del_setting(key):
    query("DELETE FROM settings WHERE key=?", (key,), None)


def force_on():
    return get_setting("force_on", "1") == "1"


# --- آهنگ‌ها ---
def add_song(file_id, title, channel_id=None):
    code = secrets.token_urlsafe(6)
    query(
        "INSERT INTO songs (code, file_id, title, channel_id) VALUES (?,?,?,?)",
        (code, file_id, title, channel_id),
        None,
    )
    return code


def song_channel(code):
    row = query("SELECT channel_id FROM songs WHERE code=?", (code,), "one")
    return row[0] if row else None


def set_song_channel(code, chat_id):
    query("UPDATE songs SET channel_id=? WHERE code=?", (chat_id, code), None)


def get_song_caption(code):
    row = query("SELECT caption FROM songs WHERE code=?", (code,), "one")
    return row[0] if row and row[0] else ""


def set_song_caption(code, text):
    query("UPDATE songs SET caption=? WHERE code=?", (text or None, code), None)


def backfill_song_channels():
    """آهنگ‌های قدیمی (بدون کانال) به کانال اصلی وصل می‌شن."""
    query(
        "UPDATE songs SET channel_id=(SELECT chat_id FROM channels WHERE is_main=1 LIMIT 1) "
        "WHERE channel_id IS NULL",
        (),
        None,
    )


def get_song(code):
    return query("SELECT file_id, title FROM songs WHERE code=?", (code,), "one")


def get_song_full(code):
    return query("SELECT code, title, downloads, COALESCE(label, CAST(num AS TEXT)), channel_id FROM songs WHERE code=?", (code,), "one")


_DIG = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")


def norm_digits(text):
    return (text or "").translate(_DIG)


def next_num(channel_id=None):
    m = scalar("SELECT MAX(num) FROM songs WHERE channel_id IS ?", (channel_id,))
    return m + 1 if m else None


def code_by_num(n):
    row = query("SELECT code FROM songs WHERE num=?", (n,), "one")
    return row[0] if row else None


def set_song_num(code, label):
    """کد آهنگ: هر متنی که ادمین بنویسه (12 یا xmp01 یا ...). خالی = بدون کد."""
    label = (str(label) if label is not None else "").strip()
    query("UPDATE songs SET label=? WHERE code=?", (label or None, code), None)
    return True


REACTIONS = ["❤️", "🔥", "👍", "😍", "👎"]


def toggle_reaction(code, uid, idx):
    e = REACTIONS[idx]
    has = query(
        "SELECT 1 FROM reactions WHERE code=? AND user_id=? AND emoji=?", (code, uid, e), "one"
    )
    if has:
        query("DELETE FROM reactions WHERE code=? AND user_id=? AND emoji=?", (code, uid, e), None)
        return False
    query("INSERT INTO reactions (code, user_id, emoji) VALUES (?,?,?)", (code, uid, e), None)
    return True


def reaction_counts(code):
    rows = dict(query("SELECT emoji, COUNT(*) FROM reactions WHERE code=? GROUP BY emoji", (code,)))
    return {i: rows.get(e, 0) for i, e in enumerate(REACTIONS)}


def vote(code, uid, val):
    cur = query("SELECT value FROM votes WHERE code=? AND user_id=?", (code, uid), "one")
    if cur and cur[0] == val:
        query("DELETE FROM votes WHERE code=? AND user_id=?", (code, uid), None)
        return None
    query(
        "INSERT INTO votes (code, user_id, value) VALUES (?,?,?) "
        "ON CONFLICT(code, user_id) DO UPDATE SET value=excluded.value",
        (code, uid, val),
        None,
    )
    return val


def vote_keyboard(code):
    likes = scalar("SELECT COUNT(*) FROM votes WHERE code=? AND value=1", (code,))
    dislikes = scalar("SELECT COUNT(*) FROM votes WHERE code=? AND value=-1", (code,))
    dl = scalar("SELECT downloads FROM songs WHERE code=?", (code,))
    return InlineKeyboardMarkup(
        [
            [
                btn(f"📥 {dl}", f"v:{code}:0"),
                btn(f"👍 {likes}", f"v:{code}:1"),
                btn(f"👎 {dislikes}", f"v:{code}:-1"),
            ],
        ]
    )


def inc_download(code, user_id):
    query("UPDATE songs SET downloads = downloads + 1 WHERE code=?", (code,), None)
    query("INSERT INTO downloads (code, user_id, ts) VALUES (?,?,?)", (code, user_id, now()), None)


def delete_song(code):
    query("DELETE FROM songs WHERE code=?", (code,), None)
    query("DELETE FROM votes WHERE code=?", (code,), None)
    query("DELETE FROM reactions WHERE code=?", (code,), None)


def _in(ids):
    return ",".join("?" * len(ids))


def list_songs(page, ids=None):
    """ids=None یعنی همه؛ وگرنه فقط آهنگ‌های اون کانال‌ها."""
    if ids is None:
        where, params = "", ()
    elif not ids:
        return []
    else:
        where, params = f"WHERE channel_id IN ({_in(ids)})", tuple(ids)
    return query(
        f"SELECT code, title, downloads, COALESCE(label, CAST(num AS TEXT)) FROM songs {where} ORDER BY rowid DESC LIMIT ? OFFSET ?",
        params + (PER_PAGE, page * PER_PAGE),
    )


def count_songs(ids=None):
    if ids is None:
        return scalar("SELECT COUNT(*) FROM songs")
    if not ids:
        return 0
    return scalar(f"SELECT COUNT(*) FROM songs WHERE channel_id IN ({_in(ids)})", tuple(ids))


# --- کاربران / مسدودی ---
def track_user(user):
    t = now()
    query(
        """INSERT INTO users (user_id, name, username, joined_at, last_seen)
           VALUES (?,?,?,?,?)
           ON CONFLICT(user_id) DO UPDATE SET
             name=excluded.name, username=excluded.username, last_seen=excluded.last_seen""",
        (user.id, user.full_name, user.username, t, t),
        None,
    )


def is_banned(uid):
    return query("SELECT 1 FROM banned WHERE user_id=?", (uid,), "one") is not None


def ban(uid):
    query("INSERT OR IGNORE INTO banned (user_id) VALUES (?)", (uid,), None)


def unban(uid):
    query("DELETE FROM banned WHERE user_id=?", (uid,), None)


# --- کانال‌ها ---
def list_channels():
    return query(
        "SELECT chat_id, title, username, link, is_main FROM channels ORDER BY is_main DESC, rowid"
    )


def get_main_channel():
    rows = list_channels()
    return rows[0] if rows else None


def get_channel(chat_id):
    return query(
        "SELECT chat_id, title, username, link, is_main FROM channels WHERE chat_id=?",
        (chat_id,),
        "one",
    )


def add_channel(chat_id, title, username, link):
    has_main = query("SELECT 1 FROM channels WHERE is_main=1", (), "one")
    query(
        """INSERT INTO channels (chat_id, title, username, link, is_main) VALUES (?,?,?,?,?)
           ON CONFLICT(chat_id) DO UPDATE SET
             title=excluded.title, username=excluded.username, link=excluded.link""",
        (chat_id, title, username, link, 0 if has_main else 1),
        None,
    )


def del_channel(chat_id):
    query("DELETE FROM channels WHERE chat_id=?", (chat_id,), None)
    query("DELETE FROM admin_channels WHERE chat_id=?", (chat_id,), None)
    query("DELETE FROM channel_prefs WHERE chat_id=?", (chat_id,), None)
    if not query("SELECT 1 FROM channels WHERE is_main=1", (), "one"):
        query(
            "UPDATE channels SET is_main=1 WHERE chat_id=(SELECT chat_id FROM channels LIMIT 1)",
            (),
            None,
        )


def set_main_channel(chat_id):
    query("UPDATE channels SET is_main=0", (), None)
    query("UPDATE channels SET is_main=1 WHERE chat_id=?", (chat_id,), None)


# --- ربات‌ها ---
def list_bots():
    return query("SELECT username, title, token, link FROM bots ORDER BY rowid")


def list_bots_scoped():
    return query("SELECT username, title, token, link, chat_id FROM bots ORDER BY rowid")


def cycle_bot_scope(username):
    ids = [None] + [c[0] for c in list_channels()]
    row = query("SELECT chat_id FROM bots WHERE username=?", (username,), "one")
    cur = row[0] if row else None
    nxt = ids[(ids.index(cur) + 1) % len(ids)] if cur in ids else None
    query("UPDATE bots SET chat_id=? WHERE username=?", (nxt, username), None)


def list_sponsor_channels():
    return query("SELECT chat_id, title, username, link, scope FROM sponsor_channels ORDER BY rowid")


def add_sponsor_channel(chat_id, title, username, link):
    query(
        """INSERT INTO sponsor_channels (chat_id, title, username, link, scope) VALUES (?,?,?,?,NULL)
           ON CONFLICT(chat_id) DO UPDATE SET
             title=excluded.title, username=excluded.username, link=excluded.link""",
        (chat_id, title, username, link),
        None,
    )


def del_sponsor_channel(chat_id):
    query("DELETE FROM sponsor_channels WHERE chat_id=?", (chat_id,), None)
    query("DELETE FROM sponsor_ack WHERE key=?", (f"c:{chat_id}",), None)


def cycle_sponsor_scope(chat_id):
    ids = [None] + [c[0] for c in list_channels()]
    row = query("SELECT scope FROM sponsor_channels WHERE chat_id=?", (chat_id,), "one")
    cur = row[0] if row else None
    nxt = ids[(ids.index(cur) + 1) % len(ids)] if cur in ids else None
    query("UPDATE sponsor_channels SET scope=? WHERE chat_id=?", (nxt, chat_id), None)


def sponsor_ack(uid, keys):
    for k in keys:
        query("INSERT OR IGNORE INTO sponsor_ack (user_id, key) VALUES (?,?)", (uid, k), None)


def is_acked(uid, key):
    return query("SELECT 1 FROM sponsor_ack WHERE user_id=? AND key=?", (uid, key), "one") is not None


def add_bot(username, title, token, link):
    query(
        """INSERT INTO bots (username, title, token, link) VALUES (?,?,?,?)
           ON CONFLICT(username) DO UPDATE SET
             title=excluded.title, token=excluded.token, link=excluded.link""",
        (username.lower(), title, token, link),
        None,
    )


def del_bot(username):
    query("DELETE FROM bots WHERE username=?", (username,), None)
    query("DELETE FROM sponsor_ack WHERE key=?", (f"b:{username}",), None)


# --- ادمین‌ها ---
def list_admins():
    return query("SELECT user_id, name FROM admins ORDER BY rowid")


def add_admin(uid, name):
    query(
        "INSERT INTO admins (user_id, name) VALUES (?,?) "
        "ON CONFLICT(user_id) DO UPDATE SET name=excluded.name",
        (uid, name),
        None,
    )


def del_admin(uid):
    query("DELETE FROM admins WHERE user_id=?", (uid,), None)
    query("DELETE FROM admin_channels WHERE user_id=?", (uid,), None)


def assigned_channels(uid):
    return [r[0] for r in query("SELECT chat_id FROM admin_channels WHERE user_id=?", (uid,))]


def toggle_admin_channel(uid, chat_id):
    if chat_id in assigned_channels(uid):
        query("DELETE FROM admin_channels WHERE user_id=? AND chat_id=?", (uid, chat_id), None)
    else:
        query("INSERT INTO admin_channels (user_id, chat_id) VALUES (?,?)", (uid, chat_id), None)


def is_owner(uid):
    return uid in OWNERS


def admin_chat_ids(uid):
    """کانال‌هایی که این ادمین اجازه‌ی کار روشون رو داره (مالک: همه)."""
    if is_owner(uid):
        return [c[0] for c in list_channels()]
    return assigned_channels(uid)


def channels_for(uid):
    ids = set(admin_chat_ids(uid))
    return [c for c in list_channels() if c[0] in ids]


def can_channel(uid, chat_id):
    return is_owner(uid) or chat_id in assigned_channels(uid)


def can_song(uid, code):
    if is_owner(uid):
        return True
    ch = song_channel(code)
    return ch is not None and ch in assigned_channels(uid)


def is_admin(uid):
    return uid in OWNERS or query("SELECT 1 FROM admins WHERE user_id=?", (uid,), "one") is not None


# ====================== کمکی ======================
def short(text, n=28):
    text = text or "-"
    return text if len(text) <= n else text[: n - 1] + "…"


def clean_name(text):
    """آیدی کانال‌ها، لینک‌ها و _ رو از اسم آهنگ پاک می‌کنه."""
    t = re.sub(r"https?://\S+|t\.me/\S+|www\.\S+", " ", text or "")
    t = re.sub(r"@\w+", " ", t)
    t = t.replace("_", " ")
    t = re.sub(r"\s+", " ", t).strip(" -–—|•·:،,")
    return t


def split_name(name, default_perf=""):
    """«خواننده - اسم» -> (title, performer). بدون خط تیره: performer = پیش‌فرض (آیدی کانال)."""
    if " - " in name:
        perf, title = [x.strip() for x in name.split(" - ", 1)]
        if perf and title:
            return title, perf
    return name.strip(), default_perf or ""


# ---------- تگ و کاور mp3 (کاور داخل خود فایل میره تا تو پلیر گوشی هم دیده بشه) ----------
def make_jpeg(img_bytes, max_side=1000, quality=88):
    """هر عکسی -> JPEG مربعی (برش وسط) برای کاور."""
    im = Image.open(io.BytesIO(img_bytes)).convert("RGB")
    w, h = im.size
    s = min(w, h)
    left, top = (w - s) // 2, (h - s) // 2
    im = im.crop((left, top, left + s, top + s))
    im.thumbnail((max_side, max_side))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def make_thumb(jpeg):
    """تامبنیل تلگرام: JPEG، حداکثر 320px و زیر 200KB."""
    im = Image.open(io.BytesIO(jpeg)).convert("RGB")
    im.thumbnail((320, 320))
    data = b""
    for q in (85, 70, 55, 40):
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=q)
        data = buf.getvalue()
        if len(data) <= 200 * 1024:
            break
    return data


def read_cover(data):
    """کاور داخل فایل mp3 (یا None)."""
    try:
        with tempfile.NamedTemporaryFile(suffix=".mp3") as f:
            f.write(data)
            f.flush()
            apics = ID3(f.name).getall("APIC")
        return apics[0].data if apics else None
    except Exception:
        return None


def embed_tags(data, title, artist, album=None, cover=None):
    """تگ‌های قدیمی رو پاک می‌کنه و اسم/خواننده/آلبوم/کاور جدید می‌نویسه.
    cover=None یعنی کاور فعلی خود فایل حفظ بشه. خروجی: (bytes فایل جدید, تامبنیل یا None)"""
    fd, path = tempfile.mkstemp(suffix=".mp3")
    os.close(fd)
    try:
        with open(path, "wb") as f:
            f.write(data)
        audio = MP3(path)
        if audio.tags is None:
            audio.add_tags()
        tags = audio.tags
        old = tags.getall("APIC")
        jpeg = None
        if cover:
            jpeg = make_jpeg(cover)
        elif old:
            try:
                jpeg = make_jpeg(old[0].data)
            except Exception:
                jpeg = None
        tags.clear()
        tags.add(TIT2(encoding=3, text=title or ""))
        if artist:
            tags.add(TPE1(encoding=3, text=artist))
        if album:
            tags.add(TALB(encoding=3, text=album))
        if jpeg:
            tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=jpeg))
        audio.save(v1=0, v2_version=3)
        with open(path, "rb") as f:
            out = f.read()
        return out, (make_thumb(jpeg) if jpeg else None)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


async def _to_mp3(data):
    """هر فایل صوتی (m4a/ogg/...) -> mp3 تا تگ داخلش نوشته بشه. خطا: None"""
    try:
        with tempfile.TemporaryDirectory() as td:
            src, dst = os.path.join(td, "in"), os.path.join(td, "out.mp3")
            with open(src, "wb") as f:
                f.write(data)
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg", "-y", "-i", src, "-vn", "-map_metadata", "-1",
                "-c:a", "libmp3lame", "-b:a", "192k", dst,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            await proc.communicate()
            if proc.returncode != 0:
                return None
            with open(dst, "rb") as f:
                return f.read()
    except Exception as e:
        log.warning("to_mp3 failed: %s", e)
        return None


async def retag_file(bot, chat_id, file_id, name, default_perf, duration=None, size=None,
                     filename_hint=None, cover=None):
    """فایل رو دانلود، تگ و کاور رو داخلش می‌نویسه و دوباره آپلود می‌کنه (تو چت chat_id).
    cover = بایت‌های عکس جدید؛ None یعنی کاور فعلی فایل حفظ بشه.
    خروجی: (file_id جدید یا None، پیام وضعیت)"""
    title, perf = split_name(name, default_perf)
    try:
        if size and size > 20 * 1024 * 1024:
            raise ValueError("فایل بزرگ‌تر از ۲۰ مگابایته")
        f = await bot.get_file(file_id)
        data = bytes(await f.download_as_bytearray())
        thumb = None
        embedded, converted = True, False
        try:
            data, thumb = await asyncio.to_thread(
                embed_tags, data, title, perf, default_perf or None, cover
            )
        except Exception as e:
            log.warning("embed failed (%s)، تلاش با تبدیل به mp3", e)
            try:
                mp3 = await _to_mp3(data)
                if mp3 is None:
                    raise ValueError("convert failed")
                data, thumb = await asyncio.to_thread(
                    embed_tags, mp3, title, perf, default_perf or None, cover
                )
                converted = True
            except Exception as e2:
                log.warning("embed after convert failed: %s", e2)
                embedded = False
                if cover:
                    raise ValueError("این فایل mp3 نیست و کاور داخلش نمی‌ره")
        ext = ".mp3" if converted else (os.path.splitext(filename_hint or "")[1] or ".mp3")
        fname = (re.sub(r'[\\/:*?"<>|]', "", name).strip()[:60] or "song") + ext
        m = await bot.send_audio(
            chat_id,
            audio=data,
            filename=fname,
            title=title,
            performer=perf or None,
            duration=duration,
            thumbnail=thumb,
            caption=f"🎵 {name}\n\n(نسخه‌ی ذخیره‌شده)",
        )
        if embedded:
            return m.audio.file_id, "✅ اسم، خواننده و کاور داخل خود فایل نوشته شد." + (
                " (فایل به mp3 تبدیل شد)" if converted else ""
            )
        return m.audio.file_id, (
            "⚠️ تگ داخل خود فایل نوشته نشد (فایل mp3 نیست و تبدیل هم نشد؛ ffmpeg نصبه؟). "
            "فقط اسم و خواننده‌ی پلیر تلگرام تنظیم شد."
        )
    except Exception as e:
        log.warning("retag failed: %s", e)
        return None, f"⚠️ فایل ساخته نشد ({e})."


def update_song_file(code, file_id, title):
    query("UPDATE songs SET file_id=?, title=? WHERE code=?", (file_id, title, code), None)


def btn(text, data=None, url=None):
    if url:
        return InlineKeyboardButton(text, url=url)
    return InlineKeyboardButton(text, callback_data=data)


def cut_kb(code):
    return InlineKeyboardMarkup(
        [
            [btn("✂️ ۳۰ ثانیه از خود آهنگ (بدون دمو)", f"c:cut:{code}")],
            [btn("🔙 برگشت (کد)", f"a:pn:{code}")],
        ]
    )


def back_kb(target="a:home"):
    return InlineKeyboardMarkup([[btn("🔙 برگشت", target)]])


def channel_tag(chat_id=None):
    ch = get_channel(chat_id) if chat_id else get_main_channel()
    if not ch:
        return ""
    _, title, username, _, _ = ch
    return f"@{username}" if username else (title or "")


def main_tag():
    return channel_tag(None)


HINT_DEFAULT = "🎧 دمو · نسخه‌ی کامل 👇"


def get_pref(chat_id, key, default=None):
    row = query("SELECT value FROM channel_prefs WHERE chat_id=? AND key=?", (chat_id, key), "one")
    return row[0] if row else default


def set_pref(chat_id, key, value):
    query(
        "INSERT INTO channel_prefs (chat_id, key, value) VALUES (?,?,?) "
        "ON CONFLICT(chat_id, key) DO UPDATE SET value=excluded.value",
        (chat_id, key, value),
        None,
    )


def del_prefs(chat_id):
    query("DELETE FROM channel_prefs WHERE chat_id=?", (chat_id,), None)


def channel_hint(chat_id):
    """متن کادر راهنمای زیر دمو (هر کانال جدا). '' یعنی بدون کادر."""
    v = get_pref(chat_id, "hint")
    if v is None:
        return HINT_DEFAULT
    return "" if v == "-" else v


def channel_footer(chat_id):
    """خط پایین پست (آیدی کانال یا ربات) — پیش‌فرض آیدی خود کانال."""
    return get_pref(chat_id, "footer") or channel_tag(chat_id)


REACT_DEFAULT = "🔥 اگه خوشت اومد ری‌اکشن بزن"
DECO_LINE = "♡ React ⎙ Save ➤ Share"


def deco_on(chat_id):
    return get_pref(chat_id, "deco", "1") == "1"


def react_text(chat_id):
    v = get_pref(chat_id, "react")
    if v is None:
        return REACT_DEFAULT
    return "" if v == "-" else v


def footer_line(chat_id):
    """خط پایین پست. اگه با کلمه‌ی Telegram تو یه خط جا نشه، فقط آیدی میاد (تا وسط آیدی شکسته نشه)."""
    tag = channel_footer(chat_id)
    if not tag:
        return ""
    full = f"Telegram 👉 {tag}"
    return full if len(full) <= 22 else f"👉 {tag}"


def post_caption(title, num, chat_id, user_caption=""):
    """کپشن پست دمو داخل کانال (HTML)."""
    cap = f"🎵 <b>{html.escape(title)}</b>"
    if num:
        cap += f"\n🔢 کد: <b>{html.escape(str(num))}</b>"
    if user_caption:
        cap += f"\n\n<blockquote>{html.escape(user_caption)}</blockquote>"
    if deco_on(chat_id):
        rt = react_text(chat_id)
        cap += "\n\n" + (html.escape(rt) + "\n" if rt else "") + DECO_LINE
    foot = footer_line(chat_id)
    if foot:
        cap += "\n\n" + html.escape(foot)
    return cap


async def bot_is_admin(bot, chat_id):
    try:
        m = await bot.get_chat_member(chat_id, bot.id)
        return m.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
    except Exception:
        return False


async def resolve_channel(bot, ref):
    """ref: '@username' یا آیدی عددی -> (chat_id, title, username, link)"""
    chat = await bot.get_chat(ref)
    if chat.type not in ("channel", "supergroup"):
        raise ValueError("این یه کانال یا سوپرگروه نیست.")
    if not await bot_is_admin(bot, chat.id):
        raise ValueError("ربات ادمین این کانال نیست. اول ربات رو ادمین کن، بعد دوباره امتحان کن.")
    if chat.username:
        link = f"https://t.me/{chat.username}"
    else:
        try:
            link = await bot.export_chat_invite_link(chat.id)
        except Exception:
            raise ValueError("لینک دعوت ساخته نشد. به ربات دسترسی «دعوت کاربران با لینک» بده.")
    return chat.id, chat.title, chat.username, link


async def resolve_sponsor(bot, ref):
    """کانال اسپانسر (ربات لازم نیست ادمینش باشه). -> (chat_id, title, username, link, verified)"""
    chat = await bot.get_chat(ref)
    if chat.type not in ("channel", "supergroup"):
        raise ValueError("این یه کانال یا سوپرگروه نیست.")
    verified = await bot_is_admin(bot, chat.id)
    if chat.username:
        link = f"https://t.me/{chat.username}"
    elif verified:
        try:
            link = await bot.export_chat_invite_link(chat.id)
        except Exception:
            raise ValueError("لینک دعوت کانال ساخته نشد. به ربات دسترسی «دعوت کاربران با لینک» بده.")
    else:
        raise ValueError("این کانال خصوصیه. برای ثبتش ربات باید ادمین اون کانال باشه تا لینک دعوت بسازه.")
    return chat.id, chat.title, chat.username, link, verified


async def seed_channels(bot, refs):
    """کانال‌های اولیه (فقط وقتی جدول خالیه)."""
    if scalar("SELECT COUNT(*) FROM channels") or not refs:
        backfill_song_channels()
        return
    for ref in refs:
        try:
            ref = int(ref) if re.fullmatch(r"-?\d+", ref) else ref
            add_channel(*await resolve_channel(bot, ref))
            log.info("seed channel added: %s", ref)
        except Exception as e:
            log.warning("seed channel %s failed: %s", ref, e)
    backfill_song_channels()


# ====================== عضویت اجباری (کانال + ربات) ======================
_aux = {}


async def _is_member(bot, chat_id, user_id):
    try:
        m = await bot.get_chat_member(chat_id, user_id)
        return m.status in (
            ChatMemberStatus.MEMBER,
            ChatMemberStatus.ADMINISTRATOR,
            ChatMemberStatus.OWNER,
        ) or (m.status == ChatMemberStatus.RESTRICTED and m.is_member)
    except Exception as e:
        log.warning("membership check failed for %s: %s", chat_id, e)
        return False


async def _aux_bot(token):
    b = _aux.get(token)
    if b is None:
        b = Bot(token)
        await b.initialize()
        _aux[token] = b
    return b


async def _bot_started(token, user_id):
    """کاربر اون ربات رو استارت کرده؟ (فقط با توکن خود ربات قابل چکه)"""
    try:
        b = await _aux_bot(token)
        await b.get_chat(user_id)
        return True
    except (BadRequest, Forbidden):
        return False
    except Exception as e:
        log.warning("bot-start check failed: %s", e)
        return False


async def _is_member_soft(bot, chat_id, user_id):
    """True/False، یا None اگه ربات نتونه چک کنه (مثلاً ادمین اون کانال نیست)."""
    try:
        m = await bot.get_chat_member(chat_id, user_id)
    except Exception as e:
        log.info("sponsor check unavailable for %s: %s", chat_id, e)
        return None
    return m.status in (
        ChatMemberStatus.MEMBER,
        ChatMemberStatus.ADMINISTRATOR,
        ChatMemberStatus.OWNER,
    ) or (m.status == ChatMemberStatus.RESTRICTED and m.is_member)


def _in_scope(scope, channel_id):
    return scope is None or channel_id is None or scope == channel_id


async def check_requirements(bot, user_id, channel_id=None):
    """عضویت لازم برای آهنگِ یه کانال (channel_id=None یعنی همه‌ی کانال‌ها) + اسپانسرها.
    خروجی: (missing, extras, ack_keys)
      missing: چیزهایی که تایید می‌شن و کاربر هنوز انجام نداده (مانع دریافت)
      extras:  اسپانسرهای فقط‌لینک که کاربر هنوز ندیده (یه بار نشون داده می‌شن)
      ack_keys: کلید همون extras (بعد از «عضو شدم» ثبت می‌شن)"""
    if not force_on():
        return [], [], []
    missing, extras, keys = [], [], []
    chans = [c for c in list_channels() if channel_id is None or c[0] == channel_id]
    for chat_id, title, _u, link, _m in chans:
        if not await _is_member(bot, chat_id, user_id):
            missing.append((f"📢 {short(title)}", link))
    for chat_id, title, _u, link, scope in list_sponsor_channels():
        if not _in_scope(scope, channel_id):
            continue
        r = await _is_member_soft(bot, chat_id, user_id)
        if r is False:
            missing.append((f"🎁 {short(title)}", link))
        elif r is None and not is_acked(user_id, f"c:{chat_id}"):
            extras.append((f"🎁 {short(title)} (اختیاری)", link))
            keys.append(f"c:{chat_id}")
    for uname, title, token, link, scope in list_bots_scoped():
        if not _in_scope(scope, channel_id):
            continue
        if token:
            if not await _bot_started(token, user_id):
                missing.append((f"🤖 {short(title)} (استارت بزن)", link))
        elif not is_acked(user_id, f"b:{uname}"):
            extras.append((f"🤖 {short(title)} (اختیاری)", link))
            keys.append(f"b:{uname}")
    return missing, extras, keys


def join_keyboard(code, missing, extras=()):
    rows = [[btn(label, url=link)] for label, link in list(missing) + list(extras)]
    rows.append([btn("✅ عضو شدم", f"check:{code}")])
    return InlineKeyboardMarkup(rows)


# ====================== داشبورد ======================
def get_stats():
    t = now()
    day, week = t - 86400, t - 7 * 86400
    return {
        "users": scalar("SELECT COUNT(*) FROM users"),
        "u24": scalar("SELECT COUNT(*) FROM users WHERE joined_at>=?", (day,)),
        "u7": scalar("SELECT COUNT(*) FROM users WHERE joined_at>=?", (week,)),
        "act7": scalar("SELECT COUNT(*) FROM users WHERE last_seen>=?", (week,)),
        "songs": scalar("SELECT COUNT(*) FROM songs"),
        "dl": scalar("SELECT COALESCE(SUM(downloads),0) FROM songs"),
        "d24": scalar("SELECT COUNT(*) FROM downloads WHERE ts>=?", (day,)),
        "d7": scalar("SELECT COUNT(*) FROM downloads WHERE ts>=?", (week,)),
        "channels": scalar("SELECT COUNT(*) FROM channels"),
        "bots": scalar("SELECT COUNT(*) FROM bots") + scalar("SELECT COUNT(*) FROM sponsor_channels"),
        "banned": scalar("SELECT COUNT(*) FROM banned"),
    }


def dashboard_text():
    s = get_stats()
    on = "روشن ✅" if force_on() else "خاموش ⛔️"
    return (
        "🛠 داشبورد مدیریت\n\n"
        f"👥 کاربران: {s['users']}  (۲۴ساعت: +{s['u24']} | ۷روز: +{s['u7']})\n"
        f"🟢 فعال ۷ روز اخیر: {s['act7']}\n"
        f"🎵 آهنگ‌ها: {s['songs']} — دانلود: {s['dl']} (۲۴ساعت: {s['d24']})\n"
        f"📢 کانال‌ها: {s['channels']} | 🎁 اسپانسرها: {s['bots']} | 🚫 مسدود: {s['banned']}\n"
        f"🔒 عضویت اجباری: {on}"
    )


def dashboard_text_for(uid):
    if is_owner(uid):
        return dashboard_text()
    chans = channels_for(uid)
    lines = ["🛠 پنل کانال شما\n"]
    for chat_id, title, _u, _l, _m in chans:
        n = scalar("SELECT COUNT(*) FROM songs WHERE channel_id=?", (chat_id,))
        dl = scalar("SELECT COALESCE(SUM(downloads),0) FROM songs WHERE channel_id=?", (chat_id,))
        lines.append(f"📢 {title}\n   🎵 {n} آهنگ · 📥 {dl} دانلود")
    if not chans:
        lines.append("هنوز کانالی بهت اختصاص داده نشده. به مالک ربات بگو.")
    else:
        lines.append("\nبرای آپلود آهنگ، mp3 کامل رو همین‌جا برای ربات بفرست.")
    return "\n".join(lines)


def dashboard_kb(uid):
    if not is_owner(uid):
        return InlineKeyboardMarkup(
            [
                [btn("🎵 آهنگ‌های من", "a:sg:0"), btn("📊 آمار من", "a:st")],
                [btn("🎨 قالب پست", "a:tp")],
                [btn("🔄 بروزرسانی", "a:home")],
            ]
        )
    rows = [
        [btn("📢 کانال‌ها", "a:ch"), btn("🎁 اسپانسرها", "a:bt")],
        [btn("🎵 آهنگ‌ها", "a:sg:0"), btn("📊 آمار", "a:st")],
        [btn("📣 ارسال همگانی", "a:bc"), btn("🚫 مسدودی‌ها", "a:bn")],
        [btn("⚙️ تنظیمات", "a:se"), btn("🎨 قالب پست", "a:tp")],
    ]
    if is_owner(uid):
        rows[-1].append(btn("👤 ادمین‌ها", "a:ad"))
        rows.append([btn("💾 بکاپ دیتابیس", "a:bk")])
    rows.append([btn("🔄 بروزرسانی", "a:home")])
    return InlineKeyboardMarkup(rows)


async def edit(q, text, kb=None):
    try:
        await q.edit_message_text(text, reply_markup=kb)
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            log.warning("edit failed: %s", e)
    except Exception as e:
        log.warning("edit failed: %s", e)


async def r_home(q, context):
    await edit(q, dashboard_text_for(q.from_user.id), dashboard_kb(q.from_user.id))


async def r_channels(q, context):
    rows = list_channels()
    lines = [
        "📢 کانال‌ها",
        "هر آهنگ فقط عضویت کانال خودش رو می‌خواد و دموش تو همون کانال می‌ره.",
        "⭐ = کانال پیش‌فرض\n",
    ]
    kb = []
    if not rows:
        lines.append("هنوز کانالی اضافه نشده.")
    for chat_id, title, username, _link, is_main in rows:
        ok = await bot_is_admin(context.bot, chat_id)
        uname = f" (@{username})" if username else ""
        n_songs = scalar("SELECT COUNT(*) FROM songs WHERE channel_id=?", (chat_id,))
        lines.append(
            f"{'⭐ ' if is_main else ''}{title}{uname} {'✅' if ok else '⚠️ ربات ادمین نیست'} · 🎵 {n_songs}"
        )
        kb.append(
            [
                btn(f"⭐ {short(title, 18)}", f"a:chmain:{chat_id}"),
                btn("🗑 حذف", f"a:chdel:{chat_id}"),
            ]
        )
    kb.append([btn("➕ افزودن کانال", "a:chadd")])
    kb.append([btn("🔙 برگشت", "a:home")])
    await edit(q, "\n".join(lines), InlineKeyboardMarkup(kb))


async def r_bots(q, context):
    lines = [
        "🎁 اسپانسرها (کانال و ربات)\n",
        "کاربر قبل از گرفتن آهنگ باید عضو این کانال‌ها بشه و این ربات‌ها رو استارت کنه.",
        "✅ تایید واقعی = ربات ادمین کانال بوده (یا توکن ربات ثبت شده) و اجباریه.",
        "🔗 فقط لینک = یه بار نشون داده می‌شه ولی تایید نمی‌شه.",
        "🎯 محدوده = برای آهنگ‌های کدوم کانالِ تو معتبره (با دکمه عوضش کن).\n",
    ]
    kb = []

    def scope_label(scope):
        if scope is None:
            return "همه‌ی کانال‌ها"
        ch = get_channel(scope)
        return short(ch[1], 18) if ch else "؟"

    sps = list_sponsor_channels()
    bts = list_bots_scoped()
    if not sps and not bts:
        lines.append("هنوز اسپانسری اضافه نشده.")
    for chat_id, title, username, _link, scope in sps:
        ok = await bot_is_admin(context.bot, chat_id)
        sc = scope_label(scope)
        lines.append(f"📢 {title} {'✅' if ok else '🔗'} — 🎯 {sc}")
        kb.append(
            [
                btn(f"🎯 {short(sc, 14)}", f"a:spsc:{chat_id}"),
                btn(f"🗑 {short(title, 16)}", f"a:spdel:{chat_id}"),
            ]
        )
    for username, title, token, _link, scope in bts:
        sc = scope_label(scope)
        lines.append(f"🤖 @{username} {'✅' if token else '🔗'} — 🎯 {sc}")
        kb.append(
            [
                btn(f"🎯 {short(sc, 14)}", f"a:btsc:{username}"),
                btn(f"🗑 @{short(username, 16)}", f"a:btdel:{username}"),
            ]
        )
    kb.append([btn("➕ کانال اسپانسر", "a:spadd"), btn("➕ ربات اسپانسر", "a:btadd")])
    kb.append([btn("🔙 برگشت", "a:home")])
    await edit(q, "\n".join(lines), InlineKeyboardMarkup(kb))


async def r_songs(q, context, page):
    uid = q.from_user.id
    ids = None if is_owner(uid) else admin_chat_ids(uid)
    total = count_songs(ids)
    pages = max(1, -(-total // PER_PAGE))
    page = max(0, min(page, pages - 1))
    rows = list_songs(page, ids)
    kb = [
        [btn(f"{'#' + str(n) + ' ' if n else ''}{short(t, 22)} · {d}", f"a:sd:{code}")]
        for code, t, d, n in rows
    ]
    nav = []
    if page > 0:
        nav.append(btn("⬅️ قبلی", f"a:sg:{page - 1}"))
    nav.append(btn(f"{page + 1}/{pages}", "a:sg:%d" % page))
    if page < pages - 1:
        nav.append(btn("بعدی ➡️", f"a:sg:{page + 1}"))
    kb.append(nav)
    kb.append([btn("🔙 برگشت", "a:home")])
    text = f"🎵 آهنگ‌ها ({total})\nروی هر آهنگ بزن تا لینک و مدیریتش رو ببینی." if total else "هنوز آهنگی ثبت نشده."
    await edit(q, text, InlineKeyboardMarkup(kb))


async def r_song(q, context, code):
    s = get_song_full(code)
    if not s:
        await edit(q, "این آهنگ پیدا نشد.", back_kb("a:sg:0"))
        return
    code, title, d, num, ch_id = s
    ch = get_channel(ch_id) if ch_id else None
    link = f"https://t.me/{context.bot.username}?start={code}"
    kb = InlineKeyboardMarkup(
        [
            [btn("✏️ تغییر کد", f"a:sn:{code}"), btn("✏️ تغییر اسم", f"a:sm:{code}")],
            [btn("🖼 تغییر کاور", f"a:ec:{code}")],
            [btn("📤 ارسال برای من", f"a:ss:{code}"), btn("🗑 حذف", f"a:sx:{code}")],
            [btn("🔙 برگشت", "a:sg:0")],
        ]
    )
    likes = scalar("SELECT COUNT(*) FROM votes WHERE code=? AND value=1", (code,))
    dislikes = scalar("SELECT COUNT(*) FROM votes WHERE code=? AND value=-1", (code,))
    await edit(
        q,
        f"🎵 {title}\n\n📢 کانال: {ch[1] if ch else '—'}\n🔢 کد: {num if num else 'ندارد'}\n"
        f"📥 دانلود: {d}\nبعد از دانلود: 👍 {likes}  👎 {dislikes}\n\n🔗 لینک دکمه:\n{link}",
        kb,
    )


async def r_stats(q, context):
    s = get_stats()
    top = query("SELECT title, downloads FROM songs ORDER BY downloads DESC LIMIT 5")
    lines = [
        "📊 آمار\n",
        f"👥 کاربران: {s['users']}",
        f"   جدید: ۲۴ساعت {s['u24']} | ۷روز {s['u7']}",
        f"   فعال ۷ روز اخیر: {s['act7']}\n",
        f"📥 دانلود کل: {s['dl']}",
        f"   ۲۴ساعت: {s['d24']} | ۷روز: {s['d7']}\n",
        "🏆 پردانلودترین‌ها:",
    ]
    lines += [f"{i}. {short(t, 30)} — {d}" for i, (t, d) in enumerate(top, 1)] or ["—"]
    await edit(q, "\n".join(lines), back_kb())


def tpl_preview(chat_id):
    lines = ["🎵 اسم آهنگ", "🔢 کد: 1", "", "┃ (کپشن ادمین زیر هر آهنگ)", ""]
    if deco_on(chat_id):
        rt = react_text(chat_id)
        if rt:
            lines.append(rt)
        lines += [DECO_LINE, ""]
    foot = footer_line(chat_id)
    if foot:
        lines.append(foot)
    return "\n".join(lines)


async def r_tpl(q, context, chat_id):
    ch = get_channel(chat_id)
    if not ch:
        await edit(q, "این کانال پیدا نشد.", back_kb())
        return
    kb = InlineKeyboardMarkup(
        [
            [btn("✏️ خط پایین (آیدی کانال یا ربات)", f"a:tpf:{chat_id}")],
            [btn(f"{'✅' if deco_on(chat_id) else '⬜'} ردیف Reaction / Save / Share", f"a:tpd:{chat_id}")],
            [btn("✏️ متن تشویق به ری‌اکشن", f"a:tpe:{chat_id}"), btn("🧹 بدون متن", f"a:tpt:{chat_id}")],
            [btn("🖼 کاور پیش‌فرض کانال", f"a:tcv:{chat_id}")],
            [btn("♻️ برگردوندن به پیش‌فرض", f"a:tpr:{chat_id}")],
            [btn("🔙 برگشت", "a:home")],
        ]
    )
    has_cover = "✅ ثبت شده" if get_pref(chat_id, "cover") else "ندارد"
    await edit(
        q,
        f"🎨 قالب پست — {ch[1]}\n\nپیش‌نمایش (زیر دمو و آهنگ کامل):\n\n{tpl_preview(chat_id)}\n\n"
        "• خط پایین: آیدی کانال یا رباتی که پایین پست و آهنگ می‌نویسی.\n"
        f"• کاور پیش‌فرض: {has_cover}\n  (روی همه‌ی آهنگ‌های جدید این کانال گذاشته می‌شه؛ اگه نذاری، کاور خود فایل می‌مونه.)",
        kb,
    )


async def r_tpl_list(q, context):
    chans = channels_for(q.from_user.id)
    if not chans:
        await edit(q, "هنوز کانالی بهت اختصاص داده نشده.", back_kb())
    elif len(chans) == 1:
        await r_tpl(q, context, chans[0][0])
    else:
        kb = [[btn(f"📢 {short(c[1], 26)}", f"a:tpc:{c[0]}")] for c in chans]
        kb.append([btn("🔙 برگشت", "a:home")])
        await edit(q, "قالب پست کدوم کانال رو می‌خوای عوض کنی؟", InlineKeyboardMarkup(kb))


async def r_stats_scoped(q, context):
    ids = tuple(admin_chat_ids(q.from_user.id))
    if not ids:
        await edit(q, "هنوز کانالی بهت اختصاص داده نشده.", back_kb())
        return
    ph, t = _in(ids), now()
    songs = scalar(f"SELECT COUNT(*) FROM songs WHERE channel_id IN ({ph})", ids)
    dl = scalar(f"SELECT COALESCE(SUM(downloads),0) FROM songs WHERE channel_id IN ({ph})", ids)
    j = f"FROM downloads d JOIN songs s ON s.code=d.code WHERE s.channel_id IN ({ph}) AND d.ts>=?"
    d24 = scalar(f"SELECT COUNT(*) {j}", ids + (t - 86400,))
    d7 = scalar(f"SELECT COUNT(*) {j}", ids + (t - 7 * 86400,))
    top = query(f"SELECT title, downloads FROM songs WHERE channel_id IN ({ph}) ORDER BY downloads DESC LIMIT 5", ids)
    lines = [
        "📊 آمار کانال شما\n",
        f"🎵 آهنگ‌ها: {songs}",
        f"📥 دانلود کل: {dl}  (۲۴ساعت: {d24} | ۷روز: {d7})",
        "",
        "🏆 پردانلودترین‌ها:",
    ]
    lines += [f"{i}. {short(t_, 30)} — {d}" for i, (t_, d) in enumerate(top, 1)] or ["—"]
    await edit(q, "\n".join(lines), back_kb())


async def r_bans(q, context):
    rows = query(
        "SELECT b.user_id, COALESCE(u.name,'-') FROM banned b LEFT JOIN users u ON u.user_id=b.user_id "
        "ORDER BY b.rowid LIMIT 20"
    )
    lines = [f"🚫 کاربران مسدود: {scalar('SELECT COUNT(*) FROM banned')}\n"]
    kb = []
    for uid, name in rows:
        lines.append(f"• {name} ({uid})")
        kb.append([btn(f"✅ آزاد کردن {short(name, 16)}", f"a:bnun:{uid}")])
    kb.append([btn("➕ مسدود کردن کاربر", "a:bnadd")])
    kb.append([btn("🔙 برگشت", "a:home")])
    await edit(q, "\n".join(lines), InlineKeyboardMarkup(kb))


async def r_settings(q, context):
    on = force_on()
    text = (
        "⚙️ تنظیمات\n\n"
        f"🔒 عضویت اجباری: {'روشن ✅' if on else 'خاموش ⛔️'}\n\n"
        f"👋 متن خوش‌آمد:\n{get_setting('welcome_text', DEFAULT_WELCOME)}\n\n"
        f"📢 متن درخواست عضویت:\n{get_setting('join_text', DEFAULT_JOIN)}"
    )
    kb = InlineKeyboardMarkup(
        [
            [btn("🔓 خاموش کردن عضویت اجباری" if on else "🔒 روشن کردن عضویت اجباری", "a:setog")],
            [btn("✏️ متن خوش‌آمد", "a:sew"), btn("✏️ متن عضویت", "a:sej")],
            [btn("♻️ برگردوندن متن‌ها به پیش‌فرض", "a:ser")],
            [btn("🔙 برگشت", "a:home")],
        ]
    )
    await edit(q, text, kb)


async def r_admin_channels(q, context, target):
    mine = set(assigned_channels(target))
    row = query("SELECT name FROM admins WHERE user_id=?", (target,), "one")
    kb = [
        [btn(f"{'✅' if c[0] in mine else '⬜'} {short(c[1], 26)}", f"a:adt:{target}:{c[0]}")]
        for c in list_channels()
    ]
    kb.append([btn("🔙 برگشت", "a:ad")])
    await edit(
        q,
        f"📢 کانال‌های {row[0] if row and row[0] else target}\n"
        "با زدن هر کانال، دسترسی این ادمین بهش روشن/خاموش می‌شه:",
        InlineKeyboardMarkup(kb),
    )


async def r_admins(q, context):
    lines = [
        "👤 ادمین‌ها",
        "هر ادمین فقط تو کانال‌هایی که بهش می‌دی می‌تونه آهنگ بذاره و آمارشون رو ببینه.\n",
        "👑 مالک‌ها (همه‌جا دسترسی دارن، قابل حذف نیستن):",
    ]
    lines += [f"• {uid}" for uid in sorted(OWNERS)]
    admins = list_admins()
    lines.append("\nادمین‌های اضافه:" if admins else "\nادمین اضافه‌ای نیست.")
    kb = []
    chan_titles = {c[0]: c[1] for c in list_channels()}
    for a_uid, name in admins:
        mine = [short(chan_titles[c], 16) for c in assigned_channels(a_uid) if c in chan_titles]
        lines.append(f"• {name or '-'} ({a_uid}) — 📢 {', '.join(mine) if mine else 'بدون کانال ⚠️'}")
        kb.append(
            [
                btn(f"📢 کانال‌های {short(name or str(a_uid), 12)}", f"a:adc:{a_uid}"),
                btn("🗑 حذف", f"a:addel:{a_uid}"),
            ]
        )
    kb.append([btn("➕ افزودن ادمین", "a:adadd")])
    kb.append([btn("🔙 برگشت", "a:home")])
    await edit(q, "\n".join(lines), InlineKeyboardMarkup(kb))


# ====================== هندلرها ======================
OWNER_ONLY = {"ad", "adadd", "addel", "bk"}
# کارهایی که ادمین عادی (محدود به کانال خودش) می‌تونه انجام بده
SCOPED_OK = {
    "home", "sg", "sd", "ss", "sx", "sy", "sn", "sm", "nm", "num", "uch", "st",
    "tp", "tpc", "tph", "tpx", "tpf", "tpr",
    "cv", "cx", "pb", "pn", "ec", "ecd", "tcv", "tpd", "tpe", "tpt", "dch", "cps", "nc",
}
OWNER_STATES = {"add_channel", "add_sponsor", "add_bot", "add_admin", "ban_user", "edit_welcome", "edit_join", "broadcast"}


async def admin_cmd(update, context):
    uid = update.effective_user.id
    if not is_admin(uid):
        return
    context.user_data.pop("await", None)
    await update.message.reply_text(dashboard_text_for(uid), reply_markup=dashboard_kb(uid))


async def cancel_cmd(update, context):
    if not is_admin(update.effective_user.id):
        return
    context.user_data.pop("await", None)
    context.user_data.pop("pending", None)
    context.user_data.pop("bc", None)
    context.user_data.pop("num_for", None)
    context.user_data.pop("draft", None)
    context.user_data.pop("clip_for", None)
    context.user_data.pop("tp_for", None)
    await update.message.reply_text("باشه، لغو شد. /admin")


def _ask(context, state):
    context.user_data["await"] = state


async def admin_cb(update, context):
    q = update.callback_query
    uid = q.from_user.id
    if not is_admin(uid):
        await q.answer("دسترسی نداری", show_alert=True)
        return
    parts = q.data.split(":")
    act = parts[1]
    arg = parts[2] if len(parts) > 2 else None
    arg2 = parts[3] if len(parts) > 3 else None
    if not is_owner(uid) and act not in SCOPED_OK:
        await q.answer("فقط مالک دسترسی داره", show_alert=True)
        return
    if act in ("sd", "ss", "sx", "sy", "sn", "sm", "ec", "ecd", "pn", "cps", "nc") and not can_song(uid, arg):
        await q.answer("این آهنگ برای کانال تو نیست", show_alert=True)
        return
    if act in ("tpc", "tph", "tpx", "tpf", "tpr", "tcv", "tpd", "tpe", "tpt") and not can_channel(uid, int(arg)):
        await q.answer("این کانال برای تو نیست", show_alert=True)
        return
    if act == "uch" and not can_channel(uid, int(arg)):
        await q.answer("این کانال برای تو نیست", show_alert=True)
        return
    await q.answer()
    if act not in ("bcok", "num"):
        context.user_data.pop("await", None)

    if act == "home":
        await r_home(q, context)
    # --- کانال‌ها
    elif act == "ch":
        await r_channels(q, context)
    elif act == "chadd":
        _ask(context, "add_channel")
        await edit(
            q,
            "کانال رو معرفی کن:\n• یوزرنیم (مثل @mychannel)\n• یا آیدی عددی\n"
            "• یا یه پیام از کانال فوروارد کن (برای کانال خصوصی لازمه)\n\n"
            "⚠️ ربات باید ادمین اون کانال باشه.",
            back_kb("a:ch"),
        )
    elif act == "chdel":
        del_channel(int(arg))
        await r_channels(q, context)
    elif act == "chmain":
        set_main_channel(int(arg))
        await r_channels(q, context)
    # --- ربات‌ها
    elif act == "bt":
        await r_bots(q, context)
    elif act == "btadd":
        _ask(context, "add_bot")
        await edit(
            q,
            "ربات رو معرفی کن:\n\n"
            "• اگه ربات خودته: توکنش رو بفرست. پیامت بعد از ثبت پاک می‌شه و استارت کاربر "
            "واقعاً چک می‌شه (اجباری).\n"
            "• اگه ربات دیگه‌ایه: یوزرنیم یا لینکش رو بفرست (مثل @example_bot). "
            "تلگرام اجازه‌ی چک کردن نمی‌ده، پس فقط به‌صورت اختیاری نشون داده می‌شه.",
            back_kb("a:bt"),
        )
    elif act == "spadd":
        _ask(context, "add_sponsor")
        await edit(
            q,
            "کانال اسپانسر رو معرفی کن:\n• یوزرنیم (مثل @sponsor)\n• یا آیدی عددی\n"
            "• یا یه پیام از اون کانال فوروارد کن\n\n"
            "اگه ربات رو تو اون کانال ادمین کنن، عضویت واقعاً چک می‌شه و اجباری می‌شه؛ "
            "وگرنه فقط یه بار لینکش به کاربر نشون داده می‌شه.",
            back_kb("a:bt"),
        )
    elif act == "spdel":
        del_sponsor_channel(int(arg))
        await r_bots(q, context)
    elif act == "spsc":
        cycle_sponsor_scope(int(arg))
        await r_bots(q, context)
    elif act == "btsc":
        cycle_bot_scope(arg)
        await r_bots(q, context)
    elif act == "uch":
        pend = context.user_data.get("pending")
        if not pend:
            await edit(q, "این مرحله منقضی شده. آهنگ رو دوباره بفرست.")
            return
        set_song_channel(pend[0], int(arg))
        ch = get_channel(int(arg))
        text, kb = num_prompt(context, pend[0])
        await edit(q, f"📢 کانال: {ch[1] if ch else arg}\n\n{text}", kb)
    elif act == "btdel":
        row = query("SELECT token FROM bots WHERE username=?", (arg,), "one")
        if row and row[0]:
            _aux.pop(row[0], None)
        del_bot(arg)
        await r_bots(q, context)
    # --- آهنگ‌ها
    elif act == "sg":
        await r_songs(q, context, int(arg or 0))
    elif act == "sd":
        await r_song(q, context, arg)
    elif act == "ss":
        s = get_song(arg)
        if s:
            await context.bot.send_audio(uid, s[0], caption=f"🎵 {s[1]}")
    elif act == "tp":
        await r_tpl_list(q, context)
    elif act == "tpc":
        await r_tpl(q, context, int(arg))
    elif act == "tph":
        _ask(context, "edit_hint")
        context.user_data["tp_for"] = int(arg)
        await edit(
            q,
            "متن جدید کادر راهنما رو بفرست (یه جمله‌ی کوتاه، حداکثر ۱۲۰ حرف):\nمثلاً: 🎧 REMIX BY WHATSMUSIC",
            back_kb(f"a:tpc:{arg}"),
        )
    elif act == "tpx":
        set_pref(int(arg), "hint", "-")
        await r_tpl(q, context, int(arg))
    elif act == "tpf":
        _ask(context, "edit_footer")
        context.user_data["tp_for"] = int(arg)
        await edit(
            q,
            "آیدی پایین پست رو بفرست (کانال یا ربات)، مثلاً @mychannel یا @my_bot:",
            back_kb(f"a:tpc:{arg}"),
        )
    elif act == "tpr":
        del_prefs(int(arg))
        await r_tpl(q, context, int(arg))
    elif act == "tpd":
        set_pref(int(arg), "deco", "0" if deco_on(int(arg)) else "1")
        await r_tpl(q, context, int(arg))
    elif act == "tpe":
        _ask(context, "edit_react")
        context.user_data["tp_for"] = int(arg)
        await edit(
            q,
            "متن تشویق به ری‌اکشن رو بفرست (کوتاه، حداکثر ۱۲۰ حرف):\nمثلاً: 🔥 اگه خوشت اومد ری‌اکشن بزن",
            back_kb(f"a:tpc:{arg}"),
        )
    elif act == "tpt":
        set_pref(int(arg), "react", "-")
        await r_tpl(q, context, int(arg))
    elif act == "dch":
        d = context.user_data.get("draft")
        if not d or not can_channel(uid, int(arg)):
            await edit(q, "این مرحله منقضی شده. آهنگ رو دوباره بفرست.")
            return
        d["channel"] = int(arg)
        ch = get_channel(int(arg))
        await edit(q, f"📢 کانال: {ch[1] if ch else arg}")
        context.user_data["await"] = "song_name"
        await context.bot.send_message(q.message.chat_id, NAME_PROMPT, reply_markup=name_kb(d.get("suggest")))
    elif act == "nc":
        context.user_data.pop("await", None)
        context.user_data.pop("num_for", None)
        set_song_num(arg, "")
        text, kb = caption_prompt(context, arg)
        await edit(q, text, kb)
    elif act == "cps":
        context.user_data.pop("await", None)
        context.user_data.pop("num_for", None)
        set_song_caption(arg, "")
        text, kb = demo_prompt(arg)
        await edit(q, text, kb)
    elif act == "tcv":
        _ask(context, "edit_cover_pref")
        context.user_data["tp_for"] = int(arg)
        await edit(q, "🖼 عکس کاور پیش‌فرض این کانال رو بفرست:", back_kb(f"a:tpc:{arg}"))
    elif act == "nm":
        d = context.user_data.get("draft")
        if not d or not d.get("suggest"):
            await edit(q, "این مرحله منقضی شده. آهنگ رو دوباره بفرست.")
            return
        await edit(q, f"✅ اسم: {d['suggest']}")
        await finalize_default(context, q.message.chat_id, uid, d["suggest"])
    elif act == "cx":
        for k in ("draft", "pending", "num_for", "clip_for", "bc", "tp_for"):
            context.user_data.pop(k, None)
        await r_home(q, context)
    elif act == "cv":
        d = context.user_data.get("draft")
        if not d or not d.get("name"):
            await edit(q, "این مرحله منقضی شده. آهنگ رو دوباره بفرست.")
            return
        if arg == "back":
            context.user_data["await"] = "song_name"
            await edit(
                q,
                "✏️ اسم آهنگ چی باشه؟\nمثلاً: Vahid Moradi - Yare Jangi\n(/cancel برای لغو)",
                name_kb(d.get("suggest")),
            )
            return
        cover = None
        if arg == "def":
            fid = cover_pref_id(d.get("channel") or single_channel(uid))
            if fid:
                try:
                    cover = await fetch_file_bytes(context.bot, fid)
                except Exception as e:
                    log.warning("default cover failed: %s", e)
        await edit(q, "⏳ در حال ساخت فایل…")
        await finalize_song(context, q.message.chat_id, uid, cover)
    elif act == "pb":  # برگشت از مرحله‌ی کانال/کد به کاور (آهنگ ذخیره‌شده پاک می‌شه)
        d = context.user_data.get("draft")
        if not d or d.get("code") != arg:
            await edit(q, "این مرحله منقضی شده.", back_kb())
            return
        delete_song(arg)
        d.pop("code", None)
        context.user_data.pop("pending", None)
        context.user_data.pop("num_for", None)
        await edit(q, "↩️ برگشتی. آهنگ ذخیره‌شده‌ی قبلی پاک شد.")
        context.user_data["await"] = "song_name"
        await context.bot.send_message(q.message.chat_id, NAME_PROMPT, reply_markup=name_kb(d.get("suggest")))
    elif act == "pn":  # برگشت از مرحله‌ی دمو به کد
        text, kb = num_prompt(context, arg)
        await edit(q, text, kb)
    elif act == "ec":
        _ask(context, "edit_cover")
        context.user_data["num_for"] = arg
        rows = []
        if cover_pref_id(song_channel(arg)):
            rows.append([btn("🎨 کاور پیش‌فرض کانال", f"a:ecd:{arg}")])
        rows.append([btn("🔙 برگشت", f"a:sd:{arg}")])
        await edit(q, "🖼 عکس کاور جدید رو بفرست.", InlineKeyboardMarkup(rows))
    elif act == "ecd":
        fid = cover_pref_id(song_channel(arg))
        if not fid:
            await edit(q, "برای این کانال کاور پیش‌فرض نذاشتی.", back_kb(f"a:sd:{arg}"))
            return
        await edit(q, "⏳ در حال ساخت فایل…")
        await apply_cover(context, q.message.chat_id, arg, await fetch_file_bytes(context.bot, fid))
    elif act == "sm":
        _ask(context, "edit_name")
        context.user_data["num_for"] = arg
        await edit(
            q,
            "اسم جدید آهنگ رو بفرست. («خواننده - اسم» بنویسی تو پلیر هم همین‌طوری نشون داده می‌شه)",
            back_kb(f"a:sd:{arg}"),
        )
    elif act == "sn":
        _ask(context, "edit_num")
        context.user_data["num_for"] = arg
        await edit(q, "کد جدید آهنگ رو بفرست (عدد یا متن، مثلاً 12 یا xmp01):", back_kb(f"a:sd:{arg}"))
    elif act == "num":
        code = context.user_data.get("num_for")
        if not code or not set_song_num(code, int(arg)):
            await edit(q, "این کد قابل استفاده نیست. یه عدد دیگه بفرست.")
            return
        context.user_data.pop("await", None)
        context.user_data.pop("num_for", None)
        text, kb = caption_prompt(context, code)
        await edit(q, f"✅ کد {arg} ثبت شد.\n\n{text}", kb)
    elif act == "sx":
        s = get_song_full(arg)
        title = s[1] if s else arg
        await edit(
            q,
            f"«{title}» حذف بشه؟\nلینک این آهنگ دیگه کار نمی‌کنه.",
            InlineKeyboardMarkup([[btn("✅ بله، حذف کن", f"a:sy:{arg}"), btn("❌ نه", f"a:sd:{arg}")]]),
        )
    elif act == "sy":
        delete_song(arg)
        await r_songs(q, context, 0)
    # --- آمار
    elif act == "st":
        await (r_stats if is_owner(uid) else r_stats_scoped)(q, context)
    # --- ارسال همگانی
    elif act == "bc":
        if context.application.bot_data.get("bc_running"):
            await edit(q, "یه ارسال همگانی در حال انجامه. صبر کن تموم شه.", back_kb())
            return
        _ask(context, "broadcast")
        n = scalar("SELECT COUNT(*) FROM users WHERE user_id NOT IN (SELECT user_id FROM banned)")
        await edit(
            q,
            f"📣 پیامت رو بفرست (متن، عکس، ویدیو، فایل… هرچی).\nبه {n} کاربر ارسال می‌شه و اول یه پیش‌نمایش می‌بینی.",
            back_kb(),
        )
    elif act == "bcok":
        data = context.user_data.pop("bc", None)
        if not data:
            await edit(q, "پیامی برای ارسال نیست.", back_kb())
            return
        await edit(q, "📣 در حال ارسال…")
        task = asyncio.create_task(
            run_broadcast(context.application, q.message.chat_id, q.message.message_id, *data)
        )
        tasks = context.application.bot_data.setdefault("tasks", set())
        tasks.add(task)
        task.add_done_callback(tasks.discard)
    elif act == "bcno":
        context.user_data.pop("bc", None)
        await r_home(q, context)
    # --- مسدودی
    elif act == "bn":
        await r_bans(q, context)
    elif act == "bnadd":
        _ask(context, "ban_user")
        await edit(
            q,
            "آیدی عددی یا @یوزرنیم کاربر رو بفرست (یوزرنیم فقط برای کسایی که ربات رو استارت کردن کار می‌کنه) "
            "یا یه پیام ازش فوروارد کن.",
            back_kb("a:bn"),
        )
    elif act == "bnun":
        unban(int(arg))
        await r_bans(q, context)
    # --- تنظیمات
    elif act == "se":
        await r_settings(q, context)
    elif act == "setog":
        set_setting("force_on", "0" if force_on() else "1")
        await r_settings(q, context)
    elif act == "sew":
        _ask(context, "edit_welcome")
        await edit(q, "متن جدید خوش‌آمد رو بفرست (وقتی کاربر /start می‌زنه نشون داده می‌شه).", back_kb("a:se"))
    elif act == "sej":
        _ask(context, "edit_join")
        await edit(q, "متن جدید درخواست عضویت رو بفرست (بالای دکمه‌های عضویت نشون داده می‌شه).", back_kb("a:se"))
    elif act == "ser":
        del_setting("welcome_text")
        del_setting("join_text")
        await r_settings(q, context)
    # --- ادمین‌ها (مالک)
    elif act == "ad":
        await r_admins(q, context)
    elif act == "adadd":
        _ask(context, "add_admin")
        await edit(
            q,
            "آیدی عددی ادمین جدید رو بفرست یا یه پیام ازش فوروارد کن.\n(آیدی عددی رو از @userinfobot می‌گیره)",
            back_kb("a:ad"),
        )
    elif act == "adc":
        await r_admin_channels(q, context, int(arg))
    elif act == "adt":
        toggle_admin_channel(int(arg), int(arg2))
        await r_admin_channels(q, context, int(arg))
    elif act == "addel":
        del_admin(int(arg))
        await r_admins(q, context)
    # --- بکاپ (مالک)
    elif act == "bk":
        tmp = os.path.join(tempfile.gettempdir(), f"songs-backup-{now()}.db")
        src, dst = sqlite3.connect(DB_PATH), sqlite3.connect(tmp)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        try:
            with open(tmp, "rb") as f:
                await context.bot.send_document(
                    uid,
                    f,
                    filename=f"songs-{time.strftime('%Y%m%d-%H%M')}.db",
                    caption="💾 بکاپ دیتابیس (فقط با همین ربات قابل استفاده‌ست). جای امن نگهش دار.",
                )
        finally:
            os.remove(tmp)


# ====================== ورودی‌های متنی ادمین ======================
def _forwarded(msg):
    return getattr(msg, "forward_origin", None)


async def h_add_channel(update, context):
    msg = update.message
    ref = None
    origin = _forwarded(msg)
    if origin is not None:
        ch = getattr(origin, "chat", None) or getattr(origin, "sender_chat", None)
        if ch:
            ref = ch.id
    if ref is None and msg.text:
        t = msg.text.strip()
        if "t.me/+" in t or "joinchat" in t:
            await msg.reply_text("لینک دعوت خصوصی کافی نیست. یه پیام از اون کانال به ربات فوروارد کن.")
            return
        m = re.search(r"(?:t\.me/|@)([A-Za-z0-9_]{4,})", t)
        if m:
            ref = "@" + m.group(1)
        elif re.fullmatch(r"-?\d{5,}", t):
            ref = int(t)
        elif re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,}", t):
            ref = "@" + t
    if ref is None:
        await msg.reply_text("ورودی نامعتبره. یوزرنیم، آیدی عددی یا پیام فوروارد شده بفرست. (/cancel برای لغو)")
        return
    try:
        data = await resolve_channel(context.bot, ref)
    except ValueError as e:
        await msg.reply_text(f"❌ {e}")
        return
    except Exception as e:
        await msg.reply_text(f"❌ کانال پیدا نشد: {e}")
        return
    add_channel(*data)
    context.user_data.pop("await", None)
    await msg.reply_text(f"✅ کانال «{data[1]}» اضافه شد.", reply_markup=back_kb("a:ch"))


async def h_add_sponsor(update, context):
    msg = update.message
    ref = None
    origin = _forwarded(msg)
    if origin is not None:
        ch = getattr(origin, "chat", None) or getattr(origin, "sender_chat", None)
        if ch:
            ref = ch.id
    if ref is None and msg.text:
        t = msg.text.strip()
        if "t.me/+" in t or "joinchat" in t:
            await msg.reply_text("لینک دعوت خصوصی کافی نیست. یه پیام از اون کانال فوروارد کن.")
            return
        m = re.search(r"(?:t\.me/|@)([A-Za-z0-9_]{4,})", t)
        if m:
            ref = "@" + m.group(1)
        elif re.fullmatch(r"-?\d{5,}", t):
            ref = int(t)
        elif re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,}", t):
            ref = "@" + t
    if ref is None:
        await msg.reply_text("ورودی نامعتبره. یوزرنیم، آیدی عددی یا پیام فوروارد شده بفرست. (/cancel برای لغو)")
        return
    try:
        chat_id, title, username, link, verified = await resolve_sponsor(context.bot, ref)
    except ValueError as e:
        await msg.reply_text(f"❌ {e}")
        return
    except Exception as e:
        await msg.reply_text(f"❌ کانال پیدا نشد: {e}")
        return
    add_sponsor_channel(chat_id, title, username, link)
    context.user_data.pop("await", None)
    state = (
        "✅ تایید واقعی: عضویت چک می‌شه و اجباریه."
        if verified
        else "🔗 فقط لینک: ربات ادمین اون کانال نیست، پس فقط یه بار لینکش نشون داده می‌شه. "
        "اگه ربات رو اونجا ادمین کنن اجباری می‌شه."
    )
    await msg.reply_text(f"🎁 کانال اسپانسر «{title}» اضافه شد.\n{state}", reply_markup=back_kb("a:bt"))


async def h_add_bot(update, context):
    msg = update.message
    t = (msg.text or "").strip()
    if re.fullmatch(r"\d{6,}:[A-Za-z0-9_-]{30,}", t):
        try:
            await msg.delete()  # توکن تو چت نمونه
        except Exception:
            pass
        try:
            aux = Bot(t)
            await aux.initialize()
            me = await aux.get_me()
        except Exception as e:
            await context.bot.send_message(msg.chat_id, f"❌ توکن معتبر نیست: {e}")
            return
        _aux[t] = aux
        add_bot(me.username, f"@{me.username}", t, f"https://t.me/{me.username}")
        context.user_data.pop("await", None)
        await context.bot.send_message(
            msg.chat_id,
            f"✅ @{me.username} با تایید واقعی اضافه شد. کاربر باید اون ربات رو استارت کرده باشه.",
            reply_markup=back_kb("a:bt"),
        )
        return
    m = re.fullmatch(
        r"(?:https?://)?(?:t\.me/|@)?([A-Za-z][A-Za-z0-9_]{3,}[Bb][Oo][Tt])(?:\?.*)?", t
    )
    if not m:
        await msg.reply_text("نامعتبره. توکن ربات یا یوزرنیمش (مثل @example_bot) رو بفرست. (/cancel برای لغو)")
        return
    uname = m.group(1)
    add_bot(uname, f"@{uname}", None, f"https://t.me/{uname}")
    context.user_data.pop("await", None)
    await msg.reply_text(
        f"✅ @{uname} اضافه شد (فقط لینک، اجباری نیست).", reply_markup=back_kb("a:bt")
    )


async def h_add_admin(update, context):
    msg = update.message
    if not is_owner(update.effective_user.id):
        return
    new_id, name = None, None
    origin = _forwarded(msg)
    su = getattr(origin, "sender_user", None) if origin is not None else None
    if su:
        new_id, name = su.id, su.full_name
    elif msg.text and re.fullmatch(r"\d{5,}", msg.text.strip()):
        new_id = int(msg.text.strip())
        try:
            ch = await context.bot.get_chat(new_id)
            name = ch.full_name or ch.first_name
        except Exception:
            name = None
    if new_id is None:
        await msg.reply_text(
            "آیدی عددی بفرست یا یه پیام فوروارد شده. اگه کاربر فوروارد رو مخفی کرده، آیدی عددی لازمه. (/cancel برای لغو)"
        )
        return
    add_admin(new_id, name or "-")
    context.user_data.pop("await", None)
    await msg.reply_text(
        f"✅ ادمین اضافه شد: {name or ''} ({new_id})\nحالا تعیین کن تو کدوم کانال‌ها می‌تونه آهنگ بذاره 👇",
        reply_markup=InlineKeyboardMarkup(
            [[btn("📢 تعیین کانال‌ها", f"a:adc:{new_id}")], [btn("🔙 برگشت", "a:ad")]]
        ),
    )


async def h_ban(update, context):
    msg = update.message
    uid = None
    origin = _forwarded(msg)
    su = getattr(origin, "sender_user", None) if origin is not None else None
    if su:
        uid = su.id
    elif msg.text:
        t = msg.text.strip()
        if re.fullmatch(r"\d{5,}", t):
            uid = int(t)
        else:
            row = query(
                "SELECT user_id FROM users WHERE lower(username)=?", (t.lstrip("@").lower(),), "one"
            )
            uid = row[0] if row else None
    if uid is None:
        await msg.reply_text("کاربر پیدا نشد. آیدی عددی بفرست یا پیام فوروارد کن. (/cancel برای لغو)")
        return
    if is_admin(uid):
        await msg.reply_text("نمی‌شه ادمین رو مسدود کرد.")
        return
    ban(uid)
    context.user_data.pop("await", None)
    await msg.reply_text(f"🚫 کاربر {uid} مسدود شد.", reply_markup=back_kb("a:bn"))


def num_prompt(context, code):
    """سؤال کد آهنگ (هر متنی؛ عدد یا مثلاً xmp01) + بدون کد + برگشت."""
    context.user_data["await"] = "song_num"
    context.user_data["num_for"] = code
    rows = [
        [btn("⏭ بدون کد", f"a:nc:{code}")],
        [btn("🔙 برگشت", f"a:pb:{code}")],
    ]
    return (
        "🔢 کد این آهنگ چیه؟ هر چی دوست داری بنویس (عدد یا متن، مثلاً 12 یا xmp01).\n"
        "نمی‌خوای؟ «⏭ بدون کد» رو بزن. (/cancel برای لغو)"
    ), InlineKeyboardMarkup(rows)


async def after_song_saved(context, chat_id, uid, code, title, ch_id, note=""):
    head = f"✅ آهنگ کامل ذخیره شد: {title}" + (f"\n{note}" if note else "")
    if ch_id is None:
        context.user_data["await"] = "song_chan"
        kb = InlineKeyboardMarkup(
            [[btn(f"📢 {short(c[1])}", f"a:uch:{c[0]}")] for c in channels_for(uid)]
            + [[btn("🔙 برگشت", f"a:pb:{code}")]]
        )
        await context.bot.send_message(chat_id, f"{head}\n\n📢 این آهنگ برای کدوم کانال باشه؟", reply_markup=kb)
    else:
        text, kb = num_prompt(context, code)
        await context.bot.send_message(chat_id, f"{head}\n\n{text}", reply_markup=kb)


# ---------- مراحل آپلود: (کانال) ← اسم ← کاور ← کد ← کپشن ← دمو ----------
def single_channel(uid):
    chans = channels_for(uid)
    return chans[0][0] if len(chans) == 1 else None


def cover_pref_id(ch_id):
    """file_id کاور پیش‌فرض کانال (اگه کانال مشخص نیست، کانال اصلی)."""
    ch = ch_id or (get_main_channel() or [None])[0]
    return get_pref(ch, "cover") if ch else None


async def fetch_file_bytes(bot, file_id):
    f = await bot.get_file(file_id)
    return bytes(await f.download_as_bytearray())


def image_file_id(msg):
    if msg.photo:
        return msg.photo[-1].file_id
    if msg.document and (msg.document.mime_type or "").startswith("image/"):
        return msg.document.file_id
    return None


def name_kb(suggest):
    rows = []
    if suggest:
        rows.append([btn(f"✅ همین: {short(suggest, 28)}", "a:nm:use")])
    rows.append([btn("❌ لغو", "a:cx")])
    return InlineKeyboardMarkup(rows)


async def ask_cover(context, chat_id, uid, name):
    d = context.user_data.get("draft")
    if not d:
        await context.bot.send_message(chat_id, "این مرحله منقضی شده. آهنگ رو دوباره بفرست.")
        return
    d["name"] = name
    context.user_data["await"] = "song_cover"
    rows = []
    if cover_pref_id(d.get("channel") or single_channel(uid)):
        rows.append([btn("🎨 کاور پیش‌فرض کانال", "a:cv:def")])
    rows.append([btn("⏭ همون کاور خود فایل", "a:cv:keep")])
    rows.append([btn("🔙 برگشت (اسم)", "a:cv:back"), btn("❌ لغو", "a:cx")])
    await context.bot.send_message(
        chat_id,
        f"🖼 کاور (پروفایل) آهنگ «{name}» چی باشه؟\n\n"
        "یه عکس بفرست یا از دکمه‌ها انتخاب کن.\n"
        "(کاور داخل خود فایل می‌ره، پس تو پلیر گوشی هم دیده می‌شه.)",
        reply_markup=InlineKeyboardMarkup(rows),
    )


NAME_PROMPT = (
    "✅ آهنگ کامل رسید.\n\n✏️ اسم آهنگ چی باشه؟\nمثلاً: Vahid Moradi - Yare Jangi\n"
    "(اگه «خواننده - اسم» بنویسی، تو پلیر هم همین‌طوری نشون داده می‌شه)\n(/cancel برای لغو)"
)


async def start_song_flow(context, chat_id, uid):
    """اگه ادمین چندتا کانال داره اول کانال رو می‌پرسه (تا تگ فایل از همون کانال پر بشه)، بعد اسم."""
    d = context.user_data.get("draft")
    if not d:
        return
    chans = channels_for(uid)
    if len(chans) == 1:
        d["channel"] = chans[0][0]
    if len(chans) > 1 and not d.get("channel"):
        context.user_data["await"] = "song_chan0"
        kb = InlineKeyboardMarkup(
            [[btn(f"📢 {short(c[1])}", f"a:dch:{c[0]}")] for c in chans] + [[btn("❌ لغو", "a:cx")]]
        )
        await context.bot.send_message(
            chat_id, "✅ آهنگ کامل رسید.\n\n📢 این آهنگ برای کدوم کانال باشه؟", reply_markup=kb
        )
        return
    context.user_data["await"] = "song_name"
    await context.bot.send_message(chat_id, NAME_PROMPT, reply_markup=name_kb(d.get("suggest")))


def caption_prompt(context, code):
    context.user_data["await"] = "song_caption"
    context.user_data["num_for"] = code
    kb = InlineKeyboardMarkup(
        [[btn("⏭ بدون کپشن", f"a:cps:{code}")], [btn("🔙 برگشت (کد)", f"a:pn:{code}")]]
    )
    return (
        "✍️ کپشن زیر آهنگ چی باشه؟\n"
        "یه متن قشنگ بنویس؛ تو کادر نقل‌قول زیر آهنگ تو کانال میاد.\n"
        "نمی‌خوای؟ «⏭ بدون کپشن» رو بزن. (/cancel برای لغو)"
    ), kb


def demo_prompt(code):
    return (
        "حالا دموی آهنگ رو بفرست تا با دکمه تو کانال بذارم.\n"
        "دمو نداری؟ دکمه‌ی زیر ۳۰ ثانیه از خود آهنگ می‌سازه. (/cancel برای رد کردن)"
    ), cut_kb(code)


async def h_song_caption(update, context):
    msg = update.message
    code = context.user_data.get("num_for")
    t = (msg.text or "").strip()
    if not code or not t or len(t) > 300 or not can_song(update.effective_user.id, code):
        await msg.reply_text("کپشن رو به‌صورت متن (حداکثر ۳۰۰ حرف) بفرست، یا «بدون کپشن» رو بزن. (/cancel برای لغو)")
        return
    set_song_caption(code, t)
    context.user_data.pop("await", None)
    context.user_data.pop("num_for", None)
    text, kb = demo_prompt(code)
    await msg.reply_text("✅ کپشن ثبت شد.\n\n" + text, reply_markup=kb)


async def finalize_default(context, chat_id, uid, name):
    """اسم مشخص شد: کاور رو نمی‌پرسه. کاور پیش‌فرض کانال (از «قالب پست») اگه باشه، وگرنه کاور خود فایل."""
    d = context.user_data.get("draft")
    if not d:
        await context.bot.send_message(chat_id, "این مرحله منقضی شده. آهنگ رو دوباره بفرست.")
        return
    d["name"] = name
    cover = None
    fid = cover_pref_id(d.get("channel") or single_channel(uid))
    if fid:
        try:
            cover = await fetch_file_bytes(context.bot, fid)
        except Exception as e:
            log.warning("default cover failed: %s", e)
    await context.bot.send_message(chat_id, "⏳ در حال ساخت فایل…")
    await finalize_song(context, chat_id, uid, cover)


async def finalize_song(context, chat_id, uid, cover=None):
    """اسم و کاور مشخص شد: فایل با تگ و کاور جدید دوباره آپلود می‌شه، آهنگ ذخیره می‌شه، بعدش (کانال) و کد."""
    d = context.user_data.get("draft")
    context.user_data.pop("await", None)
    if not d or not d.get("name"):
        await context.bot.send_message(chat_id, "این مرحله منقضی شده. آهنگ رو دوباره بفرست.")
        return
    name = d["name"]
    ch_id = d.get("channel") or single_channel(uid)
    new_id, note = await retag_file(
        context.bot, chat_id, d["file_id"], name, channel_footer(ch_id),
        duration=d.get("duration"), size=d.get("size"), filename_hint=d.get("file_name"),
        cover=cover,
    )
    code = add_song(new_id or d["file_id"], name, ch_id)
    d["code"] = code  # draft رو نگه می‌داریم تا «برگشت» کار کنه
    context.user_data["pending"] = (code, name)
    await after_song_saved(context, chat_id, uid, code, name, ch_id, note)


async def h_song_name(update, context):
    msg = update.message
    name = (msg.text or "").strip()
    if not name or len(name) > 120:
        await msg.reply_text("اسم آهنگ رو به‌صورت متن (حداکثر ۱۲۰ حرف) بفرست. (/cancel برای لغو)")
        return
    await finalize_default(context, msg.chat_id, update.effective_user.id, name)


async def h_song_cover(update, context):
    msg = update.message
    fid = image_file_id(msg)
    if not fid:
        await msg.reply_text("یه عکس بفرست یا از دکمه‌ها انتخاب کن. (/cancel برای لغو)")
        return
    await msg.reply_text("⏳ در حال ساخت فایل…")
    try:
        img = await fetch_file_bytes(context.bot, fid)
    except Exception as e:
        await msg.reply_text(f"❌ عکس دانلود نشد: {e}")
        return
    await finalize_song(context, msg.chat_id, update.effective_user.id, img)


async def apply_cover(context, chat_id, code, img):
    song = get_song(code)
    if not song:
        await context.bot.send_message(chat_id, "این آهنگ پیدا نشد.")
        return
    new_id, note = await retag_file(
        context.bot, chat_id, song[0], song[1], channel_footer(song_channel(code)), cover=img
    )
    if new_id:
        update_song_file(code, new_id, song[1])
        text = "✅ کاور آهنگ عوض شد.\n(پست‌های قبلی کانال عوض نمی‌شن.)"
    else:
        text = note
    await context.bot.send_message(chat_id, text, reply_markup=back_kb(f"a:sd:{code}"))


async def h_edit_cover(update, context):
    msg = update.message
    code = context.user_data.get("num_for")
    fid = image_file_id(msg)
    if not code or not fid or not can_song(update.effective_user.id, code):
        await msg.reply_text("یه عکس بفرست. (/cancel برای لغو)")
        return
    context.user_data.pop("await", None)
    context.user_data.pop("num_for", None)
    await msg.reply_text("⏳ در حال ساخت فایل…")
    try:
        img = await fetch_file_bytes(context.bot, fid)
    except Exception as e:
        await msg.reply_text(f"❌ عکس دانلود نشد: {e}")
        return
    await apply_cover(context, msg.chat_id, code, img)


async def h_cover_pref(update, context):
    msg = update.message
    chat_id = context.user_data.get("tp_for")
    fid = image_file_id(msg)
    if not chat_id or not fid or not can_channel(update.effective_user.id, chat_id):
        await msg.reply_text("یه عکس بفرست. (/cancel برای لغو)")
        return
    set_pref(chat_id, "cover", fid)
    context.user_data.pop("await", None)
    context.user_data.pop("tp_for", None)
    await msg.reply_text("✅ کاور پیش‌فرض کانال ذخیره شد.", reply_markup=back_kb(f"a:tpc:{chat_id}"))


async def h_pref(update, context, key):
    msg = update.message
    chat_id = context.user_data.get("tp_for")
    t = (msg.text or "").strip()
    if not chat_id or not t or not can_channel(update.effective_user.id, chat_id):
        await msg.reply_text("متن معتبر بفرست. (/cancel برای لغو)")
        return
    if key == "footer":
        m = re.search(r"(?:t\.me/|@)([A-Za-z0-9_]{4,})", t)
        if m:
            t = "@" + m.group(1)
        elif re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,}", t):
            t = "@" + t
    if len(t) > (64 if key == "footer" else 120):
        await msg.reply_text("خیلی بلنده، کوتاه‌ترش کن.")
        return
    set_pref(chat_id, key, t)
    context.user_data.pop("await", None)
    context.user_data.pop("tp_for", None)
    await msg.reply_text("✅ ذخیره شد.", reply_markup=back_kb(f"a:tpc:{chat_id}"))


async def h_edit_name(update, context):
    msg = update.message
    code = context.user_data.get("num_for")
    name = (msg.text or "").strip()
    song = get_song(code) if code else None
    if not song or not name or len(name) > 120:
        await msg.reply_text("اسم جدید رو به‌صورت متن (حداکثر ۱۲۰ حرف) بفرست. (/cancel برای لغو)")
        return
    context.user_data.pop("await", None)
    context.user_data.pop("num_for", None)
    new_id, note = await retag_file(
        context.bot, msg.chat_id, song[0], name, channel_footer(song_channel(code))
    )
    update_song_file(code, new_id or song[0], name)
    await msg.reply_text(
        f"✅ اسم آهنگ شد: {name}\n{note}\n(پست‌هایی که قبلاً تو کانال رفتن عوض نمی‌شن.)",
        reply_markup=back_kb(f"a:sd:{code}"),
    )


async def h_song_num(update, context, editing):
    msg = update.message
    code = context.user_data.get("num_for")
    t = (msg.text or "").strip()
    if not code or not t or len(t) > 30:
        await msg.reply_text("یه کد (حداکثر ۳۰ حرف) بفرست؛ عدد یا متن، مثلاً 12 یا xmp01. (/cancel برای لغو)")
        return
    set_song_num(code, t)
    context.user_data.pop("await", None)
    context.user_data.pop("num_for", None)
    if editing:
        await msg.reply_text(f"✅ کد آهنگ شد {t}", reply_markup=back_kb(f"a:sd:{code}"))
    else:
        text, kb = caption_prompt(context, code)
        await msg.reply_text(f"✅ کد {t} ثبت شد.\n\n{text}", reply_markup=kb)


async def h_text_setting(update, context, key, state):
    msg = update.message
    if not msg.text:
        await msg.reply_text("فقط متن بفرست. (/cancel برای لغو)")
        return
    set_setting(key, msg.text)
    context.user_data.pop("await", None)
    await msg.reply_text("✅ ذخیره شد.", reply_markup=back_kb("a:se"))


async def h_broadcast(update, context):
    msg = update.message
    context.user_data["bc"] = (msg.chat_id, msg.message_id)
    context.user_data.pop("await", None)
    n = scalar("SELECT COUNT(*) FROM users WHERE user_id NOT IN (SELECT user_id FROM banned)")
    try:
        await context.bot.copy_message(msg.chat_id, msg.chat_id, msg.message_id)  # پیش‌نمایش
    except Exception as e:
        await msg.reply_text(f"❌ این پیام قابل ارسال نیست: {e}")
        context.user_data.pop("bc", None)
        return
    await msg.reply_text(
        f"👆 پیش‌نمایش. برای {n} کاربر ارسال بشه؟",
        reply_markup=InlineKeyboardMarkup(
            [[btn(f"✅ ارسال برای {n} نفر", "a:bcok"), btn("❌ لغو", "a:bcno")]]
        ),
    )


async def run_broadcast(app, admin_chat, status_msg_id, from_chat, mid):
    app.bot_data["bc_running"] = True
    users = [r[0] for r in query("SELECT user_id FROM users WHERE user_id NOT IN (SELECT user_id FROM banned)")]
    ok = fail = 0

    async def one(uid):
        await app.bot.copy_message(uid, from_chat, mid)

    try:
        for i, uid in enumerate(users, 1):
            try:
                await one(uid)
                ok += 1
            except RetryAfter as e:
                ra = e.retry_after
                await asyncio.sleep((ra.total_seconds() if hasattr(ra, "total_seconds") else ra) + 1)
                try:
                    await one(uid)
                    ok += 1
                except Exception:
                    fail += 1
            except Exception:
                fail += 1
            if i % 30 == 0:
                try:
                    await app.bot.edit_message_text(
                        f"📣 در حال ارسال… {i}/{len(users)}", admin_chat, status_msg_id
                    )
                except Exception:
                    pass
            await asyncio.sleep(0.05)
    finally:
        app.bot_data["bc_running"] = False
    try:
        await app.bot.edit_message_text(
            f"✅ ارسال همگانی تموم شد.\nموفق: {ok}\nناموفق (ربات رو بلاک کردن و…): {fail}",
            admin_chat,
            status_msg_id,
            reply_markup=back_kb(),
        )
    except Exception:
        pass


async def handle_input(update, context):
    """اگه ادمین منتظر ورودی بود مصرفش می‌کنه و True برمی‌گردونه."""
    if not is_admin(update.effective_user.id):
        return False
    w = context.user_data.get("await")
    if not w:
        return False
    if w in OWNER_STATES and not is_owner(update.effective_user.id):
        context.user_data.pop("await", None)
        return False
    if w == "add_channel":
        await h_add_channel(update, context)
    elif w == "add_sponsor":
        await h_add_sponsor(update, context)
    elif w == "add_bot":
        await h_add_bot(update, context)
    elif w == "add_admin":
        await h_add_admin(update, context)
    elif w == "ban_user":
        await h_ban(update, context)
    elif w == "edit_welcome":
        await h_text_setting(update, context, "welcome_text", w)
    elif w == "edit_join":
        await h_text_setting(update, context, "join_text", w)
    elif w == "broadcast":
        await h_broadcast(update, context)
    elif w == "edit_hint":
        await h_pref(update, context, "hint")
    elif w == "edit_footer":
        await h_pref(update, context, "footer")
    elif w == "edit_react":
        await h_pref(update, context, "react")
    elif w == "song_caption":
        await h_song_caption(update, context)
    elif w == "song_chan0":
        await update.message.reply_text("کانال رو با دکمه‌ها انتخاب کن. (/cancel برای لغو)")
    elif w == "song_name":
        await h_song_name(update, context)
    elif w == "song_cover":
        await h_song_cover(update, context)
    elif w == "edit_cover":
        await h_edit_cover(update, context)
    elif w == "edit_cover_pref":
        await h_cover_pref(update, context)
    elif w == "edit_name":
        await h_edit_name(update, context)
    elif w == "song_chan":
        await update.message.reply_text("کانال رو با دکمه‌های بالا انتخاب کن. (/cancel برای لغو)")
    elif w == "song_num":
        await h_song_num(update, context, editing=False)
    elif w == "edit_num":
        await h_song_num(update, context, editing=True)
    else:
        context.user_data.pop("await", None)
        return False
    return True


def register(app):
    app.add_handler(CommandHandler(["admin", "panel"], admin_cmd))
    app.add_handler(CommandHandler(["cancel", "skip"], cancel_cmd))
    app.add_handler(CallbackQueryHandler(admin_cb, pattern=r"^a:"))
