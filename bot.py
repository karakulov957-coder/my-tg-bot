import os
import random
import time
import threading
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    filters,
    ContextTypes,
)

TOKEN = os.environ["TOKEN"]

THRESHOLD_HOURS = 4
PING_COOLDOWN_HOURS = 12
CHECK_INTERVAL = 1800
QUIET_START_HOUR = 0
QUIET_END_HOUR = 10
PICK_MIN = 3
PICK_MAX = 5

MSK = timezone(timedelta(hours=3))

QUESTIONS = [
    "Как настроение сегодня? 🙂",
    "Что слушаешь прямо сейчас? 🎧",
    "Чем занимаешься? Расскажи в двух словах",
    "Как прошёл день?",
    "Что тебя порадовало за последнее время?",
    "Есть планы на вечер?",
    "Что последнее тебя рассмешило?",
    "Какой у тебя сейчас рабочий/учебный вайб?",
    "Что нового? Давно тебя не было видно 👀",
    "Кофе или чай? И почему?",
]

users: dict[tuple[int, int], dict] = {}
chat_users: dict[int, set[int]] = {}
_last_question: str | None = None


def in_quiet_hours() -> bool:
    now_msk = datetime.now(MSK)
    return QUIET_START_HOUR <= now_msk.hour < QUIET_END_HOUR


def pick_question() -> str:
    global _last_question
    if len(QUESTIONS) == 1:
        return QUESTIONS[0]
    q = random.choice(QUESTIONS)
    while q == _last_question:
        q = random.choice(QUESTIONS)
    _last_question = q
    return q


def pick_targets(dead: list) -> list:
    if len(dead) <= PICK_MAX:
        return dead
    k = random.randint(PICK_MIN, PICK_MAX)
    return random.sample(dead, k)


def escape_html(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def mention(uid: int, info: dict) -> str:
    if info.get("username"):
        return f"@{info['username']}"
    return f'<a href="tg://user?id={uid}">{escape_html(info["name"])}</a>'


def ensure_job(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> None:
    if context.job_queue.get_jobs_by_name(f"inactive_{chat_id}"):
        return
    context.job_queue.run_repeating(
        check_inactive,
        interval=CHECK_INTERVAL,
        first=60,
        data=chat_id,
        name=f"inactive_{chat_id}",
    )


def record_user(chat_id: int, user) -> None:
    key = (chat_id, user.id)
    existing = users.get(key, {})
    users[key] = {
        "last": time.time(),
        "last_pinged": existing.get("last_pinged", 0),
        "name": user.full_name,
        "username": user.username,
    }
    chat_users.setdefault(chat_id, set()).add(user.id)


async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    chat = update.effective_chat
    if not u or u.is_bot or not chat:
        return
    if chat.type not in ("group", "supergroup"):
        return
    record_user(chat.id, u)
    ensure_job(context, chat.id)


async def on_new_members(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if not chat or chat.type not in ("group", "supergroup"):
        return
    for member in update.message.new_chat_members:
        if member.is_bot:
            continue
        record_user(chat.id, member)
    ensure_job(context, chat.id)


async def on_left_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if not chat or chat.type not in ("group", "supergroup"):
        return
    member = update.message.left_chat_member
    if not member:
        return
    chat_users.get(chat.id, set()).discard(member.id)
    users.pop((chat.id, member.id), None)


async def on_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    print("ON_START RECEIVED", flush=True)
    chat = update.effective_chat
    if not chat:
        return
    if chat.type in ("group", "supergroup"):
        ensure_job(context, chat.id)
        await update.message.reply_text("Бот запущен в этом чате.")


async def check_inactive(context: ContextTypes.DEFAULT_TYPE):
    if in_quiet_hours():
        return

    chat_id = context.job.data
    uids = chat_users.get(chat_id)
    if not uids:
        return

    now = time.time()
    dead = []
    for uid in uids:
        info = users.get((chat_id, uid))
        if not info:
            continue
        if now - info["last"] <= THRESHOLD_HOURS * 3600:
            continue
        if now - info.get("last_pinged", 0) < PING_COOLDOWN_HOURS * 3600:
            continue
        dead.append((uid, info))

    if not dead:
        return

    targets = pick_targets(dead)
    question = pick_question()

    text = (
        f"{escape_html(question)}\n\n"
        + " ".join(mention(uid, info) for uid, info in targets)
    )
    try:
        await context.bot.send_message(
            chat_id=chat_id,
            text=text,
            parse_mode="HTML",
        )
        for _, info in targets:
            info["last_pinged"] = now
    except Exception as e:
        print(f"send_message failed for chat {chat_id}: {e}")


def _run_http():
    class _H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
        def log_message(self, *a):
            pass
    HTTPServer(("0.0.0.0", 8080), _H).serve_forever()


def main():
    print("BOT STARTING OK", flush=True)
    threading.Thread(target=_run_http, daemon=True).start()
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", on_start))
    app.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, on_new_members))
    app.add_handler(MessageHandler(filters.StatusUpdate.LEFT_CHAT_MEMBER, on_left_member))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_message))
    app.run_polling()


if __name__ == "__main__":
    main()
