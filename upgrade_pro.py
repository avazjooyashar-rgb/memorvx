"""ارتقا به نسخه‌ی حرفه‌ای (داشبورد /admin).
توکن، آیدی ادمین‌ها و کانال‌ها از mp3_bot.py فعلی (یا فایل .env اگه قبلاً ساخته شده)
برداشته می‌شه و mp3_bot_pro.py جای mp3_bot.py قرار می‌گیره. دیتابیس آهنگ‌ها دست نمی‌خوره."""
import os
import re
import sys
from pathlib import Path

base = Path(__file__).resolve().parent
old = base / "mp3_bot.py"
new = base / "mp3_bot_pro.py"
panel = base / "admin_panel.py"
env = base / ".env"

if not new.exists() or not panel.exists():
    sys.exit("فایل‌های mp3_bot_pro.py و admin_panel.py باید کنار این اسکریپت باشن. git pull رو زدی؟")

src = old.read_text(encoding="utf-8")
if "import admin_panel" in src:
    sys.exit("mp3_bot.py از قبل نسخه‌ی حرفه‌ایه، کاری نکردم.")

if env.exists():
    print(".env از قبل هست؛ همون استفاده می‌شه.")
else:
    tok = re.search(r'^BOT_TOKEN\s*=\s*"([^"]+)"', src, re.M)
    adm = re.search(r"^ADMIN_IDS\s*=\s*\{([^}]*)\}", src, re.M)
    if not tok or tok.group(1).startswith("PUT_YOUR"):
        sys.exit("توکن تو mp3_bot.py فعلی پیدا نشد و .env هم نیست.")
    admin_ids = ",".join(x.strip() for x in (adm.group(1) if adm else "").split(",") if x.strip())
    block = re.search(r"CHANNELS\s*=\s*\[(.*?)\n\]", src, re.S)
    seeds = []
    if block:
        for line in block.group(1).splitlines():
            if line.strip().startswith("#"):
                continue
            m = re.search(r'\(\s*(?:"(@[A-Za-z0-9_]+)"|(-?\d{6,}))\s*,', line)
            if m:
                seeds.append(m.group(1) or m.group(2))
    env.write_text(
        f"BOT_TOKEN={tok.group(1)}\nADMIN_IDS={admin_ids}\nSEED_CHANNELS={','.join(seeds)}\n",
        encoding="utf-8",
    )
    os.chmod(env, 0o600)
    print(".env ساخته شد.")

# نسخه‌ی قبلی بدون توکن نگه داشته می‌شه
backup = base / "mp3_bot.old.py"
backup.write_text(re.sub(r'(BOT_TOKEN\s*=\s*")[^"]+(")', r"\1REDACTED\2", src), encoding="utf-8")

old.write_text(new.read_text(encoding="utf-8"), encoding="utf-8")

gi = base / ".gitignore"
have = gi.read_text(encoding="utf-8").splitlines() if gi.exists() else []
add = [x for x in (".env", "songs.db", "mp3_bot.old.py", "venv/", "__pycache__/") if x not in have]
if add:
    gi.write_text("\n".join(have + add) + "\n", encoding="utf-8")

print("✅ تموم شد. حالا: systemctl restart mp3bot  و بعد تو ربات /admin")
