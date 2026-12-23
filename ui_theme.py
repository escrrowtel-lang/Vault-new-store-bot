"""Premium message theme for the Vault OTP Shop Bot.

Every function returns a Telethon-markdown string (the bot's default parse
mode: **bold**, __italic__, `code`).  Nothing here touches the database or
Telegram, so a message can be restyled without touching bot logic.

Two layouts (admin can switch in Premium Emoji & Theme):

  elegant (default) · tree · lines  - pick in the admin panel
  tree                              lines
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
STYLES = ("elegant", "lines", "tree")
LINE = DIVIDERS["classic"]
BULLET = "◈"
STYLE = "elegant"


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
    if STYLE == "elegant":
        banner = "━━━━━━━━━━━━━━━━━━━━"
        out += [banner, f"{icon}  **{title.upper()}**", banner, ""]
        for it in items:
            if it[0] == "row":
                out.append(f"{BULLET} **{it[1]}** · {it[2]}")
            elif it[0] == "text":
                out.append(it[1])
            else:
                out.append("")
        if footer_lines:
            out += ["", "┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈┈"] + footer_lines
    elif STYLE == "tree":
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
# country flags / listing helpers
# ---------------------------------------------------------------------------
_ISO = {
    "india": "IN", "united states": "US", "usa": "US", "us": "US", "america": "US", "united kingdom": "GB",
    "uk": "GB", "england": "GB", "canada": "CA", "australia": "AU", "germany": "DE", "france": "FR",
    "italy": "IT", "spain": "ES", "portugal": "PT", "netherlands": "NL", "belgium": "BE", "switzerland": "CH",
    "austria": "AT", "sweden": "SE", "norway": "NO", "denmark": "DK", "finland": "FI", "ireland": "IE",
    "poland": "PL", "ukraine": "UA", "russia": "RU", "belarus": "BY", "kazakhstan": "KZ", "uzbekistan": "UZ",
    "turkey": "TR", "turkiye": "TR", "israel": "IL", "saudi arabia": "SA", "uae": "AE",
    "united arab emirates": "AE", "qatar": "QA", "kuwait": "KW", "oman": "OM", "bahrain": "BH", "iran": "IR",
    "iraq": "IQ", "pakistan": "PK", "bangladesh": "BD", "sri lanka": "LK", "nepal": "NP", "bhutan": "BT",
    "afghanistan": "AF", "china": "CN", "hong kong": "HK", "taiwan": "TW", "japan": "JP", "south korea": "KR",
    "korea": "KR", "vietnam": "VN", "thailand": "TH", "malaysia": "MY", "singapore": "SG", "indonesia": "ID",
    "philippines": "PH", "myanmar": "MM", "cambodia": "KH", "laos": "LA", "egypt": "EG", "morocco": "MA",
    "algeria": "DZ", "tunisia": "TN", "nigeria": "NG", "ghana": "GH", "kenya": "KE", "ethiopia": "ET",
    "south africa": "ZA", "tanzania": "TZ", "uganda": "UG", "brazil": "BR", "argentina": "AR", "chile": "CL",
    "colombia": "CO", "peru": "PE", "venezuela": "VE", "mexico": "MX", "cuba": "CU", "new zealand": "NZ",
    "greece": "GR", "czech republic": "CZ", "czechia": "CZ", "romania": "RO", "hungary": "HU", "bulgaria": "BG",
    "serbia": "RS", "croatia": "HR", "georgia": "GE", "armenia": "AM", "azerbaijan": "AZ", "moldova": "MD",
    "latvia": "LV", "lithuania": "LT", "estonia": "EE", "jordan": "JO", "lebanon": "LB", "syria": "SY",
    "yemen": "YE", "mongolia": "MN", "maldives": "MV", "cyprus": "CY", "iceland": "IS", "luxembourg": "LU",
}


# calling code -> (ISO, name): admins often store the country as "57" or "+57"
_DIAL = {
    "1": ("US", "United States"), "7": ("RU", "Russia"), "20": ("EG", "Egypt"), "27": ("ZA", "South Africa"),
    "30": ("GR", "Greece"), "31": ("NL", "Netherlands"), "32": ("BE", "Belgium"), "33": ("FR", "France"),
    "34": ("ES", "Spain"), "36": ("HU", "Hungary"), "39": ("IT", "Italy"), "40": ("RO", "Romania"),
    "41": ("CH", "Switzerland"), "43": ("AT", "Austria"), "44": ("GB", "United Kingdom"), "45": ("DK", "Denmark"),
    "46": ("SE", "Sweden"), "47": ("NO", "Norway"), "48": ("PL", "Poland"), "49": ("DE", "Germany"),
    "51": ("PE", "Peru"), "52": ("MX", "Mexico"), "53": ("CU", "Cuba"), "54": ("AR", "Argentina"),
    "55": ("BR", "Brazil"), "56": ("CL", "Chile"), "57": ("CO", "Colombia"), "58": ("VE", "Venezuela"),
    "60": ("MY", "Malaysia"), "61": ("AU", "Australia"), "62": ("ID", "Indonesia"), "63": ("PH", "Philippines"),
    "64": ("NZ", "New Zealand"), "65": ("SG", "Singapore"), "66": ("TH", "Thailand"), "81": ("JP", "Japan"),
    "82": ("KR", "South Korea"), "84": ("VN", "Vietnam"), "86": ("CN", "China"), "90": ("TR", "Turkey"),
    "91": ("IN", "India"), "92": ("PK", "Pakistan"), "93": ("AF", "Afghanistan"), "94": ("LK", "Sri Lanka"),
    "95": ("MM", "Myanmar"), "98": ("IR", "Iran"), "212": ("MA", "Morocco"), "213": ("DZ", "Algeria"),
    "216": ("TN", "Tunisia"), "234": ("NG", "Nigeria"), "233": ("GH", "Ghana"), "254": ("KE", "Kenya"),
    "251": ("ET", "Ethiopia"), "255": ("TZ", "Tanzania"), "256": ("UG", "Uganda"), "268": ("SZ", "Eswatini"),
    "351": ("PT", "Portugal"), "352": ("LU", "Luxembourg"), "353": ("IE", "Ireland"), "354": ("IS", "Iceland"),
    "357": ("CY", "Cyprus"), "358": ("FI", "Finland"), "359": ("BG", "Bulgaria"), "370": ("LT", "Lithuania"),
    "371": ("LV", "Latvia"), "372": ("EE", "Estonia"), "373": ("MD", "Moldova"), "374": ("AM", "Armenia"),
    "375": ("BY", "Belarus"), "380": ("UA", "Ukraine"), "381": ("RS", "Serbia"), "385": ("HR", "Croatia"),
    "420": ("CZ", "Czech Republic"), "679": ("FJ", "Fiji"), "880": ("BD", "Bangladesh"), "852": ("HK", "Hong Kong"),
    "886": ("TW", "Taiwan"), "960": ("MV", "Maldives"), "961": ("LB", "Lebanon"), "962": ("JO", "Jordan"),
    "963": ("SY", "Syria"), "964": ("IQ", "Iraq"), "965": ("KW", "Kuwait"), "966": ("SA", "Saudi Arabia"),
    "967": ("YE", "Yemen"), "968": ("OM", "Oman"), "971": ("AE", "UAE"), "972": ("IL", "Israel"),
    "973": ("BH", "Bahrain"), "974": ("QA", "Qatar"), "975": ("BT", "Bhutan"), "976": ("MN", "Mongolia"),
    "977": ("NP", "Nepal"), "992": ("TJ", "Tajikistan"), "994": ("AZ", "Azerbaijan"), "995": ("GE", "Georgia"),
    "998": ("UZ", "Uzbekistan"), "855": ("KH", "Cambodia"), "856": ("LA", "Laos"), "378": ("SM", "San Marino"), "505": ("NI", "Nicaragua"), "506": ("CR", "Costa Rica"),
    "507": ("PA", "Panama"), "593": ("EC", "Ecuador"), "595": ("PY", "Paraguay"), "598": ("UY", "Uruguay"),
    "591": ("BO", "Bolivia"), "502": ("GT", "Guatemala"), "503": ("SV", "El Salvador"), "504": ("HN", "Honduras"),
}


def _dial_lookup(name: str):
    digits = name.strip().lstrip("+").strip()
    return _DIAL.get(digits) if digits.isdigit() else None


def _iso_of(country: str):
    name = (country or "").strip().lower()
    d = _dial_lookup(name)
    if d:
        return d[0]
    if len(name) == 2 and name.isalpha():
        known = set(_ISO.values()) | {v[0] for v in _DIAL.values()}
        return name.upper() if name.upper() in known else None
    return _ISO.get(name)


def flag(country: str) -> str:
    """Flag emoji for a country name, 2-letter code or calling code ("57"); 🌍 when unknown."""
    code = _iso_of(country)
    if not code:
        return "🌍"
    return "".join(chr(0x1F1E6 + ord(c) - 65) for c in code)


def nice_country(country: str) -> str:
    """'INDIA' -> 'India'; '57' or '+57' -> 'Colombia'."""
    c = (country or "").strip()
    d = _dial_lookup(c)
    if d:
        return d[1]
    return c.title() if c.isupper() and len(c) > 2 else c


def country_button(country: str, count: int) -> str:
    return f"{flag(country)} {nice_country(country)} · {count}"


def price_button(price, count: int) -> str:
    """Price button label: 🔥 when nearly sold out, 💎 otherwise."""
    if count <= 3:
        return f"🔥 {money(price)} · only {count} left"
    return f"💎 {money(price)} · {count} available"


def join_lines(lines) -> str:
    """Join lines so a multi-line value stays inside the tree frame (other layouts: plain newlines)."""
    return ("\n│ " if STYLE == "tree" else "\n").join(lines)


def stock_list(rows, limit: int = 15) -> str:
    """rows = [(country, count)] -> one line per country with flag, best stocked first."""
    rows = sorted(rows, key=lambda r: (-r[1], str(r[0])))
    lines = [f"{flag(c)} **{nice_country(c)}** · `{n}` in stock" for c, n in rows[:limit]]
    if len(rows) > limit:
        lines.append(f"__…and {len(rows) - limit} more countries__")
    return join_lines(lines)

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


def buy_countries(stock_list_text: str = "", total="") -> str:
    items = [_text("🌍 Select a country to see price-wise stock:")]
    if stock_list_text:
        items += [GAP, _text(stock_list_text)]
    return render(
        "Buy Account", items,
        footer=f"📦 **{total}** accounts ready to deliver" if total != "" else None, icon="🛒")


def country_prices(country: str, total: int) -> str:
    return card(
        "Choose Your Price",
        [("Country", f"{flag(country)} {nice_country(country)}"), ("Total stock", f"`{total}`")],
        footer="💵 Select a price below:\n🔥 = almost sold out",
        icon="🌍",
    )


# ---------------------------------------------------------------------------
# rich (table) versions - sent through rich_ui, same data as the text cards
# ---------------------------------------------------------------------------
def rich_buy_countries(rows) -> str:
    """rows = [(country, stock, from_price)] best stocked first."""
    import rich_ui
    body = [[i, f"{flag(c)} {nice_country(c)}", n, money(p)] for i, (c, n, p) in enumerate(rows, 1)]
    total = sum(n for _, n, _ in rows)
    return (
        "# 🛒 Buy Telegram Account\n"
        "Pick a country to browse accounts with **instant OTP & 2FA delivery**.\n\n"
        f"**📦 Available stock · {len(rows)} countries · {total} accounts**\n\n"
        + rich_ui.table(["#", "🌍 Country", "📦 Stock", "💰 From"], body, "cllr")
        + "\n\n"
        + rich_ui.details("How buying works", rich_ui.checklist([
            "Pick a country and a price", "Confirm - the number is yours instantly",
            "Receive the login code (OTP) right here", "2FA password is delivered with the number"]))
        + "\n\n_Tap a country below to see prices._"
    )


def rich_country_prices(country: str, rows) -> str:
    """rows = [(retail_price, count)] cheapest first."""
    import rich_ui
    body = [[i, money(p), n, "🔥 Almost gone" if n <= 3 else "✅ In stock"] for i, (p, n) in enumerate(rows, 1)]
    total = sum(n for _, n in rows)
    return (
        f"# {flag(country)} {nice_country(country)}\n"
        f"**{total}** accounts available · choose your price\n\n"
        + rich_ui.table(["#", "💎 Price", "📦 Stock", "Status"], body, "clcl")
        + "\n\n_Tap a price below._"
    )


def rich_confirm(country: str, price, stock: int) -> str:
    import rich_ui
    return (
        "# 🧾 Confirm Your Order\n\n"
        + rich_ui.table(["Item", "Details"], [
            ["🌍 Country", f"{flag(country)} {nice_country(country)}"],
            ["💎 Price", money(price)],
            ["📦 In stock", stock],
        ], "ll")
        + "\n\n✔️ Once you confirm, the number is **reserved** for you.  \n"
          "💰 Deducted only when you **receive the login code**.  \n"
          "⚠️ No cancellation: OTP delivery is guaranteed."
    )


def rich_welcome(name: str, user_id, admin: bool, balance, withdrawable=None, tg_stock: int = 0, wa_stock: int = 0) -> str:
    """Account card shown on /start and in the main menu (real table)."""
    import rich_ui
    rows = [["🆔 User ID", f"`{user_id}`"],
            ["🏅 Account Tier", "Admin 👑" if admin else "Member ⭐"],
            ["💰 Available Balance", f"**{money(balance)}**"]]
    if withdrawable is not None:
        rows.append(["🏦 Withdrawable", money(withdrawable)])
    return (
        f"# 👋 Welcome back, {rich_ui.cell(name)}\n\n"
        + rich_ui.table(["👤 Account Details", "💎 Status / Value"], rows, "ll")
        + "\n\n<details><summary>⚡ **Live Stock & Services**</summary>\n\n"
          f"- 🔐 **Telegram accounts** · `{tg_stock}` ready · instant OTP & 2FA\n"
          f"- 📱 **WhatsApp numbers** · `{wa_stock}` ready · OTP delivered by admin\n"
          "- 💳 **UPI & Binance deposits** · credited automatically\n\n</details>\n\n"
          "<details><summary>🛡️ **Buyer Protection & Guarantees**</summary>\n\n"
          "- ✅ OTP delivery is guaranteed on every order\n"
          "- 🔒 Your payment is verified by the bot, never by hand\n"
          "- 📞 Any problem? Use the Support button below\n\n</details>\n\n"
          "> Select a service from the menu below to get started."
    )


def rich_balance(balance, withdrawable=None) -> str:
    import rich_ui
    rows = [["💰 Available balance", f"**{money(balance)}**"]]
    if withdrawable is not None:
        rows.append(["🏦 Withdrawable (referral)", money(withdrawable)])
    rows.append(["💳 Top-up methods", "⚡ UPI · 🪙 Binance"])
    return rich_ui.page("My Wallet", icon="💼", intro="Your balance is used for every purchase.",
                        headers=["Wallet", "Value"], rows=rows, align="lr",
                        footer="Top up any time - payments are verified automatically.")


def rich_history(items) -> str:
    """items = [(type, phone, country, amount, date_str)] newest first."""
    import rich_ui
    if not items:
        return rich_ui.page("Transaction History", icon="📜", intro="No transactions yet.")
    rows = []
    for i, (kind, phone, country, amount, date_str) in enumerate(items, 1):
        if kind == "Purchase":
            rows.append([i, "🛒 Purchase", f"{flag(country)} `{phone}`", f"-{money(amount)}", date_str])
        else:
            rows.append([i, "💰 Deposit", "Wallet top-up", f"**+{money(amount)}**", date_str])
    return rich_ui.page("Transaction History", icon="📜", intro=f"Your last {len(items)} transactions.",
                        headers=["#", "Type", "Details", "Amount", "Date"], rows=rows, align="cllrr",
                        footer="Showing newest first.")


def rich_referral(link, percent, max_bonus, invited, paid, earned, withdrawable, min_wd) -> str:
    import rich_ui
    rows = [["👥 Friends invited", f"**{invited}**"], ["✅ Bonus paid", f"**{paid}**"],
            ["💎 Total earned", f"**{money(earned)}**"], ["🏦 Withdrawable", money(withdrawable)],
            ["⬇️ Minimum withdrawal", money(min_wd)]]
    return rich_ui.page(
        "Referral Program", icon="🎁",
        intro=f"Earn **{percent}%** of every friend's **first deposit** (up to {money(max_bonus)}).",
        headers=["Your stats", "Value"], rows=rows, align="lr",
        notes=["🔗 **Your link**", f"`{link}`"], footer="Share your link and start earning!")


def rich_binance(amount, usdt, rate, coin, pay_id, address, network, minutes) -> str:
    import rich_ui
    rows = [["💵 Deposit", f"**₹{amount}**"], ["🪙 Send exactly", f"**{usdt} {coin}**"],
            ["💱 Rate", f"₹{rate} / {coin}"], ["⏱️ Time limit", f"{minutes} minutes"]]
    if pay_id:
        rows.append(["⚡ Binance Pay ID", f"`{pay_id}`"])
    if address:
        rows.append([f"⛓️ {network or 'Network'} address", f"`{address}`"])
    return rich_ui.page(
        "Binance Deposit", icon="🪙", intro=steps(0),
        headers=["Payment", "Details"], rows=rows, align="ll",
        notes=["1️⃣ Send **at least** the amount above.", "2️⃣ Send your **Order ID** here."],
        footer="Verified by the bot automatically - no waiting for an admin.")


def html_binance(amount, usdt, rate, coin, pay_id, address, network, minutes):
    """(html, keyboard-free) version of the Binance card with COPY buttons inside the message itself."""
    import rich_ui as r
    rows = [["💵 Deposit", f"<b>₹{r.esc(amount)}</b>"], ["🪙 Send exactly", f"<b>{r.esc(usdt)} {r.esc(coin)}</b>"],
            ["💱 Rate", f"₹{r.esc(rate)} / {r.esc(coin)}"], ["⏱️ Time limit", f"{minutes} minutes"]]
    copies = [r.tg_button("Copy amount", "copy_text", str(usdt), "primary")]
    if pay_id:
        rows.append(["⚡ Binance Pay ID", f"<code>{r.esc(pay_id)}</code>"])
        copies.append(r.tg_button("Copy Pay ID", "copy_text", str(pay_id), "primary"))
    second = []
    if address:
        rows.append([f"⛓️ {r.esc(network or 'Network')} address", f"<code>{r.esc(address)}</code>"])
        second.append(r.tg_button("Copy address", "copy_text", str(address), "primary"))
    how = ("<details><summary>How to pay</summary><ol>"
           "<li>Open Binance and send <b>at least</b> the amount above.</li>"
           "<li>Copy the <b>Order ID</b> (or the TXID for an on-chain transfer).</li>"
           "<li>Send it here - the bot verifies it automatically.</li></ol></details>")
    return r.html_page("Binance Deposit", icon="🪙", intro=r.esc("Pay in USDT - verified in seconds."),
                       headers=["Payment", "Details"], rows=rows, align="ll", buttons=[copies, second] if second else [copies],
                       extra=how, footer="No waiting for an admin - the payment is checked by the Binance API.")


def html_referral(link, percent, max_bonus, invited, paid, earned, withdrawable, min_wd):
    import rich_ui as r
    rows = [["👥 Friends invited", f"<b>{invited}</b>"], ["✅ Bonus paid", f"<b>{paid}</b>"],
            ["💎 Total earned", f"<b>{r.esc(money(earned))}</b>"], ["🏦 Withdrawable", r.esc(money(withdrawable))],
            ["⬇️ Minimum withdrawal", r.esc(money(min_wd))]]
    how = ("<details><summary>How it works</summary><ol><li>Share your link.</li>"
           "<li>Your friend joins and makes a first deposit.</li>"
           f"<li>You get <b>{percent}%</b> of it (up to {r.esc(money(max_bonus))}).</li></ol></details>")
    return r.html_page("Referral Program", icon="🎁",
                       intro=f"Earn <b>{percent}%</b> of every friend's <b>first deposit</b>.",
                       headers=["Your stats", "Value"], rows=rows, align="lr",
                       notes=["🔗 <b>Your link</b>", f"<code>{r.esc(link)}</code>"],
                       buttons=[[r.tg_button("Copy my link", "copy_text", link, "primary"),
                                 r.tg_button("Share", "url", "https://t.me/share/url?url=" + __import__("urllib.parse").parse.quote(str(link), safe=""), "success")]],
                       extra=how, footer="Share your link and start earning!")


def rich_admin_home(stats) -> str:
    """stats = [(label, value)]"""
    import rich_ui
    return rich_ui.page("Admin Panel", icon="⚙️", intro="Live overview of your shop.",
                        headers=["📊 Overview", "Now"], rows=[[a, f"**{b}**"] for a, b in stats], align="lr",
                        footer="Choose a category below.")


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
            _text(steps(0)),
            GAP,
            _row("Pay exactly", f"₹{amount}"),
            _row("UPI ID", f"`{upi_id}`"),
            _row("Time limit", f"{minutes} minutes"),
            GAP,
            _text("1️⃣ Scan the QR (or pay to the UPI ID) for the **exact** amount."),
            _text("2️⃣ Send your **UTR / transaction ID** here."),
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
            _text("2️⃣ Send your **Order ID** here."),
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
