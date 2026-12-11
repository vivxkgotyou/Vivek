import asyncio
import json
import os
import random
import subprocess
import sys
import threading
import time
import logging
import requests
from flask import Flask
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

# ---------------------------
# AUTO-INSTALL DEPENDENCIES
# ---------------------------
def install_requirements():
    required_packages = {
        "flask": "flask",
        "telegram": "python-telegram-bot",
        "requests": "requests",
    }
    for module_name, package_name in required_packages.items():
        try:
            __import__(module_name)
        except ImportError:
            print(f"📦 Installing missing package: {package_name}...")
            subprocess.check_call([sys.executable, "-m", "pip", "install", package_name])


install_requirements()

# ---------------------------
# CONFIG & ENVIRONMENT SETUP
# ---------------------------
OWNER_ID = 6133172474

DATA_DIR = os.getenv("DATA_DIR", ".")
os.makedirs(DATA_DIR, exist_ok=True)

TOKENS_FILE = os.path.join(DATA_DIR, "tokens.txt")
HOSTED_TOKENS_FILE = os.path.join(DATA_DIR, "hosted_tokens.json")
SUDO_FILE = os.path.join(DATA_DIR, "sudo.json")

TOKEN_BACKUP_URL = os.getenv("TOKEN_BACKUP_URL", "").strip()
TOKEN_BACKUP_TOKEN = os.getenv("TOKEN_BACKUP_TOKEN", "").strip()

DEFAULT_MAIN_BOT_TOKEN = "8706174646:AAFHxqn6uMrDHDmHJcyVDGWulsl732_6ZkU"

MAIN_BOT_TOKEN = (
    os.environ.get("MAIN_BOT_TOKEN")
    or os.environ.get("BOT_TOKEN")
    or DEFAULT_MAIN_BOT_TOKEN
).strip()

logging.basicConfig(level=logging.WARNING)
log = logging.getLogger("VIVEK-SAMRAJYA")

# ---------------------------
# PERSISTENCE & STATE
# ---------------------------
state_lock = threading.Lock()
awaiting_token_input = False

if os.path.exists(SUDO_FILE):
    try:
        with open(SUDO_FILE, "r", encoding="utf-8") as f:
            _loaded = json.load(f)
            SUDO_USERS = set(int(x) for x in _loaded)
    except Exception:
        SUDO_USERS = {OWNER_ID}
else:
    SUDO_USERS = {OWNER_ID}

SUDO_USERS.add(OWNER_ID)


def save_sudo():
    with state_lock:
        tmp = SUDO_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(list(SUDO_USERS), f, indent=2)
        os.replace(tmp, SUDO_FILE)


save_sudo()


def _backup_headers():
    headers = {"Content-Type": "application/json"}
    if TOKEN_BACKUP_TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN_BACKUP_TOKEN}"
    return headers


def sync_tokens_remote(hosted_list):
    if not TOKEN_BACKUP_URL:
        return
    try:
        requests.post(
            TOKEN_BACKUP_URL,
            json={"hosted_tokens": hosted_list, "sudo_users": list(SUDO_USERS)},
            headers=_backup_headers(),
            timeout=10,
        )
    except Exception:
        pass


def restore_tokens_remote():
    if not TOKEN_BACKUP_URL:
        return None
    try:
        resp = requests.get(TOKEN_BACKUP_URL, headers=_backup_headers(), timeout=10)
        if resp.status_code == 200 and resp.text.strip():
            data = resp.json()
            if isinstance(data.get("hosted_tokens"), list):
                return [str(t).strip() for t in data["hosted_tokens"] if str(t).strip()]
    except Exception:
        pass
    return None


def load_hosted_tokens():
    tokens = []
    if os.path.exists(HOSTED_TOKENS_FILE):
        try:
            with open(HOSTED_TOKENS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    tokens = [str(t).strip() for t in data if str(t).strip()]
        except Exception:
            tokens = []

    if not tokens and os.path.exists(TOKENS_FILE):
        try:
            with open(TOKENS_FILE, "r", encoding="utf-8") as f:
                tokens = [line.strip() for line in f if line.strip() and line.strip() != MAIN_BOT_TOKEN]
        except Exception:
            pass

    if not tokens:
        remote = restore_tokens_remote()
        if remote:
            tokens = remote
            save_hosted_tokens(tokens, sync_remote=False)

    seen = set()
    clean = []
    for t in tokens:
        if t and t != MAIN_BOT_TOKEN and t not in seen:
            seen.add(t)
            clean.append(t)
    return clean


def save_hosted_tokens(tokens, sync_remote=True):
    with state_lock:
        tmp = HOSTED_TOKENS_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(tokens, f, indent=2)
        os.replace(tmp, HOSTED_TOKENS_FILE)
    if sync_remote:
        sync_tokens_remote(tokens)


hosted_tokens = load_hosted_tokens()

group_tasks = {}         # chat_id -> {key: asyncio.Task}
swipe_tasks = {}         # message_id -> asyncio.Task
autoreply_targets = {}   # user_id -> text
spam_tasks = {}          # chat_id -> asyncio.Task
poll_tasks = {}          # chat_id -> asyncio.Task
slay_mode = {}           # chat_id -> prefix
pfp_loop_tasks = {}      # chat_id -> {key: asyncio.Task}
saved_pfp_bytes = []

apps = []
bots = []
delay = 0.05
bot_loop = None

sequential_lock = None
worker_turn_index = 0


def get_sequential_lock():
    global sequential_lock
    if sequential_lock is None:
        sequential_lock = asyncio.Lock()
    return sequential_lock


def next_worker_bot():
    global worker_turn_index
    if not bots:
        return None
    bot = bots[worker_turn_index % len(bots)]
    worker_turn_index += 1
    return bot


def mask_token(token: str) -> str:
    if len(token) <= 10:
        return "***"
    return f"{token[:6]}...{token[-4:]}"


# ---------------------------
# FLASK WEB APP (DASHBOARD)
# ---------------------------
app_flask = Flask(__name__)


@app_flask.route("/")
@app_flask.route("/health")
def index():
    return """
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>VIVEK SAMRAJYA - Ultimate Control Center</title>
        <style>
            * { margin: 0; padding: 0; box-sizing: border-box; }
            body {
                background-color: #070707;
                color: #ffffff;
                font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif;
                height: 100vh;
                display: flex;
                justify-content: center;
                align-items: center;
                overflow: hidden;
            }
            .container {
                text-align: center;
                background: rgba(15, 15, 15, 0.9);
                border: 2px solid #ff2222;
                padding: 50px 70px;
                border-radius: 24px;
                box-shadow: 0 0 40px rgba(255, 34, 34, 0.5);
            }
            h1 {
                font-family: 'Georgia', serif;
                font-size: 3rem;
                font-weight: 900;
                font-style: italic;
                color: #ff3333;
                text-shadow: 0 0 20px rgba(255, 0, 0, 0.9);
                letter-spacing: 3px;
                margin-bottom: 20px;
            }
            .subtitle {
                font-size: 1.1rem;
                color: #aaaaaa;
                letter-spacing: 2px;
                margin-bottom: 30px;
                text-transform: uppercase;
            }
            .chakra-loader {
                width: 90px;
                height: 90px;
                border: 6px dashed #ff2222;
                border-top: 6px solid transparent;
                border-radius: 50%;
                margin: 0 auto 25px auto;
                animation: spin 1s linear infinite;
                box-shadow: 0 0 25px rgba(255, 0, 0, 0.7);
            }
            @keyframes spin {
                0% { transform: rotate(0deg); }
                100% { transform: rotate(360deg); }
            }
            .status {
                font-size: 1.15rem;
                color: #00ff66;
                font-weight: bold;
                letter-spacing: 1.5px;
                background: rgba(0, 255, 102, 0.12);
                padding: 10px 20px;
                border-radius: 10px;
                display: inline-block;
                border: 1px solid rgba(0, 255, 102, 0.4);
                box-shadow: 0 0 15px rgba(0, 255, 102, 0.2);
            }
        </style>
    </head>
    <body>
        <div class="container">
            <div class="chakra-loader"></div>
            <h1><i>VIVEK SAMRAJYA</i></h1>
            <div class="subtitle">⚡ Sequential Multi-Bot Architecture ⚡</div>
            <div class="status">🚀 Status: Operational</div>
        </div>
    </body>
    </html>
    """


def run_flask():
    port = int(os.environ.get("PORT", 8080))
    app_flask.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)


# ---------------------------
# WEBSITE WAKEUP / SELF-PING
# ---------------------------
def self_ping():
    port = int(os.environ.get("PORT", 8080))
    app_url = (os.environ.get("RENDER_EXTERNAL_URL") or f"http://127.0.0.1:{port}").rstrip("/")
    target = f"{app_url}/health"
    while True:
        time.sleep(240)
        try:
            requests.get(target, timeout=10)
        except Exception:
            pass


# ---------------------------
# DECORATORS
# ---------------------------
def only_owner(func):
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not update.effective_user:
            return
        if update.effective_user.id != OWNER_ID:
            if update.message:
                await update.message.reply_text("❌ Access Denied: Only Owner can use this bot.")
            return
        return await func(update, context)

    return wrapper


def only_sudo(func):
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not update.effective_user:
            return
        uid = update.effective_user.id
        if uid not in SUDO_USERS and uid != OWNER_ID:
            if update.message:
                await update.message.reply_text("❌ Access Denied: You are not authorized.")
            return
        return await func(update, context)

    return wrapper


# ---------------------------
# SEQUENTIAL BACKGROUND WORKERS
# ---------------------------
NCEMO_EMOJIS = [
    "😋", "😝", "😜", "🤪", "😑", "🤫", "🤭", "🥱", "🤗", "😡",
    "😠", "😤", "😎", "🥸", "😹", "💫", "⭐", "✨", "🔥", "⚡",
]


async def bot_loop(chat_id, base, mode):
    lock = get_sequential_lock()
    i = 0
    while True:
        try:
            bot = next_worker_bot()
            if bot:
                text = f"{base} {NCEMO_EMOJIS[i % len(NCEMO_EMOJIS)]}"
                async with lock:
                    await bot.set_chat_title(chat_id, text)
                i += 1
            await asyncio.sleep(max(0.2, delay))
        except Exception:
            await asyncio.sleep(0.5)


async def pfp_loop_task(chat_id):
    lock = get_sequential_lock()
    while True:
        try:
            bot = next_worker_bot()
            if bot and saved_pfp_bytes:
                photo_bytes = random.choice(saved_pfp_bytes)
                async with lock:
                    await bot.set_chat_photo(chat_id=chat_id, photo=bytes(photo_bytes))
            await asyncio.sleep(max(5.0, delay * 20))
        except Exception:
            await asyncio.sleep(1)


async def swipe_worker(chat_id, message_id, text):
    lock = get_sequential_lock()
    while True:
        try:
            bot = next_worker_bot()
            if bot:
                async with lock:
                    await bot.send_message(
                        chat_id=chat_id,
                        text=text,
                        reply_to_message_id=message_id,
                    )
            await asyncio.sleep(max(0.05, delay))
        except Exception:
            await asyncio.sleep(0.2)


async def spam_worker(chat_id, text):
    lock = get_sequential_lock()
    while True:
        try:
            bot = next_worker_bot()
            if bot:
                async with lock:
                    await bot.send_message(chat_id=chat_id, text=text)
            await asyncio.sleep(max(0.05, delay))
        except Exception:
            await asyncio.sleep(0.2)


async def poll_worker(chat_id, question_text):
    lock = get_sequential_lock()
    emoji_sets = [
        ["🔥", "⚡", "🗿", "🚀"],
        ["💥", "👑", "🎯", "💎"],
        ["⭐", "💀", "🌪️", "🔥"],
    ]
    while True:
        try:
            bot = next_worker_bot()
            if bot:
                options = [f"{question_text} {e}" for e in random.choice(emoji_sets)]
                async with lock:
                    await bot.send_poll(
                        chat_id=chat_id,
                        question=question_text,
                        options=options,
                        is_anonymous=False,
                    )
            await asyncio.sleep(max(0.5, delay * 5))
        except Exception:
            await asyncio.sleep(1)


# ---------------------------
# DYNAMIC TOKEN HOSTING ENGINE
# ---------------------------
async def start_single_hosted_bot(token: str):
    for existing_app in apps:
        if existing_app.bot.token == token:
            return existing_app.bot

    app_inst = (
        Application.builder()
        .token(token)
        .read_timeout(7)
        .write_timeout(7)
        .connect_timeout(7)
        .pool_timeout(7)
        .build()
    )
    register_handlers(app_inst)
    await app_inst.initialize()
    await app_inst.start()
    await app_inst.updater.start_polling(drop_pending_updates=True, allowed_updates=Update.ALL_TYPES)
    apps.append(app_inst)
    bots.append(app_inst.bot)
    return app_inst.bot


async def stop_hosted_bot_at_index(idx: int):
    if idx < 0 or idx >= len(hosted_tokens):
        return False, "Invalid token index."
    token = hosted_tokens.pop(idx)
    save_hosted_tokens(hosted_tokens)

    for i, app_inst in enumerate(list(apps)):
        if app_inst.bot.token == token:
            try:
                if app_inst.updater.running:
                    await app_inst.updater.stop()
                await app_inst.stop()
                await app_inst.shutdown()
            except Exception:
                pass
            apps.pop(i)
            break

    for i, b in enumerate(list(bots)):
        if b.token == token:
            bots.pop(i)
            break

    return True, f"Removed & stopped token `{mask_token(token)}`."


async def process_new_token(update: Update, token: str):
    token = token.strip()
    if ":" not in token or len(token) < 25:
        await update.message.reply_text("❌ Invalid bot token format. Please send a valid BotFather token.")
        return

    if token == MAIN_BOT_TOKEN or token in hosted_tokens:
        await update.message.reply_text("⚠️ This token is already active/hosted.")
        return

    status_msg = await update.message.reply_text("⏳ Hosting new bot token...")
    try:
        bot_obj = await start_single_hosted_bot(token)
        hosted_tokens.append(token)
        save_hosted_tokens(hosted_tokens)
        me = await bot_obj.get_me()
        await status_msg.edit_text(
            f"✅ **Hosted Successfully!**\n"
            f"• Bot: @{me.username or me.first_name}\n"
            f"• Token: `{mask_token(token)}`\n"
            f"• Total Active Bots: `{len(bots)}` (Sequential mode enabled)",
            parse_mode="Markdown",
        )
    except Exception as e:
        await status_msg.edit_text(f"❌ Failed to host token: `{e}`", parse_mode="Markdown")


# ---------------------------
# COMMAND HANDLERS
# ---------------------------
@only_owner
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global awaiting_token_input
    awaiting_token_input = True
    await update.message.reply_text(
        "👑 **Welcome Owner Vivek!**\n\n"
        "Please send the **Bot Token** you want to host now.\n"
        "• Jitne tokens bhejte jaoge, utne bots host hote jayenge.\n"
        "• Sabhi hosted bots **ek-ek karke (sequentially)** kaam karenge.\n"
        "• Use `/tokenlist`, `/deltoken <num>`, or `/menu` anytime.",
        parse_mode="Markdown",
    )


@only_owner
async def addtoken_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global awaiting_token_input
    if context.args:
        awaiting_token_input = False
        await process_new_token(update, context.args[0])
    else:
        awaiting_token_input = True
        await update.message.reply_text("🔑 Send the bot token now:")


@only_owner
async def tokenlist_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not hosted_tokens:
        return await update.message.reply_text("📭 No extra hosted tokens yet. Use `/start` or `/addtoken`.")
    lines = [f"`{i+1}.` `{mask_token(t)}`" for i, t in enumerate(hosted_tokens)]
    await update.message.reply_text(
        f"🤖 **Hosted Child Bots ({len(hosted_tokens)}) — Sequential Execution:**\n\n" + "\n".join(lines),
        parse_mode="Markdown",
    )


@only_owner
async def deltoken_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        return await update.message.reply_text("⚠️ Usage: `/deltoken <number>` (check `/tokenlist`)", parse_mode="Markdown")
    try:
        idx = int(context.args[0]) - 1
    except ValueError:
        return await update.message.reply_text("⚠️ Enter a valid number.")
    ok, msg = await stop_hosted_bot_at_index(idx)
    await update.message.reply_text(msg, parse_mode="Markdown")


@only_sudo
async def assist_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    menu_text = (
        "⚡ **VIVEK SAMRAJYA - COMMAND SUITE** ⚡\n\n"
        "👑 **Token & Hosting Controls (Owner):**\n"
        "• `/start` or `/addtoken` - Add & host a bot token\n"
        "• `/tokenlist` - View hosted tokens\n"
        "• `/deltoken <no>` - Remove & stop a hosted token\n\n"
        "🌀 **Sequential Loop Controls:**\n"
        "• `/gcnc <text>` - Start group title loop (one bot at a time)\n"
        "• `/ncemo <text>` - Start emoji suffix title loop\n"
        "• `/pausegcnc` - Stop title loops in current chat\n"
        "• `/pauseall` - Stop all active loops\n"
        "• `/delay <seconds>` - Set loop delay\n\n"
        "⚔️ **Target & Spam Controls:**\n"
        "• `/swipe <text>` (Reply) & `/swipeend` (Reply)\n"
        "• `/autoreply <text>` (Reply) & `/autoreplyend` (Reply)\n"
        "• `/spam <text>` & `/spamend`\n"
        "• `/poll <text>` & `/pollend`\n"
        "• `/slay <text>` & `/stopslay`\n\n"
        "🖼 **Profile & Admin:**\n"
        "• `/dp` (Reply Image), `/name <text>`, `/startpfp`, `/stoppfp`\n"
        "• `/addadmin`, `/deladmin`, `/adminlist`, `/ping`, `/myid`"
    )
    await update.message.reply_text(menu_text, parse_mode="Markdown")


@only_sudo
async def ping_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    start_time = time.time()
    msg = await update.message.reply_text("🏓 Calculating latency...")
    latency = int((time.time() - start_time) * 1000)
    await msg.edit_text(f"🏓 Online! Latency: `{latency} ms` | Active Bots: `{len(bots)}`", parse_mode="Markdown")


@only_sudo
async def myid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"🆔 Your Telegram ID: `{update.effective_user.id}`", parse_mode="Markdown")


@only_sudo
async def gcnc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        return await update.message.reply_text("⚠️ Syntax: `/gcnc <text>`", parse_mode="Markdown")
    base = " ".join(context.args)
    chat_id = update.message.chat_id
    group_tasks.setdefault(chat_id, {})
    if "seq_gcnc" not in group_tasks[chat_id]:
        group_tasks[chat_id]["seq_gcnc"] = asyncio.create_task(bot_loop(chat_id, base, "raid"))
        await update.message.reply_text("🚀 Sequential group name loop started.")
    else:
        await update.message.reply_text("⚠️ Loop already running in this chat.")


@only_sudo
async def ncemo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        return await update.message.reply_text("⚠️ Syntax: `/ncemo <text>`", parse_mode="Markdown")
    base = " ".join(context.args)
    chat_id = update.message.chat_id
    group_tasks.setdefault(chat_id, {})
    if "seq_ncemo" not in group_tasks[chat_id]:
        group_tasks[chat_id]["seq_ncemo"] = asyncio.create_task(bot_loop(chat_id, base, "emoji"))
        await update.message.reply_text("✨ Sequential emoji title loop started.")
    else:
        await update.message.reply_text("⚠️ Loop already running in this chat.")


@only_sudo
async def pausegcnc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.message.chat_id
    if chat_id in group_tasks and group_tasks[chat_id]:
        for task in group_tasks[chat_id].values():
            task.cancel()
        group_tasks[chat_id] = {}
        await update.message.reply_text("⏹ Title loops stopped in this chat.")
    else:
        await update.message.reply_text("⚠️ No active title loops in this chat.")


@only_sudo
async def pauseall(update: Update, context: ContextTypes.DEFAULT_TYPE):
    for chat_id in list(group_tasks.keys()):
        for task in group_tasks[chat_id].values():
            task.cancel()
        group_tasks[chat_id] = {}
    for task in swipe_tasks.values():
        task.cancel()
    swipe_tasks.clear()
    for task in spam_tasks.values():
        task.cancel()
    spam_tasks.clear()
    for task in poll_tasks.values():
        task.cancel()
    poll_tasks.clear()
    autoreply_targets.clear()
    for chat_id in list(pfp_loop_tasks.keys()):
        for task in pfp_loop_tasks[chat_id].values():
            task.cancel()
        pfp_loop_tasks[chat_id] = {}
    await update.message.reply_text("⏹ All active loops halted.")


@only_sudo
async def delay_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global delay
    if not context.args:
        return await update.message.reply_text(f"⏱ Current delay: `{delay}s`", parse_mode="Markdown")
    try:
        delay = max(0.05, float(context.args[0]))
        await update.message.reply_text(f"✅ Delay updated to `{delay}s`", parse_mode="Markdown")
    except ValueError:
        await update.message.reply_text("⚠️ Invalid number.")


@only_sudo
async def swipe_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.reply_to_message:
        return await update.message.reply_text("⚠️ Reply to a message to swipe.")
    if not context.args:
        return await update.message.reply_text("⚠️ Syntax: `/swipe <text>`", parse_mode="Markdown")
    msg_id = update.message.reply_to_message.message_id
    chat_id = update.message.chat_id
    text = " ".join(context.args)
    if msg_id in swipe_tasks:
        swipe_tasks[msg_id].cancel()
    swipe_tasks[msg_id] = asyncio.create_task(swipe_worker(chat_id, msg_id, text))
    await update.message.reply_text("⚡ Sequential swipe loop started.")


@only_sudo
async def swipeend_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.reply_to_message:
        return await update.message.reply_text("⚠️ Reply to the swiped message.")
    msg_id = update.message.reply_to_message.message_id
    if msg_id in swipe_tasks:
        swipe_tasks[msg_id].cancel()
        del swipe_tasks[msg_id]
        await update.message.reply_text("🛑 Swipe loop stopped.")
    else:
        await update.message.reply_text("⚠️ No active swipe loop on this message.")


@only_sudo
async def autoreply_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.reply_to_message or not update.message.reply_to_message.from_user:
        return await update.message.reply_text("⚠️ Reply to a user's message.")
    if not context.args:
        return await update.message.reply_text("⚠️ Syntax: `/autoreply <text>`", parse_mode="Markdown")
    uid = update.message.reply_to_message.from_user.id
    autoreply_targets[uid] = " ".join(context.args)
    await update.message.reply_text(f"🔄 Autoreply set for `{uid}`.", parse_mode="Markdown")


@only_sudo
async def autoreplyend_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.reply_to_message or not update.message.reply_to_message.from_user:
        return await update.message.reply_text("⚠️ Reply to the target user's message.")
    uid = update.message.reply_to_message.from_user.id
    if uid in autoreply_targets:
        del autoreply_targets[uid]
        await update.message.reply_text(f"🛑 Autoreply removed for `{uid}`.", parse_mode="Markdown")
    else:
        await update.message.reply_text("⚠️ No autoreply found for this user.")


@only_sudo
async def spam_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        return await update.message.reply_text("⚠️ Syntax: `/spam <text>`", parse_mode="Markdown")
    text = " ".join(context.args)
    chat_id = update.message.chat_id
    if chat_id in spam_tasks:
        spam_tasks[chat_id].cancel()
    spam_tasks[chat_id] = asyncio.create_task(spam_worker(chat_id, text))
    await update.message.reply_text("💥 Sequential spam started.")


@only_sudo
async def spamend_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.message.chat_id
    if chat_id in spam_tasks:
        spam_tasks[chat_id].cancel()
        del spam_tasks[chat_id]
        await update.message.reply_text("🛑 Spam stopped.")
    else:
        await update.message.reply_text("⚠️ No active spam in this chat.")


@only_sudo
async def poll_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        return await update.message.reply_text("⚠️ Syntax: `/poll <text>`", parse_mode="Markdown")
    question_text = " ".join(context.args)
    chat_id = update.message.chat_id
    if chat_id in poll_tasks:
        poll_tasks[chat_id].cancel()
    poll_tasks[chat_id] = asyncio.create_task(poll_worker(chat_id, question_text))
    await update.message.reply_text("📊 Sequential poll spam started.")


@only_sudo
async def pollend_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.message.chat_id
    if chat_id in poll_tasks:
        poll_tasks[chat_id].cancel()
        del poll_tasks[chat_id]
        await update.message.reply_text("🛑 Poll spam stopped.")
    else:
        await update.message.reply_text("⚠️ No active poll spam in this chat.")


@only_sudo
async def slay_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        return await update.message.reply_text("⚠️ Syntax: `/slay <text>`", parse_mode="Markdown")
    slay_mode[update.message.chat_id] = " ".join(context.args)
    await update.message.reply_text("⚡ Group Slay Mode activated.")


@only_sudo
async def stopslay_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.chat_id in slay_mode:
        slay_mode.pop(update.message.chat_id, None)
        await update.message.reply_text("🛑 Group Slay Mode deactivated.")
    else:
        await update.message.reply_text("⚠️ Slay mode is not active here.")


@only_sudo
async def dp_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.reply_to_message or not update.message.reply_to_message.photo:
        return await update.message.reply_text("⚠️ Reply to an image.")
    photo = update.message.reply_to_message.photo[-1]
    file = await context.bot.get_file(photo.file_id)
    photo_bytes = await file.download_as_bytearray()
    lock = get_sequential_lock()
    count = 0
    for b in list(bots):
        try:
            async with lock:
                await b.set_chat_photo(chat_id=b.id, photo=bytes(photo_bytes))
            count += 1
        except Exception:
            pass
    await update.message.reply_text(f"🖼 Updated DP across `{count}` bot(s) sequentially.", parse_mode="Markdown")


@only_sudo
async def name_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        return await update.message.reply_text("⚠️ Syntax: `/name <new_name>`", parse_mode="Markdown")
    new_name = " ".join(context.args)
    lock = get_sequential_lock()
    count = 0
    for b in list(bots):
        try:
            async with lock:
                await b.set_my_name(new_name)
            count += 1
        except Exception:
            pass
    await update.message.reply_text(f"✏️ Updated name to `{new_name}` across `{count}` bot(s).", parse_mode="Markdown")


@only_sudo
async def startpfp_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.reply_to_message or not update.message.reply_to_message.photo:
        return await update.message.reply_text("⚠️ Reply to an image.")
    photo = update.message.reply_to_message.photo[-1]
    file = await context.bot.get_file(photo.file_id)
    photo_bytes = await file.download_as_bytearray()
    saved_pfp_bytes.append(photo_bytes)
    chat_id = update.message.chat_id
    pfp_loop_tasks.setdefault(chat_id, {})
    if "seq_pfp" not in pfp_loop_tasks[chat_id]:
        pfp_loop_tasks[chat_id]["seq_pfp"] = asyncio.create_task(pfp_loop_task(chat_id))
    await update.message.reply_text("🔄 Sequential group PFP loop started.")


@only_sudo
async def stoppfp_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.message.chat_id
    if chat_id in pfp_loop_tasks and pfp_loop_tasks[chat_id]:
        for task in pfp_loop_tasks[chat_id].values():
            task.cancel()
        pfp_loop_tasks[chat_id] = {}
        await update.message.reply_text("🛑 Group PFP loop stopped.")
    else:
        await update.message.reply_text("⚠️ No active PFP loop here.")


@only_owner
async def addadmin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.reply_to_message and update.message.reply_to_message.from_user:
        uid = update.message.reply_to_message.from_user.id
        SUDO_USERS.add(uid)
        save_sudo()
        await update.message.reply_text(f"✅ Added `{uid}` as admin.", parse_mode="Markdown")
    else:
        await update.message.reply_text("⚠️ Reply to a user.")


@only_owner
async def deladmin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.reply_to_message and update.message.reply_to_message.from_user:
        uid = update.message.reply_to_message.from_user.id
        if uid == OWNER_ID:
            return await update.message.reply_text("❌ Cannot remove owner.")
        if uid in SUDO_USERS:
            SUDO_USERS.remove(uid)
            save_sudo()
            await update.message.reply_text(f"🗑 Removed `{uid}` from admins.", parse_mode="Markdown")
        else:
            await update.message.reply_text("⚠️ Not an admin.")
    else:
        await update.message.reply_text("⚠️ Reply to an admin.")


@only_sudo
async def adminlist(update: Update, context: ContextTypes.DEFAULT_TYPE):
    admins = "\n".join([f"• `{uid}`" + (" (Owner)" if uid == OWNER_ID else "") for uid in SUDO_USERS])
    await update.message.reply_text(f"👑 **Admins:**\n\n{admins}", parse_mode="Markdown")


async def message_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global awaiting_token_input
    if not update.message or not update.message.from_user or not update.message.text:
        return

    uid = update.message.from_user.id
    text_msg = update.message.text.strip()

    if uid == OWNER_ID and awaiting_token_input and update.message.chat.type == "private":
        awaiting_token_input = False
        await process_new_token(update, text_msg)
        return

    chat_id = update.message.chat_id
    if uid in autoreply_targets:
        asyncio.create_task(update.message.reply_text(autoreply_targets[uid]))

    if chat_id in slay_mode:
        prefix = slay_mode[chat_id]
        asyncio.create_task(update.message.reply_text(f"{prefix} {random.choice(NCEMO_EMOJIS)}"))


def register_handlers(app_inst: Application):
    app_inst.add_handler(CommandHandler("start", start_cmd))
    app_inst.add_handler(CommandHandler("addtoken", addtoken_cmd))
    app_inst.add_handler(CommandHandler("tokenlist", tokenlist_cmd))
    app_inst.add_handler(CommandHandler("deltoken", deltoken_cmd))
    app_inst.add_handler(CommandHandler("assist", assist_cmd))
    app_inst.add_handler(CommandHandler("menu", assist_cmd))
    app_inst.add_handler(CommandHandler("ping", ping_cmd))
    app_inst.add_handler(CommandHandler("myid", myid))
    app_inst.add_handler(CommandHandler("gcnc", gcnc))
    app_inst.add_handler(CommandHandler("ncemo", ncemo))
    app_inst.add_handler(CommandHandler("pausegcnc", pausegcnc))
    app_inst.add_handler(CommandHandler("pauseall", pauseall))
    app_inst.add_handler(CommandHandler("delay", delay_cmd))
    app_inst.add_handler(CommandHandler("swipe", swipe_cmd))
    app_inst.add_handler(CommandHandler("swipeend", swipeend_cmd))
    app_inst.add_handler(CommandHandler("autoreply", autoreply_cmd))
    app_inst.add_handler(CommandHandler("autoreplyend", autoreplyend_cmd))
    app_inst.add_handler(CommandHandler("spam", spam_cmd))
    app_inst.add_handler(CommandHandler("spamend", spamend_cmd))
    app_inst.add_handler(CommandHandler("poll", poll_cmd))
    app_inst.add_handler(CommandHandler("pollend", pollend_cmd))
    app_inst.add_handler(CommandHandler("slay", slay_cmd))
    app_inst.add_handler(CommandHandler("stopslay", stopslay_cmd))
    app_inst.add_handler(CommandHandler("dp", dp_cmd))
    app_inst.add_handler(CommandHandler("name", name_cmd))
    app_inst.add_handler(CommandHandler("startpfp", startpfp_cmd))
    app_inst.add_handler(CommandHandler("stoppfp", stoppfp_cmd))
    app_inst.add_handler(CommandHandler("addadmin", addadmin))
    app_inst.add_handler(CommandHandler("deladmin", deladmin))
    app_inst.add_handler(CommandHandler("adminlist", adminlist))
    app_inst.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, message_router), group=1)


async def run_all_bots():
    global bot_loop
    bot_loop = asyncio.get_running_loop()

    main_app = (
        Application.builder()
        .token(MAIN_BOT_TOKEN)
        .read_timeout(7)
        .write_timeout(7)
        .connect_timeout(7)
        .pool_timeout(7)
        .build()
    )
    register_handlers(main_app)
    await main_app.initialize()
    await main_app.start()
    await main_app.updater.start_polling(drop_pending_updates=True, allowed_updates=Update.ALL_TYPES)
    apps.append(main_app)
    bots.append(main_app.bot)

    for tok in list(hosted_tokens):
        if tok and tok != MAIN_BOT_TOKEN:
            try:
                await start_single_hosted_bot(tok)
            except Exception as e:
                print(f"Failed starting saved token {mask_token(tok)}: {e}")

    print(f"⚡ VIVEK SAMRAJYA ONLINE | Total Bots: {len(bots)} (Sequential Queue Active) ⚡")
    await asyncio.Event().wait()


if __name__ == "__main__":
    ping_thread = threading.Thread(target=self_ping, daemon=True)
    ping_thread.start()

    flask_thread = threading.Thread(target=run_flask, daemon=True)
    flask_thread.start()

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    loop.run_until_complete(run_all_bots())
