# SaveNet VPN Bot

Telegram bot for selling VPN subscriptions with automated USDT TRC20 payments and VLESS key distribution.

## Features

- **Subscription plans**: 1, 3, and 6 month plans with USDT TRC20 payments
- **Auto-payment verification**: Validates transactions via Tron Grid API (amount, recipient, confirmations)
- **3X-UI integration**: Automatically creates/deletes VLESS+Reality clients via 3X-UI REST API
- **QR codes**: Generates QR codes for easy mobile app setup
- **Promo codes**: Built-in promo code system with 7-day free trials
- **Referral program**: Invite friends, earn free months (every 7 paid referrals = 1 free month)
- **First-purchase discounts**: 20% standard, 33% via referral link
- **Admin panel**: /admin, /stats, /users, /pending, /block, /unblock
- **Auto-expiry**: Scheduler deactivates expired subscriptions and removes 3X-UI clients
- **Subscription management**: Extend, create, expire subscriptions with full lifecycle

## Tech Stack

- **Python 3.10+**
- **aiogram 3.7** - async Telegram bot framework
- **aiosqlite** - async SQLite database
- **aiohttp** - async HTTP client (3X-UI API, Tron API)
- **APScheduler** - background job scheduling
- **qrcode + Pillow** - QR code generation
- **3X-UI** - Xray/VLESS panel with Reality protocol
- **Tron Grid API** - USDT TRC20 payment verification

## Architecture

```
Telegram User
    |
    v
aiogram Bot (bot.py)
    |
    +-- handlers/user.py      # /start, menu, account, promo, referrals
    +-- handlers/payment.py   # payment flow, USDT TRC20
    +-- handlers/admin.py     # admin commands, payment confirmation
    |
    +-- database.py           # SQLite: users, subscriptions, payments, promos
    +-- xui_api.py            # 3X-UI REST API client (VLESS+Reality)
    +-- tron_api.py           # Tron Grid API (payment verification)
    |
    +-- APScheduler
        +-- check_pending_payments (every 30s)
        +-- check_expired_subscriptions (every 6h)
```

## Setup

1. Clone the repo
2. Create virtual environment and install dependencies:
   ```bash
   python -m venv venv
   source venv/bin/activate  # Linux/Mac
   pip install -r requirements.txt
   ```
3. Copy `.env.example` to `.env` and fill in your values
4. Set up 3X-UI panel with VLESS+Reality inbound
5. Run the bot:
   ```bash
   python bot.py
   ```

## Database

SQLite with 5 tables:
- `users` - Telegram users with referral tracking
- `subscriptions` - VPN subscriptions with VLESS keys
- `payments` - USDT payment records with tx hashes
- `promo_codes` - promotional codes for free trials
- `user_promo_used` - promo code usage tracking

## User Flow

1. User starts bot -> gets welcome message with first-purchase discount
2. Chooses plan -> sees USDT wallet address and amount
3. Sends TxID after payment -> bot verifies via Tron Grid API
4. On confirmation -> 3X-UI client created, VLESS key sent to user
5. User copies key or scans QR -> connects via V2RayTun/v2rayNG

## License

MIT
