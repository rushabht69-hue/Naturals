#!/usr/bin/env python3
"""
Naturals First — Santa Catch 24/7 Multi-User Telegram Bot
- Multiple numbers per Telegram chat
- User-block scheduling: finish ALL plays for user 1, then user 2 ...
- Global admin stats as BUTTON (admin sees extra button)
- Remove number UI with confirmation
- All options are buttons — no commands to type
- Quiet worker loop with once-per-minute idle diagnostics
"""

import os
import sys
import json
import time
import uuid
import random
import sqlite3
import threading
import traceback
from datetime import datetime

import requests
import telebot
from telebot import types

# ═══════════════════════════ CONFIG ═══════════════════════════
BOT_TOKEN = os.environ.get(
    "BOT_TOKEN",
    "9229948103:AAF-YQmW89XIYs0elO4E1kiTLB9NUNIsqzg"
)

API_BASE       = "https://api.famepilot.com"
WEB_ORIGIN     = "https://rewards.naturalicecreams.in"
LOYALTY_DOMAIN = "rewards.naturalicecreams.in"
MIN_SCORE      = 100
HOURLY_LIMIT   = 10
PLAY_WAIT_MIN  = 30.8
PLAY_WAIT_MAX  = 31.8
OTP_COOLDOWN   = 20

# ═══════════════════════════ ADMIN CONFIG ═════════════════════
DEFAULT_ADMIN_ID = 5177144784

_admin_env = os.environ.get("ADMIN_ID", "").strip()
ADMIN_IDS = {DEFAULT_ADMIN_ID}
if _admin_env:
    for _x in _admin_env.replace(" ", "").split(","):
        if _x.isdigit():
            ADMIN_IDS.add(int(_x))

def is_admin(chat_id):
    return chat_id in ADMIN_IDS

_env_db = os.environ.get("DB_PATH")
if _env_db:
    DB_PATH = _env_db
elif os.path.isdir("/data") and os.access("/data", os.W_OK):
    DB_PATH = "/data/naturals_bot.db"
else:
    DB_PATH = "naturals_bot.db"

HEADERS_BASE = {
    "accept": "*/*",
    "accept-encoding": "gzip, deflate",
    "accept-language": "en-IN,en-GB;q=0.9,en-US;q=0.8,en;q=0.7",
    "content-type": "application/json",
    "origin": WEB_ORIGIN,
    "referer": WEB_ORIGIN + "/",
    "sec-ch-ua": '"Mises";v="141", "Not?A_Brand";v="8", "Chromium";v="141"',
    "sec-ch-ua-mobile": "?1",
    "sec-ch-ua-platform": '"Android"',
    "sec-fetch-dest": "empty",
    "sec-fetch-mode": "cors",
    "sec-fetch-site": "cross-site",
    "user-agent": ("Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"),
    "x-loyalty-domain": LOYALTY_DOMAIN,
}

def log(msg):
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"[{ts}] {msg}", flush=True)

# ═══════════════════════════ UNICODE FONTS ════════════════════
def ufont(text):
    out = []
    for ch in str(text):
        o = ord(ch)
        if 65 <= o <= 90:
            out.append(chr(0x1D5D4 + (o - 65)))
        elif 97 <= o <= 122:
            out.append(chr(0x1D5EE + (o - 97)))
        elif 48 <= o <= 57:
            out.append(chr(0x1D7EC + (o - 48)))
        else:
            out.append(ch)
    return "".join(out)

def progress_bar(done, total, size=10):
    if total <= 0:
        return "⬜" * size
    filled = int(round(size * min(done, total) / total))
    return "🟩" * filled + "⬜" * (size - filled)

# ═══════════════════════════ DATABASE ═════════════════════════
_db_lock = threading.RLock()

def db_conn():
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
    except Exception:
        pass
    return conn

def init_db():
    with _db_lock:
        conn = db_conn()
        conn.execute("""
        CREATE TABLE IF NOT EXISTS accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            phone TEXT UNIQUE,
            token TEXT,
            cookies TEXT,
            device_id TEXT,
            balance REAL DEFAULT 0,
            total_claimed REAL DEFAULT 0,
            session_valid INTEGER DEFAULT 1,
            auto_play INTEGER DEFAULT 1,
            last_error TEXT,
            last_login_ts REAL DEFAULT 0,
            cooldown_until REAL DEFAULT 0,
            status_msg_id INTEGER,
            created_at REAL,
            updated_at REAL
        )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_accounts_user ON accounts(user_id)")

        conn.execute("""
        CREATE TABLE IF NOT EXISTS plays (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            account_id INTEGER,
            user_id INTEGER,
            phone TEXT,
            score INTEGER,
            points REAL,
            status TEXT,
            ts REAL
        )
        """)
        cols = [r[1] for r in conn.execute("PRAGMA table_info(plays)").fetchall()]
        if "account_id" not in cols:
            try:
                conn.execute("ALTER TABLE plays ADD COLUMN account_id INTEGER")
            except Exception:
                pass

        conn.execute("CREATE INDEX IF NOT EXISTS idx_plays_ts ON plays(ts)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_plays_account_ts ON plays(account_id, ts)")

        try:
            old = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='users'").fetchone()
            if old:
                cnt = conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
                if cnt == 0:
                    rows = conn.execute("SELECT * FROM users").fetchall()
                    for r in rows:
                        d = dict(r)
                        conn.execute("""
                            INSERT INTO accounts (user_id, phone, token, cookies, device_id,
                            balance, total_claimed, session_valid, auto_play, last_error,
                            last_login_ts, cooldown_until, created_at, updated_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """, (
                            d.get("user_id"), d.get("phone"), d.get("token"), d.get("cookies"),
                            d.get("device_id"), d.get("balance", 0), d.get("total_claimed", 0),
                            d.get("session_valid", 1), d.get("auto_play", 1), d.get("last_error"),
                            d.get("last_login_ts", 0), d.get("cooldown_until", 0),
                            d.get("created_at"), d.get("updated_at")
                        ))
                    conn.execute("""
                        UPDATE plays SET account_id = (
                            SELECT id FROM accounts
                            WHERE accounts.user_id = plays.user_id AND accounts.phone = plays.phone
                        ) WHERE account_id IS NULL
                    """)
                    conn.commit()
        except Exception as e:
            log(f"migration error: {e}")

        conn.commit()
        conn.close()

def db_get_accounts_by_user(user_id):
    with _db_lock:
        conn = db_conn()
        rows = conn.execute("SELECT * FROM accounts WHERE user_id=? ORDER BY id ASC", (user_id,)).fetchall()
        conn.close()
        return [dict(r) for r in rows]

def db_get_account(account_id):
    with _db_lock:
        conn = db_conn()
        row = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
        conn.close()
        return dict(row) if row else None

def db_get_account_by_phone(phone):
    with _db_lock:
        conn = db_conn()
        row = conn.execute("SELECT * FROM accounts WHERE phone=?", (phone,)).fetchone()
        conn.close()
        return dict(row) if row else None

def db_add_or_update_account(user_id, phone, token, cookies, device_id):
    now = time.time()
    cookies_json = json.dumps(cookies)
    with _db_lock:
        conn = db_conn()
        existing = conn.execute("SELECT id, user_id FROM accounts WHERE phone=?", (phone,)).fetchone()
        if existing:
            if existing["user_id"] != user_id:
                conn.close()
                return False, "This number is already linked to another user."
            conn.execute("""
                UPDATE accounts SET token=?, cookies=?, device_id=?, session_valid=1,
                last_error=NULL, last_login_ts=?, cooldown_until=0, updated_at=?
                WHERE id=?
            """, (token, cookies_json, device_id, now, now, existing["id"]))
            acc_id = existing["id"]
        else:
            cur = conn.execute("""
                INSERT INTO accounts (user_id, phone, token, cookies, device_id,
                session_valid, auto_play, last_login_ts, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, 1, 1, ?, ?, ?)
            """, (user_id, phone, token, cookies_json, device_id, now, now, now))
            acc_id = cur.lastrowid
        conn.commit()
        conn.close()
        return True, acc_id

def db_delete_account(account_id):
    with _db_lock:
        conn = db_conn()
        row = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
        conn.execute("DELETE FROM accounts WHERE id=?", (account_id,))
        conn.commit()
        conn.close()
        return dict(row) if row else None

def db_update_balance(account_id, balance):
    with _db_lock:
        conn = db_conn()
        conn.execute("UPDATE accounts SET balance=?, updated_at=? WHERE id=?",
                     (float(balance), time.time(), account_id))
        conn.commit()
        conn.close()

def db_add_claimed(account_id, points):
    with _db_lock:
        conn = db_conn()
        conn.execute("UPDATE accounts SET total_claimed = total_claimed + ?, updated_at=? WHERE id=?",
                     (float(points), time.time(), account_id))
        conn.commit()
        conn.close()

def db_mark_session_invalid(account_id, reason="", expected_token=None):
    with _db_lock:
        conn = db_conn()
        if expected_token:
            row = conn.execute("SELECT token FROM accounts WHERE id=?", (account_id,)).fetchone()
            if not row or row["token"] != expected_token:
                conn.close()
                return False
        conn.execute("UPDATE accounts SET session_valid=0, last_error=?, updated_at=? WHERE id=?",
                     (str(reason)[:200], time.time(), account_id))
        conn.commit()
        conn.close()
        return True

def db_set_cooldown(account_id, seconds):
    until = time.time() + seconds
    with _db_lock:
        conn = db_conn()
        conn.execute("UPDATE accounts SET cooldown_until=?, updated_at=? WHERE id=?",
                     (until, time.time(), account_id))
        conn.commit()
        conn.close()

def db_toggle_auto_for_user(user_id):
    with _db_lock:
        conn = db_conn()
        rows = conn.execute("SELECT id, auto_play FROM accounts WHERE user_id=?", (user_id,)).fetchall()
        if not rows:
            conn.close()
            return None
        all_on = all(r["auto_play"] for r in rows)
        new_val = 0 if all_on else 1
        conn.execute("UPDATE accounts SET auto_play=?, updated_at=? WHERE user_id=?",
                     (new_val, time.time(), user_id))
        conn.commit()
        conn.close()
        return new_val

def db_log_play(account_id, user_id, phone, score, points, status):
    with _db_lock:
        conn = db_conn()
        conn.execute("""
            INSERT INTO plays (account_id, user_id, phone, score, points, status, ts)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (account_id, user_id, phone, int(score or 0), float(points or 0), status, time.time()))
        conn.commit()
        conn.close()

def db_plays_last_hour(account_id):
    since = time.time() - 3600
    with _db_lock:
        conn = db_conn()
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM plays WHERE account_id=? AND ts>=? AND status='ok'",
            (account_id, since)
        ).fetchone()
        conn.close()
        return row["c"] if row else 0

def db_oldest_play_in_last_hour(account_id):
    since = time.time() - 3600
    with _db_lock:
        conn = db_conn()
        row = conn.execute(
            "SELECT MIN(ts) AS t FROM plays WHERE account_id=? AND ts>=? AND status='ok'",
            (account_id, since)
        ).fetchone()
        conn.close()
        return float(row["t"]) if row and row["t"] else None

def db_claimed_last_5h(account_id):
    since = time.time() - 5 * 3600
    with _db_lock:
        conn = db_conn()
        row = conn.execute(
            "SELECT COALESCE(SUM(points),0) AS s FROM plays WHERE account_id=? AND ts>=?",
            (account_id, since)
        ).fetchone()
        conn.close()
        return float(row["s"]) if row else 0.0

def db_get_active_accounts():
    with _db_lock:
        conn = db_conn()
        rows = conn.execute(
            "SELECT * FROM accounts WHERE session_valid=1 AND auto_play=1 ORDER BY id ASC"
        ).fetchall()
        conn.close()
        return [dict(r) for r in rows]

def db_set_status_msg_id(account_id, msg_id):
    with _db_lock:
        conn = db_conn()
        conn.execute("UPDATE accounts SET status_msg_id=? WHERE id=?", (msg_id, account_id))
        conn.commit()
        conn.close()

def db_global_stats():
    now = time.time()
    since_1h = now - 3600
    since_24h = now - 86400
    with _db_lock:
        conn = db_conn()

        total_users = conn.execute(
            "SELECT COUNT(DISTINCT user_id) FROM accounts"
        ).fetchone()[0]
        total_accounts = conn.execute(
            "SELECT COUNT(*) FROM accounts"
        ).fetchone()[0]
        active_accounts = conn.execute(
            "SELECT COUNT(*) FROM accounts WHERE session_valid=1 AND auto_play=1"
        ).fetchone()[0]
        paused_accounts = conn.execute(
            "SELECT COUNT(*) FROM accounts WHERE session_valid=1 AND auto_play=0"
        ).fetchone()[0]
        expired_accounts = conn.execute(
            "SELECT COUNT(*) FROM accounts WHERE session_valid=0"
        ).fetchone()[0]

        plays_1h = conn.execute(
            "SELECT COUNT(*) FROM plays WHERE ts>=? AND status='ok'", (since_1h,)
        ).fetchone()[0]
        pts_1h = conn.execute(
            "SELECT COALESCE(SUM(points),0) FROM plays WHERE ts>=? AND status='ok'", (since_1h,)
        ).fetchone()[0]
        plays_24h = conn.execute(
            "SELECT COUNT(*) FROM plays WHERE ts>=? AND status='ok'", (since_24h,)
        ).fetchone()[0]
        pts_24h = conn.execute(
            "SELECT COALESCE(SUM(points),0) FROM plays WHERE ts>=? AND status='ok'", (since_24h,)
        ).fetchone()[0]
        plays_total = conn.execute(
            "SELECT COUNT(*) FROM plays WHERE status='ok'"
        ).fetchone()[0]
        pts_total = conn.execute(
            "SELECT COALESCE(SUM(points),0) FROM plays WHERE status='ok'"
        ).fetchone()[0]
        balance_total = conn.execute(
            "SELECT COALESCE(SUM(balance),0) FROM accounts WHERE session_valid=1"
        ).fetchone()[0]

        playing_now = conn.execute(
            "SELECT COUNT(DISTINCT p.account_id) FROM plays p "
            "INNER JOIN accounts a ON a.id = p.account_id "
            "WHERE p.ts>=? AND p.status='ok' AND a.session_valid=1 AND a.auto_play=1",
            (now - 120,)
        ).fetchone()[0]

        user_rows = conn.execute("""
            SELECT user_id,
                   COUNT(*) AS acc_cnt,
                   SUM(CASE WHEN session_valid=1 AND auto_play=1 THEN 1 ELSE 0 END) AS active_cnt,
                   COALESCE(SUM(balance),0) AS bal
            FROM accounts
            GROUP BY user_id
            ORDER BY acc_cnt DESC, user_id ASC
            LIMIT 15
        """).fetchall()
        per_user = [dict(r) for r in user_rows]

        conn.close()

    return {
        "total_users": total_users,
        "total_accounts": total_accounts,
        "active_accounts": active_accounts,
        "paused_accounts": paused_accounts,
        "expired_accounts": expired_accounts,
        "plays_1h": plays_1h, "pts_1h": float(pts_1h or 0),
        "plays_24h": plays_24h, "pts_24h": float(pts_24h or 0),
        "plays_total": plays_total, "pts_total": float(pts_total or 0),
        "balance_total": float(balance_total or 0),
        "playing_now": playing_now,
        "per_user": per_user,
    }

# ═══════════════════════════ FAME API ═════════════════════════
def build_headers(user_state):
    h = dict(HEADERS_BASE)
    h["x-device-id"] = user_state.get("device_id") or str(uuid.uuid4())
    if user_state.get("token"):
        h["authorization"] = f"Bearer {user_state['token']}"
    cookies_raw = user_state.get("cookies")
    if cookies_raw:
        try:
            cookies = json.loads(cookies_raw) if isinstance(cookies_raw, str) else cookies_raw
            if isinstance(cookies, list) and cookies:
                h["cookie"] = "; ".join(f"{c['name']}={c['value']}" for c in cookies)
        except Exception:
            pass
    return h

def decode_response(r):
    try:
        d = r.json()
        if isinstance(d, dict):
            d["_status"] = r.status_code
            return d
    except Exception:
        pass
    raw = r.content
    try:
        d = json.loads(raw.decode("utf-8", errors="replace"))
        if isinstance(d, dict):
            d["_status"] = r.status_code
            return d
    except Exception:
        pass
    return {"_status": r.status_code, "_raw": raw[:400].decode("utf-8", errors="replace")}

def is_auth_error(resp):
    if not isinstance(resp, dict):
        return False
    if resp.get("_status") == 401:
        return True
    if resp.get("success") is False:
        code = str(resp.get("code") or "").lower()
        msg = str(resp.get("message") or resp.get("error") or "").lower()
        if any(x in code for x in ("unauth", "token_expired", "invalid_token",
                                   "session_expired", "login_required", "auth_expired")):
            return True
        if any(x in msg for x in ("unauthorized", "token expired", "invalid token",
                                  "login again", "session expired", "please login")):
            return True
    return False

def api_request(session, method, path, user_state, json_body=None, timeout=25):
    url = API_BASE + path
    headers = build_headers(user_state)
    for attempt in range(1, 4):
        try:
            r = session.request(method, url, headers=headers, json=json_body,
                                timeout=timeout, proxies={"http": None, "https": None})
            if r.status_code == 429 and attempt < 3:
                time.sleep(2.0 * attempt + random.uniform(0, 0.5))
                continue
            if r.status_code in (500, 502, 503, 504) and attempt < 3:
                time.sleep(1.5 * attempt)
                continue
            return decode_response(r)
        except Exception as e:
            if attempt == 3:
                return {"_status": 0, "_error": str(e)[:160]}
            time.sleep(1.2 * attempt)
    return {"_status": 0, "_error": "max retries"}

def generate_plausible_stats(cfg):
    cfg = cfg or {}
    max_stack = int(cfg.get("max_stack", 4) or 4)
    combo_step = int(cfg.get("combo_step", 4) or 4)
    pts = cfg.get("points") or {}
    p_scoop = float(pts.get("scoop", 1))
    p_gold  = float(pts.get("gold", 2))
    p_coal  = float(pts.get("coal", -1.5))
    p_serve = float(pts.get("serve", 10))

    serves = random.randint(7, 9)
    total_catches = serves * max_stack
    golds = random.randint(1, 2)
    scoops = total_catches - golds
    coal_hits = random.randint(0, 1)
    misses = random.randint(22, 30)
    top_streak = min(random.randint(8, 12), total_catches)

    base = scoops * p_scoop + golds * p_gold + serves * p_serve + coal_hits * p_coal
    combo_bonus = sum(i // combo_step for i in range(top_streak)) + golds * 2
    score = int(round(base + combo_bonus))
    if score < MIN_SCORE + 2:
        score = MIN_SCORE + 5

    return {
        "score": score, "scoops": int(scoops), "golds": int(golds),
        "coal_hits": int(coal_hits), "serves": int(serves),
        "top_streak": int(top_streak), "misses": int(misses),
    }

# ═══════════════════════════ TELEGRAM BOT ═════════════════════
bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")

pending = {}
pending_lock = threading.Lock()

otp_cooldown_lock = threading.Lock()
otp_last_request = {}

BTN_STATS   = ufont("📊 Stats")
BTN_LOGIN   = ufont("🔐 Login / Add Number")
BTN_REFRESH = ufont("🔄 Refresh Balance")
BTN_AUTO    = ufont("⏯ Autoplay")
BTN_REMOVE  = ufont("🗑 Remove Number")
BTN_CANCEL  = ufont("❌ Cancel")
BTN_GSTATS  = ufont("🌐 Global Stats")

def kb_main(chat_id=None):
    k = types.ReplyKeyboardMarkup(resize_keyboard=True)
    k.row(BTN_STATS, BTN_REFRESH)
    k.row(BTN_LOGIN, BTN_AUTO)
    k.row(BTN_REMOVE)
    if chat_id and is_admin(chat_id):
        k.row(BTN_GSTATS)
    return k

def kb_cancel():
    k = types.ReplyKeyboardMarkup(resize_keyboard=True)
    k.row(BTN_CANCEL)
    return k

def mask_phone(phone):
    phone = "".join(ch for ch in str(phone or "") if ch.isdigit())
    if len(phone) >= 10:
        return phone[:2] + "••••••" + phone[-2:]
    return "•••"

def send(chat_id, text, kb=None):
    try:
        return bot.send_message(chat_id, text, reply_markup=kb, disable_web_page_preview=True)
    except Exception as e:
        log(f"send error {chat_id}: {e}")
        return None

def edit_msg(chat_id, msg_id, text):
    if not msg_id:
        return
    try:
        bot.edit_message_text(text, chat_id=chat_id, message_id=msg_id,
                              disable_web_page_preview=True)
    except Exception:
        pass

def clear_pending(chat_id):
    with pending_lock:
        pending.pop(chat_id, None)

def notify_expired(user_id, phone, msg_id=None):
    text = (
        "╔══════════════════════╗\n"
        "   ⚠️  𝕊𝕖𝕤𝕤𝕚𝕠𝕟 𝔼𝕩𝕡𝕚𝕣𝕖𝕕  ⚠️\n"
        "╚══════════════════════╝\n\n"
        f"📱 <code>{mask_phone(phone)}</code> session has expired.\n"
        "🔐 Tap <b>🔐 𝕃𝕠𝕘𝕚𝕟 / 𝔸𝕕𝕕 ℕ𝕦𝕞𝕓𝕖𝕣</b> to re-login and keep earning."
    )
    if msg_id:
        edit_msg(user_id, msg_id, text)
    else:
        send(user_id, text, kb_main(user_id))

# ═══════════════════════════ UI HELPERS ═══════════════════════
def format_account_stats(acc):
    used_hr = db_plays_last_hour(acc["id"])
    remaining = max(0, HOURLY_LIMIT - used_hr)
    claimed_5h = db_claimed_last_5h(acc["id"])
    oldest = db_oldest_play_in_last_hour(acc["id"])
    if remaining == 0 and oldest:
        reset_in = max(0, int((oldest + 3600) - time.time()))
        reset_txt = f"⏳ Next slot: <b>{reset_in//60}m {reset_in%60}s</b>"
    else:
        reset_txt = f"✅ <b>{remaining}</b> play(s) ready in next cycle"
    bal = float(acc.get("balance") or 0)
    claimed = float(acc.get("total_claimed") or 0)
    status = "🟢 𝔸𝕔𝕥𝕚𝕧𝕖" if acc.get("session_valid") else "🔴 𝔼𝕩𝖕𝖎𝖗𝖊𝖉"
    auto = "🟢 𝕆ℕ" if acc.get("auto_play") else "🔴 𝕆𝔽𝔽"
    bar = progress_bar(used_hr, HOURLY_LIMIT)
    text = (
        f"📱 𝕹𝖚𝖒𝖇𝖊𝖗 : <code>{mask_phone(acc.get('phone'))}</code>\n"
        f"🔐 𝕾𝖊𝖘𝖘𝖎𝖔𝖓 : {status}\n"
        f"⏯ 𝔸𝕦𝕥𝕡𝕝𝖆𝖞 : {auto}\n"
        "────────────────────────\n"
        f"💳 𝔹𝕒𝕝𝕒𝕟𝕔𝕖 : <b>{bal:.0f} pts</b> <i>(₹{bal/100:.2f})</i>\n"
        f"🏆 𝕮𝖑𝖆𝖎𝖒𝖊𝖉 𝕓𝕠𝖙 : <b>{claimed:.0f} pts</b> <i>(₹{claimed/100:.2f})</i>\n"
        f"🕒 𝕃𝖆𝖘𝖙 𝟝𝖍 : <b>{claimed_5h:.0f} pts</b> <i>(₹{claimed_5h/100:.2f})</i>\n"
        "────────────────────────\n"
        f"⏱ 𝕳𝖔𝖚𝖗𝖑𝖞 : {bar} <b>{used_hr}/{HOURLY_LIMIT}</b>\n"
        f"{reset_txt}"
    )
    if acc.get("last_error"):
        text += f"\n\n⚠️ <i>{str(acc['last_error'])[:100]}</i>"
    return text

def update_account_status(acc, text):
    user_id = acc["user_id"]
    phone = acc["phone"]
    msg_id = acc.get("status_msg_id")
    body = (
        "╔══════════════════════╗\n"
        f"  🎄 {ufont('Santa Catch')}\n"
        "╚══════════════════════╝\n\n"
        f"📱 <code>{mask_phone(phone)}</code>\n"
        f"{text}"
    )
    if msg_id:
        try:
            bot.edit_message_text(body, chat_id=user_id, message_id=msg_id,
                                  disable_web_page_preview=True)
            return
        except Exception:
            pass
    m = send(user_id, body, None)
    if m:
        db_set_status_msg_id(acc["id"], m.message_id)
        acc["status_msg_id"] = m.message_id

# ═══════════════════════════ BUTTON HANDLERS ══════════════════
def fn_login_start(m):
    with otp_cooldown_lock:
        keys_to_remove = [k for k in otp_last_request if k[0] == m.chat.id]
        for k in keys_to_remove:
            otp_last_request.pop(k, None)
    with pending_lock:
        pending[m.chat.id] = {"stage": "phone", "ts": time.time()}
    send(m.chat.id,
         "╭──────────────────────╮\n"
         f"  🔐 {ufont('Login / Add Number')}\n"
         "╰──────────────────────╯\n\n"
         "📲 Send your <b>10-digit mobile number</b>:\n\n"
         f"Tap <b>{BTN_CANCEL}</b> anytime to abort.",
         kb_cancel())

def fn_stats(m):
    accounts = db_get_accounts_by_user(m.chat.id)
    if not accounts:
        send(m.chat.id, "❌ 𝕹𝖔 𝖘𝖊𝖘𝖘𝖎𝖔𝖓 𝖋𝖔𝖚𝖓𝖉.\nTap 🔐 𝕃𝖔𝖌𝖎𝖓 / 𝔸𝕕𝖉 ℕ𝖚𝖒𝖇𝖊𝖗.", kb_main(m.chat.id))
        return
    header = (
        "╔══════════════════════╗\n"
        f"   📊  {ufont('MY STATS')}\n"
        "╚══════════════════════╝\n\n"
    )
    blocks = [format_account_stats(acc) for acc in accounts]
    current = header
    for block in blocks:
        addition = ("\n\n──────────\n\n" if current != header else "") + block
        if len(current) + len(addition) > 4000:
            send(m.chat.id, current, None)
            current = block
        else:
            current += addition
    if current:
        send(m.chat.id, current, kb_main(m.chat.id))

def fetch_balance(user):
    s = requests.Session(); s.trust_env = False
    r = api_request(s, "GET", "/loyalty/public/home/", user)
    if not r or not r.get("success"):
        if is_auth_error(r):
            return None, "auth"
        return None, None
    pts = (r.get("data") or {}).get("points") or {}
    return float(pts.get("balance", 0) or 0), r.get("data")

def fn_refresh(m):
    accounts = db_get_accounts_by_user(m.chat.id)
    if not accounts:
        send(m.chat.id, "❌ 𝕹𝖔 𝖘𝖊𝖘𝖘𝖎𝖔𝖓 𝖋𝖔𝖚𝖓𝖉.", kb_main(m.chat.id))
        return
    lines = []
    for acc in accounts:
        bal, data = fetch_balance(acc)
        if bal is None:
            if data == "auth":
                if db_mark_session_invalid(acc["id"], "refresh auth error", expected_token=acc.get("token")):
                    notify_expired(m.chat.id, acc.get("phone"))
            lines.append(f"📱 {mask_phone(acc.get('phone'))}: ⚠️ error")
        else:
            db_update_balance(acc["id"], bal)
            lines.append(f"📱 {mask_phone(acc.get('phone'))}: <b>{bal:.0f} pts</b> <i>(₹{bal/100:.2f})</i>")
    send(m.chat.id,
         "╭──────────────────────╮\n"
         f"  🔄 {ufont('Balance Updated')}\n"
         "╰──────────────────────╯\n\n" + "\n".join(lines),
         kb_main(m.chat.id))

def fn_toggle(m):
    accounts = db_get_accounts_by_user(m.chat.id)
    if not accounts:
        send(m.chat.id, "❌ 𝕹𝖔 𝖘𝖊𝖘𝖘𝖎𝖔𝖓 𝖋𝖔𝖚𝖓𝖉.", kb_main(m.chat.id))
        return
    new_val = db_toggle_auto_for_user(m.chat.id)
    state = "🟢 𝕆ℕ" if new_val else "🔴 𝕆𝔽𝔽"
    send(m.chat.id,
         "╭──────────────────────╮\n"
         f"  ⏯ {ufont('Autoplay')}\n"
         "╰──────────────────────╯\n\n"
         f"𝕾𝖙𝖆𝖙𝖚𝖘 : <b>{state}</b> for all {len(accounts)} number(s)\n\n"
         + ("✅ Bot will play automatically for every linked number."
            if new_val else "⏸ All numbers paused."),
         kb_main(m.chat.id))

def fn_remove_menu(m):
    accounts = db_get_accounts_by_user(m.chat.id)
    if not accounts:
        send(m.chat.id, "❌ 𝕹𝖔 𝖓𝖚𝖒𝖇𝖊𝖗𝖘 𝖑𝖎𝖓𝖐𝖊𝖉.", kb_main(m.chat.id))
        return
    k = types.InlineKeyboardMarkup(row_width=1)
    for acc in accounts:
        label = f"📱 {mask_phone(acc['phone'])} • {float(acc.get('balance') or 0):.0f} pts"
        k.add(types.InlineKeyboardButton(label, callback_data=f"rm:{acc['id']}"))
    send(m.chat.id,
         "╭──────────────────────╮\n"
         f"  🗑 {ufont('Remove Number')}\n"
         "╰──────────────────────╯\n\n"
         "𝕾𝖊𝖑𝖊𝖈𝖙 𝖆 𝖓𝖚𝖒𝖇𝖊𝖗 𝖙𝖔 𝖗𝖊𝖒𝖔𝖛𝖊:",
         k)

def fn_globalstats(m):
    if not is_admin(m.chat.id):
        send(m.chat.id, "⛔ 𝔸𝕕𝕞𝕚𝕟 𝕠𝕟𝕝𝕪.", kb_main(m.chat.id))
        return

    s = db_global_stats()
    text = (
        "╔══════════════════════╗\n"
        f"  🌐 {ufont('GLOBAL STATS')}\n"
        "╚══════════════════════╝\n\n"
        f"👥 𝕋𝕠𝕥𝖆𝖑 𝕦𝖘𝖊𝖗𝖘 : <b>{s['total_users']}</b>\n"
        f"📱 𝕋𝕠𝕥𝖆𝖑 𝕒𝕔𝕔𝕠𝖚𝖓𝖙𝖘 : <b>{s['total_accounts']}</b>\n"
        "────────────────────────\n"
        f"🟢 𝔸𝖈𝖙𝖎𝖛𝖊 (ON) : <b>{s['active_accounts']}</b>\n"
        f"⏸ ℙ𝕒𝕦𝖘𝖊𝖉 : <b>{s['paused_accounts']}</b>\n"
        f"🔴 𝔼𝕩𝖕𝖎𝖗𝖊𝖉 : <b>{s['expired_accounts']}</b>\n"
        f"🎮 ℙ𝕝𝖆𝖞𝖎𝖓𝖌 𝖓𝖔𝖜 (2m) : <b>{s['playing_now']}</b>\n"
        "────────────────────────\n"
        f"⏱ 𝕃𝕒𝖘𝖙 𝟙𝕙 : <b>{s['plays_1h']}</b> plays • <b>{s['pts_1h']:.0f} pts</b>\n"
        f"📅 𝕃𝕒𝖘𝖙 𝟚𝟜𝕙 : <b>{s['plays_24h']}</b> plays • <b>{s['pts_24h']:.0f} pts</b>\n"
        f"🏆 𝕋𝕠𝖙𝖆𝖑 : <b>{s['plays_total']}</b> plays • <b>{s['pts_total']:.0f} pts</b>\n"
        "────────────────────────\n"
        f"💰 𝔹𝖆𝖑𝖆𝖓𝖈𝖊 (active) : <b>{s['balance_total']:.0f} pts</b> "
        f"<i>(₹{s['balance_total']/100:.2f})</i>\n"
    )

    if s["per_user"]:
        text += "\n👥 𝕋𝖔𝖕 𝖚𝖘𝖊𝖗𝖘 𝖇𝖞 𝖆𝖈𝖈𝖔𝖚𝖓𝖙 𝖈𝖔𝖚𝖓𝖙 :\n"
        for u in s["per_user"]:
            text += (
                f"  • <code>{u['user_id']}</code> → "
                f"<b>{u['acc_cnt']}</b> acc (<b>{u['active_cnt']}</b> active) • "
                f"{float(u['bal']):.0f} pts\n"
            )

    send(m.chat.id, text, kb_main(m.chat.id))

# ═══════════════════════════ CALLBACK HANDLERS ════════════════
@bot.callback_query_handler(func=lambda call: call.data.startswith("rm:"))
def cb_remove_select(call):
    try:
        acc_id = int(call.data.split(":")[1])
    except Exception:
        bot.answer_callback_query(call.id, "❌ Invalid")
        return
    acc = db_get_account(acc_id)
    if not acc or acc["user_id"] != call.from_user.id:
        bot.answer_callback_query(call.id, "❌ Not found")
        return
    k = types.InlineKeyboardMarkup(row_width=2)
    k.add(
        types.InlineKeyboardButton("✅ Yes, remove", callback_data=f"rmc:{acc_id}"),
        types.InlineKeyboardButton("❌ Cancel", callback_data="rmx"),
    )
    try:
        bot.edit_message_text(
            f"⚠️ {ufont('Confirm Removal')}\n\n"
            f"📱 <code>{mask_phone(acc['phone'])}</code>\n"
            f"💳 {float(acc.get('balance') or 0):.0f} pts\n"
            f"🏆 Claimed : {float(acc.get('total_claimed') or 0):.0f} pts\n\n"
            "Bot will stop playing for this number and unlink it. "
            "Historical plays remain in global stats.",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            reply_markup=k,
            parse_mode="HTML"
        )
    except Exception as e:
        log(f"edit remove menu error: {e}")
    bot.answer_callback_query(call.id)

@bot.callback_query_handler(func=lambda call: call.data.startswith("rmc:"))
def cb_remove_confirm(call):
    try:
        acc_id = int(call.data.split(":")[1])
    except Exception:
        bot.answer_callback_query(call.id, "❌ Invalid")
        return
    acc = db_get_account(acc_id)
    if not acc or acc["user_id"] != call.from_user.id:
        bot.answer_callback_query(call.id, "❌ Not found")
        return
    phone = acc["phone"]
    status_msg_id = acc.get("status_msg_id")
    owner_id = acc["user_id"]

    db_delete_account(acc_id)

    if status_msg_id:
        try:
            bot.delete_message(owner_id, status_msg_id)
        except Exception:
            pass

    remaining = len(db_get_accounts_by_user(call.from_user.id))
    try:
        bot.edit_message_text(
            f"✅ {ufont('Removed')}\n\n"
            f"📱 <code>{mask_phone(phone)}</code> has been unlinked.\n"
            f"📊 𝕹𝖚𝖒𝖇𝖊𝖗𝖘 𝖗𝖊𝖒𝖆𝖎𝖓𝖎𝖓𝖌 : <b>{remaining}</b>\n\n"
            "You can re-add it anytime via 🔐 Login / Add Number.",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
            parse_mode="HTML"
        )
    except Exception as e:
        log(f"edit remove confirm error: {e}")
    bot.answer_callback_query(call.id)

@bot.callback_query_handler(func=lambda call: call.data == "rmx")
def cb_remove_cancel(call):
    try:
        bot.edit_message_text(
            "❌ ℂ𝕒𝕟𝕔𝕖𝕝𝕝𝕖𝕕.",
            chat_id=call.message.chat.id,
            message_id=call.message.message_id,
        )
    except Exception as e:
        log(f"edit remove cancel error: {e}")
    bot.answer_callback_query(call.id)

# ═══════════════════════════ WORKER ═══════════════════════════
def process_one_play(account_id):
    acc = db_get_account(account_id)
    if not acc:
        return False
    if not acc.get("session_valid") or not acc.get("auto_play"):
        return False
    if float(acc.get("cooldown_until") or 0) > time.time():
        return False
    if db_plays_last_hour(account_id) >= HOURLY_LIMIT:
        return False

    user_id = acc["user_id"]
    phone = acc["phone"]
    token_snapshot = acc.get("token")
    s = requests.Session(); s.trust_env = False

    st = None
    for attempt in range(1, 4):
        st = api_request(s, "POST", "/loyalty/public/games/santa-catch/start/", acc, json_body={})
        if is_auth_error(st):
            if db_mark_session_invalid(account_id, "start auth error", expected_token=token_snapshot):
                notify_expired(user_id, phone)
            return False
        if st and st.get("success"):
            break
        code = str((st or {}).get("code") or "").lower()
        msg = str((st or {}).get("message") or "").lower()
        if any(x in code for x in ("session", "active", "already", "invalid")) or "session" in msg:
            log(f"acc {account_id} start retry {attempt}: {code} {msg[:60]}")
            update_account_status(acc, f"⚠️ Start retry {attempt}... waiting 35s for old session")
            time.sleep(35)
            continue
        if (st or {}).get("_status") == 429 or "limit" in msg or "already" in code:
            db_set_cooldown(account_id, 300)
            update_account_status(acc, "⏸ Hourly limit or rate limit. Cooldown 5m.")
            return False
        log(f"acc {account_id} start fail: {code} {msg[:60]}")
        time.sleep(2)
        return False
    else:
        log(f"acc {account_id} start failed after retries")
        return False

    d = st.get("data") or {}
    tok = d.get("session")
    cfg = d.get("config") or {}
    if not tok:
        return False

    used = db_plays_last_hour(account_id)
    update_account_status(
        acc,
        f"🎮 Playing...\n⏱ Hourly: {progress_bar(used, HOURLY_LIMIT)} {used}/{HOURLY_LIMIT}\n"
        f"⏳ Waiting {int(PLAY_WAIT_MIN)}s..."
    )

    wait_s = random.uniform(PLAY_WAIT_MIN, PLAY_WAIT_MAX)
    time.sleep(wait_s)

    stats = generate_plausible_stats(cfg)
    stats["session"] = tok
    stats["device_id"] = acc["device_id"]

    res = api_request(s, "POST", "/loyalty/public/games/santa-catch/play/", acc, json_body=stats)
    if isinstance(res, dict) and not res.get("success") and res.get("code") == "too_fast":
        time.sleep(2.5 + random.uniform(0, 1.0))
        res = api_request(s, "POST", "/loyalty/public/games/santa-catch/play/", acc, json_body=stats)

    if is_auth_error(res):
        if db_mark_session_invalid(account_id, "play auth error", expected_token=token_snapshot):
            notify_expired(user_id, phone)
        return False

    if res and res.get("success"):
        dd = res.get("data") or {}
        pts = float(dd.get("points", 0) or 0)
        db_add_claimed(account_id, pts)
        db_log_play(account_id, user_id, phone, stats["score"], pts, "ok")
        bal, _ = fetch_balance(acc)
        if bal is not None:
            db_update_balance(account_id, bal)
        else:
            old = float(acc.get("balance") or 0)
            db_update_balance(account_id, old + pts)
        used_after = db_plays_last_hour(account_id)
        update_account_status(
            acc,
            f"✅ Play ok • score {stats['score']} • +{pts:.0f} pts\n"
            f"⏱ Hourly: {progress_bar(used_after, HOURLY_LIMIT)} {used_after}/{HOURLY_LIMIT}"
        )
        return True
    else:
        code = str((res or {}).get("code") or "").lower()
        msg = str((res or {}).get("message") or "").lower()
        db_log_play(account_id, user_id, phone, stats["score"], 0, code or "fail")
        log(f"acc {account_id} play fail: {code} {msg[:60]}")
        if code in ("already_played", "limit_reached") or "limit" in msg or "come back" in msg:
            db_set_cooldown(account_id, 300)
            update_account_status(acc, "⏸ Limit reached. Cooldown 5m.")
        elif code == "score_implausible":
            db_set_cooldown(account_id, 600)
            update_account_status(acc, "⏸ Score flagged. Cooldown 10m.")
        else:
            update_account_status(acc, f"⚠️ Play failed: {code or msg[:30]}")
        return False

def _why_skip(acc_id):
    """Return a short reason string if this account cannot play right now, else None."""
    fresh = db_get_account(acc_id)
    if not fresh:
        return "deleted"
    if not fresh.get("session_valid"):
        return "session invalid"
    if not fresh.get("auto_play"):
        return "autoplay off"
    cd = float(fresh.get("cooldown_until") or 0)
    if cd > time.time():
        return f"cooldown {int(cd - time.time())}s"
    played = db_plays_last_hour(acc_id)
    if played >= HOURLY_LIMIT:
        return f"hourly limit {played}/{HOURLY_LIMIT}"
    return None

def worker_loop():
    log("Worker loop started")
    last_skip_log = 0
    while True:
        try:
            accounts = db_get_active_accounts()
            if not accounts:
                time.sleep(10)
                continue

            user_accounts = {}
            for acc in accounts:
                user_accounts.setdefault(acc["user_id"], []).append(acc)

            user_order = sorted(
                user_accounts.keys(),
                key=lambda uid: min(a["id"] for a in user_accounts[uid])
            )

            processed_any = False
            skip_reasons = []

            for uid in user_order:
                accs = user_accounts[uid]

                # Pre-flight: only log START if at least one account is eligible
                eligible = []
                for acc in accs:
                    reason = _why_skip(acc["id"])
                    if reason is None:
                        eligible.append(acc)
                    else:
                        skip_reasons.append(f"u{uid}/acc{acc['id']}: {reason}")

                if not eligible:
                    continue

                attempts = {}
                log(f"=== User {uid} block START ({len(eligible)}/{len(accs)} eligible) ===")

                while True:
                    block_played = False
                    for acc in accs:
                        acc_id = acc["id"]
                        if attempts.get(acc_id, 0) >= 3:
                            continue
                        if _why_skip(acc_id) is not None:
                            continue

                        try:
                            ok = process_one_play(acc_id)
                            processed_any = True
                            block_played = True
                            if ok:
                                attempts[acc_id] = 0
                            else:
                                attempts[acc_id] = attempts.get(acc_id, 0) + 1
                            log(f"user {uid} acc {acc_id} play {'ok' if ok else 'fail'}")
                        except Exception as e:
                            log(f"worker acc {acc_id} error: {e}")
                            traceback.print_exc()
                            attempts[acc_id] = attempts.get(acc_id, 0) + 1
                            block_played = True

                        time.sleep(1.5)

                    if not block_played:
                        break

                log(f"=== User {uid} block END ===")

            # Rate-limited diagnostic: one line per minute when idle
            if not processed_any:
                now = time.time()
                if now - last_skip_log > 60 and skip_reasons:
                    log("idle: " + " | ".join(skip_reasons[:8]))
                    last_skip_log = now
                time.sleep(15)

        except Exception as e:
            log(f"worker loop error: {e}")
            traceback.print_exc()
            time.sleep(5)

# ═══════════════════════════ MESSAGE ROUTER ═══════════════════
@bot.message_handler(commands=["start"])
def cmd_start(m):
    clear_pending(m.chat.id)
    extra = ""
    if is_admin(m.chat.id):
        extra = (
            f"\n🔑 <b>Admin menu</b> visible below:\n"
            f"• {BTN_GSTATS} — bot-wide stats\n"
        )
    send(m.chat.id,
         "╔══════════════════════╗\n"
         f"  🍦 {ufont('Naturals Santa Catch Bot')}\n"
         "╚══════════════════════╝\n\n"
         "🎄 Earn points automatically every hour with <b>Santa Catch</b>.\n\n"
         "You can link <b>multiple numbers</b>. Plays run sequentially in "
         "<b>11-minute user slots</b>:\n"
         "  user 1 plays all their accounts → user 2 plays → …\n\n"
         "Use the buttons below:\n"
         f"• {BTN_STATS} — check all numbers & progress\n"
         f"• {BTN_LOGIN} — add another number via OTP\n"
         f"• {BTN_REFRESH} — update balances\n"
         f"• {BTN_AUTO} — pause / resume all numbers\n"
         f"• {BTN_REMOVE} — unlink a number\n"
         + extra + "\n"
         "🔒 Every user has private sessions.",
         kb_main(m.chat.id))

@bot.message_handler(commands=["globalstats", "gstats"])
def cmd_globalstats(m):
    fn_globalstats(m)

@bot.message_handler(content_types=["text"])
def handle_text(m):
    txt = (m.text or "").strip()

    if txt == BTN_CANCEL:
        clear_pending(m.chat.id)
        with otp_cooldown_lock:
            keys_to_remove = [k for k in otp_last_request if k[0] == m.chat.id]
            for k in keys_to_remove:
                otp_last_request.pop(k, None)
        send(m.chat.id, "❌ ℂ𝕒𝕟𝕔𝕖𝕝𝕝𝕖𝕕.", kb_main(m.chat.id))
        return
    if txt == BTN_STATS:   fn_stats(m); return
    if txt == BTN_LOGIN:   fn_login_start(m); return
    if txt == BTN_REFRESH: fn_refresh(m); return
    if txt == BTN_AUTO:    fn_toggle(m); return
    if txt == BTN_REMOVE:  fn_remove_menu(m); return
    if txt == BTN_GSTATS:  fn_globalstats(m); return

    with pending_lock:
        st = pending.get(m.chat.id)

    if not st:
        send(m.chat.id,
             "👆 ℙ𝕝𝖊𝖆𝖘𝖊 𝕦𝖘𝖊 𝖙𝖍𝖊 𝕓𝖚𝖙𝖙𝖔𝖓𝖘 𝖇𝖊𝖑𝖔𝖜.",
             kb_main(m.chat.id))
        return

    stage = st.get("stage")

    if stage == "phone":
        phone = "".join(ch for ch in txt if ch.isdigit())[-10:]
        if len(phone) != 10:
            send(m.chat.id, "❌ 𝕀𝕟𝕧𝕒𝕝𝖎𝖉 𝕟𝖚𝖒𝖇𝖊𝖗.\nSend a 10-digit number or tap Cancel.", kb_cancel())
            return

        key = (m.chat.id, phone)
        with otp_cooldown_lock:
            last_req = otp_last_request.get(key, 0)
            diff = time.time() - last_req
            if diff < OTP_COOLDOWN:
                wait = int(OTP_COOLDOWN - diff) + 1
                send(m.chat.id,
                     f"⏳ ℙ𝕝𝖊𝖆𝖘𝖊 𝕨𝖆𝖎𝖙 <b>{wait}s</b> 𝕓𝖊𝖋𝖔𝖗𝖊 𝕣𝖊𝖖𝖚𝖊𝖘𝖙𝖎𝖓𝖌 𝕒𝖓𝖔𝖙𝖍𝖊𝖗 𝕆𝕋ℙ 𝖋𝖔𝖗 𝖙𝖍𝖎𝖘 𝖓𝖚𝖒𝖇𝖊𝖗.",
                     kb_cancel())
                return

        existing = db_get_account_by_phone(phone)
        if existing and existing["user_id"] != m.chat.id:
            send(m.chat.id, "❌ 𝕋𝖍𝖎𝖘 𝕟𝖚𝖒𝖇𝖊𝖗 𝕚𝖘 𝕒𝖑𝖗𝖊𝖆𝖉𝖞 𝖑𝖎𝖓𝖐𝖊𝖉 𝖙𝖔 𝖆𝖓𝖔𝖙𝖍𝖊𝖗 𝖚𝖘𝖊𝖗.", kb_main(m.chat.id))
            clear_pending(m.chat.id)
            return

        s = requests.Session(); s.trust_env = False
        tmp = {"device_id": str(uuid.uuid4())}
        try:
            r = s.post(API_BASE + "/loyalty/public/otp/",
                       headers=build_headers(tmp),
                       json={"phone": phone}, timeout=20,
                       proxies={"http": None, "https": None})
            log(f"OTP request {phone}: {r.status_code}")
            if r.status_code != 200:
                send(m.chat.id, f"❌ OTP request failed: HTTP {r.status_code}", kb_main(m.chat.id))
                clear_pending(m.chat.id)
                return
        except Exception as e:
            send(m.chat.id, f"❌ OTP request error: {e}", kb_main(m.chat.id))
            clear_pending(m.chat.id)
            return

        with otp_cooldown_lock:
            otp_last_request[key] = time.time()

        with pending_lock:
            pending[m.chat.id] = {
                "stage": "otp",
                "phone": phone,
                "device_id": tmp["device_id"],
                "ts": time.time(),
            }
        send(m.chat.id,
             "╭──────────────────────╮\n"
             f"  📩 {ufont('OTP Sent')}\n"
             "╰──────────────────────╯\n\n"
             f"📱 To : <code>{mask_phone(phone)}</code>\n"
             "🔢 Reply with the <b>4-digit OTP</b>:",
             kb_cancel())
        return

    if stage == "otp":
        otp = "".join(ch for ch in txt if ch.isdigit())
        phone = st.get("phone")
        device_id = st.get("device_id")
        if not phone or not (4 <= len(otp) <= 8):
            send(m.chat.id, "❌ 𝕀𝕟𝕧𝕒𝕝𝖎𝖉 𝕆𝕋ℙ.\nSend the 4-digit code or tap Cancel.", kb_cancel())
            return
        s = requests.Session(); s.trust_env = False
        tmp = {"device_id": device_id}
        try:
            r = s.post(API_BASE + "/loyalty/public/verify/",
                       headers=build_headers(tmp),
                       json={"phone": phone, "otp": otp, "consent": True}, timeout=20,
                       proxies={"http": None, "https": None})
            j = r.json()
            log(f"OTP verify {phone}: {r.status_code} {str(j)[:120]}")
            if not j.get("success") or not (j.get("data") or {}).get("token"):
                send(m.chat.id, "❌ 𝕍𝖊𝖗𝖎𝖋𝖎𝖈𝖆𝖙𝖎𝖔𝖓 𝖋𝖆𝖎𝖑𝖊𝖉.", kb_main(m.chat.id))
                clear_pending(m.chat.id)
                return
            token = j["data"]["token"]
        except Exception as e:
            send(m.chat.id, f"❌ Verify error: {e}", kb_main(m.chat.id))
            clear_pending(m.chat.id)
            return

        cookies = [{"name": c.name, "value": c.value, "domain": c.domain, "path": c.path}
                   for c in s.cookies]
        ok, res = db_add_or_update_account(m.chat.id, phone, token, cookies, device_id)
        if not ok:
            send(m.chat.id, f"❌ {res}", kb_main(m.chat.id))
            clear_pending(m.chat.id)
            return

        acc = db_get_account(res)
        bal, _ = fetch_balance(acc)
        if bal is not None:
            db_update_balance(res, bal)
        total = len(db_get_accounts_by_user(m.chat.id))
        clear_pending(m.chat.id)
        send(m.chat.id,
             "╔══════════════════════╗\n"
             f"  ✅ {ufont('Login Successful')}\n"
             "╚══════════════════════╝\n\n"
             f"📱 𝕹𝖚𝖒𝖇𝖊𝖗 : <code>{mask_phone(phone)}</code>\n"
             f"💳 𝔹𝕒𝖑𝕒𝖓𝖈𝖊 : <b>{(bal if bal is not None else 0):.0f} pts</b>\n"
             f"⏯ 𝔸𝕦𝖙𝕡𝕝𝖆𝖞 : <b>🟢 𝕆ℕ</b>\n"
             f"📊 𝕋𝕠𝖙𝖆𝖑 𝖓𝖚𝖒𝖇𝖊𝖗𝖘 : <b>{total}</b>\n\n"
             "✨ <i>Plays run in 11-minute user slots sequentially.</i>",
             kb_main(m.chat.id))
        return

# ═══════════════════════════ MAIN ═════════════════════════════
def main():
    if not BOT_TOKEN or len(BOT_TOKEN) < 20:
        print("BOT_TOKEN is invalid.")
        sys.exit(1)
    init_db()
    t = threading.Thread(target=worker_loop, daemon=True)
    t.start()
    log(f"Bot polling started — DB={DB_PATH}")
    log(f"Admin IDs: {sorted(ADMIN_IDS)}")
    bot.infinity_polling(timeout=25, long_polling_timeout=15, skip_pending=True)

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Shutdown.")
