import asyncio
import random
import uuid
import os
import json
from instagrapi import Client
from instagrapi.exceptions import LoginRequired, RateLimitError

# ================= ACCOUNT CONFIG =================

USERNAME = "hamster.35062123"
PASSWORD = "vivu09"

SESSION_FILE = f"session_{USERNAME}.json"

# ================= DELAYS =================

MSG_DELAY = 32        # delay between sending messages
GROUP_DELAY = 2      # delay between processing groups
ERROR_COOLDOWN = 3   # delay on error

# ================= FILES =================

MESSAGE_FILE = "message.txt"
TITLE_FILE = "nc.txt"

DOC_ID = "29088580780787855"
IG_APP_ID = "936619743392459"

# ================= LOAD FILES =================

def load_lines(path):
    if not os.path.exists(path):
        print(f"❌ File missing: {path}")
        exit()
    with open(path, "r", encoding="utf-8") as f:
        return [x.strip() for x in f if x.strip()]

MESSAGES = load_lines(MESSAGE_FILE)
TITLES = load_lines(TITLE_FILE)

# ================= LOG COLORS =================

GREEN = "\033[92m"
CYAN = "\033[96m"
RED = "\033[91m"
YELLOW = "\033[93m"
RESET = "\033[0m"

def log_ok(msg): print(f"{GREEN}{msg}{RESET}")
def log_info(msg): print(f"{CYAN}{msg}{RESET}")
def log_warn(msg): print(f"{YELLOW}{msg}{RESET}")
def log_err(msg): print(f"{RED}{msg}{RESET}")

# ================= CLIENT =================

cl = Client()
login_lock = asyncio.Lock()

# Optional: Set a proxy if needed
# PROXY = "http://ip:port"
# cl.set_proxy(PROXY)

# ================= DEVICE FINGERPRINT =================

def setup_mobile_fingerprint():
    cl.set_user_agent(
        "Instagram 312.0.0.22.114 Android "
        "(33/13; 420dpi; 1080x2400; OnePlus; "
        "GM1913; OnePlus7Pro; qcom; en_US)"
    )
    cl.set_locale("en_US")
    cl.set_country_code(1)
    cl.set_timezone_offset(-18000)

    uuids = {
        "phone_id": str(uuid.uuid4()),
        "uuid": str(uuid.uuid4()),
        "client_session_id": str(uuid.uuid4()),
        "advertising_id": str(uuid.uuid4()),
        "device_id": "android-" + uuid.uuid4().hex[:16]
    }
    cl.set_uuids(uuids)

    cl.private.headers.update({
        "X-IG-App-ID": IG_APP_ID,
        "X-IG-Device-ID": uuids["uuid"],
        "X-IG-Android-ID": uuids["device_id"],
        "X-IG-Timezone-Offset": "-18000",
        "Accept-Language": "en-US",
        "Connection": "keep-alive"
    })

# ================= LOGIN =================

async def login():
    async with login_lock:
        if os.path.exists(SESSION_FILE):
            try:
                cl.load_settings(SESSION_FILE)
                cl.login(USERNAME, PASSWORD)
                cl.get_timeline_feed()
                log_ok(f"✅ Logged in using session → {SESSION_FILE}")
                return
            except Exception:
                log_warn("⚠️ Session invalid, doing fresh login")

        cl.login(USERNAME, PASSWORD)
        cl.dump_settings(SESSION_FILE)
        log_ok(f"✅ Fresh login, session saved → {SESSION_FILE}")

# ================= FETCH GROUPS =================

def fetch_group_threads():
    log_info("📡 Fetching group threads")
    threads = cl.direct_threads(amount=100)

    group_ids = [
        t.id for t in threads
        if getattr(t, "is_group", False) and len(t.users) >= 2
    ]

    log_ok(f"✅ Found {len(group_ids)} groups")
    return group_ids

# ================= ASYNC HELPER =================

async def api_call(func, *args, **kwargs):
    return await asyncio.to_thread(func, *args, **kwargs)

# ================= RENAME THREAD =================

def graphql_rename(thread_id, title):
    csrf = cl.private.cookies.get("csrftoken", "")
    cl.private.headers.update({
        "X-CSRFToken": csrf,
        "Referer": f"https://www.instagram.com/direct/t/{thread_id}/"
    })

    payload = {
        "doc_id": DOC_ID,
        "variables": json.dumps({
            "thread_fbid": str(thread_id),
            "new_title": title
        })
    }

    r = cl.private.post(
        "https://www.instagram.com/api/graphql/",
        data=payload,
        timeout=10
    )
    return r.status_code == 200

def rename_thread(thread_id, title):
    try:
        cl.private_request(
            f"direct_v2/threads/{thread_id}/update_title/",
            data={"title": title}
        )
        return True
    except RateLimitError:
        return graphql_rename(thread_id, title)
    except Exception as e:
        if "rate" in str(e).lower():
            return graphql_rename(thread_id, title)
        return False

# ================= MAIN LOGIC =================

async def process_groups(group_ids):
    log_info("🚀 Processing groups (message → name change)")

    for gid in group_ids:
        try:
            # SEND MESSAGE
            msg = random.choice(MESSAGES)
            await api_call(cl.direct_send, msg, thread_ids=[gid])
            log_ok(f"📨 Message sent → {gid}")

            await asyncio.sleep(MSG_DELAY)

            # CHANGE NAME
            title = random.choice(TITLES)
            success = await api_call(rename_thread, gid, title)

            if success:
                log_ok(f"📝 Name changed → {title}")
            else:
                log_warn(f"⚠️ Name change failed → {gid}")

            await asyncio.sleep(GROUP_DELAY)

        except LoginRequired:
            log_warn("🔐 Login required again")
            await login()

        except Exception as e:
            log_err(f"[ERROR] {gid} → {e}")
            await asyncio.sleep(ERROR_COOLDOWN)

    log_ok("✅ All groups processed in this cycle")

# ================= RUN WITH LOOP =================

async def main():
    setup_mobile_fingerprint()
    await login()

    while True:  # 🔁 Infinite loop
        groups = fetch_group_threads()

        if not groups:
            log_warn("⚠️ No groups found, waiting 120 sec before retry")
        else:
            log_info("🚀 Starting full group cycle (1 by 1)")
            await process_groups(groups)

        log_info("⏱ Full cycle complete → waiting 120 sec before restarting")
        await asyncio.sleep(120)

# ================= START SCRIPT =================

asyncio.run(main())
