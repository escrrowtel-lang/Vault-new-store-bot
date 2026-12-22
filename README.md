<div align="center">

# 🔐 Vault · OTP Shop Bot

**A fast, reliable Telegram storefront for OTP numbers — with wallet, UPI deposits, referrals and a full admin panel.**

![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)
![Telethon](https://img.shields.io/badge/Telethon-1.36-2CA5E0?logo=telegram&logoColor=white)
![MongoDB](https://img.shields.io/badge/MongoDB-Motor-47A248?logo=mongodb&logoColor=white)
![Status](https://img.shields.io/badge/status-active-success)

</div>

---

## ✨ Highlights

| | |
|---|---|
| 🌍 **Country-wise stock** | Buyers browse and buy numbers by country (Server 1 stock). |
| ⚡ **Instant OTP delivery** | OTPs are forwarded automatically, with the exact Telegram arrival time (IST). Re-request window: 72 h. |
| 🩺 **Session health checks** | Every session is verified before sale; post-purchase warranty replacement is built in. |
| 💳 **Wallet & UPI deposits** | Balance, UPI deposits with proof, withdrawals. |
| 🎁 **Referrals** | Configurable bonus percentage and cap. |
| 🪙 **Binance deposits** | USDT: user sends the Order ID (or on-chain TXID), verified through the Binance API (read-only key), rate set by admin, 20 min window. |
| ⚡ **Instant UPI** | Add Credit → choose UPI or Binance → amount. UPI shows a QR with the exact amount; the user sends the UTR (10–20 digits) and the Gmail-verified payment is credited automatically (10 min window). No manual screenshot flow. |
| 🎨 **Editable menus** | Admin → Messages & Buttons: rename buttons, change emoji/colour, move left/right/up/down, hide, add custom buttons, edit message texts. |
| ✨ **Premium emoji** | Map any normal emoji to a Telegram Premium emoji once; it is used everywhere in the bot (messages and button icons). Per-button premium icons too. |
| 📱 **WhatsApp accounts** | Users buy from a table with hidden numbers and get the full number + editable rules at once. Admin Panel → 📱 WhatsApp Management: active orders, listed/sold numbers, add, change price/country, delete, send OTP, edit rules. Commands `/addwa /listwa /otp /cancelwa` also work. |
| 👋 **Account card** | /start and the main menu show a table with User ID, tier and balance in rupees (rich message, text fallback). |
| 📊 **Rich tables** | Buy screens (countries, prices, confirm) are sent as Telegram Rich Messages with real tables; falls back to text automatically. Switch in Theme. |
| 🎨 **Themes** | New default **tree** layout (`╭─ ├ ╰─`) or the classic **lines** layout; pick divider and bullet too, all from the admin panel. |
| 🛡️ **Admin panel** | Dynamic admins, force-join channels, support link, logs channel, live settings. |
| 🔧 **Inactive-stock tools** | One-tap **Replace Session** or **Remove From Stock** when a session goes inactive. |

---

## 🚀 Quick start

```bash
git clone https://github.com/escrrowtel-lang/Vault-new-store-bot.git
cd Vault-new-store-bot

python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt

cp env.example .env      # then fill in the values below
python bot.py
```

**Requirements:** Python 3.10+, MongoDB (local or Atlas), Telegram `API_ID` / `API_HASH`, and a bot token from [@BotFather](https://t.me/BotFather).

---

## ⚙️ Configuration

### Required

| Key | Description |
|-----|-------------|
| `API_ID` | From [my.telegram.org](https://my.telegram.org) |
| `API_HASH` | From [my.telegram.org](https://my.telegram.org) |
| `BOT_TOKEN` | From @BotFather |
| `MONGO_URL` | `mongodb://localhost:27017` or an Atlas URI |
| `ADMIN_IDS` | Comma-separated Telegram user IDs |
| `SESSION_ENC_KEY` | Encryption key for the database. Generate with `python secure_store.py genkey` |

### Binance deposits (optional)

1. Binance → API Management → create a key with **only "Enable Reading"** and restrict it to the VPS IP.
2. Put `BINANCE_API_KEY`, `BINANCE_API_SECRET`, `BINANCE_PAY_ID` and/or `BINANCE_DEPOSIT_ADDRESS` + `BINANCE_NETWORK` in `.env`.
3. Admin → Finance → **🪙 Binance Deposits**: *Set rate* (rupees per 1 USDT), *Test API*, then *Turn ON*.

The user pays in USDT and sends the Order ID (Binance Pay) or TXID (on-chain); the bot finds it in your own Binance history and credits the balance once. The rate is locked when the deposit starts.

### Instant UPI (optional)

| Key | Description |
|-----|-------------|
| `UPI_MAIL_USER` | The Gmail that receives your UPI app's "payment received" mails |
| `UPI_MAIL_APP_PASSWORD` | Gmail **App Password** (16 letters) from myaccount.google.com/apppasswords |
| `UPI_MAIL_SENDER` | A word in the sender address of those mails (e.g. `famapp`) |

Then switch it on in **Admin → Finance → ⚡ Instant UPI (Email)** (use *Test Gmail login* first). Only mails from the trusted sender that pass Gmail's DKIM check are accepted; each payment can credit one deposit only, and the payment must be made after the deposit was requested.

### Premium emoji (optional)

Admin → **Messages & Buttons → ✨ Premium Emoji & Theme**.

1. **Add premium emoji** and send a message like `🛒 <premium emoji>` (the normal emoji first, then the premium one from your emoji keyboard). From then on every 🛒 in the bot becomes that premium emoji.
2. **Turn ON.** The bot first sends a real test message and test button; if Telegram rejects it, it stays OFF.
3. For a single button, open it in **Buttons & layout → Emoji** and send a premium emoji.

Telegram rules: the account that **owns the bot** must have Telegram Premium (Bot API 9.4), otherwise Telegram shows the normal emoji. Button icons need a recent Telethon (`pip install -U telethon`); the menu shows ❌ if yours is too old.

### Optional

`MONGO_DB_NAME` (default `otp_bot_sale`), `BOT_DISPLAY_NAME`, `DEFAULT_PRICE`, `MIN_DEPOSIT`, `UPI_ID`, `PAYEE_NAME`, `SUPPORT_LINK`, `FORCE_JOIN_CHAT_IDS`, `LOGS_CHANNEL_ID`, `REFERRAL_BONUS_PERCENT`, `REFERRAL_BONUS_MAX`.

> Most settings can also be changed at runtime from **Admin Panel → Bot Settings**.

---

## 🖥️ Production (Ubuntu VPS)

Run the bot under **systemd** (or `tmux` / `screen`) so it survives disconnects:

```ini
# /etc/systemd/system/vault-bot.service
[Unit]
Description=Vault OTP Shop Bot
After=network-online.target

[Service]
WorkingDirectory=/opt/Vault-new-store-bot
ExecStart=/opt/Vault-new-store-bot/venv/bin/python bot.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl enable --now vault-bot
journalctl -u vault-bot -f
```

---

## 🔒 Security

- **Never commit `.env`** or any `*.session` file (both are already in `.gitignore`).
- **Database encryption:** `session_string` and `twofa_password` are encrypted (Fernet / AES-128-CBC + HMAC) before they reach MongoDB, using `SESSION_ENC_KEY`. Existing plaintext records are encrypted automatically on the first start (take a `mongodump` backup first). Back up the key offline: if it is lost, the stored sessions cannot be recovered. For rotation use `SESSION_ENC_KEY=<new>,<old>`.
- A Telethon `StringSession` gives full access to its account. Keep MongoDB private (bind to localhost or use Atlas IP allow-listing) and use a strong database password.
- If a token or session leaks, revoke it immediately (BotFather `/revoke`, or terminate the session from Telegram).

---

## 📁 Project layout

```
bot.py              main bot (handlers, admin panel, payments)
account_manager.py  Telethon session monitoring & OTP forwarding
secure_store.py     encryption of sessions / 2FA passwords in MongoDB
upi_mail.py         Gmail-verified instant UPI deposits
binance_pay.py      Binance (Pay / on-chain USDT) deposits verified by API
menu_config.py      editable buttons & message texts (MongoDB)
menu_admin.py       admin UI for Messages & Buttons
premium_emoji.py    premium emoji mapping, button icons, divider/bullet theme
ui_theme.py         premium message templates (tree / lines layouts)
wa_shop.py          Buy WhatsApp Account (orders, admin commands)
rich_ui.py          Telegram Rich Messages (tables) over the Bot API, with text fallback
requirements.txt    dependencies
env.example         configuration template
```

---

## 📜 Changelog (this build)

- **Inactive stock actions** — admins get *Replace Session* / *Remove From Stock*. Replacement validates the new StringSession, updates the same stock record, marks it available and clears old inactive/sold OTP state; an invalid session stays inactive. Removal deletes the record and disconnects its client.
- **Telegram profile name in stock** — `tg_name`, `tg_user_id`, `tg_username` are saved (also for bulk-added sessions), shown in the admin stock list, and backfilled automatically for older records.
- **Exact OTP timestamp** — buyer and admin OTP messages show the Telegram arrival time in IST (`last_otp_received_at`).
- **Sold-status redeploy fix** — invalid session + `available` → `inactive`; invalid session + `sold` → stays `sold`.
- **No repeat alerts for dead sold sessions** — the dead session string is removed and `monitor_disabled=true` is stored, so it is not re-checked on every restart.
- **ButtonUrlInvalidError fix** — invalid legacy Support URLs are ignored; `@username` and `t.me/username` are normalised to `https://t.me/username`; malformed URLs are rejected in Admin Settings.
- Earlier OTP-only, centralised settings and single-proof deposit fixes are retained.
