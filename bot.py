"""
bot.py - entry point.

Run:
    python bot.py

Environment variables are loaded from .env (see .env.example).
"""

import asyncio
import logging
import os

from aiogram import Bot, Dispatcher
from aiogram.fsm.storage.memory import MemoryStorage
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from dotenv import load_dotenv

import database as db
from xui_api import XUIApi
from tron_api import TronApi
from handlers import user, admin, payment


# --- Config ---

load_dotenv()

BOT_TOKEN    = os.getenv("BOT_TOKEN", "")
ADMIN_ID     = int(os.getenv("ADMIN_ID", "0"))
USDT_WALLET  = os.getenv("USDT_WALLET", "")
XRAY_URL    = os.getenv("XRAY_URL", "")
XRAY_USER   = os.getenv("XRAY_USER", "")
XRAY_PASS   = os.getenv("XRAY_PASS", "")
INBOUND_ID  = int(os.getenv("XRAY_INBOUND_ID", "1"))
SERVER_HOST = os.getenv("SERVER_HOST", "")
SERVER_PORT = int(os.getenv("SERVER_PORT", "443"))

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


# --- Scheduler: check pending payments ---

async def check_pending_payments(bot: Bot, xui: XUIApi):
    """Every 30 seconds check pending payments via Tron Grid API."""
    if not USDT_WALLET:
        return

    pending = await db.get_pending_payments()
    for payment in pending:
        if not payment.get("tx_hash"):
            continue

        tron = TronApi(
            to_address=USDT_WALLET,
            expected_amount_usdt=payment["price_usd"],
        )

        result = await tron.check_transaction(payment["tx_hash"])
        await tron.close()

        if result["valid"] and result["confirmed"]:
            logger.info("Payment #%s: auto-confirmed via TRON (tx=%s)", payment["id"], payment["tx_hash"])

            user_id     = payment["user_id"]
            plan_months = payment["plan_months"]
            price_usd   = payment["price_usd"]

            await db.confirm_payment(payment["id"], admin_id=0)
            await db.set_first_purchase_done(user_id)

            client_info = await xui.add_client(user_id, days=30 * plan_months)

            if client_info:
                await db.create_subscription(
                    user_id=user_id,
                    plan_months=plan_months,
                    price_usd=price_usd,
                    vless_key=client_info["vless_key"],
                    xui_client_id=client_info["client_id"],
                )

                from datetime import datetime, timedelta
                expires = (datetime.utcnow() + timedelta(days=30 * plan_months)).strftime("%d.%m.%Y")
                try:
                    await bot.send_message(
                        user_id,
                        f"Payment confirmed!\n\n"
                        f"Plan: {plan_months} mo. - ${price_usd}\n"
                        f"Active until: {expires}\n\n"
                        f"Your VLESS key:\n<code>{client_info['vless_key']}</code>\n\n"
                        f"Copy the key into V2RayTun (iPhone) or v2rayNG (Android).\n"
                        f"Or open your Account for QR code.",
                        parse_mode="HTML",
                    )
                except Exception as e:
                    logger.warning("Failed to notify user %s: %s", user_id, e)
            else:
                logger.error("Payment #%s: confirmed but failed to create 3X-UI client for user %s",
                             payment["id"], user_id)
                try:
                    await bot.send_message(
                        user_id,
                        "Payment confirmed, but there was an error creating your subscription.\n"
                        "Please contact support.",
                    )
                except Exception:
                    pass

        elif result["valid"] and not result["confirmed"]:
            logger.debug("Payment #%s: valid but unconfirmed (%d conf), waiting...",
                         payment["id"], result.get("confirmations", 0))

        elif not result["valid"] and result.get("error") and "not found" not in result["error"].lower():
            logger.warning("Payment #%s: invalid - %s", payment["id"], result["error"])
            await db.reject_payment(payment["id"], admin_id=0)
            try:
                await bot.send_message(
                    payment["user_id"],
                    f"Payment rejected automatically.\n\n"
                    f"Reason: {result['error']}\n\n"
                    f"Please check:\n"
                    f"- Wallet address (TRC20)\n"
                    f"- Payment amount\n"
                    f"- Correct network (TRC20, not ERC20)\n\n"
                    f"Try again or contact support.",
                    parse_mode="HTML",
                )
            except Exception as e:
                logger.warning("Failed to notify user %s: %s", payment["user_id"], e)


async def check_expired_subscriptions(bot: Bot, xui: XUIApi):
    """Every 6 hours check expired subscriptions and deactivate clients in 3X-UI."""
    expired = await db.get_expired_subscriptions()
    for sub in expired:
        logger.info("Deactivating expired subscription #%s (user %s)", sub["id"], sub["user_id"])
        await db.expire_subscription(sub["id"])
        if sub.get("xui_client_id"):
            await xui.delete_client(sub["xui_client_id"])
        try:
            await bot.send_message(
                sub["user_id"],
                "Your subscription has expired.\n\n"
                "To renew, go to the menu and select 'Buy subscription'.",
                parse_mode="HTML",
            )
        except Exception as e:
            logger.warning("Failed to notify %s: %s", sub["user_id"], e)


# --- Main ---

async def main():
    if not BOT_TOKEN:
        raise ValueError("BOT_TOKEN is not set in .env")

    await db.init_db()
    logger.info("Database initialized.")

    xui = XUIApi(
        base_url=XRAY_URL,
        username=XRAY_USER,
        password=XRAY_PASS,
        inbound_id=INBOUND_ID,
        server_host=SERVER_HOST,
        server_port=SERVER_PORT,
    )
    ok = await xui.login()
    if not ok:
        logger.warning("Failed to authenticate with 3X-UI. Check XRAY_URL / XRAY_USER / XRAY_PASS.")

    bot = Bot(token=BOT_TOKEN)
    dp = Dispatcher(storage=MemoryStorage())
    dp["xui"] = xui

    # Register routers (order matters: payment before user, as it handles plan_*)
    dp.include_router(payment.router)
    dp.include_router(admin.router)
    dp.include_router(user.router)

    # Scheduler
    scheduler = AsyncIOScheduler()
    scheduler.add_job(
        check_expired_subscriptions,
        "interval",
        hours=6,
        args=[bot, xui],
        id="expire_check",
    )
    scheduler.add_job(
        check_pending_payments,
        "interval",
        seconds=30,
        args=[bot, xui],
        id="tron_payment_check",
    )
    scheduler.start()
    logger.info("Scheduler started (expired sub check every 6h, payment check every 30s).")

    await bot.delete_webhook(drop_pending_updates=True)
    logger.info("Webhook deleted, pending updates cleared.")

    logger.info("Bot started. Waiting for messages...")
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        scheduler.shutdown()
        await xui.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
