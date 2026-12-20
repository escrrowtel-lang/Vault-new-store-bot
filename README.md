# Vault / OTP Shop Bot (Server 1)

Telegram OTP number shop bot with balance, deposits (UPI), referrals, admin panel, and automatic session health checks.

## Features

- Buy OTP numbers by country (Server 1 stock)
- Auto OTP delivery + re-request (72h window)
- Session health check before sale + post-purchase warranty replacement
- Inactive stock admin actions: **Replace Session** / **Remove From Stock**
- UPI deposits, withdrawals, referral bonus
- Force-join channels, support link, dynamic admins
- MongoDB storage

## Requirements

- Python 3.10+
- MongoDB (local or Atlas)
- Telegram API ID / HASH + Bot Token

## Quick setup

```bash
# 1. Clone
git clone https://github.com/escrrowtel-lang/Vault-new-store-bot.git
cd Vault-new-store-bot

# 2. Virtualenv
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# 3. Config
cp env.example .env
nano .env   # fill API_ID, API_HASH, BOT_TOKEN, MONGO_URL, ADMIN_IDS

# 4. Run
python bot.py
```

## Required `.env` keys

| Key | Description |
|-----|-------------|
| `API_ID` | From my.telegram.org |
| `API_HASH` | From my.telegram.org |
| `BOT_TOKEN` | From @BotFather |
| `MONGO_URL` | e.g. `mongodb://localhost:27017` or Atlas URI |
| `ADMIN_IDS` | Comma-separated Telegram user IDs |
| `MONGO_DB_NAME` | Optional, default `otp_bot_sale` |

Optional: `UPI_ID`, `PAYEE_NAME`, `SUPPORT_LINK`, `FORCE_JOIN_CHAT_IDS`, `LOGS_CHANNEL_ID`, prices, referral settings.

Most runtime settings can also be changed from **Admin Panel → Bot Settings**.

## VPS (Ubuntu) production tips

Use `screen` / `tmux` or a systemd service so the bot survives disconnects.

**Never commit your real `.env` file.**

## Files

- `bot.py` — main bot
- `account_manager.py` — Telethon session monitoring & OTP forwarding
- `requirements.txt` — dependencies
- `env.example` — config template

## Notes (this build)

- Inactive stock → admin buttons for replace session / remove
- Sold invalid sessions are not re-notified on every restart
- OTP messages show exact Telegram arrival time (IST)
- Support URL validation to avoid ButtonUrlInvalidError
