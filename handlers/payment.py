"""
handlers/payment.py - USDT TRC20 payment flow.

FSM States:
  PaymentStates.waiting_tx_hash - waiting for transaction hash from user

Discounts:
  - 20% on first payment (standard)
  - 33% on first payment when registered via referral link
"""

import logging
import os

from aiogram import Router, F, Bot
from aiogram.types import Message, CallbackQuery, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup

import database as db

logger = logging.getLogger(__name__)
router = Router()

BASE_PRICES = {1: 5.0, 3: 12.0, 6: 22.0}


class PaymentStates(StatesGroup):
    waiting_tx_hash = State()


def _apply_discount(base_price: float, discount_pct: int) -> float:
    """Apply percentage discount."""
    if discount_pct <= 0:
        return base_price
    return round(base_price * (1 - discount_pct / 100), 2)


def _discount_for_user(user: dict) -> int:
    """Return discount percentage for user's first purchase."""
    if user.get("first_purchase_done"):
        return 0
    if user.get("referred_by"):
        return 33
    return 20


# --- Plan selected -> show payment details ---

@router.callback_query(F.data.startswith("plan_"))
async def cb_plan_selected(call: CallbackQuery, state: FSMContext, bot: Bot):
    parts = call.data.split("_")
    if len(parts) < 3:
        await call.answer("Unknown plan", show_alert=True)
        return

    try:
        months = int(parts[1])
        price  = float(parts[2])
    except ValueError:
        await call.answer("Unknown plan", show_alert=True)
        return

    wallet = os.getenv("USDT_WALLET", "-")

    u = await db.get_user(call.from_user.id)
    discount = _discount_for_user(u) if u else 0
    base_price = BASE_PRICES.get(months, price)

    payment_id = await db.create_payment(call.from_user.id, months, price)

    await state.update_data(
        payment_id=payment_id,
        months=months,
        price=price,
        discount_pct=discount,
    )
    await state.set_state(PaymentStates.waiting_tx_hash)

    if discount > 0:
        price_line = (
            f"Amount: <b>${price}</b> "
            f"<s>${base_price}</s> ({discount}% first-purchase discount)"
        )
    else:
        price_line = f"Amount: <b>${price}</b>"

    text = (
        f"<b>Payment for {months} mo. plan</b>\n\n"
        f"Network: <b>TRON (TRC20)</b>\n"
        f"Token: <b>USDT</b>\n"
        f"{price_line}\n\n"
        f"Send payment to:\n"
        f"<code>{wallet}</code>\n\n"
        "After transfer, send the <b>transaction hash</b> (TxID) here.\n"
        "<i>Hash looks like: abc123def456...</i>"
    )

    await call.message.edit_text(
        text,
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="Cancel", callback_data="cancel_payment")],
        ]),
    )
    await call.answer()


# --- Receive transaction hash ---

@router.message(PaymentStates.waiting_tx_hash)
async def handle_tx_hash(message: Message, state: FSMContext, bot: Bot):
    tx_hash = message.text.strip() if message.text else ""

    if len(tx_hash) < 20:
        await message.answer(
            "Hash looks too short. "
            "Please copy the TxID from your wallet and send it again."
        )
        return

    data = await state.get_data()
    payment_id   = data["payment_id"]
    months       = data["months"]
    price        = data["price"]

    await db.set_payment_tx(payment_id, tx_hash)
    await state.clear()

    admin_id = int(os.getenv("ADMIN_ID", "0"))

    await message.answer(
        f"Hash received!\n\n"
        f"<code>{tx_hash}</code>\n\n"
        f"Waiting for admin confirmation. "
        f"Usually takes up to 30 minutes.\n\n"
        f"You'll receive your VLESS key automatically after confirmation.",
        parse_mode="HTML",
    )

    user = message.from_user
    username_str = f"@{user.username}" if user.username else f"ID:{user.id}"

    u = await db.get_user(user.id)
    discount = _discount_for_user(u) if u else 0
    base = BASE_PRICES.get(months, price)
    discount_note = f"\nDiscount: {discount}% (${price} instead of ${base})" if discount else ""

    try:
        await bot.send_message(
            admin_id,
            f"<b>New payment #{payment_id}</b>\n\n"
            f"User: {username_str} ({user.full_name})\n"
            f"Plan: {months} mo. - ${price}"
            f"{discount_note}\n"
            f"TxHash: <code>{tx_hash}</code>",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="Confirm",
                        callback_data=f"admin_confirm_{payment_id}"
                    ),
                    InlineKeyboardButton(
                        text="Reject",
                        callback_data=f"admin_reject_{payment_id}"
                    ),
                ]
            ]),
        )
    except Exception as e:
        logger.warning("Failed to notify admin: %s", e)


# --- Cancel payment ---

@router.callback_query(F.data == "cancel_payment")
async def cb_cancel_payment(call: CallbackQuery, state: FSMContext):
    await state.clear()
    await call.message.edit_text(
        "Payment cancelled. Returning to main menu.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="Menu", callback_data="back_main")],
        ]),
    )
    await call.answer()
