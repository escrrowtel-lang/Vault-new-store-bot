"""Premium message theme for the Vault OTP Shop Bot.

Every function returns a Telethon-markdown string (the bot's default parse
mode: **bold**, __italic__, `code`).  Nothing here touches the database or
Telegram, so a message can be restyled without touching bot logic.

Two layouts (admin can switch in Premium Emoji & Theme):

  tree  (default)                   lines
  ╭─ 💎 **My Wallet**               💎 **My Wallet**
  │                                 ━━━━━━━━━━━━━━━━━━━━
  ├ **Balance** · `₹250`            ▸ **Balance** · `₹250`
  │                                 ━━━━━━━━━━━━━━━━━━━━
  ╰─ __Top up anytime.__            __Top up anytime.__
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
STYLES = ("tree", "lines")
LINE = DIVIDERS["classic"]
BULLET = BULLETS[0]
STYLE = "tree"


def configure(divider: str | None = None, bullet: str | None = None, style: str | None = None) -> None:
    """Change divider line / bullet / layout used by every card (unknown names are ignored)."""
    global LINE, BULLET, STYLE
    if divider in DIVIDERS:
        LINE = DIVIDERS[divider]
    if bullet in BULLETS:
        BULLET = bullet
    if style in STYLES:
        STYLE = style


def money(amount) -> str:
    """1234.5 -> ₹1,234.5 ; 50 -> ₹50 (keeps the bot's existing number style)."""
    try:
        f = float(amount)
    except (TypeError, ValueError):
        return f"₹{amount}"
    text = f"{f:,.2f}".rstrip("0").rstrip(".")
    return f"₹{text}"


# ---------------------------------------------------------------------------
# Layout engine.  Items:  ("row", label, value) | ("text", line) | ("gap",)
# ---------------------------------------------------------------------------
def _row(label, value):
    return ("row", label, value)


def _text(line):
    return ("text", line)


GAP = ("gap",)


def render(title: str, items, footer: str | None = None, icon: str = "💎") -> str:
    footer_lines = footer.split("\n") if footer else []
    out = []
    if STYLE == "tree":
        out.append(f"╭─ {icon} **{title}**")
        out.append("│")
        for it in items:
            if it[0] == "row":
                out.append(f"├ **{it[1]}** · {it[2]}")
            elif it[0] == "text":
                out.append(f"│ {it[1]}" if it[1] else "│")
            else:
                out.append("│")
        if footer_lines:
            out.append("│")
            out.append(f"╰─ {footer_lines[0]}")
            out += [f"    {ln}" for ln in footer_lines[1:]]
        else:
            out.append("╰─────")
    else:
        out.append(f"{icon} **{title}**")
        out.append(LINE)
        for it in items:
            if it[0] == "row":
                out.append(f"{BULLET} **{it[1]}** · {it[2]}")
            elif it[0] == "text":
                out.append(it[1])
            else:
                out.append("")
        if footer_lines:
            out.append(LINE)
            out += footer_lines
    return "\n".join(out)


def card(title: str, rows=None, footer: str | None = None, icon: str = "💎") -> str:
    """Title, label · value rows and optional footer in the active layout."""
    return render(title, [_row(label, value) for label, value in rows or []], footer, icon)


# ---------------------------------------------------------------------------
# user screens
# ---------------------------------------------------------------------------
def welcome(display_name: str) -> str:
    return render(
        f"Welcome to {display_name}",
        [
            _text("🔐 **Premium Telegram Accounts**"),
            _text("__Login OTP & 2FA password, delivered instantly.__"),
            GAP,
            _text("💳 **Easy UPI / QR Deposits**"),
            _text("__Pay and your balance is added fast.__"),
            GAP,
            _text("🌍 **Multiple Countries & Prices**"),
            _text("__Pick a country, see live price-wise stock.__"),
        ],
        footer="__Tap a button below to get started.__",
        icon="✨",
    )


def main_menu(display_name: str) -> str:
    return render(display_name, [_text("__Choose what you'd like to do.__")], icon="🌟")


def join_required() -> str:
    return render(
        "Join Required",
        [_text("Please join the channels below to unlock the bot.")],
        footer="Then tap **Check Again**.",
        icon="🔒",
    )


def buy_countries() -> str:
    return render("Buy Account", [_text("🌍 Select a country to see price-wise stock:")], icon="🛒")


def country_prices(country: str, total: int) -> str:
    return card(
        "Choose Your Price",
        [("Country", country), ("Total stock", f"`{total}`")],
        footer="💵 Select a price below:",
        icon="🌍",
    )


def confirm_purchase(country: str, price, stock: int) -> str:
    return render(
        "Confirm Your Order",
        [
            _row("Country", country),
            _row("Price", money(price)),
            _row("In stock", f"`{stock}`"),
            GAP,
            _text("✔️ Once you confirm, the number is **reserved** for you."),
            _text("💰 Deducted only when you **receive the login code**."),
            _text("⚠️ No cancellation: OTP delivery is guaranteed."),
        ],
        icon="🧾",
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
        return render("Transaction History", [_text("__No transactions yet.__")], icon="📜")
    return render("Transaction History", [_text(ln) for ln in lines], icon="📜")


def history_purchase(phone, country, amount, date_str) -> str:
    return f"🛒 `{phone}` · {country} · **{money(amount)}** · {date_str}"


def history_deposit(amount, date_str) -> str:
    return f"💰 Deposit · **+{money(amount)}** · {date_str}"


def referral(link, percent, max_bonus, invited, paid, earned, withdrawable, min_wd) -> str:
    return render(
        "Referral Program",
        [
            _text("🔗 **Your referral link**"),
            _text(f"`{link}`"),
            GAP,
            _text(f"🎁 **{percent}%** of your referral's **first deposit** (up to {money(max_bonus)})"),
            GAP,
            _row("Invited", f"**{invited}**"),
            _row("Bonus paid", f"**{paid}**"),
            _row("Total earned", f"**{money(earned)}**"),
            GAP,
            _row("Withdrawable", money(withdrawable)),
            _row("Minimum withdrawal", money(min_wd)),
        ],
        footer="__Share your link and start earning!__",
        icon="👥",
    )


def deposit_prompt(min_deposit) -> str:
    return render(
        "Add Funds",
        [_text("💵 Send the amount you want to add."), _row("Minimum", f"₹{min_deposit}")],
        icon="💳",
    )


def instant_upi_pay(amount, upi_id, minutes) -> str:
    return render(
        "Instant UPI",
        [
            _row("Pay exactly", f"₹{amount}"),
            _row("UPI ID", f"`{upi_id}`"),
            _row("Time limit", f"{minutes} minutes"),
            GAP,
            _text("1️⃣ Pay the exact amount in any UPI app."),
            _text("2️⃣ Tap **I've paid** and send your UTR."),
        ],
        footer="✅ Your balance is added automatically once verified.",
        icon="⚡",
    )


def pending_deposit(amount, txn_id, submitted) -> str:
    return card(
        "Deposit Pending",
        [("Amount", money(amount)), ("Txn ID", f"`{txn_id}`"), ("Submitted", submitted)],
        footer="__Please wait for admin approval, or cancel it first.__",
        icon="⏳",
    )


def steps(active: int = 0, labels=("Pay", "Verify", "Credited")) -> str:
    """Little progress tracker: ◉ Pay ─ ○ Verify ─ ○ Credited  (active = index of the current step)."""
    return " ─ ".join(f"{'●' if i < active else '◉' if i == active else '○'} {name}" for i, name in enumerate(labels))


def binance_pay(amount, usdt, rate, coin, methods, minutes) -> str:
    return render(
        "Binance Deposit",
        [
            _text(steps(0)),
            GAP,
            _row("Deposit", f"₹{amount}"),
            _row("Send exactly", f"`{usdt} {coin}`"),
            _row("Rate", f"₹{rate} / {coin}"),
            _row("Time limit", f"{minutes} minutes"),
            GAP,
            _text(methods),
            GAP,
            _text("1️⃣ Send **at least** the amount above."),
            _text("2️⃣ Tap the button below and send your **Order ID / TXID**."),
        ],
        footer="✅ Verified by the bot automatically - no waiting for an admin.",
        icon="🪙",
    )


def receipt(amount, via, ref, balance=None) -> str:
    rows = [("Amount", f"`{money(amount)}`"), ("Method", via)]
    if ref:
        rows.append(("Reference", f"`{ref}`"))
    if balance is not None:
        rows.append(("New balance", f"`{money(balance)}`"))
    return render(
        "Deposit Successful",
        [_text(steps(3)), GAP] + [_row(a, b) for a, b in rows],
        footer="__Thank you! Your balance is ready to use.__",
        icon="✅",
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
        footer="🔒 __Never share this code with anyone.__\n⏱️ __Re-Request stays active for 72 hours.__",
        icon="🔑",
    )


if __name__ == "__main__":
    for style in STYLES:
        configure(style=style)
        print(f"===== {style} =====")
        print(welcome("OTP Shop Bot"))
        print()
        print(confirm_purchase("India", 55, 12))
        print()
        print(otp_message("+911234567890", "48213", "20/12/2026 09:41:07 PM"))
        print()
