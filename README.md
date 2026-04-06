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

### Prerequisites

- VPS with Linux (Ubuntu 22.04+ recommended), minimum 1 CPU / 512 MB RAM
- Domain name (optional, but recommended for Reality SNI)
- Python 3.10+
- USDT TRC20 wallet (for receiving payments)

### Step 1: Install 3X-UI (VPN panel)

```bash
# SSH into your VPS
bash <(curl -Ls https://raw.githubusercontent.com/mhsanaei/3x-ui/master/install.sh)
```

After installation:
1. Open `https://YOUR_SERVER_IP:2053` in your browser
2. Log in with the credentials shown during install
3. Go to **Inbounds** -> **Add Inbound**
4. Configure:
   - Protocol: **VLESS**
   - Transport: **TCP**
   - Security: **Reality**
   - Dest (SNI): `www.google.com:443` (or any popular site)
   - Click **Generate** for keys (public + private)
   - Note the **Inbound ID** (usually `1`)
5. Save the inbound

### Step 2: Create Telegram Bot

1. Open [@BotFather](https://t.me/BotFather) in Telegram
2. Send `/newbot`, choose a name and username
3. Copy the **bot token**
4. Send `/mybots` -> your bot -> **Bot Settings** -> **Inline Mode** -> disable it
5. Find your own Telegram ID: send any message to [@userinfobot](https://t.me/userinfobot)

### Step 3: Deploy the Bot

```bash
# Clone the repo
git clone https://github.com/YOUR_USERNAME/savenet-vpn-bot.git
cd savenet-vpn-bot

# Create virtual environment
python3 -m venv venv
source venv/bin/activate

# Install dependencies
pip install -r requirements.txt

# Configure environment
cp .env.example .env
nano .env
```

Fill in `.env`:
```
BOT_TOKEN=123456:ABC-DEF...        # from BotFather
BOT_USERNAME=YourBotName            # without @
ADMIN_ID=123456789                  # your Telegram ID
USDT_WALLET=TYourWalletAddress...   # TRC20 address
XRAY_URL=https://1.2.3.4:2053/path # 3X-UI panel URL
XRAY_USER=admin                     # 3X-UI login
XRAY_PASS=password                  # 3X-UI password
XRAY_INBOUND_ID=1                   # inbound ID from step 1
SERVER_HOST=1.2.3.4                 # your VPS IP
SERVER_PORT=443                     # VLESS port from inbound
```

### Step 4: Run

```bash
# Test run (foreground)
python bot.py

# Production run (background, survives SSH disconnect)
nohup venv/bin/python bot.py > bot.log 2>&1 &

# Or create a systemd service (recommended)
```

#### Systemd service (optional, auto-restart on crash):

```bash
sudo tee /etc/systemd/system/vpn-bot.service << 'EOF'
[Unit]
Description=SaveNet VPN Bot
After=network.target

[Service]
Type=simple
User=root
WorkingDirectory=/root/savenet-vpn-bot
ExecStart=/root/savenet-vpn-bot/venv/bin/python bot.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable vpn-bot
sudo systemctl start vpn-bot

# Check status
sudo systemctl status vpn-bot
# View logs
journalctl -u vpn-bot -f
```

### Step 5: Test

1. Open your bot in Telegram
2. Send `/start` - you should see the welcome menu
3. Try entering a promo code: `VPN-FREE-0001` (gives 7 days free)
4. Check admin panel: `/admin`, `/stats`

### Customization

| What | Where |
|------|-------|
| Subscription prices | `handlers/user.py` -> `plans_kb()`, `handlers/payment.py` -> `BASE_PRICES` |
| Discount percentages | `handlers/user.py` -> `_discount_for_user()` |
| Promo code count/duration | `database.py` -> `_seed_promo_codes()` |
| Referral threshold | `handlers/admin.py` -> `new_count % 7` |
| Payment check interval | `bot.py` -> scheduler `seconds=30` |
| Expiry check interval | `bot.py` -> scheduler `hours=6` |
| Bot messages | `handlers/*.py` - all text strings |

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

---

**More projects:** [lcr154.github.io](https://lcr154.github.io) | [ZenMind Bot](https://github.com/lcr154/zenmind-bot) | [Video Downloader](https://github.com/lcr154/video-downloader-ext)
