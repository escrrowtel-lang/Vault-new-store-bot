"""Premium message theme for the Vault OTP Shop Bot.

Every function returns a Telethon-markdown string (the bot's default parse
mode: **bold**, __italic__, `code`).  Nothing here touches the database or
Telegram, so a message can be restyled without touching bot logic.
"""

from __future__ import annotations

DIVIDERS = {
    "classic": "━━━━━━━━━━━━━━━━━━━━",
    "double": "════════════════════",
    "dots": "┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈",
    "stars": "✦ ✦ ✦ ✦ ✦ ✦ ✦ ✦ ✦ ✦",
    "diamonds": "◆◇◆◇◆◇◆◇◆◇◆◇◆◇◆◇◆◇",
    "gold": "⟡──────✦──────⟡",
    "wave": "﹏﹏﹏﹏﹏﹏﹏﹏﹏﹏",
    "sparkle": "·:*¨¨*:·.·:*¨¨*:·.·:*",
}
BULLETS = ["▸", "✦", "➤", "❖", "◈", "✧", "•", "»"]
LINE = DIVIDERS["classic"]
BULLET = BULLETS[0]


def configure(divider: str | None = None, bullet: str | None = None) -> None:
    """Change the divider line / bullet used by every card (names from DIVIDERS / BULLETS)."""
    global LINE, BULLET
    if divider in DIVIDERS:
        LINE = DIVIDERS[divider]
    if bullet in BULLETS:
        BULLET = bullet


def money(amount) -> str:
    """1234.5 -> ₹1,234.5 ; 50 -> ₹50 (keeps the bot's existing number style)."""
    try:
        f = float(amount)
    except (TypeError, ValueError):
        return f"₹{amount}"
    text = f"{f:,.2f}".rstrip("0").rstrip(".")
    return f"₹{text}"


def card(title: str, rows=None, footer: str | None = None, icon: str = "💎") -> str:
    """Title, divider, bullet label · value rows, optional footer."""
    out = [f"{icon} **{title}**", LINE]
    for label, value in rows or []:
        out.append(f"{BULLET} **{label}** · {value}")
    if footer:
        out += [LINE, footer]
    return "\n".join(out)


# ---------- user screens ----------

def welcome(display_name: str) -> str:
    return (
        f"✨ **Welcome to {display_name}** ✨\n"
        f"{LINE}\n"
        "🔐 **Premium Telegram Accounts**\n"
        "     Login OTP & 2FA password, delivered instantly.\n\n"
        "💳 **Easy UPI / QR Deposits**\n"
        "     Send the payment screenshot, get approved fast.\n\n"
        "🌍 **Multiple Countries & Prices**\n"
        "     Pick your country and see live price-wise stock.\n"
        f"{LINE}\n"
        "__Tap a button below to get started.__"
    )


def main_menu(display_name: str) -> str:
    return f"🌟 **{display_name}**\n{LINE}\n__Choose what you'd like to do.__"


def join_required() -> str:
    return (
        "🔒 **Join Required**\n"
        f"{LINE}\n"
        "Please join the channels below to unlock the bot,\n"
        "then tap **Check Again**."
    )


def buy_countries() -> str:
    return (
        "🛒 **Buy Account**\n"
        f"{LINE}\n"
        "🌍 Select a country to see price-wise stock:"
    )


def country_prices(country: str, total: int) -> str:
    return card(
        "Choose Your Price",
        [("Country", country), ("Total stock", f"`{total}`")],
        footer="💵 Select a price below:",
        icon="🌍",
    )


def confirm_purchase(country: str, price, stock: int) -> str:
    return (
        "🧾 **Confirm Your Order**\n"
        f"{LINE}\n"
        f"{BULLET} **Country** · {country}\n"
        f"{BULLET} **Price** · {money(price)}\n"
        f"{BULLET} **In stock** · `{stock}`\n"
        f"{LINE}\n"
        "✔️ Once you confirm, the number is **reserved** for you.\n"
        "💰 The amount is deducted only when you **successfully receive the login code**.\n"
        "⚠️ Cancellation is not available on this server because OTP delivery is guaranteed."
    )


def purchase_success(phone: str, twofa_password: str | None = None) -> str:
    rows = [("Number", f"`{phone}`")]
    if twofa_password:
        rows.append(("2FA Password", f"`{twofa_password}`"))
    return card(
        "Purchase Successful",
        rows,
        footer=(
            "📲 Log in to Telegram with this number.\n"
            "The OTP will appear here automatically.\n"
            "__Need a fresh code later? Tap the button below.__"
        ),
        icon="✅",
    )


def balance(amount) -> str:
    return card(
        "My Wallet",
        [("Balance", f"`{money(amount)}`")],
        footer="__Top up anytime with UPI / QR.__",
        icon="💼",
    )


def history(lines: list[str]) -> str:
    if not lines:
        return f"📜 **Transaction History**\n{LINE}\n__No transactions yet.__"
    return f"📜 **Transaction History**\n{LINE}\n" + "\n".join(lines)


def history_purchase(phone, country, amount, date_str) -> str:
    return f"🛒 `{phone}` · {country} · **{money(amount)}** · {date_str}"


def history_deposit(amount, date_str) -> str:
    return f"💰 Deposit · **+{money(amount)}** · {date_str}"


def referral(link, percent, max_bonus, invited, paid, earned, withdrawable, min_wd) -> str:
    return (
        "👥 **Referral Program**\n"
        f"{LINE}\n"
        "🔗 **Your referral link**\n"
        f"`{link}`\n\n"
        f"🎁 **Bonus** · {percent}% of your referral's **first deposit** (up to {money(max_bonus)})\n"
        f"{LINE}\n"
        "📊 **Your stats**\n"
        f"{BULLET} Invited · **{invited}**\n"
        f"{BULLET} Bonus paid · **{paid}**\n"
        f"{BULLET} Total earned · **{money(earned)}**\n"
        f"{LINE}\n"
        f"💸 **Withdrawable** · {money(withdrawable)}\n"
        f"📏 **Minimum withdrawal** · {money(min_wd)}\n\n"
        "__Share your link and start earning!__"
    )


def deposit_prompt(min_deposit) -> str:
    return (
        "💳 **Add Funds**\n"
        f"{LINE}\n"
        "💵 Send the amount you want to add.\n"
        f"{BULLET} **Minimum** · ₹{min_deposit}"
    )


def instant_upi_pay(amount, upi_id, minutes) -> str:
    return (
        "⚡ **Instant UPI**\n"
        f"{LINE}\n"
        f"{BULLET} **Pay exactly** · ₹{amount}\n"
        f"{BULLET} **UPI ID** · `{upi_id}`\n"
        f"{BULLET} **Time limit** · {minutes} minutes\n"
        f"{LINE}\n"
        "1️⃣ Pay the exact amount in any UPI app.\n"
        "2️⃣ Tap **I've paid** and send your UTR.\n"
        "✅ Your balance is added automatically once the payment is verified."
    )


def pending_deposit(amount, txn_id, submitted) -> str:
    return card(
        "Deposit Pending",
        [("Amount", money(amount)), ("Txn ID", f"`{txn_id}`"), ("Submitted", submitted)],
        footer="__Please wait for admin approval, or cancel it first.__",
        icon="⏳",
    )


def otp_message(phone: str, otp: str, received_at: str, twofa_password: str | None = None) -> str:
    rows = [
        ("Phone", f"`{phone}`"),
        ("OTP", f"`{otp}`"),
        ("Received", f"`{received_at} IST`"),
    ]
    if twofa_password:
        rows.append(("Password", f"`{twofa_password}`"))
    return card(
        "Login Code",
        rows,
        footer=(
            "🔒 __Never share this code with anyone.__\n"
            "⏱️ __Re-Request stays active for 72 hours.__"
        ),
        icon="🔑",
    )


if __name__ == "__main__":
    print(welcome("OTP Shop Bot"))
    print()
    print(confirm_purchase("India", 55, 12))
    print()
    print(purchase_success("+911234567890", "pass123"))
    print()
    print(otp_message("+911234567890", "48213", "20/12/2026 09:41:07 PM"))
