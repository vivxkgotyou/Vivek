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
from telegram.error import RetryAfter, TelegramError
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

logging.basicConfig(level=logging.INFO)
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

group_tasks = {}         # chat_id -> {task_name: asyncio.Task}
swipe_tasks = {}         # (chat_id, message_id) -> asyncio.Task
autoreply_targets = {}   # user_id -> text
spam_tasks = {}          # chat_id -> asyncio.Task
poll_tasks = {}          # chat_id -> asyncio.Task
slay_mode = {}           # chat_id -> prefix
pfp_loop_tasks = {}      # chat_id -> {task_name: asyncio.Task}
saved_pfp_bytes = []

apps = []
bots = []
delay = 0.5
bot_loop = None
seq_lock = None


def get_seq_lock():
    global seq_lock
    if seq_lock is None:
        seq_lock = asyncio.Lock()
    return seq_lock


def mask_token(token: str) -> str:
    if len(token) <= 10:
        return "***"
    return f"{token[:6]}...{token[-4:]}"


def get_active_bot_pool():
    # Use hosted child bots when present; otherwise fallback to main controller bot
    child_bots = [b for b in bots if b.token != MAIN_BOT_TOKEN]
    return child_bots if child_bots else list(bots)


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
# PERMISSION / AUTH DECORATORS
# ---------------------------
def is_authorized(user_id: int) -> bool:
    return user_id == OWNER_ID or user_id in SUDO_USERS


def only_owner(func):
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not update.effective_user:
            return
        if update.effective_user.id != OWNER_ID:
            if update.message:
                await update.message.reply_text("❌ Access Denied: Only Owner Vivek can run this command.")
            return
        return await func(update, context)

    return wrapper


def only_sudo(func):
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not update.effective_user:
            return
        if not is_authorized(update.effective_user.id):
            if update.message:
                await update.message.reply_text("❌ Access Denied: You are not authorized.")
            return
        return await func(update, context)

    return wrapper


# ---------------------------
# SEQUENTIAL BACKGROUND WORKERS (ONE BOT AT A TIME)
# ---------------------------
NCEMO_EMOJIS = [
    "😋", "😝", "😜", "🤪", "😑", "🤫", "🤭", "🥱", "🤗", "😡",
    "😠", "😤", "😎", "🥸", "😹", "💫", "⭐", "✨", "🔥", "⚡",
]


async def title_loop_worker(chat_id: int, base: str, mode: str, notify_bot=None):
    lock = get_seq_lock()
    step = 0
    error_reported = False
    while True:
        pool = get_active_bot_pool()
        if not pool:
            await asyncio.sleep(1.0)
            continue

        for bot in pool:
            try:
                suffix = NCEMO_EMOJIS[step % len(NCEMO_EMOJIS)] if mode == "emoji" else ""
                new_title = f"{base} {suffix}".strip()[:128]
                async with lock:
                    await bot.set_chat_title(chat_id=chat_id, title=new_title)
                step += 1
                error_reported = False
            except RetryAfter as e:
                await asyncio.sleep(float(e.retry_after) + 0.5)
            except TelegramError as e:
                log.warning(f"Title change failed ({bot.id}): {e}")
                if not error_reported and notify_bot:
                    error_reported = True
                    try:
                        await notify_bot.send_message(
                            chat_id=chat_id,
                            text=f"⚠️ Title change failed: `{e}` (Make sure bot is Admin with Change Info permission).",
                            parse_mode="Markdown",
                        )
                    except Exception:
                        pass
            except Exception as e:
                log.warning(f"Unexpected title loop error: {e}")

            await asyncio.sleep(max(0.4, delay))


async def pfp_loop_worker(chat_id: int):
    lock = get_seq_lock()
    while True:
        pool = get_active_bot_pool()
        if pool and saved_pfp_bytes:
            for bot in pool:
                try:
                    photo_bytes = random.choice(saved_pfp_bytes)
                    async with lock:
                        await bot.set_chat_photo(chat_id=chat_id, photo=bytes(photo_bytes))
                except RetryAfter as e:
                    await asyncio.sleep(float(e.retry_after) + 0.5)
                except Exception as e:
                    log.warning(f"PFP loop error: {e}")
                await asyncio.sleep(max(2.0, delay * 5))
        else:
            await asyncio.sleep(1.5)


async def swipe_worker(chat_id: int, message_id: int, text: str):
    lock = get_seq_lock()
    while True:
        pool = get_active_bot_pool()
        if not pool:
            await asyncio.sleep(1.0)
            continue

        for bot in pool:
            try:
                async with lock:
                    await bot.send_message(
                        chat_id=chat_id,
                        text=text,
                        reply_to_message_id=message_id,
                    )
            except RetryAfter as e:
                await asyncio.sleep(float(e.retry_after) + 0.5)
            except Exception as e:
                log.warning(f"Swipe error: {e}")
            await asyncio.sleep(max(0.3, delay))


async def spam_worker(chat_id: int, text: str):
    lock = get_seq_lock()
    while True:
        pool = get_active_bot_pool()
        if not pool:
            await asyncio.sleep(1.0)
            continue

        for bot in pool:
            try:
                async with lock:
                    await bot.send_message(chat_id=chat_id, text=text)
            except RetryAfter as e:
                await asyncio.sleep(float(e.retry_after) + 0.5)
            except Exception as e:
                log.warning(f"Spam error: {e}")
            await asyncio.sleep(max(0.3, delay))


async def poll_worker(chat_id: int, question_text: str):
    lock = get_seq_lock()
    emoji_sets = [
        ["🔥", "⚡", "🗿", "🚀"],
        ["💥", "👑", "🎯", "💎"],
        ["⭐", "💀", "🌪️", "🔥"],
    ]
    while True:
        pool = get_active_bot_pool()
        if not pool:
            await asyncio.sleep(1.0)
            continue

        for bot in pool:
            try:
                options = [f"{question_text} {e}" for e in random.choice(emoji_sets)]
                async with lock:
                    await bot.send_poll(
                        chat_id=chat_id,
                        question=question_text,
                        options=options,
                        is_anonymous=False,
                    )
            except RetryAfter as e:
                await asyncio.sleep(float(e.retry_after) + 0.5)
            except Exception as e:
                log.warning(f"Poll error: {e}")
            await asyncio.sleep(max(1.0, delay * 3))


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
        .read_timeout(15)
        .write_timeout(15)
        .connect_timeout(15)
        .pool_timeout(15)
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
        return False, "⚠️ Invalid token index."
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

    return True, f"✅ Removed & stopped token `{mask_token(token)}`."


async def process_new_token(update: Update, token: str):
    token = token.strip()
    if ":" not in token or len(token) < 25:
        await update.message.reply_text("❌ Invalid bot token format. Please send a valid token.")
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
            f"• Total Bots: `{len(bots)}` (Hosted Child Bots: `{len(hosted_tokens)}`)\n"
            f"• Execution Mode: Sequential (one-by-one)",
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
        "• Use `/menu` to see all commands.",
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
        return await update.message.reply_text("📭 No hosted child tokens yet. Use `/start` or `/addtoken`.")
    lines = [f"`{i+1}.` `{mask_token(t)}`" for i, t in enumerate(hosted_tokens)]
    await update.message.reply_text(
        f"🤖 **Hosted Child Bots ({len(hosted_tokens)}) — Sequential Mode:**\n\n" + "\n".join(lines),
        parse_mode="Markdown",
    )


@only_owner
async def deltoken_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        return await update.message.reply_text("⚠️ Usage: `/deltoken <number>`", parse_mode="Markdown")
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
        "• `/tokenlist` - List hosted tokens\n"
        "• `/deltoken <no>` - Remove & stop a token\n\n"
        "🌀 **Group Name & Loop Controls:**\n"
        "• `/gcnc <text>` - Sequential group name rotation\n"
        "• `/ncemo <text>` - Sequential emoji title rotation\n"
        "• `/pausegcnc` - Stop title loops in current chat\n"
        "• `/pauseall` - Stop all active loops\n"
        "• `/delay <seconds>` - Set delay between steps\n\n"
        "⚔️ **Target & Spam Controls:**\n"
        "• `/swipe <text>` (Reply Msg) & `/swipeend` (Reply Msg)\n"
        "• `/autoreply <text>` (Reply User) & `/autoreplyend` (Reply User)\n"
        "• `/spam <text>` & `/spamend`\n"
        "• `/poll <text>` & `/pollend`\n"
        "• `/slay <text>` & `/stopslay`\n\n"
        "🖼 **Profile, Admin & Info:**\n"
        "• `/dp` (Reply Image), `/name <text>`, `/startpfp`, `/stoppfp`\n"
        "• `/addadmin`, `/deladmin`, `/adminlist`, `/ping`, `/myid`"
    )
    await update.message.reply_text(menu_text, parse_mode="Markdown")


@only_sudo
async def ping_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    start_time = time.time()
    msg = await update.message.reply_text("🏓 Calculating latency...")
    latency = int((time.time() - start_time) * 1000)
    await msg.edit_text(
        f"🏓 **Pong!** Latency: `{latency} ms` | Total Bots: `{len(bots)}` | Delay: `{delay}s`",
        parse_mode="Markdown",
    )


@only_sudo
async def myid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"🆔 Your Telegram ID: `{update.effective_user.id}`", parse_mode="Markdown")


def _stop_chat_title_loops(chat_id: int) -> int:
    stopped = 0
    chat_map = group_tasks.get(chat_id)
    if chat_map:
        for t in list(chat_map.values()):
            t.cancel()
            stopped += 1
        group_tasks[chat_id] = {}
    return stopped


@only_sudo
async def gcnc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        return await update.message.reply_text("⚠️ Syntax: `/gcnc <text>`", parse_mode="Markdown")
    base = " ".join(context.args)
    chat_id = update.message.chat_id
    _stop_chat_title_loops(chat_id)
    group_tasks.setdefault(chat_id, {})["gcnc"] = asyncio.create_task(
        title_loop_worker(chat_id, base, "raid", notify_bot=context.bot)
    )
    await update.message.reply_text("🚀 Sequential `/gcnc` loop started.")


@only_sudo
async def ncemo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        return await update.message.reply_text("⚠️ Syntax: `/ncemo <text>`", parse_mode="Markdown")
    base = " ".join(context.args)
    chat_id = update.message.chat_id
    _stop_chat_title_loops(chat_id)
    group_tasks.setdefault(chat_id, {})["ncemo"] = asyncio.create_task(
        title_loop_worker(chat_id, base, "emoji", notify_bot=context.bot)
    )
    await update.message.reply_text("✨ Sequential `/ncemo` loop started.")


@only_sudo
async def pausegcnc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    stopped = _stop_chat_title_loops(update.message.chat_id)
    if stopped:
        await update.message.reply_text("⏹ Title loops stopped in this chat.")
    else:
        await update.message.reply_text("⚠️ No active title loops in this chat.")


@only_sudo
async def pauseall(update: Update, context: ContextTypes.DEFAULT_TYPE):
    for cid in list(group_tasks.keys()):
        _stop_chat_title_loops(cid)
    for t in list(swipe_tasks.values()):
        t.cancel()
    swipe_tasks.clear()
    for t in list(spam_tasks.values()):
        t.cancel()
    spam_tasks.clear()
    for t in list(poll_tasks.values()):
        t.cancel()
    poll_tasks.clear()
    autoreply_targets.clear()
    slay_mode.clear()
    for cid in list(pfp_loop_tasks.keys()):
        for t in list(pfp_loop_tasks[cid].values()):
            t.cancel()
        pfp_loop_tasks[cid] = {}
    await update.message.reply_text("⏹ All active loops & modes halted.")


@only_sudo
async def delay_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global delay
    if not context.args:
        return await update.message.reply_text(f"⏱ Current delay: `{delay}s`", parse_mode="Markdown")
    try:
        val = float(context.args[0])
        if val < 0.05:
            return await update.message.reply_text("⚠️ Minimum delay is `0.05s`.", parse_mode="Markdown")
        delay = val
        await update.message.reply_text(f"✅ Delay updated to `{delay}s`", parse_mode="Markdown")
    except ValueError:
        await update.message.reply_text("⚠️ Invalid number.")


@only_sudo
async def swipe_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.reply_to_message:
        return await update.message.reply_text("⚠️ Reply to a message to swipe.")
    if not context.args:
        return await update.message.reply_text("⚠️ Syntax: `/swipe <text>`", parse_mode="Markdown")
    key = (update.message.chat_id, update.message.reply_to_message.message_id)
    if key in swipe_tasks:
        swipe_tasks[key].cancel()
    swipe_tasks[key] = asyncio.create_task(
        swipe_worker(update.message.chat_id, update.message.reply_to_message.message_id, " ".join(context.args))
    )
    await update.message.reply_text("⚡ Sequential swipe loop started.")


@only_sudo
async def swipeend_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.reply_to_message:
        return await update.message.reply_text("⚠️ Reply to the swiped message.")
    key = (update.message.chat_id, update.message.reply_to_message.message_id)
    if key in swipe_tasks:
        swipe_tasks[key].cancel()
        del swipe_tasks[key]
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
    await update.message.reply_text(f"🔄 Autoreply set for user `{uid}`.", parse_mode="Markdown")


@only_sudo
async def autoreplyend_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.reply_to_message or not update.message.reply_to_message.from_user:
        return await update.message.reply_text("⚠️ Reply to the target user's message.")
    uid = update.message.reply_to_message.from_user.id
    if uid in autoreply_targets:
        del autoreply_targets[uid]
        await update.message.reply_text(f"🛑 Autoreply removed for user `{uid}`.", parse_mode="Markdown")
    else:
        await update.message.reply_text("⚠️ No active autoreply for this user.")


@only_sudo
async def spam_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = " ".join(context.args).strip() if context.args else ""
    if not text and update.message.reply_to_message and update.message.reply_to_message.text:
        text = update.message.reply_to_message.text.strip()
    if not text:
        return await update.message.reply_text("⚠️ Use `/spam <text>` or reply to a text message.", parse_mode="Markdown")

    chat_id = update.message.chat_id
    if chat_id in spam_tasks:
        spam_tasks[chat_id].cancel()
    spam_tasks[chat_id] = asyncio.create_task(spam_worker(chat_id, text))
    await update.message.reply_text("💥 Sequential spam loop started.")


@only_sudo
async def spamend_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.message.chat_id
    if chat_id in spam_tasks:
        spam_tasks[chat_id].cancel()
        del spam_tasks[chat_id]
        await update.message.reply_text("🛑 Spam loop stopped.")
    else:
        await update.message.reply_text("⚠️ No active spam loop in this chat.")


@only_sudo
async def poll_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        return await update.message.reply_text("⚠️ Syntax: `/poll <question>`", parse_mode="Markdown")
    chat_id = update.message.chat_id
    if chat_id in poll_tasks:
        poll_tasks[chat_id].cancel()
    poll_tasks[chat_id] = asyncio.create_task(poll_worker(chat_id, " ".join(context.args)))
    await update.message.reply_text("📊 Sequential poll loop started.")


@only_sudo
async def pollend_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.message.chat_id
    if chat_id in poll_tasks:
        poll_tasks[chat_id].cancel()
        del poll_tasks[chat_id]
        await update.message.reply_text("🛑 Poll loop stopped.")
    else:
        await update.message.reply_text("⚠️ No active poll loop in this chat.")


@only_sudo
async def slay_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        return await update.message.reply_text("⚠️ Syntax: `/slay <text>`", parse_mode="Markdown")
    slay_mode[update.message.chat_id] = " ".join(context.args)
    await update.message.reply_text("⚡ Slay mode enabled for this chat.")


@only_sudo
async def stopslay_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.chat_id in slay_mode:
        slay_mode.pop(update.message.chat_id, None)
        await update.message.reply_text("🛑 Slay mode disabled.")
    else:
        await update.message.reply_text("⚠️ Slay mode is not active in this chat.")


@only_sudo
async def dp_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.reply_to_message or not update.message.reply_to_message.photo:
        return await update.message.reply_text("⚠️ Reply to an image.")
    photo = update.message.reply_to_message.photo[-1]
    file = await context.bot.get_file(photo.file_id)
    photo_bytes = await file.download_as_bytearray()
    lock = get_seq_lock()
    updated = 0
    for b in list(bots):
        try:
            async with lock:
                await b.set_chat_photo(chat_id=b.id, photo=bytes(photo_bytes))
            updated += 1
        except Exception:
            pass
    await update.message.reply_text(f"🖼 Updated DP for `{updated}` bot(s) sequentially.", parse_mode="Markdown")


@only_sudo
async def name_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        return await update.message.reply_text("⚠️ Syntax: `/name <new_name>`", parse_mode="Markdown")
    new_name = " ".join(context.args)
    lock = get_seq_lock()
    updated = 0
    for b in list(bots):
        try:
            async with lock:
                await b.set_my_name(new_name)
            updated += 1
        except Exception:
            pass
    await update.message.reply_text(f"✏️ Updated name to `{new_name}` for `{updated}` bot(s).", parse_mode="Markdown")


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
    if "pfp" not in pfp_loop_tasks[chat_id]:
        pfp_loop_tasks[chat_id]["pfp"] = asyncio.create_task(pfp_loop_worker(chat_id))
    await update.message.reply_text("🔄 Sequential group PFP loop started.")


@only_sudo
async def stoppfp_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.message.chat_id
    if chat_id in pfp_loop_tasks and pfp_loop_tasks[chat_id]:
        for t in list(pfp_loop_tasks[chat_id].values()):
            t.cancel()
        pfp_loop_tasks[chat_id] = {}
        await update.message.reply_text("🛑 Group PFP loop stopped.")
    else:
        await update.message.reply_text("⚠️ No active PFP loop in this chat.")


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
            await update.message.reply_text("⚠️ User is not an admin.")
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
        .read_timeout(15)
        .write_timeout(15)
        .connect_timeout(15)
        .pool_timeout(15)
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
                log.error(f"Failed starting saved token {mask_token(tok)}: {e}")

    log.info(f"⚡ VIVEK SAMRAJYA ONLINE | Total Bots: {len(bots)} ⚡")
    await asyncio.Event().wait()


if __name__ == "__main__":
    threading.Thread(target=self_ping, daemon=True).start()
    threading.Thread(target=run_flask, daemon=True).start()

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    loop.run_until_complete(run_all_bots())
