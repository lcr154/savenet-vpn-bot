"""
database.py - SQLite management via aiosqlite.
Tables: users, subscriptions, payments, promo_codes, user_promo_used
"""

import aiosqlite
import asyncio
from datetime import datetime, timedelta
from typing import Optional, List, Dict

DB_PATH = "vpn_bot.db"

# --- Init ---

async def init_db():
    """Initialize database, create tables."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id                  INTEGER PRIMARY KEY,      -- Telegram user_id
                username            TEXT,
                full_name           TEXT,
                is_blocked          INTEGER DEFAULT 0,
                first_purchase_done INTEGER DEFAULT 0,
                referred_by         INTEGER DEFAULT NULL,
                referral_paid_count INTEGER DEFAULT 0,
                created_at          TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS subscriptions (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id       INTEGER NOT NULL,
                plan_months   INTEGER NOT NULL,               -- 1, 3 or 6
                price_usd     REAL NOT NULL,
                status        TEXT DEFAULT 'active',          -- active | expired | blocked
                vless_key     TEXT,
                xui_client_id TEXT,                           -- UUID client in 3X-UI
                expires_at    TEXT,                           -- ISO datetime
                created_at    TEXT DEFAULT (datetime('now')),
                FOREIGN KEY(user_id) REFERENCES users(id)
            );

            CREATE TABLE IF NOT EXISTS payments (
                id            INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id       INTEGER NOT NULL,
                plan_months   INTEGER NOT NULL,
                price_usd     REAL NOT NULL,
                tx_hash       TEXT,                           -- USDT transaction hash
                status        TEXT DEFAULT 'pending',         -- pending | confirmed | rejected
                confirmed_by  INTEGER,                        -- admin_id who confirmed
                created_at    TEXT DEFAULT (datetime('now')),
                confirmed_at  TEXT,
                FOREIGN KEY(user_id) REFERENCES users(id)
            );

            CREATE TABLE IF NOT EXISTS promo_codes (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                code        TEXT UNIQUE NOT NULL,
                days_free   INTEGER NOT NULL DEFAULT 7,
                is_active   INTEGER DEFAULT 1,
                used_count  INTEGER DEFAULT 0,
                created_at  TEXT DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS user_promo_used (
                user_id     INTEGER NOT NULL,
                promo_id    INTEGER NOT NULL,
                used_at     TEXT DEFAULT (datetime('now')),
                PRIMARY KEY (user_id, promo_id),
                FOREIGN KEY(user_id)  REFERENCES users(id),
                FOREIGN KEY(promo_id) REFERENCES promo_codes(id)
            );
        """)
        await db.commit()

    # Migration: add new columns to users if they don't exist
    async with aiosqlite.connect(DB_PATH) as db:
        for col, typedef in [
            ("first_purchase_done", "INTEGER DEFAULT 0"),
            ("referred_by",         "INTEGER DEFAULT NULL"),
            ("referral_paid_count", "INTEGER DEFAULT 0"),
        ]:
            try:
                await db.execute(f"ALTER TABLE users ADD COLUMN {col} {typedef}")
                await db.commit()
            except Exception:
                pass  # column already exists

    await _seed_promo_codes()


async def _seed_promo_codes():
    """Create 10 promo codes on startup if none exist."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT COUNT(*) FROM promo_codes") as cur:
            count = (await cur.fetchone())[0]
        if count == 0:
            for i in range(1, 11):
                code = f"VPN-FREE-{i:04d}"
                await db.execute(
                    "INSERT OR IGNORE INTO promo_codes (code, days_free) VALUES (?, 7)",
                    (code,)
                )
            await db.commit()


# --- Users ---

async def upsert_user(user_id: int, username: str, full_name: str,
                      referred_by: Optional[int] = None):
    """Add or update user. referred_by is only set on creation."""
    async with aiosqlite.connect(DB_PATH) as db:
        if referred_by is not None:
            await db.execute("""
                INSERT INTO users (id, username, full_name, referred_by)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    username  = excluded.username,
                    full_name = excluded.full_name
            """, (user_id, username, full_name, referred_by))
        else:
            await db.execute("""
                INSERT INTO users (id, username, full_name)
                VALUES (?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    username  = excluded.username,
                    full_name = excluded.full_name
            """, (user_id, username, full_name))
        await db.commit()


async def get_user(user_id: int) -> Optional[Dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM users WHERE id = ?", (user_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def get_all_users() -> List[Dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM users ORDER BY created_at DESC") as cur:
            return [dict(r) for r in await cur.fetchall()]


async def set_user_blocked(user_id: int, blocked: bool):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE users SET is_blocked = ? WHERE id = ?",
            (1 if blocked else 0, user_id)
        )
        await db.commit()


async def set_first_purchase_done(user_id: int):
    """Mark first purchase as completed."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE users SET first_purchase_done = 1 WHERE id = ?",
            (user_id,)
        )
        await db.commit()


# --- Referrals ---

async def increment_referral_paid(referrer_id: int) -> int:
    """
    +1 to referrer's paid referral count.
    Returns new referral_paid_count value.
    """
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            UPDATE users SET referral_paid_count = referral_paid_count + 1
            WHERE id = ?
        """, (referrer_id,))
        await db.commit()
        async with db.execute(
            "SELECT referral_paid_count FROM users WHERE id = ?", (referrer_id,)
        ) as cur:
            row = await cur.fetchone()
            return row[0] if row else 0


async def get_referral_stats(user_id: int) -> Dict:
    """Number of paid referrals and how many more until free month."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT referral_paid_count FROM users WHERE id = ?", (user_id,)
        ) as cur:
            row = await cur.fetchone()
            paid = row[0] if row else 0

    until_free = 7 - (paid % 7) if paid % 7 != 0 else (0 if paid > 0 else 7)
    return {"paid": paid, "until_free": until_free}


# --- Payments ---

async def create_payment(user_id: int, plan_months: int, price_usd: float) -> int:
    """Create payment record, return payment_id."""
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
            INSERT INTO payments (user_id, plan_months, price_usd)
            VALUES (?, ?, ?)
        """, (user_id, plan_months, price_usd))
        await db.commit()
        return cur.lastrowid


async def set_payment_tx(payment_id: int, tx_hash: str):
    """User sent transaction hash."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE payments SET tx_hash = ? WHERE id = ?",
            (tx_hash, payment_id)
        )
        await db.commit()


async def get_pending_payments() -> List[Dict]:
    """All payments in pending status (with hash)."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT p.*, u.username, u.full_name
            FROM payments p
            JOIN users u ON u.id = p.user_id
            WHERE p.status = 'pending' AND p.tx_hash IS NOT NULL
            ORDER BY p.created_at DESC
        """) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def confirm_payment(payment_id: int, admin_id: int) -> Optional[Dict]:
    """Confirm payment. Return data for creating subscription."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM payments WHERE id = ?", (payment_id,)) as cur:
            payment = await cur.fetchone()
        if not payment:
            return None
        await db.execute("""
            UPDATE payments
            SET status = 'confirmed', confirmed_by = ?, confirmed_at = datetime('now')
            WHERE id = ?
        """, (admin_id, payment_id))
        await db.commit()
        return dict(payment)


async def reject_payment(payment_id: int, admin_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            UPDATE payments SET status = 'rejected', confirmed_by = ?
            WHERE id = ?
        """, (admin_id, payment_id))
        await db.commit()


async def get_payment(payment_id: int) -> Optional[Dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("SELECT * FROM payments WHERE id = ?", (payment_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def get_user_last_pending_payment(user_id: int) -> Optional[Dict]:
    """User's last pending payment."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT * FROM payments
            WHERE user_id = ? AND status = 'pending'
            ORDER BY created_at DESC LIMIT 1
        """, (user_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


# --- Subscriptions ---

async def create_subscription(
    user_id: int,
    plan_months: int,
    price_usd: float,
    vless_key: str,
    xui_client_id: str,
) -> int:
    expires_at = (datetime.utcnow() + timedelta(days=30 * plan_months)).isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        cur = await db.execute("""
            INSERT INTO subscriptions
                (user_id, plan_months, price_usd, vless_key, xui_client_id, expires_at)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (user_id, plan_months, price_usd, vless_key, xui_client_id, expires_at))
        await db.commit()
        return cur.lastrowid


async def get_active_subscription(user_id: int) -> Optional[Dict]:
    """User's active subscription."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT * FROM subscriptions
            WHERE user_id = ? AND status = 'active'
            ORDER BY expires_at DESC LIMIT 1
        """, (user_id,)) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def extend_subscription(user_id: int, days: int, vless_key: str = "",
                               xui_client_id: str = "") -> str:
    """
    Extend active subscription by N days.
    If no active sub exists, create a new (free) one for N days.
    Returns new expiry date (string).
    """
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT * FROM subscriptions
            WHERE user_id = ? AND status = 'active'
            ORDER BY expires_at DESC LIMIT 1
        """, (user_id,)) as cur:
            sub = await cur.fetchone()

        if sub:
            sub = dict(sub)
            current_exp = datetime.fromisoformat(sub["expires_at"])
            new_exp = max(current_exp, datetime.utcnow()) + timedelta(days=days)
            new_exp_str = new_exp.isoformat()
            await db.execute(
                "UPDATE subscriptions SET expires_at = ?, vless_key = ?, xui_client_id = ? WHERE id = ?",
                (new_exp_str, vless_key, xui_client_id, sub["id"])
            )
            await db.commit()
            return new_exp_str
        else:
            new_exp = datetime.utcnow() + timedelta(days=days)
            new_exp_str = new_exp.isoformat()
            await db.execute("""
                INSERT INTO subscriptions
                    (user_id, plan_months, price_usd, vless_key, xui_client_id, expires_at)
                VALUES (?, 0, 0, ?, ?, ?)
            """, (user_id, vless_key, xui_client_id, new_exp_str))
            await db.commit()
            return new_exp_str


async def get_expired_subscriptions() -> List[Dict]:
    """Subscriptions that expired but are still marked active."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute("""
            SELECT * FROM subscriptions
            WHERE status = 'active' AND expires_at < datetime('now')
        """) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def expire_subscription(sub_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE subscriptions SET status = 'expired' WHERE id = ?",
            (sub_id,)
        )
        await db.commit()


# --- Promo Codes ---

async def get_all_promo_codes() -> List[Dict]:
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM promo_codes ORDER BY code"
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]


async def get_promo_code(code: str) -> Optional[Dict]:
    """Find promo code by code string."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        async with db.execute(
            "SELECT * FROM promo_codes WHERE code = ? AND is_active = 1",
            (code.upper().strip(),)
        ) as cur:
            row = await cur.fetchone()
            return dict(row) if row else None


async def has_user_used_promo(user_id: int) -> bool:
    """Check if user has used any promo code."""
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT COUNT(*) FROM user_promo_used WHERE user_id = ?",
            (user_id,)
        ) as cur:
            count = (await cur.fetchone())[0]
            return count > 0


async def apply_promo_code(user_id: int, promo_id: int) -> bool:
    """
    Apply promo code: record usage and increment used_count.
    Returns True on success, False if already used.
    """
    async with aiosqlite.connect(DB_PATH) as db:
        try:
            await db.execute(
                "INSERT INTO user_promo_used (user_id, promo_id) VALUES (?, ?)",
                (user_id, promo_id)
            )
            await db.execute(
                "UPDATE promo_codes SET used_count = used_count + 1 WHERE id = ?",
                (promo_id,)
            )
            await db.commit()
            return True
        except Exception:
            return False  # already used by this user


# --- Statistics ---

async def get_stats() -> Dict:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT COUNT(*) FROM users") as cur:
            total_users = (await cur.fetchone())[0]
        async with db.execute(
            "SELECT COUNT(*) FROM subscriptions WHERE status = 'active'"
        ) as cur:
            active_subs = (await cur.fetchone())[0]
        async with db.execute(
            "SELECT COALESCE(SUM(price_usd), 0) FROM payments WHERE status = 'confirmed'"
        ) as cur:
            total_income = (await cur.fetchone())[0]
        async with db.execute(
            "SELECT COUNT(*) FROM payments WHERE status = 'pending' AND tx_hash IS NOT NULL"
        ) as cur:
            pending_count = (await cur.fetchone())[0]
    return {
        "total_users": total_users,
        "active_subs": active_subs,
        "total_income": total_income,
        "pending_payments": pending_count,
    }
