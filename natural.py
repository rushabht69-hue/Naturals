#!/usr/bin/env python3
"""
Naturals First — Santa Catch 24/7 Multi-User Telegram Bot (Final Fixed v2)
- Keeps original UI, SQLite schema, user-block scheduling, Global Stats, Remove UI
- Uses exact Next.js Server Actions + embedded Santa Catch v2 Simulator & Solver (H=12)
- 30–50 second random wait gap per play
- Safe retryAfter parsing
"""

import os
import re
import sys
import gzip
import math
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

WEB_ORIGIN = "https://rewards.naturalicecreams.in"
LOYALTY_DOMAIN = "rewards.naturalicecreams.in"

# Next.js Server Action hashes
ACTION_OTP_SEND    = "4024330a23d0446df658ea4110c0e09576eb457900"
ACTION_OTP_VERIFY  = "78f62f260d65ebee7fcdcdf6f2dab8df7887f9996f"
ACTION_GAME_START  = os.environ.get("NEXT_START_ACTION", "00fedc5343ae67308eccb67274cdb3581025906338").strip()
ACTION_GAME_SUBMIT = os.environ.get("NEXT_SUBMIT_ACTION", "40c446939f8f8f7f1b839e861e9d4af703a1af6bb9").strip()

STATE_TREE_LOGIN = (
    '%5B%22%22%2C%7B%22children%22%3A%5B%22login%22%2C%7B%22children%22%3A%5B'
    '%22__PAGE__%22%2C%7B%7D%2Cnull%2Cnull%2C49314%5D%7D%2Cnull%2Cnull%2C49218'
    '%5D%7D%2Cnull%2Cnull%2C49170%5D'
)
STATE_TREE_GAME = (
    '%5B%22%22%2C%7B%22children%22%3A%5B%22(app)%22%2C%7B%22children%22%3A%5B'
    '%22play%22%2C%7B%22children%22%3A%5B%22game%22%2C%7B%22children%22%3A%5B'
    '%22__PAGE__%22%2C%7B%7D%2Cnull%2Cnull%2C162%5D%7D%2Cnull%2Cnull%2C98%5D'
    '%7D%2Cnull%2Cnull%2C98%5D%7D%2Cnull%2Cnull%2C66%5D%7D%2Cnull%2Cnull%2C18%5D'
)

# Legacy Famepilot base for balance check
LEGACY_API_BASE = "https://api.famepilot.com"

HOURLY_LIMIT  = 10
PLAY_WAIT_MIN = 30.0
PLAY_WAIT_MAX = 50.0
OTP_COOLDOWN  = 20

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

DEFAULT_UA = (
    "Mozilla/5.0 (Linux; Android 16; RMX3998 Build/BP2A.250605.015) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.8154.107 Mobile Safari/537.36"
)

HEADERS_NEXT_BASE = {
    "Host": LOYALTY_DOMAIN,
    "User-Agent": DEFAULT_UA,
    "Accept": "text/x-component",
    "Content-Type": "text/plain;charset=UTF-8",
    "Origin": WEB_ORIGIN,
    "Referer": f"{WEB_ORIGIN}/play/game",
    "X-Requested-With": "mark.via.gp",
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Dest": "empty",
    "Accept-Language": "en-IN,en-US;q=0.9,en;q=0.8",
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
        conn.execute("CREATE INDEX IF NOT EXISTS idx_plays_ts ON plays(ts)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_plays_account_ts ON plays(account_id, ts)")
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
        total_users = conn.execute("SELECT COUNT(DISTINCT user_id) FROM accounts").fetchone()[0]
        total_accounts = conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0]
        active_accounts = conn.execute("SELECT COUNT(*) FROM accounts WHERE session_valid=1 AND auto_play=1").fetchone()[0]
        paused_accounts = conn.execute("SELECT COUNT(*) FROM accounts WHERE session_valid=1 AND auto_play=0").fetchone()[0]
        expired_accounts = conn.execute("SELECT COUNT(*) FROM accounts WHERE session_valid=0").fetchone()[0]
        plays_1h = conn.execute("SELECT COUNT(*) FROM plays WHERE ts>=? AND status='ok'", (since_1h,)).fetchone()[0]
        pts_1h = conn.execute("SELECT COALESCE(SUM(points),0) FROM plays WHERE ts>=? AND status='ok'", (since_1h,)).fetchone()[0]
        plays_24h = conn.execute("SELECT COUNT(*) FROM plays WHERE ts>=? AND status='ok'", (since_24h,)).fetchone()[0]
        pts_24h = conn.execute("SELECT COALESCE(SUM(points),0) FROM plays WHERE ts>=? AND status='ok'", (since_24h,)).fetchone()[0]
        plays_total = conn.execute("SELECT COUNT(*) FROM plays WHERE status='ok'").fetchone()[0]
        pts_total = conn.execute("SELECT COALESCE(SUM(points),0) FROM plays WHERE status='ok'").fetchone()[0]
        balance_total = conn.execute("SELECT COALESCE(SUM(balance),0) FROM accounts WHERE session_valid=1").fetchone()[0]
        playing_now = conn.execute(
            "SELECT COUNT(DISTINCT p.account_id) FROM plays p "
            "INNER JOIN accounts a ON a.id = p.account_id "
            "WHERE p.ts>=? AND p.status='ok' AND a.session_valid=1 AND a.auto_play=1",
            (now - 120,)
        ).fetchone()[0]
        user_rows = conn.execute("""
            SELECT user_id, COUNT(*) AS acc_cnt,
                   SUM(CASE WHEN session_valid=1 AND auto_play=1 THEN 1 ELSE 0 END) AS active_cnt,
                   COALESCE(SUM(balance),0) AS bal
            FROM accounts GROUP BY user_id ORDER BY acc_cnt DESC, user_id ASC LIMIT 15
        """).fetchall()
        conn.close()
    return {
        "total_users": total_users, "total_accounts": total_accounts,
        "active_accounts": active_accounts, "paused_accounts": paused_accounts,
        "expired_accounts": expired_accounts,
        "plays_1h": plays_1h, "pts_1h": float(pts_1h or 0),
        "plays_24h": plays_24h, "pts_24h": float(pts_24h or 0),
        "plays_total": plays_total, "pts_total": float(pts_total or 0),
        "balance_total": float(balance_total or 0),
        "playing_now": playing_now,
        "per_user": [dict(r) for r in user_rows],
    }

# ═══════════════════════════ HELPERS & PARSERS ════════════════
def parse_retry_after(val, default: int = 0) -> int:
    if val is None:
        return default
    if isinstance(val, (int, float)):
        return max(0, int(val))
    s = str(val).strip()
    if not s or s.startswith("$") or s.lower() in ("none", "null", "undefined"):
        return default
    try:
        return max(0, int(float(s)))
    except ValueError:
        return default

def decode_response_text(res: requests.Response) -> str:
    raw = res.content or b""
    enc = (res.headers.get("Content-Encoding") or "").lower()
    if "gzip" in enc or raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)
        except Exception:
            pass
    return raw.decode("utf-8", errors="replace")

def parse_rsc_data(text: str):
    if not text:
        return None
    for line in text.splitlines():
        m = re.match(r"^\d+:(.*)$", line.strip())
        if not m:
            continue
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict) and ("ok" in obj or "data" in obj or "code" in obj):
                return obj
        except Exception:
            pass
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    return None

def build_cookie_header(acc):
    token = acc.get("token") or ""
    dev = acc.get("device_id") or ""
    if token and dev:
        return f"loyalty_device={dev}; loyalty_token={token}"
    parts = []
    cookies_raw = acc.get("cookies")
    if cookies_raw:
        try:
            cookies = json.loads(cookies_raw) if isinstance(cookies_raw, str) else cookies_raw
            if isinstance(cookies, list):
                for c in cookies:
                    if c.get("name") and c.get("value"):
                        parts.append(f"{c['name']}={c['value']}")
        except Exception:
            pass
    return "; ".join(parts)

def next_action_post(session, path, action_hash, state_tree, payload_obj, acc=None, timeout=25):
    url = WEB_ORIGIN + path
    headers = dict(HEADERS_NEXT_BASE)
    headers["Referer"] = url
    headers["next-action"] = action_hash
    headers["next-router-state-tree"] = state_tree
    if acc:
        cookie_hdr = build_cookie_header(acc)
        if cookie_hdr:
            headers["Cookie"] = cookie_hdr
    body_bytes = json.dumps(payload_obj, separators=(",", ":")).encode("utf-8")
    for attempt in range(1, 4):
        try:
            r = session.post(url, headers=headers, data=body_bytes, timeout=timeout,
                             proxies={"http": None, "https": None})
            if r.status_code == 429 and attempt < 3:
                time.sleep(2.0 * attempt + random.uniform(0, 0.5))
                continue
            if r.status_code in (500, 502, 503, 504) and attempt < 3:
                time.sleep(1.5 * attempt)
                continue
            text = decode_response_text(r)
            parsed = parse_rsc_data(text)
            if not isinstance(parsed, dict):
                return {"ok": False, "code": "unreadable_response", "_http": r.status_code, "message": text[:200]}
            parsed["_http"] = r.status_code
            parsed["_cookies"] = [
                {"name": c.name, "value": c.value, "domain": c.domain, "path": c.path}
                for c in session.cookies
            ]
            return parsed
        except Exception as e:
            if attempt == 3:
                return {"ok": False, "code": "network", "_http": 0, "message": str(e)[:160]}
            time.sleep(1.2 * attempt)
    return {"ok": False, "code": "network", "_http": 0, "message": "max retries"}

def fetch_balance_legacy(acc):
    headers = {
        "Content-Type": "application/json",
        "X-Loyalty-Domain": LOYALTY_DOMAIN,
        "X-Device-Id": acc.get("device_id") or "",
        "Accept": "application/json, text/x-component",
        "Origin": WEB_ORIGIN,
        "Referer": WEB_ORIGIN + "/",
        "User-Agent": DEFAULT_UA,
    }
    if acc.get("token"):
        headers["Authorization"] = f"Bearer {acc['token']}"
    try:
        r = requests.get(f"{LEGACY_API_BASE}/loyalty/public/home/", headers=headers, timeout=20,
                         proxies={"http": None, "https": None})
        d = r.json()
        if d.get("success"):
            bal = float(((d.get("data") or {}).get("points") or {}).get("balance", 0) or 0)
            return bal, d.get("data")
    except Exception:
        pass
    return None, None

def is_auth_error(resp):
    if not isinstance(resp, dict):
        return False
    if resp.get("_http") == 401 or resp.get("status") == 401:
        return True
    code = str(resp.get("code") or "").lower()
    msg = str(resp.get("message") or "").lower()
    if any(x in code for x in ("unauth", "token_expired", "token_invalid", "invalid_token", "session_expired", "login_required")):
        return True
    if any(x in msg for x in ("unauthorized", "token expired", "invalid token", "login again", "session expired")):
        return True
    return False

# ═══════════════════════════ REAL SANTA CATCH v2 SIMULATOR ════
def _i32(x):
    x &= 0xFFFFFFFF
    return x - 0x100000000 if x >= 0x80000000 else x

def _u32(x):
    return x & 0xFFFFFFFF

def _imul(a, b):
    return _i32(_i32(a) * _i32(b))

def _js_round(x):
    return math.floor(x + 0.5)

def _aT(e):
    return _js_round(100.0 * e) / 100.0

def _lerp(a, b, t):
    return a + (b - a) * t

def _default_config():
    return {
        "version": 0,
        "points": {"scoop": 1, "gold": 2, "coal": -1.5, "serve": 10},
        "combo_step": 4, "max_multiplier": 5, "max_stack": 4,
        "coal_floors_at_zero": True,
        "spawn": {"coal_chance": .15, "coal_from_s": 3, "gold_chance": .1, "gold_from_s": 5, "gold_speed_mult": 1.25},
        "rank_thresholds": [20, 45, 80],
    }

def _merge_config(e):
    aw = _default_config()
    if not e:
        return aw
    out = {**aw, **e}
    out["points"] = {**aw["points"], **(e.get("points") or {})}
    out["spawn"] = {**aw["spawn"], **(e.get("spawn") or {})}
    if not (isinstance(e.get("rank_thresholds"), list) and e.get("rank_thresholds")):
        out["rank_thresholds"] = aw["rank_thresholds"]
    return out

class Sim:
    def __init__(self, seed, seconds=30, tick_rate=60, config=None, demo=False):
        self.tickRate = tick_rate
        self.dt = 1.0 / tick_rate
        self.total = 10**9 if demo else _js_round(seconds * tick_rate)
        self.cfg = _merge_config(config) if config else _default_config()
        self.demo = demo
        self._s = _i32(seed)
        self.moves = []
        self.items = []
        self.tick = 0
        self.stacked = 0
        self.spawnT = _js_round((0.5 if demo else 1.2) * tick_rate)
        self.tally = {
            "score": 0, "combo": 0, "topStreak": 0, "serves": 0,
            "catches": 0, "scoops": 0, "golds": 0, "coalHits": 0, "misses": 0,
        }
        self.nextId = 0

    def rng(self):
        s = _i32(self._s + 0x6D2B79F5)
        self._s = s
        e = _imul(_i32(s ^ (_u32(s) >> 15)), _i32(1 | s))
        old = e
        e2 = _i32(old + _imul(_i32(old ^ (_u32(old) >> 7)), _i32(61 | old)))
        e3 = _i32(e2 ^ old)
        return _u32(_i32(e3 ^ (_u32(e3) >> 14))) / 4294967296.0

    @property
    def done(self):
        return self.tick >= self.total

    def results(self):
        t = self.tally
        return {
            "score": t["score"], "scoops": t["scoops"], "golds": t["golds"],
            "coal_hits": t["coalHits"], "serves": t["serves"],
            "top_streak": t["topStreak"], "misses": t["misses"],
        }

    def fallen(self, vy, age):
        return math.floor(vy * age / self.tickRate)

    def spawn_due(self, e, events):
        self.spawnT -= 1
        if self.spawnT > 0:
            return
        i = self.tick + 1
        n = 0.3 if self.demo else i / self.total
        r = self.rng()
        s = self.rng()
        arrs = [[self.rng() for _ in range(5)] for _ in range(3)]
        self.spawnT = _js_round(_lerp(.85, .36, n) * (.8 + .4 * r) * (1.5 if self.demo else 1) * self.tickRate)
        o = 3 if ((not self.demo) and i > 10 * self.tickRate and s < .18) else 1
        for arr in arrs[:o]:
            self.spawn(e, i, arr, events)

    def spawn(self, e, t, arr, events):
        i, n, r, s, a = arr
        l = self.cfg["spawn"]
        h = self.tickRate
        c = "scoop"
        if (not self.demo) and t > l["coal_from_s"] * h and i < l["coal_chance"]:
            c = "coal"
        elif (not self.demo) and t > l["gold_from_s"] * h and i > 1 - l["gold_chance"]:
            c = "gold"
        u = 0.27 if self.demo else t / self.total
        if n < .4:
            x = max(-430, min(430, e + _js_round(600 * r) - 300))
        else:
            x = _js_round(860 * r) - 430
        d = {
            "id": self.nextId, "type": c, "x": x, "y": 1840,
            "vy": _js_round(_lerp(540, 900, u) * (.9 + .25 * s) * (l["gold_speed_mult"] if c == "gold" else 1)),
            "ph": 6 * a, "age": 0,
        }
        self.nextId += 1
        self.items.append(d)
        events.append({"kind": "spawn", "item": d})

    def catch_item(self, item, active, events):
        n = 0
        if item["type"] == "coal":
            if active:
                tt = self.tally
                sc = _aT(tt["score"] + self.cfg["points"]["coal"])
                if self.cfg["coal_floors_at_zero"] and sc < 0:
                    sc = 0
                tt["combo"] = 0
                tt["score"] = sc
                tt["coalHits"] += 1
            self.stacked = max(0, self.stacked - 1)
        else:
            if active:
                tt = self.tally
                combo = tt["combo"] + 1
                mult = min(1 + math.floor(combo / self.cfg["combo_step"]), self.cfg["max_multiplier"])
                r = _aT(self.cfg["points"][item["type"]] * mult)
                tt["combo"] = combo
                tt["topStreak"] = max(tt["topStreak"], combo)
                tt["score"] = _aT(tt["score"] + r)
                tt["catches"] += 1
                if item["type"] == "scoop":
                    tt["scoops"] += 1
                if item["type"] == "gold":
                    tt["golds"] += 1
                n = r
            self.stacked += 1
        events.append({"kind": "catch", "item": item, "points": n})
        if self.stacked >= self.cfg["max_stack"]:
            self.stacked = 0
            if active:
                self.tally["serves"] += 1
                self.tally["score"] = _aT(self.tally["score"] + self.cfg["points"]["serve"])
            events.append({"kind": "serve"})

    def step(self, e):
        events = []
        i = not self.done
        n = i and not self.demo
        if i:
            if (not self.demo) and (not self.moves or e != self.moves[-1][1]):
                self.moves.append([self.tick, e])
            self.spawn_due(e, events)
        for idx in range(len(self.items) - 1, -1, -1):
            r = self.items[idx]
            s = r["y"]
            r["y"] -= self.fallen(r["vy"], r["age"] + 1) - self.fallen(r["vy"], r["age"])
            r["age"] += 1
            a = 530 + 85 * self.stacked
            if s > a and r["y"] <= a and 90 > abs(r["x"] - e):
                self.items.pop(idx)
                self.catch_item(r, n, events)
            elif r["y"] < 45:
                self.items.pop(idx)
                if n and r["type"] != "coal":
                    self.tally["combo"] = 0
                    self.tally["misses"] += 1
                events.append({"kind": "miss", "item": r})
        if i:
            self.tick += 1
        return events

def _clone_sim(s):
    n = Sim.__new__(Sim)
    n.tickRate = s.tickRate; n.dt = s.dt; n.total = s.total; n.cfg = s.cfg
    n.demo = s.demo; n._s = s._s
    n.moves = list(s.moves)
    n.items = [dict(it) for it in s.items]
    n.tick = s.tick; n.stacked = s.stacked; n.spawnT = s.spawnT
    n.tally = dict(s.tally); n.nextId = s.nextId
    return n

def _cross_eta(s, it):
    a = 530 + 85 * s.stacked
    if it["y"] <= a:
        return None
    y = it["y"]; age = it["age"]; vy = it["vy"]
    base = s.fallen(vy, age)
    k = 1
    while True:
        ny = y - (s.fallen(vy, age + k) - base)
        if ny <= a:
            return k
        k += 1
        if k > 400:
            return None

def _greedy_step(s, spd):
    e = s.moves[-1][1] if s.moves else 0
    a = 530 + 85 * s.stacked
    crossing = []
    for it in s.items:
        ny = it["y"] - (s.fallen(it["vy"], it["age"] + 1) - s.fallen(it["vy"], it["age"]))
        if it["y"] > a and ny <= a:
            crossing.append(it)
    target = None
    if crossing:
        non_coal = [it for it in crossing if it["type"] != "coal"]
        coals = [it for it in crossing if it["type"] == "coal"]
        if non_coal:
            non_coal.sort(key=lambda it: 0 if it["type"] == "gold" else 1)
            tx = non_coal[0]["x"]
            cand = None
            for off in (0, 20, -20, 40, -40, 60, -60, 80, -80):
                ex = max(-430, min(430, tx + off))
                if abs(ex - tx) < 90 and all(abs(ex - c["x"]) >= 90 for c in coals):
                    cand = ex; break
            target = tx if cand is None else cand
        elif coals:
            c = coals[0]
            target = max(-430, min(430, c["x"] + (95 if c["x"] <= 0 else -95)))
            if abs(target - c["x"]) < 90:
                target = max(-430, min(430, c["x"] + 95))
    if target is None:
        best = None
        for it in s.items:
            if it["type"] == "coal":
                continue
            eta = _cross_eta(s, it)
            if eta is not None and (best is None or eta < best[0]):
                best = (eta, it)
        target = best[1]["x"] if best is not None else 0
    d = target - e
    if d > spd:
        return e + spd
    if d < -spd:
        return e - spd
    return max(-430, min(430, e + d))

def _eval_cand(s, e, spd, H):
    c = _clone_sim(s)
    c.step(e)
    for _ in range(H):
        if c.done:
            break
        c.step(_greedy_step(c, spd))
    t = c.tally
    return t["score"] + 0.25 * t["combo"] - 3.0 * t["misses"]

def _choose_e(s, spd, H=12):
    e = s.moves[-1][1] if s.moves else 0
    cands = {e, max(-430, e - spd), min(430, e + spd), max(-430, e - spd // 2), min(430, e + spd // 2)}
    for it in s.items:
        tx = max(-430, min(430, it["x"]))
        if abs(tx - e) <= spd:
            cands.add(tx)
        cands.add(max(-430, min(430, e + (spd if tx > e else -spd))))
    best_e, best_v = e, -1e18
    for cand in cands:
        v = _eval_cand(s, cand, spd, H)
        if v > best_v:
            best_v, best_e = v, cand
    return best_e

def gen_builtin_game_result(seed: int, seconds: float = 30.0, tick_rate: int = 60, config: dict = None):
    s = Sim(int(seed), seconds=seconds, tick_rate=tick_rate, config=config)
    while not s.done:
        s.step(_choose_e(s, spd=24, H=12))
    return s.results(), s.moves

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
        bot.edit_message_text(text, chat_id=chat_id, message_id=msg_id, disable_web_page_preview=True)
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
        "🔐 Tap <b>🔐 𝕃𝕠𝕘𝕚𝕟 / 𝔸𝕕𝕕 ℕ𝕦𝕞𝕓𝕖𝕣</b> to re-login."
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
    status = "🟢 𝔸𝕔𝕥𝕚𝕧𝕖" if acc.get("session_valid") else "🔴 𝔼𝕩𝕡𝕚𝕣𝕖𝕕"
    auto = "🟢 𝕆ℕ" if acc.get("auto_play") else "🔴 𝕆𝔽𝔽"
    bar = progress_bar(used_hr, HOURLY_LIMIT)
    text = (
        f"📱 𝕹𝖚𝖒𝖇𝖊𝖗 : <code>{mask_phone(acc.get('phone'))}</code>\n"
        f"🔐 𝕾𝖊𝖘𝖘𝖎𝖔𝖓 : {status}\n"
        f"⏯ 𝔸𝕦𝕥𝕠𝕡𝕝𝕒𝕪 : {auto}\n"
        "────────────────────────\n"
        f"💳 𝔹𝕒𝕝𝕒𝕟𝕔𝕖 : <b>{bal:.0f} pts</b> <i>(₹{bal/100:.2f})</i>\n"
        f"🏆 𝕮𝖑𝖆𝖎𝖒𝖊𝖉 𝕓𝕠𝖙 : <b>{claimed:.0f} pts</b> <i>(₹{claimed/100:.2f})</i>\n"
        f"🕒 𝕃𝕒𝖘𝖙 𝟝𝖍 : <b>{claimed_5h:.0f} pts</b> <i>(₹{claimed_5h/100:.2f})</i>\n"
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
            bot.edit_message_text(body, chat_id=user_id, message_id=msg_id, disable_web_page_preview=True)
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
        for k in [k for k in otp_last_request if k[0] == m.chat.id]:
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
        send(m.chat.id, "❌ 𝕹𝖔 𝖘𝖊𝖘𝖘𝖎𝖔𝖓 𝖋𝖔𝖚𝖓𝖉.\nTap 🔐 𝕃𝕠𝕘𝕚𝕟 / 𝔸𝕕𝖉 ℕ𝖚𝖒𝖇𝖊𝖗.", kb_main(m.chat.id))
        return
    header = (
        "╔══════════════════════╗\n"
        f"   📊  {ufont('MY STATS')}\n"
        "╚══════════════════════╝\n\n"
    )
    current = header
    for block in [format_account_stats(acc) for acc in accounts]:
        addition = ("\n\n──────────\n\n" if current != header else "") + block
        if len(current) + len(addition) > 4000:
            send(m.chat.id, current, None)
            current = block
        else:
            current += addition
    if current:
        send(m.chat.id, current, kb_main(m.chat.id))

def fn_refresh(m):
    accounts = db_get_accounts_by_user(m.chat.id)
    if not accounts:
        send(m.chat.id, "❌ 𝕹𝖔 𝖘𝖊𝖘𝖘𝖎𝖔𝖓 𝖋𝖔𝖚𝖓𝖉.", kb_main(m.chat.id))
        return
    lines = []
    for acc in accounts:
        bal, _ = fetch_balance_legacy(acc)
        if bal is not None:
            db_update_balance(acc["id"], bal)
        else:
            bal = float(acc.get("balance") or 0)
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
         f"𝕾𝖙𝖆𝖙𝖚𝖘 : <b>{state}</b> for all {len(accounts)} number(s)",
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
         "𝕾𝖊𝖑𝖊𝖈𝖙 𝖆 𝖓𝖚𝖒𝖇𝖊𝖗 𝖙𝖔 𝖗𝖊𝖒𝖔𝖛𝖊:", k)

def fn_globalstats(m):
    if not is_admin(m.chat.id):
        send(m.chat.id, "⛔ 𝔸𝕕𝕞𝕚𝕟 𝕠𝕟𝕝𝕪.", kb_main(m.chat.id))
        return
    s = db_global_stats()
    text = (
        "╔══════════════════════╗\n"
        f"  🌐 {ufont('GLOBAL STATS')}\n"
        "╚══════════════════════╝\n\n"
        f"👥 Users : <b>{s['total_users']}</b> | 📱 Accounts : <b>{s['total_accounts']}</b>\n"
        f"🟢 Active : <b>{s['active_accounts']}</b> | ⏸ Paused : <b>{s['paused_accounts']}</b> | 🔴 Expired : <b>{s['expired_accounts']}</b>\n"
        f"🎮 Playing (2m) : <b>{s['playing_now']}</b>\n"
        "────────────────────────\n"
        f"⏱ Last 1h : <b>{s['plays_1h']}</b> plays • <b>{s['pts_1h']:.0f} pts</b>\n"
        f"📅 Last 24h : <b>{s['plays_24h']}</b> plays • <b>{s['pts_24h']:.0f} pts</b>\n"
        f"🏆 Total : <b>{s['plays_total']}</b> plays • <b>{s['pts_total']:.0f} pts</b>\n"
        f"💰 Balance : <b>{s['balance_total']:.0f} pts</b> <i>(₹{s['balance_total']/100:.2f})</i>\n"
    )
    if s["per_user"]:
        text += "\n👥 Top users:\n"
        for u in s["per_user"]:
            text += f"  • <code>{u['user_id']}</code> → <b>{u['acc_cnt']}</b> acc ({u['active_cnt']} on) • {float(u['bal']):.0f} pts\n"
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
            f"💳 {float(acc.get('balance') or 0):.0f} pts",
            chat_id=call.message.chat.id, message_id=call.message.message_id,
            reply_markup=k, parse_mode="HTML"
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
            f"✅ {ufont('Removed')}\n📱 <code>{mask_phone(phone)}</code> unlinked.\nRemaining: <b>{remaining}</b>",
            chat_id=call.message.chat.id, message_id=call.message.message_id,
            parse_mode="HTML"
        )
    except Exception as e:
        log(f"edit remove confirm error: {e}")
    bot.answer_callback_query(call.id)

@bot.callback_query_handler(func=lambda call: call.data == "rmx")
def cb_remove_cancel(call):
    try:
        bot.edit_message_text("❌ ℂ𝕒𝕟𝕔𝕖𝕝𝕝𝕖𝕕.", chat_id=call.message.chat.id, message_id=call.message.message_id)
    except Exception:
        pass
    bot.answer_callback_query(call.id)

# ═══════════════════════════ WORKER ═══════════════════════════
def process_one_play(account_id):
    acc = db_get_account(account_id)
    if not acc or not acc.get("session_valid") or not acc.get("auto_play"):
        return False
    if float(acc.get("cooldown_until") or 0) > time.time():
        return False
    if db_plays_last_hour(account_id) >= HOURLY_LIMIT:
        return False

    user_id = acc["user_id"]
    phone = acc["phone"]
    token_snapshot = acc.get("token")
    s = requests.Session()
    s.trust_env = False

    # 1. Start Game
    st = None
    for attempt in range(1, 4):
        st = next_action_post(s, "/play/game", ACTION_GAME_START, STATE_TREE_GAME, [], acc=acc)
        if is_auth_error(st):
            if db_mark_session_invalid(account_id, "start auth error", expected_token=token_snapshot):
                notify_expired(user_id, phone)
            return False
        if st and st.get("ok"):
            break
        code = str((st or {}).get("code") or "").lower()
        msg = str((st or {}).get("message") or "").lower()
        ra = parse_retry_after((st or {}).get("retryAfter"), default=0)
        if ra > 0:
            db_set_cooldown(account_id, ra + 2)
            update_account_status(acc, f"⏸ Retry after {ra + 2}s...")
            return False
        if any(x in code for x in ("session", "active", "already")) or "session" in msg:
            log(f"acc {account_id} start retry {attempt}: {code} {msg[:60]}")
            update_account_status(acc, f"⚠️ Start retry {attempt}... waiting 35s")
            time.sleep(35)
            continue
        if (st or {}).get("_http") == 429 or "limit" in msg or "plays for this hour" in msg:
            db_set_cooldown(account_id, 300)
            update_account_status(acc, "⏸ Hourly limit reached. Cooldown 5m.")
            return False
        log(f"acc {account_id} start fail: {str(st)[:180]}")
        time.sleep(3)
        return False
    else:
        return False

    d = st.get("data") or {}
    tok = d.get("session")
    cfg = d.get("config") or {}
    seconds = float(d.get("seconds", 30) or 30)
    tick_rate = int(d.get("tick_rate", 60) or 60)
    game_version = int(d.get("game_version", 2) or 2)
    seed = int(d.get("seed", 0) or 0)
    if not tok:
        log(f"acc {account_id} start missing session token")
        return False

    # 2. Simulate exact v2 game using seed + solver (H=12)
    t0 = time.monotonic()
    res_stats, moves = gen_builtin_game_result(seed, seconds=seconds, tick_rate=tick_rate, config=cfg)
    sim_elapsed = time.monotonic() - t0

    # Random 30–50s total gap per play
    target_wait = random.uniform(PLAY_WAIT_MIN, PLAY_WAIT_MAX)
    wait_s = max(1.0, target_wait - sim_elapsed)

    used = db_plays_last_hour(account_id)
    update_account_status(
        acc,
        f"🎮 Playing (sim score {res_stats['score']}, {len(moves)} moves)...\n"
        f"⏱ Hourly: {progress_bar(used, HOURLY_LIMIT)} {used}/{HOURLY_LIMIT}\n"
        f"⏳ Waiting {wait_s:.1f}s before submit..."
    )
    time.sleep(wait_s)

    # 3. Submit Score with exact trace
    payload = {
        **res_stats,
        "session": tok,
        "game_version": game_version,
        "trace": {"v": 1, "moves": moves},
    }
    res = next_action_post(s, "/play/game", ACTION_GAME_SUBMIT, STATE_TREE_GAME, [payload], acc=acc)

    if isinstance(res, dict) and not res.get("ok"):
        ra = parse_retry_after(res.get("retryAfter"), default=0)
        if ra > 0:
            time.sleep(ra + 2)
            res = next_action_post(s, "/play/game", ACTION_GAME_SUBMIT, STATE_TREE_GAME, [payload], acc=acc)
        elif str(res.get("code") or "").lower() == "too_fast":
            time.sleep(3.0 + random.uniform(0.5, 2.0))
            res = next_action_post(s, "/play/game", ACTION_GAME_SUBMIT, STATE_TREE_GAME, [payload], acc=acc)

    if is_auth_error(res):
        if db_mark_session_invalid(account_id, "play auth error", expected_token=token_snapshot):
            notify_expired(user_id, phone)
        return False

    if res and res.get("ok"):
        dd = res.get("data") or {}
        pts = float(dd.get("points", 0) or 0)
        db_add_claimed(account_id, pts)
        db_log_play(account_id, user_id, phone, res_stats["score"], pts, "ok")
        bal, _ = fetch_balance_legacy(acc)
        if bal is not None:
            db_update_balance(account_id, bal)
        else:
            db_update_balance(account_id, float(acc.get("balance") or 0) + pts)
        used_after = db_plays_last_hour(account_id)
        update_account_status(
            acc,
            f"✅ Play ok • score {res_stats['score']} • +{pts:.0f} pts\n"
            f"⏱ Hourly: {progress_bar(used_after, HOURLY_LIMIT)} {used_after}/{HOURLY_LIMIT}"
        )
        return True
    else:
        code = str((res or {}).get("code") or "").lower()
        msg = str((res or {}).get("message") or "").lower()
        db_log_play(account_id, user_id, phone, res_stats["score"], 0, code or "fail")
        log(f"acc {account_id} submit fail: {code} {msg[:100]}")
        if code in ("already_played", "limit_reached") or "limit" in msg or "come back" in msg:
            db_set_cooldown(account_id, 300)
            update_account_status(acc, "⏸ Limit reached. Cooldown 5m.")
        elif code in ("score_implausible", "score_too_low", "invalid_trace"):
            db_set_cooldown(account_id, 600)
            update_account_status(acc, f"⏸ {code}. Cooldown 10m.")
        else:
            update_account_status(acc, f"⚠️ Submit failed: {code or msg[:40]}")
        return False

def _why_skip(acc_id):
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
    log("Worker loop started (Exact Sim v2 + H=12, 30–50s random gap)")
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
                        if attempts.get(acc_id, 0) >= 3 or _why_skip(acc_id) is not None:
                            continue
                        try:
                            ok = process_one_play(acc_id)
                            processed_any = True
                            block_played = True
                            attempts[acc_id] = 0 if ok else attempts.get(acc_id, 0) + 1
                            log(f"user {uid} acc {acc_id} play {'ok' if ok else 'fail'}")
                        except Exception as e:
                            log(f"worker acc {acc_id} error: {e}")
                            traceback.print_exc()
                            attempts[acc_id] = attempts.get(acc_id, 0) + 1
                            block_played = True
                        time.sleep(2.0)
                    if not block_played:
                        break
                log(f"=== User {uid} block END ===")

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
    send(m.chat.id,
         "╔══════════════════════╗\n"
         f"  🍦 {ufont('Naturals Santa Catch Bot')}\n"
         "╚══════════════════════╝\n\n"
         "🎄 Updated with exact Santa Catch v2 Simulator & Solver.\n"
         f"⏱ Random gap: <b>{int(PLAY_WAIT_MIN)}–{int(PLAY_WAIT_MAX)}s</b> per play.\n\n"
         f"• {BTN_STATS}\n• {BTN_LOGIN}\n• {BTN_REFRESH}\n• {BTN_AUTO}\n• {BTN_REMOVE}",
         kb_main(m.chat.id))

@bot.message_handler(commands=["globalstats", "gstats"])
def cmd_globalstats(m):
    fn_globalstats(m)

@bot.message_handler(content_types=["text"])
def handle_text(m):
    txt = (m.text or "").strip()
    if txt == BTN_CANCEL:
        clear_pending(m.chat.id)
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
        send(m.chat.id, "👆 Use the buttons below.", kb_main(m.chat.id))
        return

    stage = st.get("stage")
    if stage == "phone":
        phone = "".join(ch for ch in txt if ch.isdigit())[-10:]
        if len(phone) != 10:
            send(m.chat.id, "❌ Invalid 10-digit number.", kb_cancel())
            return

        key = (m.chat.id, phone)
        with otp_cooldown_lock:
            diff = time.time() - otp_last_request.get(key, 0)
            if diff < OTP_COOLDOWN:
                send(m.chat.id, f"⏳ Wait <b>{int(OTP_COOLDOWN - diff) + 1}s</b> before retrying.", kb_cancel())
                return

        existing = db_get_account_by_phone(phone)
        if existing and existing["user_id"] != m.chat.id:
            send(m.chat.id, "❌ Number already linked to another user.", kb_main(m.chat.id))
            clear_pending(m.chat.id)
            return

        s = requests.Session()
        s.trust_env = False
        r = next_action_post(s, "/login", ACTION_OTP_SEND, STATE_TREE_LOGIN, [phone])
        log(f"OTP send {phone}: {r.get('_http')} ok={r.get('ok')}")
        if r.get("_http") != 200 or (isinstance(r, dict) and r.get("ok") is False):
            send(m.chat.id, f"❌ OTP request failed: {str(r.get('message') or r.get('_http'))[:80]}", kb_main(m.chat.id))
            clear_pending(m.chat.id)
            return

        with otp_cooldown_lock:
            otp_last_request[key] = time.time()
        with pending_lock:
            pending[m.chat.id] = {
                "stage": "otp",
                "phone": phone,
                "device_id": str(uuid.uuid4()),
                "ts": time.time(),
            }
        send(m.chat.id, f"📩 OTP sent to <code>{mask_phone(phone)}</code>.\n🔢 Reply with the <b>4-digit OTP</b>:", kb_cancel())
        return

    if stage == "otp":
        otp = "".join(ch for ch in txt if ch.isdigit())
        phone = st.get("phone")
        device_id = st.get("device_id")
        if not phone or not (4 <= len(otp) <= 8):
            send(m.chat.id, "❌ Invalid OTP.", kb_cancel())
            return

        s = requests.Session()
        s.trust_env = False
        r = next_action_post(s, "/login", ACTION_OTP_VERIFY, STATE_TREE_LOGIN, [phone, otp, True, None])
        log(f"OTP verify {phone}: {r.get('_http')} ok={r.get('ok')}")
        cookies = r.get("_cookies") or []
        tok_cookie = next((c["value"] for c in cookies if c["name"] == "loyalty_token"), "")
        dev_cookie = next((c["value"] for c in cookies if c["name"] == "loyalty_device"), device_id)

        if not tok_cookie and (not r or r.get("ok") is False):
            send(m.chat.id, "❌ Verification failed.", kb_main(m.chat.id))
            clear_pending(m.chat.id)
            return

        ok, res = db_add_or_update_account(m.chat.id, phone, tok_cookie, cookies, dev_cookie)
        if not ok:
            send(m.chat.id, f"❌ {res}", kb_main(m.chat.id))
            clear_pending(m.chat.id)
            return

        acc = db_get_account(res)
        bal, _ = fetch_balance_legacy(acc)
        if bal is not None:
            db_update_balance(res, bal)
        total = len(db_get_accounts_by_user(m.chat.id))
        clear_pending(m.chat.id)
        send(m.chat.id,
             f"✅ {ufont('Login Successful')}\n\n"
             f"📱 <code>{mask_phone(phone)}</code>\n"
             f"💳 Balance: <b>{(bal if bal is not None else 0):.0f} pts</b>\n"
             f"⏯ Autoplay: <b>🟢 ON</b>\n"
             f"📊 Total numbers: <b>{total}</b>",
             kb_main(m.chat.id))

# ═══════════════════════════ MAIN ═════════════════════════════
def main():
    if not BOT_TOKEN or len(BOT_TOKEN) < 20:
        print("BOT_TOKEN is invalid.")
        sys.exit(1)
    init_db()
    t = threading.Thread(target=worker_loop, daemon=True)
    t.start()
    log(f"Bot polling started — DB={DB_PATH}")
    bot.infinity_polling(timeout=25, long_polling_timeout=15, skip_pending=True)

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Shutdown.")
