"""
handlers/admin.py - admin commands and callbacks.

Available commands (ADMIN_ID only):
  /admin         - control panel
  /users         - user list
  /stats         - statistics
  /pending       - pending payments
  /promoCodes    - all promo codes with usage counts
  /adduser <id> <months> - manually add subscription
  /block <id>    - block user
  /unblock <id>  - unblock user
"""

import os
import functools
import logging
from datetime import datetime, timedelta

from aiogram import Router, F, Bot
from aiogram.types import (
    Message, CallbackQuery,
    InlineKeyboardMarkup, InlineKeyboardButton,
)
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

import database as db
from xui_api import XUIApi

logger = logging.getLogger(__name__)
router = Router()

BASE_PRICES = {1: 5.0, 3: 12.0, 6: 22.0}


def is_admin(user_id: int) -> bool:
    return user_id == int(os.getenv("ADMIN_ID", "0"))


def admin_only(handler):
    """Decorator: reject non-admins."""
    @functools.wraps(handler)
    async def wrapper(event, *args, **kwargs):
        uid = event.from_user.id if hasattr(event, "from_user") else 0
        if not is_admin(uid):
            if isinstance(event, Message):
                await event.answer("Access denied.")
            elif isinstance(event, CallbackQuery):
                await event.answer("Access denied.", show_alert=True)
            return
        return await handler(event, *args, **kwargs)
    return wrapper


# --- /admin ---

@router.message(Command("admin"))
@admin_only
async def cmd_admin(message: Message):
    await message.answer(
        "<b>Admin Panel</b>\n\n"
        "/stats - statistics\n"
        "/users - user list\n"
        "/pending - pending payments\n"
        "/promoCodes - all promo codes\n"
        "/adduser &lt;user_id&gt; &lt;months&gt; - add manually\n"
        "/block &lt;user_id&gt; - block user\n"
        "/unblock &lt;user_id&gt; - unblock user",
        parse_mode="HTML",
    )


# --- Stats ---

@router.message(Command("stats"))
@admin_only
async def cmd_stats(message: Message):
    s = await db.get_stats()
    await message.answer(
        f"<b>Statistics</b>\n\n"
        f"Total users: <b>{s['total_users']}</b>\n"
        f"Active subs: <b>{s['active_subs']}</b>\n"
        f"Pending payments: <b>{s['pending_payments']}</b>\n"
        f"Total revenue: <b>${s['total_income']:.2f}</b>",
        parse_mode="HTML",
    )


# --- User list ---

@router.message(Command("users"))
@admin_only
async def cmd_users(message: Message):
    users = await db.get_all_users()
    if not users:
        await message.answer("No users yet.")
        return

    lines = []
    for u in users[:30]:
        status = "blocked" if u["is_blocked"] else "active"
        name   = u["full_name"] or "-"
        uname  = f"@{u['username']}" if u["username"] else ""
        lines.append(f"[{status}] <code>{u['id']}</code> {name} {uname}")

    text = "<b>Users</b>:\n\n" + "\n".join(lines)
    if len(users) > 30:
        text += f"\n\n... and {len(users) - 30} more"
    await message.answer(text, parse_mode="HTML")


# --- Pending payments ---

@router.message(Command("pending"))
@admin_only
async def cmd_pending(message: Message):
    payments = await db.get_pending_payments()
    if not payments:
        await message.answer("No pending payments.")
        return

    for p in payments:
        uname = f"@{p['username']}" if p['username'] else f"ID:{p['user_id']}"
        kb = InlineKeyboardMarkup(inline_keyboard=[[
            InlineKeyboardButton(
                text="Confirm",
                callback_data=f"admin_confirm_{p['id']}"
            ),
            InlineKeyboardButton(
                text="Reject",
                callback_data=f"admin_reject_{p['id']}"
            ),
        ]])
        await message.answer(
            f"<b>Payment #{p['id']}</b>\n"
            f"User: {uname} ({p['full_name']})\n"
            f"Plan: {p['plan_months']} mo. - ${p['price_usd']}\n"
            f"TxHash: <code>{p['tx_hash']}</code>\n"
            f"Date: {p['created_at'][:16]}",
            parse_mode="HTML",
            reply_markup=kb,
        )


# --- Promo codes ---

@router.message(Command("promoCodes"))
@admin_only
async def cmd_promo_codes(message: Message):
    codes = await db.get_all_promo_codes()
    if not codes:
        await message.answer("No promo codes in database.")
        return

    lines = []
    for c in codes:
        status = "active" if c["is_active"] else "disabled"
        lines.append(
            f"[{status}] <code>{c['code']}</code> - {c['days_free']} days | "
            f"used: <b>{c['used_count']}</b>"
        )

    await message.answer(
        "<b>Promo Codes:</b>\n\n" + "\n".join(lines),
        parse_mode="HTML",
    )


# --- Confirm payment (callback) ---

@router.callback_query(F.data.startswith("admin_confirm_"))
async def cb_admin_confirm(call: CallbackQuery, bot: Bot, xui: XUIApi = None):
    if not is_admin(call.from_user.id):
        await call.answer("Access denied.", show_alert=True)
        return

    payment_id = int(call.data.split("_")[-1])
    payment = await db.confirm_payment(payment_id, call.from_user.id)

    if not payment:
        await call.answer("Payment not found.", show_alert=True)
        return

    user_id     = payment["user_id"]
    plan_months = payment["plan_months"]
    price_usd   = payment["price_usd"]

    result = await xui.add_client(user_id, days=30 * plan_months)

    if not result:
        await call.message.edit_text(
            f"Payment #{payment_id} confirmed, but failed to create 3X-UI client.\n"
            f"Create manually for user_id={user_id}."
        )
        await call.answer()
        return

    await db.create_subscription(
        user_id=user_id,
        plan_months=plan_months,
        price_usd=price_usd,
        vless_key=result["vless_key"],
        xui_client_id=result["client_id"],
    )

    u = await db.get_user(user_id)
    was_first = not (u and u.get("first_purchase_done"))

    await db.set_first_purchase_done(user_id)

    # Referral logic: if first payment and user came via referral link
    if was_first and u and u.get("referred_by"):
        referrer_id = u["referred_by"]
        new_count = await db.increment_referral_paid(referrer_id)

        if new_count % 7 == 0:
            free_exp = await db.extend_subscription(referrer_id, 30)
            free_exp_date = free_exp[:10]
            try:
                await bot.send_message(
                    referrer_id,
                    f"<b>Congratulations!</b>\n\n"
                    f"You've invited {new_count} paying users!\n"
                    f"<b>+1 free month of VPN!</b>\n"
                    f"Extended until: <b>{free_exp_date}</b>",
                    parse_mode="HTML",
                )
            except Exception as e:
                logger.warning("Failed to notify referrer %s: %s", referrer_id, e)
        else:
            until_free = 7 - (new_count % 7)
            try:
                await bot.send_message(
                    referrer_id,
                    f"<b>New paid referral!</b>\n\n"
                    f"Total paid: <b>{new_count}</b>\n"
                    f"Until free month: <b>{until_free}</b> more",
                    parse_mode="HTML",
                )
            except Exception as e:
                logger.warning("Failed to notify referrer %s: %s", referrer_id, e)

    expires = (datetime.utcnow() + timedelta(days=30 * plan_months)).strftime("%d.%m.%Y")
    try:
        await bot.send_message(
            user_id,
            f"<b>Payment confirmed!</b>\n\n"
            f"Active until: <b>{expires}</b>\n"
            f"Plan: {plan_months} mo.\n\n"
            f"<b>Your VLESS key:</b>\n<code>{result['vless_key']}</code>\n\n"
            f"Copy the key and add it to V2RayTun (iPhone) or v2rayNG (Android).\n"
            f"Use <b>My Account</b> for QR code.",
            parse_mode="HTML",
        )
    except Exception as e:
        logger.warning("Failed to notify user %s: %s", user_id, e)

    await call.message.edit_text(
        f"Payment #{payment_id} confirmed. User {user_id} notified."
    )
    await call.answer("Done!")


# --- Reject payment ---

@router.callback_query(F.data.startswith("admin_reject_"))
async def cb_admin_reject(call: CallbackQuery, bot: Bot):
    if not is_admin(call.from_user.id):
        await call.answer("Access denied.", show_alert=True)
        return

    payment_id = int(call.data.split("_")[-1])
    payment = await db.get_payment(payment_id)
    if not payment:
        await call.answer("Payment not found.", show_alert=True)
        return

    await db.reject_payment(payment_id, call.from_user.id)

    try:
        await bot.send_message(
            payment["user_id"],
            f"<b>Payment #{payment_id} rejected.</b>\n\n"
            "Possible reasons: invalid hash, amount mismatch, or transaction not found.\n"
            "Please check and try again or contact support.",
            parse_mode="HTML",
        )
    except Exception as e:
        logger.warning("Failed to notify user: %s", e)

    await call.message.edit_text(f"Payment #{payment_id} rejected.")
    await call.answer()


# --- Manual subscription ---

@router.message(Command("adduser"))
@admin_only
async def cmd_adduser(message: Message, bot: Bot, xui: XUIApi = None):
    """
    /adduser <user_id> <months>
    Create subscription without payment (for testing / manual add).
    """
    parts = message.text.split()
    if len(parts) < 3:
        await message.answer("Usage: /adduser <user_id> <months>")
        return

    try:
        user_id = int(parts[1])
        months  = int(parts[2])
    except ValueError:
        await message.answer("Invalid format. user_id and months must be numbers.")
        return

    result = await xui.add_client(user_id, days=30 * months)

    if not result:
        await message.answer(f"Failed to create 3X-UI client for user_id={user_id}.")
        return

    await db.upsert_user(user_id, "", f"Manual_{user_id}")
    sub_id = await db.create_subscription(
        user_id=user_id,
        plan_months=months,
        price_usd=0.0,
        vless_key=result["vless_key"],
        xui_client_id=result["client_id"],
    )

    expires = (datetime.utcnow() + timedelta(days=30 * months)).strftime("%d.%m.%Y")
    await message.answer(
        f"Subscription created (sub #{sub_id}).\n"
        f"User: {user_id}\n"
        f"Until: {expires}\n"
        f"Key: <code>{result['vless_key']}</code>",
        parse_mode="HTML",
    )

    try:
        await bot.send_message(
            user_id,
            f"<b>Admin activated your subscription!</b>\n\n"
            f"Active until: <b>{expires}</b>\n\n"
            f"VLESS key:\n<code>{result['vless_key']}</code>",
            parse_mode="HTML",
        )
    except Exception:
        pass


# --- Block/Unblock ---

@router.message(Command("block"))
@admin_only
async def cmd_block(message: Message):
    parts = message.text.split()
    if len(parts) < 2:
        await message.answer("Usage: /block <user_id>")
        return
    try:
        uid = int(parts[1])
    except ValueError:
        await message.answer("Invalid user_id")
        return

    await db.set_user_blocked(uid, True)
    await message.answer(f"User {uid} blocked.")


@router.message(Command("unblock"))
@admin_only
async def cmd_unblock(message: Message):
    parts = message.text.split()
    if len(parts) < 2:
        await message.answer("Usage: /unblock <user_id>")
        return
    try:
        uid = int(parts[1])
    except ValueError:
        await message.answer("Invalid user_id")
        return

    await db.set_user_blocked(uid, False)
    await message.answer(f"User {uid} unblocked.")
