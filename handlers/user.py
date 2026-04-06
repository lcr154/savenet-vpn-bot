"""
handlers/user.py - user-facing handlers.
/start, menu, account, promo codes, referrals, connection instructions.
"""

import io
import logging
import os
import qrcode

from aiogram import Router, F
from aiogram.types import (
    Message, CallbackQuery,
    InlineKeyboardMarkup, InlineKeyboardButton,
    BufferedInputFile,
)
from aiogram.filters import CommandStart, Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

import database as db

logger = logging.getLogger(__name__)
router = Router()

BOT_USERNAME = os.getenv("BOT_USERNAME", "YourVPNBot")


# --- FSM ---

class PromoStates(StatesGroup):
    waiting_promo_code = State()


# --- Keyboards ---

def main_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Buy subscription",    callback_data="buy")],
        [InlineKeyboardButton(text="My account",          callback_data="cabinet")],
        [InlineKeyboardButton(text="Enter promo code",    callback_data="promo")],
        [InlineKeyboardButton(text="Invite a friend",     callback_data="referral")],
        [InlineKeyboardButton(text="Instructions",        callback_data="instructions")],
    ])


def plans_kb(discount_pct: int = 0) -> InlineKeyboardMarkup:
    """Plan selection keyboard with optional discount."""
    base_prices = [(1, 5.0), (3, 12.0), (6, 22.0)]
    keys = ["plan_1", "plan_3", "plan_6"]
    rows = []
    for (months, base), key in zip(base_prices, keys):
        if discount_pct > 0:
            price = round(base * (1 - discount_pct / 100), 2)
            label = f"{months} mo. - ${price} ({discount_pct}% off)"
        else:
            price = base
            months_label = {1: "1 month ", 3: "3 months", 6: "6 months"}[months]
            label = f"{months_label} - ${price}"
        rows.append([InlineKeyboardButton(text=label, callback_data=f"{key}_{price}")])
    rows.append([InlineKeyboardButton(text="< Back", callback_data="back_main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def instructions_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="iPhone (V2RayTun)",  callback_data="instr_iphone")],
        [InlineKeyboardButton(text="Android (v2rayNG)",  callback_data="instr_android")],
        [InlineKeyboardButton(text="< Back",             callback_data="back_main")],
    ])


def back_main_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="< Menu", callback_data="back_main")],
    ])


def _discount_for_user(user: dict) -> int:
    """Return discount percentage for user's first purchase."""
    if user.get("first_purchase_done"):
        return 0
    if user.get("referred_by"):
        return 33  # referral discount
    return 20  # standard first-purchase discount


# --- /start ---

@router.message(CommandStart())
async def cmd_start(message: Message):
    user = message.from_user
    args = message.text.split(maxsplit=1)[1] if len(message.text.split()) > 1 else ""

    referred_by: int | None = None
    if args.startswith("ref_"):
        try:
            ref_id = int(args[4:])
            if ref_id != user.id:
                referred_by = ref_id
        except ValueError:
            pass

    await db.upsert_user(user.id, user.username or "", user.full_name,
                         referred_by=referred_by)

    u = await db.get_user(user.id)
    if u and u["is_blocked"]:
        await message.answer("Your account is blocked. Contact support.")
        return

    if referred_by and u and not u["first_purchase_done"]:
        welcome_extra = "\n\nYou came via referral link - <b>33% off</b> your first purchase!"
    else:
        welcome_extra = "\n\n<b>20% off</b> your first purchase - just for you!"

    await message.answer(
        f"Hello, <b>{user.first_name}</b>!\n\n"
        "Fast, secure, and reliable VPN service."
        + welcome_extra +
        "\n\nChoose an action:",
        reply_markup=main_menu_kb(),
        parse_mode="HTML",
    )


# --- Main menu ---

@router.callback_query(F.data == "back_main")
async def cb_back_main(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.message.edit_text(
        "Main menu:",
        reply_markup=main_menu_kb(),
    )
    await call.answer()


# --- Buy ---

@router.callback_query(F.data == "buy")
async def cb_buy(call: CallbackQuery):
    user_id = call.from_user.id
    u = await db.get_user(user_id)
    discount = _discount_for_user(u) if u else 20

    if discount > 0:
        header = (
            f"<b>Choose a plan:</b>\n\n"
            f"Your {discount}% first-purchase discount is already applied!\n\n"
            "Payment: <b>USDT TRC20</b>"
        )
    else:
        header = (
            "<b>Choose a plan:</b>\n\n"
            "- 1 month - $5\n"
            "- 3 months - $12 (save $3)\n"
            "- 6 months - $22 (save $8)\n\n"
            "Payment: <b>USDT TRC20</b>"
        )

    await call.message.edit_text(
        header,
        reply_markup=plans_kb(discount),
        parse_mode="HTML",
    )
    await call.answer()


# --- Account ---

@router.callback_query(F.data == "cabinet")
async def cb_cabinet(call: CallbackQuery):
    user_id = call.from_user.id
    sub = await db.get_active_subscription(user_id)
    ref_stats = await db.get_referral_stats(user_id)

    ref_text = (
        f"\n\n<b>Referrals:</b> {ref_stats['paid']} paid"
        f"\nUntil free month: {ref_stats['until_free']} more"
    )

    if not sub:
        await call.message.edit_text(
            "You don't have an active subscription.\n\n"
            "Press <b>'Buy subscription'</b> to get started."
            + ref_text,
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="Buy subscription", callback_data="buy")],
                [InlineKeyboardButton(text="< Back", callback_data="back_main")],
            ]),
            parse_mode="HTML",
        )
        await call.answer()
        return

    expires = sub["expires_at"][:10]
    vless   = sub["vless_key"]

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="QR Code", callback_data="show_qr")],
        [InlineKeyboardButton(text="< Back",  callback_data="back_main")],
    ])

    await call.message.edit_text(
        f"<b>My Account</b>\n\n"
        f"Subscription active until: <b>{expires}</b>\n"
        f"Plan: {sub['plan_months']} mo.\n\n"
        f"<b>VLESS key:</b>\n<code>{vless}</code>"
        + ref_text,
        reply_markup=kb,
        parse_mode="HTML",
    )
    await call.answer()


@router.callback_query(F.data == "show_qr")
async def cb_show_qr(call: CallbackQuery):
    user_id = call.from_user.id
    sub = await db.get_active_subscription(user_id)
    if not sub or not sub.get("vless_key"):
        await call.answer("No active subscription.", show_alert=True)
        return

    img = qrcode.make(sub["vless_key"])
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)

    await call.message.answer_photo(
        BufferedInputFile(buf.read(), filename="vpn_qr.png"),
        caption="Scan QR code in V2RayTun / v2rayNG app",
    )
    await call.answer()


# --- Promo code ---

@router.callback_query(F.data == "promo")
async def cb_promo(call: CallbackQuery, state: FSMContext):
    already_used = await db.has_user_used_promo(call.from_user.id)
    if already_used:
        await call.answer("You've already used a promo code.", show_alert=True)
        return

    await state.set_state(PromoStates.waiting_promo_code)
    await call.message.edit_text(
        "<b>Enter promo code:</b>\n\n"
        "Example: <code>VPN-FREE-0001</code>\n\n"
        "<i>Promo code gives 7 days of free VPN.</i>",
        reply_markup=back_main_kb(),
        parse_mode="HTML",
    )
    await call.answer()


@router.message(PromoStates.waiting_promo_code)
async def handle_promo_input(message: Message, state: FSMContext, xui):
    code = (message.text or "").strip().upper()

    if await db.has_user_used_promo(message.from_user.id):
        await state.clear()
        await message.answer(
            "You've already used a promo code.",
            reply_markup=back_main_kb(),
        )
        return

    promo = await db.get_promo_code(code)
    if not promo:
        await message.answer(
            "Promo code not found or inactive. Try again:",
            reply_markup=back_main_kb(),
        )
        return

    success = await db.apply_promo_code(message.from_user.id, promo["id"])
    if not success:
        await state.clear()
        await message.answer(
            "You've already used this promo code.",
            reply_markup=back_main_kb(),
        )
        return

    # Create client in 3X-UI and get VLESS key
    days = promo["days_free"]

    client_info = await xui.add_client(message.from_user.id, days=days)
    if not client_info:
        logger.error(f"Promo {code}: failed to create 3X-UI client for user {message.from_user.id}")
        await state.clear()
        await message.answer(
            "Server error: failed to create subscription. Contact support.",
            reply_markup=back_main_kb(),
        )
        return

    vless_key = client_info["vless_key"]
    xui_client_id = client_info["client_id"]
    logger.info(f"Promo {code}: created 3X-UI client for user {message.from_user.id}")

    new_exp = await db.extend_subscription(message.from_user.id, days,
                                           vless_key=vless_key,
                                           xui_client_id=xui_client_id)
    new_exp_date = new_exp[:10]

    await state.clear()
    await message.answer(
        f"<b>Promo code activated!</b>\n\n"
        f"+{days} days of free VPN\n"
        f"Active until: <b>{new_exp_date}</b>\n\n"
        f"Use <b>My Account</b> to view your key and QR code.",
        reply_markup=back_main_kb(),
        parse_mode="HTML",
    )


# --- Referral system ---

@router.callback_query(F.data == "referral")
async def cb_referral(call: CallbackQuery):
    user_id = call.from_user.id
    ref_link = f"https://t.me/{BOT_USERNAME}?start=ref_{user_id}"
    stats = await db.get_referral_stats(user_id)

    await call.message.edit_text(
        f"<b>Referral Program</b>\n\n"
        f"Invite friends - earn free months!\n\n"
        f"Your link:\n<code>{ref_link}</code>\n\n"
        f"<b>Your stats:</b>\n"
        f"  - Paid referrals: <b>{stats['paid']}</b>\n"
        f"  - Until free month: <b>{stats['until_free']}</b> more\n\n"
        f"<i>Every 7 paid referrals = 1 free month of VPN.</i>\n"
        f"<i>Your friend gets 33% off their first purchase.</i>",
        reply_markup=back_main_kb(),
        parse_mode="HTML",
    )
    await call.answer()


# --- Instructions ---

@router.callback_query(F.data == "instructions")
async def cb_instructions(call: CallbackQuery):
    await call.message.edit_text(
        "<b>Connection Instructions</b>\n\nChoose your platform:",
        reply_markup=instructions_kb(),
        parse_mode="HTML",
    )
    await call.answer()


@router.callback_query(F.data == "instr_iphone")
async def cb_instr_iphone(call: CallbackQuery):
    text = (
        "<b>iPhone (V2RayTun)</b>\n\n"
        "1. Install <b>V2RayTun</b> from App Store\n\n"
        "2. Open the bot and go to <b>My Account</b>\n\n"
        "3. Copy your VLESS key or tap <b>'QR Code'</b>\n\n"
        "4. In V2RayTun tap <b>+</b> -> <b>Scan QR</b> (or paste key manually)\n\n"
        "5. Tap <b>Connect</b> - done!\n\n"
        "<i>iOS will ask for VPN permission on first connect - allow it.</i>"
    )
    await call.message.edit_text(text, reply_markup=back_main_kb(), parse_mode="HTML",
                                  disable_web_page_preview=True)
    await call.answer()


@router.callback_query(F.data == "instr_android")
async def cb_instr_android(call: CallbackQuery):
    text = (
        "<b>Android (v2rayNG)</b>\n\n"
        "1. Install <b>v2rayNG</b> from Google Play\n"
        "   or download APK from GitHub\n\n"
        "2. Open bot -> <b>My Account</b> -> copy VLESS key\n\n"
        "3. In v2rayNG tap <b>+</b> -> <b>Import from clipboard</b>\n"
        "   or choose <b>Scan QR</b>\n\n"
        "4. Tap the play button (Connect)\n\n"
        "5. Allow VPN connection - done!"
    )
    await call.message.edit_text(text, reply_markup=back_main_kb(), parse_mode="HTML",
                                  disable_web_page_preview=True)
    await call.answer()


# --- /user command ---

@router.message(Command("user"))
async def cmd_user(message: Message):
    """Show user account and subscription status."""
    user_id = message.from_user.id
    sub = await db.get_active_subscription(user_id)
    ref_stats = await db.get_referral_stats(user_id)

    ref_text = (
        f"\n\n<b>Referrals:</b> {ref_stats['paid']} paid"
        f"\nUntil free month: {ref_stats['until_free']} more"
    )

    if not sub:
        await message.answer(
            "You don't have an active subscription.\n\n"
            "Use <b>'Buy subscription'</b> to get started."
            + ref_text,
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="Buy subscription", callback_data="buy")],
            ]),
        )
        return

    expires = sub["expires_at"][:10]
    vless   = sub["vless_key"]

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="QR Code", callback_data="show_qr")],
        [InlineKeyboardButton(text="Main menu", callback_data="back_main")],
    ])

    await message.answer(
        f"<b>My Account</b>\n\n"
        f"Subscription active until: <b>{expires}</b>\n"
        f"Plan: {sub['plan_months']} mo.\n\n"
        f"<b>VLESS key:</b>\n<code>{vless}</code>"
        + ref_text,
        reply_markup=kb,
        parse_mode="HTML",
    )
