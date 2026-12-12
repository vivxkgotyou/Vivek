import asyncio
import json
import os
import subprocess
import sys
import threading
import time
import random
import logging
import requests
from flask import Flask, jsonify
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
        "requests": "requests"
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
SUDO_FILE = "sudo.json"
TOKENS_FILE = "tokens.txt"
HOSTED_TOKENS_FILE = "hosted_tokens.json"

DEFAULT_HOSTER_TOKEN = "8706174646:AAFHxqn6uMrDHDmHJcyVDGWulsl732_6ZkU"

TOKENS = []
env_tokens = os.environ.get("BOT_TOKENS") or os.environ.get("TOKENS") or os.environ.get("BOT_TOKEN")
if env_tokens:
    TOKENS = [t.strip() for t in env_tokens.replace(",", " ").split() if t.strip()]

if not TOKENS and os.path.exists(TOKENS_FILE):
    with open(TOKENS_FILE, "r", encoding="utf-8") as f:
        TOKENS = [line.strip() for line in f if line.strip()]

if not TOKENS:
    TOKENS = [DEFAULT_HOSTER_TOKEN]

HOSTER_TOKEN = TOKENS[0]

# ---------------------------
# GLOBAL STATE MANAGEMENT
# ---------------------------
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
with open(SUDO_FILE, "w", encoding="utf-8") as f:
    json.dump(list(SUDO_USERS), f)

def save_sudo():
    with open(SUDO_FILE, "w", encoding="utf-8") as f:
        json.dump(list(SUDO_USERS), f)

def load_hosted_tokens():
    saved = []
    if os.path.exists(HOSTED_TOKENS_FILE):
        try:
            with open(HOSTED_TOKENS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    saved = [str(t).strip() for t in data if str(t).strip()]
        except Exception:
            saved = []
    for t in TOKENS[1:]:
        if t not in saved:
            saved.append(t)
    return saved

def save_hosted_tokens(tokens_list):
    unique = []
    for t in tokens_list:
        t = t.strip()
        if t and t != HOSTER_TOKEN and t not in unique:
            unique.append(t)
    with open(HOSTED_TOKENS_FILE, "w", encoding="utf-8") as f:
        json.dump(unique, f, indent=2)
    return unique

hosted_tokens = save_hosted_tokens(load_hosted_tokens())
awaiting_token_input = False

group_tasks = {}         
swipe_tasks = {}         # Stores message_id: asyncio.Task
autoreply_targets = {}   # Stores user_id: text
spam_tasks = {}          # Stores chat_id: asyncio.Task
poll_tasks = {}          # Stores chat_id: asyncio.Task
slay_mode = {}
pfp_loop_tasks = {}     
saved_pfp_bytes = []    
apps, bots = [], []
delay = 0.3
nc_delay = 0.2
nc_pause = 0.0
bot_cooldowns = {}       # Stores bot.token: unlock_timestamp

logging.basicConfig(level=logging.WARNING)

# ---------------------------
# FLASK WEB APP (DESIGNABLE MENU + LIVE STATS)
# ---------------------------
app_flask = Flask(__name__)

def _active_loops_count():
    g_cnt = sum(len(v) for v in group_tasks.values())
    p_cnt = sum(len(v) for v in pfp_loop_tasks.values())
    return g_cnt + len(swipe_tasks) + len(spam_tasks) + len(poll_tasks) + p_cnt

@app_flask.route("/api/stats")
def api_stats():
    return jsonify({
        "status": "ONLINE",
        "delay": delay,
        "nc_delay": nc_delay,
        "nc_pause": nc_pause,
        "total_bots": len(bots),
        "hosted_child_bots": len(hosted_tokens),
        "active_loops": _active_loops_count(),
        "slay_chats": len(slay_mode),
        "autoreply_targets": len(autoreply_targets),
        "admins": len(SUDO_USERS)
    })

@app_flask.route("/")
@app_flask.route("/health")
def index():
    total_bots_now = len(bots)
    child_count_now = len(hosted_tokens)
    active_loops_now = _active_loops_count()
    nc_delay_now = nc_delay
    nc_pause_now = nc_pause

    return f"""
    <!DOCTYPE html>
    <html lang="en">
    <head>
        <meta charset="UTF-8">
        <meta name="viewport" content="width=device-width, initial-scale=1.0">
        <title>VIVEK SAMRAJYA • Command Menu & Live Panel</title>
        <style>
            :root {{
                --bg: #07070b;
                --card: rgba(18, 18, 26, 0.88);
                --border: rgba(255, 50, 75, 0.35);
                --accent: #ff2a4b;
                --accent-glow: rgba(255, 42, 75, 0.45);
                --text: #f5f5fa;
                --muted: #a1a1b5;
                --ok: #19e68c;
            }}
            * {{ margin: 0; padding: 0; box-sizing: border-box; }}
            body {{
                background: radial-gradient(circle at top, #1b0910 0%, var(--bg) 58%);
                color: var(--text);
                font-family: 'Segoe UI', system-ui, -apple-system, sans-serif;
                min-height: 100vh;
                padding: 32px 18px 56px;
            }}
            .wrap {{
                max-width: 1060px;
                margin: 0 auto;
            }}
            .hero {{
                background: var(--card);
                border: 1px solid var(--border);
                border-radius: 22px;
                padding: 28px 26px;
                box-shadow: 0 18px 45px rgba(0,0,0,0.55), 0 0 28px var(--accent-glow);
                display: flex;
                flex-wrap: wrap;
                align-items: center;
                justify-content: space-between;
                gap: 18px;
                margin-bottom: 24px;
            }}
            .brand h1 {{
                font-size: 2.15rem;
                font-weight: 900;
                letter-spacing: 2px;
                background: linear-gradient(90deg, #ff3b5c, #ff8a65);
                -webkit-background-clip: text;
                -webkit-text-fill-color: transparent;
            }}
            .brand p {{
                color: var(--muted);
                margin-top: 6px;
                font-size: 0.96rem;
            }}
            .badge-row {{
                display: flex;
                align-items: center;
                gap: 10px;
                flex-wrap: wrap;
            }}
            .pill {{
                padding: 8px 14px;
                border-radius: 999px;
                font-size: 0.85rem;
                font-weight: 700;
                background: rgba(25, 230, 140, 0.12);
                color: var(--ok);
                border: 1px solid rgba(25, 230, 140, 0.35);
            }}
            .pill.ver {{
                background: rgba(255, 42, 75, 0.14);
                color: #ff758a;
                border-color: rgba(255, 42, 75, 0.4);
            }}
            .stats {{
                display: grid;
                grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
                gap: 14px;
                margin-bottom: 26px;
            }}
            .stat-box {{
                background: var(--card);
                border: 1px solid rgba(255,255,255,0.08);
                border-radius: 16px;
                padding: 18px;
            }}
            .stat-label {{
                font-size: 0.8rem;
                text-transform: uppercase;
                letter-spacing: 1px;
                color: var(--muted);
            }}
            .stat-val {{
                font-size: 1.75rem;
                font-weight: 800;
                margin-top: 6px;
                color: #ffffff;
            }}
            .section-title {{
                font-size: 1.15rem;
                font-weight: 800;
                margin-bottom: 14px;
                letter-spacing: 0.6px;
                color: #ff9aa9;
            }}
            .grid {{
                display: grid;
                grid-template-columns: repeat(auto-fit, minmax(310px, 1fr));
                gap: 16px;
            }}
            .card {{
                background: var(--card);
                border: 1px solid rgba(255,255,255,0.08);
                border-radius: 18px;
                padding: 20px;
                transition: transform 0.18s ease, border-color 0.18s ease;
            }}
            .card:hover {{
                transform: translateY(-2px);
                border-color: var(--border);
            }}
            .card h3 {{
                font-size: 1.05rem;
                margin-bottom: 12px;
                color: #ffffff;
                display: flex;
                align-items: center;
                gap: 8px;
            }}
            .cmd-list {{
                list-style: none;
                display: flex;
                flex-direction: column;
                gap: 9px;
            }}
            .cmd-list li {{
                font-size: 0.9rem;
                color: var(--muted);
                line-height: 1.4;
                display: flex;
                flex-direction: column;
                gap: 2px;
            }}
            code {{
                color: #ff6b81;
                background: rgba(255, 42, 75, 0.12);
                padding: 2px 7px;
                border-radius: 6px;
                font-size: 0.86rem;
                width: fit-content;
            }}
            .footer {{
                margin-top: 26px;
                text-align: center;
                color: var(--muted);
                font-size: 0.85rem;
            }}
        </style>
    </head>
    <body>
        <div class="wrap">
            <div class="hero">
                <div class="brand">
                    <h1>VIVEK SAMRAJYA</h1>
                    <p>Single-Hoster Controller • Simultaneous All-Bot Burst • Live Command Menu</p>
                </div>
                <div class="badge-row">
                    <span class="pill">● ONLINE</span>
                    <span class="pill ver">UI v2.7 • TURBO BURST</span>
                </div>
            </div>

            <div class="stats">
                <div class="stat-box">
                    <div class="stat-label">Total Active Bots</div>
                    <div class="stat-val" id="s-bots">{total_bots_now}</div>
                </div>
                <div class="stat-box">
                    <div class="stat-label">Hosted Child Tokens</div>
                    <div class="stat-val" id="s-child">{child_count_now}</div>
                </div>
                <div class="stat-box">
                    <div class="stat-label">NC Delay / Pause</div>
                    <div class="stat-val" id="s-nc">{nc_delay_now}s / {nc_pause_now}s</div>
                </div>
                <div class="stat-box">
                    <div class="stat-label">Active Loops</div>
                    <div class="stat-val" id="s-loops">{active_loops_now}</div>
                </div>
            </div>

            <div class="section-title">⚡ COMMAND MENU SUITE</div>
            <div class="grid">
                <div class="card">
                    <h3>👑 Token Hoster (Owner)</h3>
                    <ul class="cmd-list">
                        <li><code>/start</code><span>DM mein token input prompt open karega</span></li>
                        <li><code>/addtoken &lt;token&gt;</code><span>Naya bot token host karega</span></li>
                        <li><code>/tokenlist</code><span>Hosted tokens ki list dikhayega</span></li>
                        <li><code>/deltoken &lt;no&gt;</code><span>Hosted bot ko stop &amp; remove karega</span></li>
                    </ul>
                </div>

                <div class="card">
                    <h3>🌀 Group Name &amp; Loop Control</h3>
                    <ul class="cmd-list">
                        <li><code>/gcnc &lt;text&gt;</code> &amp; <code>/ncemo &lt;text&gt;</code><span>Sabhi bots ek saath title change karenge</span></li>
                        <li><code>/ncturbo</code> &amp; <code>/ncdelay &lt;sec&gt;</code><span>Fast preset ya custom burst delay</span></li>
                        <li><code>/ncpause &lt;sec&gt;</code> &amp; <code>/pausegcnc</code><span>Burst pause aur current chat stop</span></li>
                        <li><code>/pauseall</code> &amp; <code>/delay &lt;sec&gt;</code><span>Sabhi loops stop / task delay</span></li>
                    </ul>
                </div>

                <div class="card">
                    <h3>⚔️ Target, Spam &amp; Slay</h3>
                    <ul class="cmd-list">
                        <li><code>/swipe &lt;text&gt;</code> &amp; <code>/swipeend</code><span>Replied message par swipe start/stop</span></li>
                        <li><code>/autoreply &lt;text&gt;</code> &amp; <code>/autoreplyend</code><span>Target user auto-reply on/off</span></li>
                        <li><code>/spam &lt;text&gt;</code> &amp; <code>/spamend</code><span>Chat spam start/stop</span></li>
                        <li><code>/poll &lt;text&gt;</code> &amp; <code>/slay &lt;text&gt;</code><span>Poll spam &amp; group slay prefix mode</span></li>
                    </ul>
                </div>

                <div class="card">
                    <h3>🖼 Profile, Identity &amp; Admin</h3>
                    <ul class="cmd-list">
                        <li><code>/dp</code> &amp; <code>/name &lt;text&gt;</code><span>Bot DP aur first name update</span></li>
                        <li><code>/startpfp</code> &amp; <code>/stoppfp</code><span>Group PFP rotation loop on/off</span></li>
                        <li><code>/addadmin</code> &amp; <code>/deladmin</code><span>Reply se sudo admin add/remove</span></li>
                        <li><code>/adminlist</code>, <code>/ping</code>, <code>/myid</code><span>Admins, latency aur user ID</span></li>
                    </ul>
                </div>
            </div>

            <div class="footer">
                Auto-refreshing live metrics every 5s • VIVEK SAMRAJYA Control Core
            </div>
        </div>

        <script>
            async function refreshStats() {{
                try {{
                    const r = await fetch('/api/stats', {{ cache: 'no-store' }});
                    if (!r.ok) return;
                    const d = await r.json();
                    document.getElementById('s-bots').textContent = d.total_bots;
                    document.getElementById('s-child').textContent = d.hosted_child_bots;
                    document.getElementById('s-nc').textContent = d.nc_delay + 's / ' + d.nc_pause + 's';
                    document.getElementById('s-loops').textContent = d.active_loops;
                }} catch (e) {{}}
            }}
            setInterval(refreshStats, 5000);
        </script>
    </body>
    </html>
    """

def run_flask():
    port = int(os.environ.get("PORT", 8080))
    app_flask.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)

# ---------------------------
# SELF-PING MECHANISM
# ---------------------------
def self_ping():
    port = int(os.environ.get("PORT", 8080))
    app_url = (os.environ.get("RENDER_EXTERNAL_URL") or f"http://127.0.0.1:{port}").rstrip("/")
    target = f"{app_url}/health"
    while True:
        try:
            time.sleep(240)
            requests.get(target, timeout=10)
        except Exception:
            pass

# ---------------------------
# DECORATORS
# ---------------------------
def only_sudo(func):
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not update.effective_user:
            return
        uid = update.effective_user.id
        if uid not in SUDO_USERS:
            return await update.message.reply_text("❌ Access Denied: You are not authorized as an Administrator.")
        return await func(update, context)
    return wrapper

def only_owner(func):
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not update.effective_user:
            return
        uid = update.effective_user.id
        if uid != OWNER_ID:
            return await update.message.reply_text("❌ Access Denied: Only Vivek (Owner) can execute this command.")
        return await func(update, context)
    return wrapper

# ---------------------------
# HIGH-SPEED BACKGROUND WORKERS
# ---------------------------
NCEMO_EMOJIS = ["😋","😝","😜","🤪","😑","🤫","🤭","🥱","🤗","😡","😠","😤","😎","🥸","😹","💫","⭐","✨","🔥","⚡"]

def get_title_pool():
    now = time.monotonic()
    # Include all active bots so every bot in the group fires together, skipping bots currently on per-bot FloodWait
    return [b for b in bots if bot_cooldowns.get(b.token, 0.0) <= now]

async def _single_bot_title_set(bot, chat_id, title_text):
    try:
        await bot.set_chat_title(chat_id=chat_id, title=title_text)
    except RetryAfter as e:
        wait_sec = float(getattr(e, "retry_after", 3)) + 0.5
        bot_cooldowns[bot.token] = time.monotonic() + wait_sec
    except TelegramError:
        pass
    except Exception:
        pass

async def bot_loop(chat_id, base, mode, notify_bot=None):
    i = 0
    last_title = None
    while True:
        pool = get_title_pool()
        if not pool:
            await asyncio.sleep(0.25)
            continue

        emoji = NCEMO_EMOJIS[i % len(NCEMO_EMOJIS)]
        if mode == "emoji":
            text = f"{base} {emoji} {NCEMO_EMOJIS[(i + 3) % len(NCEMO_EMOJIS)]}".strip()[:128]
        else:
            text = f"{base} {emoji} #{(i % 99) + 1}".strip()[:128]

        if text == last_title:
            text = f"{base} {emoji} {(i + 1)}".strip()[:128]

        # Fire all ready bots together so unadded bots never stall the cycle
        await asyncio.gather(
            *[_single_bot_title_set(b, chat_id, text) for b in list(pool)],
            return_exceptions=True,
        )
        last_title = text
        i += 1

        sleep_time = max(0.05, nc_delay) + max(0.0, nc_pause)
        await asyncio.sleep(sleep_time)

async def pfp_loop_task(bot, chat_id):
    while True:
        try:
            if saved_pfp_bytes:
                photo_bytes = random.choice(saved_pfp_bytes)
                await bot.set_chat_photo(chat_id=chat_id, photo=bytes(photo_bytes))
            await asyncio.sleep(max(5.0, delay * 20))
        except Exception:
            await asyncio.sleep(1)

async def swipe_worker(bot, chat_id, message_id, text):
    while True:
        try:
            await bot.send_message(
                chat_id=chat_id,
                text=text,
                reply_to_message_id=message_id
            )
            await asyncio.sleep(max(0.05, delay))
        except Exception:
            await asyncio.sleep(0.2)

async def spam_worker(bot, chat_id, text):
    while True:
        try:
            await bot.send_message(chat_id=chat_id, text=text)
            await asyncio.sleep(max(0.05, delay))
        except Exception:
            await asyncio.sleep(0.2)

async def poll_worker(bot, chat_id, question_text):
    emoji_sets = [["🔥", "⚡", "🗿", "🚀"], ["💥", "👑", "🎯", "💎"], ["⭐", "💀", "🌪️", "🔥"]]
    while True:
        try:
            options = [f"{question_text} {e}" for e in random.choice(emoji_sets)]
            await bot.send_poll(chat_id=chat_id, question=question_text, options=options, is_anonymous=False)
            await asyncio.sleep(max(0.5, delay * 5))
        except Exception:
            await asyncio.sleep(1)

# ---------------------------
# HOSTING ENGINE (SINGLE BOT HOSTS ALL TOKENS)
# ---------------------------
async def start_single_bot(token: str):
    for existing_app in apps:
        if existing_app.bot.token == token:
            return existing_app.bot
    app_inst = build_app(token)
    await app_inst.initialize()
    await app_inst.start()
    await app_inst.updater.start_polling(drop_pending_updates=True, allowed_updates=Update.ALL_TYPES)
    apps.append(app_inst)
    bots.append(app_inst.bot)
    return app_inst.bot

async def handle_new_token_input(update: Update, token_text: str):
    global hosted_tokens
    token = token_text.strip()
    if ":" not in token or len(token) < 25:
        await update.message.reply_text("❌ Invalid bot token! Please send a valid Telegram bot token.")
        return
    if token == HOSTER_TOKEN or token in hosted_tokens:
        await update.message.reply_text("⚠️ Ye bot token pehle se host hai.")
        return

    msg = await update.message.reply_text("⏳ Hosting new bot token...")
    try:
        bot_obj = await start_single_bot(token)
        hosted_tokens.append(token)
        hosted_tokens = save_hosted_tokens(hosted_tokens)
        me = await bot_obj.get_me()
        await msg.edit_text(
            f"✅ Bot hosted successfully!\n• Bot: @{me.username or me.first_name}\n• Total hosted bots: {len(hosted_tokens)}",
        )
    except Exception as e:
        await msg.edit_text(f"❌ Failed to host token: {e}")

# ---------------------------
# COMMAND HANDLERS
# ---------------------------
async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global awaiting_token_input
    if update.effective_user and update.effective_user.id == OWNER_ID and update.message.chat.type == "private":
        awaiting_token_input = True
        await update.message.reply_text(
            "🔥 Welcome to Vivek Samrajya Control Core!\n\n"
            "Send the **Bot Token** you want to host now (jitne tokens bhejoge utne host hote jayenge).\n"
            "Type `/menu` or `/assist` to access the command suite.",
            parse_mode="Markdown",
        )
        return
    await update.message.reply_text("🔥 Welcome to Vivek Samrajya Control Core!\nType /menu or /assist to access the command suite.")

@only_owner
async def addtoken_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global awaiting_token_input
    if context.args:
        awaiting_token_input = False
        await handle_new_token_input(update, context.args[0])
    else:
        awaiting_token_input = True
        await update.message.reply_text("🔑 Send the bot token now:")

@only_owner
async def tokenlist_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not hosted_tokens:
        return await update.message.reply_text("📭 No hosted child bots yet. Send `/start` in DM to add a token.", parse_mode="Markdown")
    lines = [f"{i+1}. `{t[:8]}...{t[-5:]}`" for i, t in enumerate(hosted_tokens)]
    await update.message.reply_text("🤖 **Hosted Bots:**\n\n" + "\n".join(lines), parse_mode="Markdown")

@only_owner
async def deltoken_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global hosted_tokens
    if not context.args:
        return await update.message.reply_text("⚠️ Syntax Error: `/deltoken <number>`", parse_mode="Markdown")
    try:
        idx = int(context.args[0]) - 1
    except ValueError:
        return await update.message.reply_text("⚠️ Invalid number.")
    if idx < 0 or idx >= len(hosted_tokens):
        return await update.message.reply_text("⚠️ Token number not found.")

    removed_token = hosted_tokens.pop(idx)
    hosted_tokens = save_hosted_tokens(hosted_tokens)

    for i, app_inst in enumerate(list(apps)):
        if app_inst.bot.token == removed_token:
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
        if b.token == removed_token:
            bots.pop(i)
            break

    await update.message.reply_text(f"🗑 Removed and stopped hosted bot #{idx + 1}.")

async def assist_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    menu_text = (
        "⚡ **VIVEK SAMRAJYA - COMMAND SUITE** ⚡\n\n"
        "👑 **Token Hoster (Owner):**\n"
        "• `/start` (DM) or `/addtoken` - Host a new bot token.\n"
        "• `/tokenlist` - Show hosted tokens.\n"
        "• `/deltoken <no>` - Remove & stop a hosted token.\n\n"
        "👑 **Group Name & Loop Management:**\n"
        "• `/gcnc <text>` - Start simultaneous name rotation burst.\n"
        "• `/ncemo <text>` - Start simultaneous emoji suffix burst.\n"
        "• `/ncturbo` - Set fast NC preset (`0.15s` delay, `0.0s` pause).\n"
        "• `/ncdelay <seconds>` - Set NC burst delay (min 0.05s).\n"
        "• `/ncpause <seconds>` - Set wait/pause after each burst.\n"
        "• `/pausegcnc` - Terminate loops in current chat.\n"
        "• `/pauseall` - Terminate all active loops.\n"
        "• `/delay <seconds>` - Universal execution speed controller.\n\n"
        "⚔️ **Advanced Target Controls:**\n"
        "• `/swipe <text>` (Reply to Msg) - Continuous swipe/quote spam on that specific message until `/swipeend`.\n"
        "• `/swipeend` (Reply to Msg) - Stop swipe loop.\n"
        "• `/autoreply <text>` (Reply to User) - Auto-replies whenever the target texts until `/autoreplyend`.\n"
        "• `/autoreplyend` (Reply to User) - Stop autoreply.\n"
        "• `/spam <text>` - Continuous chat spam until `/spamend`.\n"
        "• `/spamend` - Stop spam loop.\n"
        "• `/poll <text>` - Continuous poll spam until `/pollend`.\n"
        "• `/pollend` - Stop poll spam.\n\n"
        "⚡ **Group Wide Slay Mode:**\n"
        "• `/slay <text>` - Set custom prefix for group messages.\n"
        "• `/stopslay` - Disable group slay mode.\n\n"
        "🖼 **Profile & Identity Controls:**\n"
        "• `/dp` (Reply to Image) - Set replied image as bot profile picture instantly.\n"
        "• `/name <text>` - Change all bots' first name instantly.\n"
        "• `/startpfp` (Reply to Image) - Start continuous group PFP rotation loop.\n"
        "• `/stoppfp` - Stop group PFP rotation loop.\n\n"
        "🛡 **Administration:**\n"
        "• `/addadmin` / `/deladmin` / `/adminlist`\n"
        "• `/ping` - Check latency."
    )
    await update.message.reply_text(menu_text, parse_mode="Markdown")

async def ping_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    start_time = time.time()
    msg = await update.message.reply_text("🏓 Calculating system latency...")
    latency = int((time.time() - start_time) * 1000)
    await msg.edit_text(f"🏓 System Operational! ✅ Latency: {latency} ms")

async def myid(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"🆔 Your Unique Telegram ID: `{update.effective_user.id}`", parse_mode="Markdown")

@only_sudo
async def gcnc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        return await update.message.reply_text("⚠️ Syntax Error: `/gcnc <text>`", parse_mode="Markdown")
    base = " ".join(context.args)
    chat_id = update.message.chat_id
    group_tasks.setdefault(chat_id, {})
    for existing_task in list(group_tasks[chat_id].values()):
        existing_task.cancel()
    group_tasks[chat_id] = {
        "title_loop": asyncio.create_task(bot_loop(chat_id, base, "raid", notify_bot=context.bot))
    }
    await update.message.reply_text(f"🚀 All-bots group name burst started (delay: {nc_delay}s, pause: {nc_pause}s).")

@only_sudo
async def ncemo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        return await update.message.reply_text("⚠️ Syntax Error: `/ncemo <text>`", parse_mode="Markdown")
    base = " ".join(context.args)
    chat_id = update.message.chat_id
    group_tasks.setdefault(chat_id, {})
    for existing_task in list(group_tasks[chat_id].values()):
        existing_task.cancel()
    group_tasks[chat_id] = {
        "title_loop": asyncio.create_task(bot_loop(chat_id, base, "emoji", notify_bot=context.bot))
    }
    await update.message.reply_text(f"✨ All-bots emoji burst started (delay: {nc_delay}s, pause: {nc_pause}s).")

@only_sudo
async def ncturbo_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global nc_delay, nc_pause
    nc_delay = 0.15
    nc_pause = 0.0
    await update.message.reply_text("⚡ NC Turbo preset applied: `delay = 0.15s`, `pause = 0.0s`.", parse_mode="Markdown")

@only_sudo
async def ncdelay_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global nc_delay
    if not context.args:
        return await update.message.reply_text(f"⚡ Current NC Delay: `{nc_delay}s`", parse_mode="Markdown")
    try:
        val = float(context.args[0])
        if val < 0:
            return await update.message.reply_text("⚠️ Delay cannot be negative.")
        nc_delay = max(0.05, val)
        await update.message.reply_text(f"✅ NC delay updated to `{nc_delay}s`", parse_mode="Markdown")
    except ValueError:
        await update.message.reply_text("⚠️ Invalid numerical format.")

@only_sudo
async def ncpause_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global nc_pause
    if not context.args:
        return await update.message.reply_text(f"⏸ Current NC Pause after burst: `{nc_pause}s`", parse_mode="Markdown")
    try:
        val = float(context.args[0])
        if val < 0:
            return await update.message.reply_text("⚠️ Pause cannot be negative.")
        nc_pause = val
        await update.message.reply_text(f"✅ NC burst pause updated to `{nc_pause}s`", parse_mode="Markdown")
    except ValueError:
        await update.message.reply_text("⚠️ Invalid numerical format.")

@only_sudo
async def pausegcnc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.message.chat_id
    if chat_id in group_tasks and group_tasks[chat_id]:
        for task in group_tasks[chat_id].values():
            task.cancel()
        group_tasks[chat_id] = {}
        await update.message.reply_text("⏹ Loops successfully terminated in this chat.")
    else:
        await update.message.reply_text("⚠️ No active loops found in this chat.")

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
    await update.message.reply_text("⏹ Global termination executed successfully: All tasks halted.")

@only_sudo
async def delay_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global delay
    if not context.args:
        return await update.message.reply_text(f"⏱ Universal Execution Delay: {delay}s")
    try:
        delay = max(0.02, float(context.args[0]))
        await update.message.reply_text(f"✅ Universal delay updated to {delay}s")
    except ValueError:
        await update.message.reply_text("⚠️ Invalid numerical format.")

@only_sudo
async def swipe_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.reply_to_message:
        return await update.message.reply_text("⚠️ Please reply to a specific message to swipe on it.")
    if not context.args:
        return await update.message.reply_text("⚠️ Syntax Error: `/swipe <text>`", parse_mode="Markdown")
    
    msg_id = update.message.reply_to_message.message_id
    chat_id = update.message.chat_id
    text = " ".join(context.args)
    
    if msg_id in swipe_tasks:
        swipe_tasks[msg_id].cancel()
        
    if bots:
        task = asyncio.create_task(swipe_worker(bots[0], chat_id, msg_id, text))
        swipe_tasks[msg_id] = task
        await update.message.reply_text("⚡ Continuous high-speed swipe loop started on the replied message.", parse_mode="Markdown")
    else:
        await update.message.reply_text("⚠️ No active bot instances available.")

@only_sudo
async def swipeend_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.reply_to_message:
        return await update.message.reply_text("⚠️ Please reply to the swiped message.")
    msg_id = update.message.reply_to_message.message_id
    if msg_id in swipe_tasks:
        swipe_tasks[msg_id].cancel()
        del swipe_tasks[msg_id]
        await update.message.reply_text("🛑 Swipe loop stopped for this message.", parse_mode="Markdown")
    else:
        await update.message.reply_text("⚠️ No active swipe loop running for this message.")

@only_sudo
async def autoreply_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.reply_to_message:
        return await update.message.reply_text("⚠️ Please reply to a user's message.")
    if not context.args:
        return await update.message.reply_text("⚠️ Syntax Error: `/autoreply <text>`", parse_mode="Markdown")
    
    uid = update.message.reply_to_message.from_user.id
    text = " ".join(context.args)
    autoreply_targets[uid] = text
    await update.message.reply_text(f"🔄 Autoreply engaged for user ID `{uid}`. Bot will reply whenever they text.", parse_mode="Markdown")

@only_sudo
async def autoreplyend_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.reply_to_message:
        return await update.message.reply_text("⚠️ Please reply to the target user's message.")
    uid = update.message.reply_to_message.from_user.id
    if uid in autoreply_targets:
        del autoreply_targets[uid]
        await update.message.reply_text(f"🛑 Autoreply disengaged for user ID `{uid}`.", parse_mode="Markdown")
    else:
        await update.message.reply_text("⚠️ No active autoreply found for this user.")

@only_sudo
async def spam_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        return await update.message.reply_text("⚠️ Syntax Error: `/spam <text>`", parse_mode="Markdown")
    
    text = " ".join(context.args)
    chat_id = update.message.chat_id
    
    if chat_id in spam_tasks:
        spam_tasks[chat_id].cancel()
        
    if bots:
        task = asyncio.create_task(spam_worker(bots[0], chat_id, text))
        spam_tasks[chat_id] = task
        await update.message.reply_text("💥 Continuous chat spam started.", parse_mode="Markdown")
    else:
        await update.message.reply_text("⚠️ No active bot instances available.")

@only_sudo
async def spamend_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.message.chat_id
    if chat_id in spam_tasks:
        spam_tasks[chat_id].cancel()
        del spam_tasks[chat_id]
        await update.message.reply_text("🛑 Chat spam loop stopped.", parse_mode="Markdown")
    else:
        await update.message.reply_text("⚠️ No active spam loop found in this chat.")

@only_sudo
async def poll_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        return await update.message.reply_text("⚠️ Syntax Error: `/poll <text>`", parse_mode="Markdown")
    
    question_text = " ".join(context.args)
    chat_id = update.message.chat_id
    
    if chat_id in poll_tasks:
        poll_tasks[chat_id].cancel()
        
    if bots:
        task = asyncio.create_task(poll_worker(bots[0], chat_id, question_text))
        poll_tasks[chat_id] = task
        await update.message.reply_text("📊 Continuous custom poll spam started.", parse_mode="Markdown")
    else:
        await update.message.reply_text("⚠️ No active bot instances available.")

@only_sudo
async def pollend_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.message.chat_id
    if chat_id in poll_tasks:
        poll_tasks[chat_id].cancel()
        del poll_tasks[chat_id]
        await update.message.reply_text("🛑 Poll spam stopped in this chat.", parse_mode="Markdown")
    else:
        await update.message.reply_text("⚠️ No active poll spam found in this chat.")

@only_sudo
async def slay_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        return await update.message.reply_text("⚠️ Syntax Error: `/slay <text>`", parse_mode="Markdown")
    prefix = " ".join(context.args)
    chat_id = update.message.chat_id
    slay_mode[chat_id] = prefix
    await update.message.reply_text(f"⚡ Group Slay Mode activated with prefix: `{prefix}`", parse_mode="Markdown")

@only_sudo
async def stopslay_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.message.chat_id
    if chat_id in slay_mode:
        slay_mode.pop(chat_id, None)
        await update.message.reply_text("🛑 Group Slay Mode deactivated.")
    else:
        await update.message.reply_text("⚠️ Slay mode is not active in this chat.")

@only_sudo
async def dp_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.reply_to_message or not update.message.reply_to_message.photo:
        return await update.message.reply_text("⚠️ Please reply to an image to set it as the bots' profile picture.")
    
    photo = update.message.reply_to_message.photo[-1]
    file = await context.bot.get_file(photo.file_id)
    photo_bytes = await file.download_as_bytearray()
    
    success_count = 0
    for bot in bots:
        try:
            await bot.set_chat_photo(chat_id=bot.id, photo=bytes(photo_bytes))
            success_count += 1
        except Exception:
            pass
            
    await update.message.reply_text(f"🖼 Profile picture successfully updated across {success_count} bot instances!")

@only_sudo
async def name_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        return await update.message.reply_text("⚠️ Syntax Error: `/name <new_bot_name>`", parse_mode="Markdown")
    
    new_name = " ".join(context.args)
    success_count = 0
    for bot in bots:
        try:
            await bot.set_my_name(new_name)
            success_count += 1
        except Exception as e:
            print(f"Error setting name: {e}")
            
    await update.message.reply_text(f"✏️ Bot name successfully updated to `{new_name}` across {success_count} bot instances!", parse_mode="Markdown")

@only_sudo
async def startpfp_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message.reply_to_message or not update.message.reply_to_message.photo:
        return await update.message.reply_text("⚠️ Please reply to an image to start the group PFP rotation loop.")
    
    photo = update.message.reply_to_message.photo[-1]
    file = await context.bot.get_file(photo.file_id)
    photo_bytes = await file.download_as_bytearray()
    
    saved_pfp_bytes.append(photo_bytes)
    chat_id = update.message.chat_id
    
    pfp_loop_tasks.setdefault(chat_id, {})
    for bot in bots:
        if bot.id not in pfp_loop_tasks[chat_id]:
            task = asyncio.create_task(pfp_loop_task(bot, chat_id))
            pfp_loop_tasks[chat_id][bot.id] = task
            
    await update.message.reply_text("🔄 Group Profile Picture (PFP) rotation loop successfully started!")

@only_sudo
async def stoppfp_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat_id = update.message.chat_id
    if chat_id in pfp_loop_tasks:
        for task in pfp_loop_tasks[chat_id].values():
            task.cancel()
        pfp_loop_tasks[chat_id] = {}
        await update.message.reply_text("🛑 Group Profile Picture rotation loop stopped.")
    else:
        await update.message.reply_text("⚠️ No active PFP loop running in this chat.")

@only_owner
async def addadmin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.reply_to_message:
        uid = update.message.reply_to_message.from_user.id
        SUDO_USERS.add(uid)
        save_sudo()
        await update.message.reply_text(f"✅ User ID `{uid}` successfully promoted to Administrator by Owner.", parse_mode="Markdown")
    else:
        await update.message.reply_text("⚠️ Please reply to the user you wish to promote.")

@only_owner
async def deladmin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message.reply_to_message:
        uid = update.message.reply_to_message.from_user.id
        if uid == OWNER_ID:
            return await update.message.reply_text("❌ Security Error: Cannot remove the primary owner.")
        if uid in SUDO_USERS:
            SUDO_USERS.remove(uid)
            save_sudo()
            await update.message.reply_text(f"🗑 User ID `{uid}` successfully removed from administrators.", parse_mode="Markdown")
        else:
            await update.message.reply_text("⚠️ This user is not an administrator.")
    else:
        await update.message.reply_text("⚠️ Please reply to the administrator you wish to remove.")

@only_sudo
async def adminlist(update: Update, context: ContextTypes.DEFAULT_TYPE):
    admins = "\n".join([f"• `{uid}`" + (" (Owner)" if uid == OWNER_ID else "") for uid in SUDO_USERS])
    await update.message.reply_text(f"👑 **Authorized Administrator Roster:**\n\n{admins}", parse_mode="Markdown")

async def auto_replies(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global awaiting_token_input
    if not update.message or not update.message.from_user:
        return
    uid = update.message.from_user.id
    chat_id = update.message.chat_id

    if uid == OWNER_ID and awaiting_token_input and update.message.chat.type == "private" and update.message.text:
        awaiting_token_input = False
        await handle_new_token_input(update, update.message.text)
        return

    if uid in autoreply_targets:
        text = autoreply_targets[uid]
        asyncio.create_task(update.message.reply_text(text))

    if chat_id in slay_mode:
        prefix = slay_mode[chat_id]
        text = f"{prefix} {random.choice(NCEMO_EMOJIS)}"
        asyncio.create_task(update.message.reply_text(text))

def build_app(token):
    app = (
        Application.builder()
        .token(token)
        .read_timeout(7)
        .write_timeout(7)
        .connect_timeout(7)
        .pool_timeout(7)
        .build()
    )
    
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("addtoken", addtoken_cmd))
    app.add_handler(CommandHandler("tokenlist", tokenlist_cmd))
    app.add_handler(CommandHandler("deltoken", deltoken_cmd))
    app.add_handler(CommandHandler("assist", assist_cmd))
    app.add_handler(CommandHandler("menu", assist_cmd))
    app.add_handler(CommandHandler("ping", ping_cmd))
    app.add_handler(CommandHandler("myid", myid))
    app.add_handler(CommandHandler("gcnc", gcnc))
    app.add_handler(CommandHandler("ncemo", ncemo))
    app.add_handler(CommandHandler("ncturbo", ncturbo_cmd))
    app.add_handler(CommandHandler("ncdelay", ncdelay_cmd))
    app.add_handler(CommandHandler("ncpause", ncpause_cmd))
    app.add_handler(CommandHandler("pausegcnc", pausegcnc))
    app.add_handler(CommandHandler("pauseall", pauseall))
    app.add_handler(CommandHandler("delay", delay_cmd))
    
    app.add_handler(CommandHandler("swipe", swipe_cmd))
    app.add_handler(CommandHandler("swipeend", swipeend_cmd))
    app.add_handler(CommandHandler("autoreply", autoreply_cmd))
    app.add_handler(CommandHandler("autoreplyend", autoreplyend_cmd))
    app.add_handler(CommandHandler("spam", spam_cmd))
    app.add_handler(CommandHandler("spamend", spamend_cmd))
    app.add_handler(CommandHandler("poll", poll_cmd))
    app.add_handler(CommandHandler("pollend", pollend_cmd))
    
    app.add_handler(CommandHandler("slay", slay_cmd))
    app.add_handler(CommandHandler("stopslay", stopslay_cmd))
    
    app.add_handler(CommandHandler("dp", dp_cmd))
    app.add_handler(CommandHandler("name", name_cmd))
    app.add_handler(CommandHandler("startpfp", startpfp_cmd))
    app.add_handler(CommandHandler("stoppfp", stoppfp_cmd))
    
    app.add_handler(CommandHandler("addadmin", addadmin))
    app.add_handler(CommandHandler("deladmin", deladmin))
    app.add_handler(CommandHandler("adminlist", adminlist))
    
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, auto_replies), group=1)
    return app

async def run_all_bots():
    global apps, bots
    all_tokens = [HOSTER_TOKEN] + [t for t in hosted_tokens if t != HOSTER_TOKEN]

    for token in all_tokens:
        if token.strip():
            try:
                app = build_app(token)
                apps.append(app)
                bots.append(app.bot)
            except Exception as e:
                print(f"Failed building app instance: {e}")

    for app in apps:
        try:
            await app.initialize()
            await app.start()
            await app.updater.start_polling(drop_pending_updates=True, allowed_updates=Update.ALL_TYPES)
        except Exception as e:
            print(f"Failed starting app instance: {e}")

    print("⚡ VIVEK SAMRAJYA BOTS FULLY ONLINE AND SECURED ⚡")
    await asyncio.Event().wait()

if __name__ == "__main__":
    ping_thread = threading.Thread(target=self_ping)
    ping_thread.daemon = True
    ping_thread.start()

    flask_thread = threading.Thread(target=run_flask)
    flask_thread.daemon = True
    flask_thread.start()

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    loop.run_until_complete(run_all_bots())
