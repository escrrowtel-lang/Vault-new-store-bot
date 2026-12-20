"""Premium message theme for the Vault OTP Shop Bot.

Pure functions that return Telegram HTML strings (use parse_mode="html").
Nothing here touches the database or Telegram, so each function can be
dropped into existing handlers by replacing the plain-text message.

Example (Telethon):
    await event.respond(ui_theme.welcome(name, balance), parse_mode="html")
"""

from __future__ import annotations

from html import escape

LINE = "━━━━━━━━━━━━━━━━━━━━"
THIN = "┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈"
BRAND = "VAULT"


def _e(value) -> str:
    return escape(str(value), quote=False)


def money(amount) -> str:
    """Format a rupee amount: 1234.5 -> ₹1,234.50"""
    try:
        return f"₹{float(amount):,.2f}"
    except (TypeError, ValueError):
        return f"₹{_e(amount)}"


def card(title: str, rows: list[tuple[str, object]] | None = None,
         footer: str | None = None, icon: str = "💎") -> str:
    """Generic premium card: title, divider, label/value rows, optional footer."""
    parts = [f"{icon} <b>{_e(title)}</b>", f"<code>{LINE}</code>"]
    for label, value in rows or []:
        parts.append(f"▸ <b>{_e(label)}</b> · {value}")
    if footer:
        parts += [f"<code>{LINE}</code>", footer]
    return "\n".join(parts)


def welcome(name: str, balance, bot_name: str = BRAND) -> str:
    return (
        f"✨ <b>Welcome to {_e(bot_name)}</b> ✨\n"
        f"<code>{LINE}</code>\n"
        f"Hello, <b>{_e(name)}</b> 👋\n\n"
        f"💼 <b>Wallet</b> · <code>{money(balance)}</code>\n"
        f"<code>{LINE}</code>\n"
        "⚡ Instant delivery   🛡️ Verified sessions   🔁 72h OTP re-request\n\n"
        "<i>Choose an option below to get started.</i>"
    )


def wallet(balance, total_spent=0, referrals=0) -> str:
    return card(
        "My Wallet",
        [
            ("Balance", f"<code>{money(balance)}</code>"),
            ("Total spent", f"<code>{money(total_spent)}</code>"),
            ("Referrals", f"<code>{_e(referrals)}</code>"),
        ],
        footer="<i>Top up anytime via UPI.</i>",
        icon="💼",
    )


def country_item(flag: str, country: str, price, stock: int) -> str:
    status = "🟢 In stock" if stock > 0 else "🔴 Sold out"
    return f"{flag} <b>{_e(country)}</b> · {money(price)} · {status} ({_e(stock)})"


def purchase_success(number: str, country: str, price, balance_left) -> str:
    return card(
        "Purchase Successful",
        [
            ("Country", _e(country)),
            ("Number", f"<code>{_e(number)}</code>"),
            ("Paid", money(price)),
            ("Balance left", money(balance_left)),
        ],
        footer="📩 Request the login code in Telegram, then press <b>Get OTP</b>.",
        icon="✅",
    )


def otp_delivered(number: str, otp: str, received_at: str) -> str:
    """received_at: already formatted, e.g. '20 Dec 2026, 09:41 PM IST'."""
    return card(
        "OTP Received",
        [
            ("Number", f"<code>{_e(number)}</code>"),
            ("Code", f"<code>{_e(otp)}</code>"),
            ("Arrived", _e(received_at)),
        ],
        footer="🔒 <i>Never share this code with anyone.</i>",
        icon="🔑",
    )


def deposit_instructions(amount, upi_id: str, payee: str) -> str:
    return card(
        "Add Funds · UPI",
        [
            ("Amount", f"<code>{money(amount)}</code>"),
            ("UPI ID", f"<code>{_e(upi_id)}</code>"),
            ("Payee", _e(payee)),
        ],
        footer="📸 After paying, send <b>one</b> payment screenshot here.",
        icon="💳",
    )


def deposit_approved(amount, balance) -> str:
    return card(
        "Deposit Approved",
        [("Credited", money(amount)), ("New balance", money(balance))],
        icon="🎉",
    )


def inactive_alert(number: str, tg_name: str | None = None, reason: str = "Session inactive") -> str:
    rows = [("Number", f"<code>{_e(number)}</code>")]
    if tg_name:
        rows.append(("Profile", _e(tg_name)))
    rows.append(("Reason", _e(reason)))
    return card(
        "Stock Alert",
        rows,
        footer="Choose an action: <b>Replace Session</b> or <b>Remove From Stock</b>.",
        icon="🚨",
    )


def admin_stats(users: int, available: int, sold: int, revenue) -> str:
    return card(
        "Admin Dashboard",
        [
            ("Users", f"<code>{_e(users)}</code>"),
            ("Available", f"<code>{_e(available)}</code>"),
            ("Sold", f"<code>{_e(sold)}</code>"),
            ("Revenue", f"<code>{money(revenue)}</code>"),
        ],
        icon="🛡️",
    )


if __name__ == "__main__":
    # Quick visual check:  python ui_theme.py
    print(welcome("Rahul", 250))
    print()
    print(purchase_success("+91 98765 43210", "India", 50, 200))
    print()
    print(otp_delivered("+91 98765 43210", "48213", "20 Dec 2026, 09:41 PM IST"))
    print()
    print(inactive_alert("+91 98765 43210", "Rahul S."))
