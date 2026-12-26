"""Buy WhatsApp Account - sell WhatsApp numbers, admin confirms and delivers the OTP by command.

Admin commands (admins only)
    /addwa <country> <full_number> <price>   e.g. /addwa India +919876543210 350
    /listwa                                   available accounts + latest orders
    /confirm <order_id>                       confirm an order -> buyer is told to request the OTP
    /otp <order_id> <otp>                     deliver the OTP to the buyer
    /cancelwa <order_id>                      cancel an unfinished order (refund + account back in stock)

User side: the main-menu button "Buy WhatsApp Account" shows a table of Country / hidden number / Price;
the full number is never shown in the list.

Status flow
    account : available -> sold
    order   : confirmed (at purchase) -> completed (OTP delivered); cancelled by /cancelwa.
              'pending' only exists for orders made by older versions - /confirm moves them on.

Stored in MongoDB (the bot's database) as whatsapp_accounts and wa_orders, with the fields requested:
    whatsapp_accounts: id, country, full_number, display_number, price, status, added_by, created_at
    wa_orders:         id, user_id, account_id, price, status, otp, created_at, confirmed_at, completed_at
"""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime

from pymongo.errors import DuplicateKeyError
from telethon import Button, events

import rich_ui
import sales_feed
import ui_theme

log = logging.getLogger(__name__)

# The buyer needs the number to log in to WhatsApp, so the confirmation message includes it.
# (It is never shown in the public list.)  Set to False to hide it there as well.
SHOW_NUMBER_AFTER_CONFIRM = True
PAGE = 15                                   # accounts shown at once
_c: dict = {}

NUMBER_RE = re.compile(r"^\+\d{8,15}$")


# ----------------------------------------------------------------------------
# Pure helpers
# ----------------------------------------------------------------------------
def mask_number(full_number: str) -> str:
    """+919876543210 -> '+91 ******3210' (country code and last 4 digits only)."""
    digits = full_number.lstrip("+")
    cc = next((digits[:n] for n in (3, 2, 1) if digits[:n] in ui_theme._DIAL), digits[:2])
    rest = digits[len(cc):]
    if len(rest) <= 4:
        return f"+{cc} {'*' * len(rest)}"
    return f"+{cc} {'*' * (len(rest) - 4)}{rest[-4:]}"


def parse_addwa(text: str):
    """'/addwa South Africa +27123456789 150' -> (country, number, price) or an error string.

    Forgiving on purpose: the number may be written with spaces / dashes / brackets ('+91 98765 43210'), without the
    leading '+', or inside backticks; a ₹ sign or a comma in the price is fine."""
    parts = text.replace("`", " ").replace("*", " ").split()[1:]
    usage = "Usage: `<country> <full_number> <price>`\nExample: `India +919876543210 350`"
    if len(parts) < 3:
        return usage
    try:
        price = float(parts[-1].replace("₹", "").replace(",", ""))
    except ValueError:
        return "Price must be a number at the end of the line, e.g. `350`."
    if price <= 0:
        return "Price must be more than 0."
    rest = parts[:-1]
    num_tokens = []
    while rest and re.fullmatch(r"[+\d()\-.]+", rest[-1]):
        num_tokens.insert(0, rest.pop())
    country = " ".join(rest).strip()
    digits = re.sub(r"\D", "", "".join(num_tokens))
    if not country:
        return "Country is missing. " + usage
    if not (8 <= len(digits) <= 15):
        return "The number must have 8-15 digits with the country code, e.g. `+919876543210`."
    return country, "+" + digits, round(price, 2)


DEFAULT_RULES = """📞 **Rules for whatsapp number** 📞

🔥 **How to Warm Up a WhatsApp Number Without Getting Banned**

Getting a new WhatsApp number banned is one of the most common (and expensive) mistakes.
WhatsApp’s anti-spam system is strict — but if you warm up your number correctly, you drastically reduce the risk.

Here’s how to do it safely 👇

⏳ **1️⃣ After activating WhatsApp:**

👉 Do nothing for the first 1–2 hours
👉 No messages
👉 No contacts added

This helps WhatsApp treat the account as normal human behavior.

💬 **2️⃣ Start With Real Conversations**

Day 1–2:

➡️ Message 1–2 contacts only
➡️ Short, natural messages
➡️ Let the other person reply first if possible

❌ No links
❌ No copy-paste texts
❌ No bulk messaging

🎁 **3️⃣ Increase Activity Gradually**

A safe example:

👉 Day 1: 1–2 chats
👉 Day 3: 3–5 chats
👉 Day 5+: normal usage

WhatsApp looks for progressive behavior, not spikes.

🟢 **4️⃣ Complete Your Profile**

Accounts without identity look suspicious.

✔️ Add profile photo
✔️ Set a name
✔️ Update status

Small things — big trust signal.

🌍 **5️⃣ Match IP, Country & Number**

If you use a virtual number:

😬 IP country = number country
😬 Avoid VPNs with bad reputation
😬 Keep one IP per account

Mismatch = higher ban risk.

🚫 **6️⃣ Avoid Automation at the Start**

No bots.
No mass sending tools.
No API usage.

Automation is the #1 reason new numbers get banned.

🟡 **Final Tip**

Think like WhatsApp:

“Does this account behave like a real person?”

If the answer is yes — you’re safe 🖤"""


async def get_rules() -> str:
    row = await _c["settings"].find_one({"key": "wa_rules_text"}) if _c.get("settings") is not None else None
    return (row or {}).get("value") or DEFAULT_RULES


async def set_rules(text: str | None) -> None:
    if _c.get("settings") is None:
        return
    if text is None:
        await _c["settings"].delete_one({"key": "wa_rules_text"})
    else:
        await _c["settings"].update_one({"key": "wa_rules_text"}, {"$set": {"value": text}}, upsert=True)


def _admin_username() -> str:
    name = os.getenv("WA_ADMIN_USERNAME", "").strip().lstrip("@")
    if not name:
        link = os.getenv("SUPPORT_LINK", "").strip()
        m = re.search(r"t\.me/([A-Za-z0-9_]{4,})", link)
        name = m.group(1) if m else "admin"
    return "@" + name


def confirmed_text(number: str | None) -> str:
    extra = f"\n📱 Your number: `{number}`" if number else ""
    return ("✅ **Order Confirmed.** Now send OTP.\n"
            f"If any problem, contact admin: {_admin_username()}\n"
            f"After sending OTP, contact admin if any issue.{extra}")


# ----------------------------------------------------------------------------
# Database (MongoDB collections: whatsapp_accounts, wa_orders)
# ----------------------------------------------------------------------------
def init(*, db, users_col, now, is_admin, admin_ids, settings_col=None) -> None:
    _c.update(accounts=db["whatsapp_accounts"], orders=db["wa_orders"], users=users_col, now=now,
              is_admin=is_admin, admin_ids=admin_ids, settings=settings_col)


async def ensure_indexes() -> None:
    await _c["accounts"].create_index("id", unique=True)
    await _c["accounts"].create_index("full_number", unique=True)
    await _c["orders"].create_index("id", unique=True)


async def _insert_with_id(col, doc: dict) -> dict:
    """Insert with the next integer id (unique index + retry, safe under concurrent buyers)."""
    for _ in range(8):
        last = await col.find({}).sort("id", -1).to_list(length=1)
        doc["id"] = (last[0]["id"] if last else 0) + 1
        try:
            await col.insert_one(dict(doc))
            return doc
        except DuplicateKeyError:
            continue
    raise RuntimeError("could not allocate an id")


async def add_account(country: str, number: str, price: float, admin_id: int) -> dict | None:
    """Returns the new account, or None when the number already exists."""
    if await _c["accounts"].find_one({"full_number": number}):
        return None
    doc = {"country": country, "full_number": number, "display_number": mask_number(number), "price": price,
           "status": "available", "added_by": admin_id, "created_at": _c["now"]()}
    try:
        return await _insert_with_id(_c["accounts"], doc)
    except DuplicateKeyError:
        return None


async def available_accounts() -> list[dict]:
    rows = await _c["accounts"].find({"status": "available"}).sort("id", 1).to_list(length=None)
    return rows


_CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _ref(order: dict | None) -> str:
    """The order reference people see: a short random code like K7M2Q (never the running number)."""
    if not order:
        return "?"
    return order.get("code") or str(order.get("id", "?"))


async def _new_code() -> str:
    import secrets
    for _ in range(30):
        code = "".join(secrets.choice(_CODE_CHARS) for _ in range(5))
        if await _c["orders"].find_one({"code": code}) is None:
            return code
    return "".join(secrets.choice(_CODE_CHARS) for _ in range(7))


async def _refid(oid: int) -> str:
    return _ref(await _c["orders"].find_one({"id": oid}))


async def _resolve_order_id(arg: str) -> int | None:
    """Admin typed an order code (K7M2Q) or an old plain number -> the internal numeric id."""
    arg = (arg or "").strip().lstrip("#")
    if not arg:
        return None
    o = await _c["orders"].find_one({"code": arg.upper()})
    if o:
        return o["id"]
    return int(arg) if arg.isdigit() else None


async def create_order(user_id: int, account_id: int) -> tuple[str, dict | None, dict | None]:
    """Buy an account: charge the wallet, mark the account sold, create the pending order.
    The order starts as "confirmed": the buyer gets the number and the rules at once and the admin only has to
    deliver the OTP.  Returns (status, order, account) with status ok | no_account | no_balance."""
    acc = await _c["accounts"].find_one({"id": account_id, "status": "available"})
    if acc is None:
        return "no_account", None, None
    price = acc["price"]
    paid = await _c["users"].find_one_and_update(
        {"user_id": user_id, "balance": {"$gte": price}}, {"$inc": {"balance": -price}})
    if paid is None:
        return "no_balance", None, acc
    sold = await _c["accounts"].find_one_and_update(
        {"id": account_id, "status": "available"}, {"$set": {"status": "sold"}})
    if sold is None:                                        # somebody else was faster -> give the money back
        await _c["users"].update_one({"user_id": user_id}, {"$inc": {"balance": price}})
        return "no_account", None, None
    order = await _insert_with_id(_c["orders"], {
        "user_id": user_id, "account_id": account_id, "price": price, "status": "confirmed", "otp": None,
        "created_at": _c["now"](), "confirmed_at": _c["now"](), "completed_at": None,
        "code": await _new_code()})
    return "ok", order, sold


async def confirm_order(order_id: int) -> tuple[str, dict | None]:
    order = await _c["orders"].find_one_and_update(
        {"id": order_id, "status": "pending"}, {"$set": {"status": "confirmed", "confirmed_at": _c["now"]()}})
    if order is None:
        existing = await _c["orders"].find_one({"id": order_id})
        return ("missing" if existing is None else f"already_{existing['status']}"), existing
    return "ok", order


async def deliver_otp(order_id: int, otp: str) -> tuple[str, dict | None]:
    order = await _c["orders"].find_one({"id": order_id})
    if order is None:
        return "missing", None
    if order["status"] == "pending":
        return "not_confirmed", order
    if order["status"] == "cancelled":
        return "cancelled", order
    await _c["orders"].update_one({"id": order_id}, {"$set": {"status": "completed", "otp": otp,
                                                              "completed_at": _c["now"]()}})
    return "ok", order


async def cancel_order(order_id: int) -> tuple[str, dict | None]:
    order = await _c["orders"].find_one_and_update(
        {"id": order_id, "status": "pending"}, {"$set": {"status": "cancelled"}})
    if order is None:
        order = await _c["orders"].find_one_and_update(
            {"id": order_id, "status": "confirmed"}, {"$set": {"status": "cancelled"}})
    if order is None:
        existing = await _c["orders"].find_one({"id": order_id})
        return ("missing" if existing is None else f"already_{existing['status']}"), existing
    await _c["users"].update_one({"user_id": order["user_id"]}, {"$inc": {"balance": order["price"]}})
    await _c["accounts"].update_one({"id": order["account_id"]}, {"$set": {"status": "available"}})
    return "ok", order


# ----------------------------------------------------------------------------
# Screens
# ----------------------------------------------------------------------------
def list_text(rows: list[dict]) -> str:
    """Text fallback of the buy list (the rich version is a real table)."""
    lines = [f"{ui_theme.flag(a['country'])} **{ui_theme.nice_country(a['country'])}** · `{a['display_number']}` · "
             f"**{ui_theme.money(a['price'])}**" for a in rows]
    return ui_theme.render("Buy WhatsApp Account",
                           [("text", "Pick an account below. The full number is shared after your order is confirmed."),
                            ui_theme.GAP, *[("text", ln) for ln in lines]],
                           footer="__Price is deducted from your wallet when you order.__", icon="📱")


def list_rich(rows: list[dict]) -> str:
    body = [[i, f"{ui_theme.flag(a['country'])} {ui_theme.nice_country(a['country'])}", f"`{a['display_number']}`",
             ui_theme.money(a["price"])] for i, a in enumerate(rows, 1)]
    return ("# 📱 Buy WhatsApp Account\n"
            "Pick an account below. The **full number** is shared after your order is confirmed.\n\n"
            f"**📦 {len(rows)} accounts available**\n\n"
            + rich_ui.table(["#", "🌍 Country", "📱 Number", "💰 Price"], body, "cllr"))


def _buy_rows(rows: list[dict]) -> list:
    out = [[Button.inline(f"🛒 #{i} · {a['display_number']} · {ui_theme.money(a['price'])}",
                          f"wa_pick_{a['id']}".encode(), style="primary")] for i, a in enumerate(rows, 1)]
    out.append([Button.inline("🔙 Back", b"main", style="primary")])
    return out


async def show_list(event) -> None:
    rows = (await available_accounts())[:PAGE]
    if not rows:
        return await event.answer("❌ No WhatsApp accounts available right now.", alert=True)
    await rich_ui.present(event, list_text(rows), _buy_rows(rows), list_rich(rows))
    await event.answer()


async def _notify_admins(client, text: str, buttons=None) -> None:
    for admin in await _c["admin_ids"]():
        try:
            await client.send_message(admin, text, buttons=buttons)
        except Exception:
            pass


async def _send_rules(client, chat_id: int) -> None:
    text = await get_rules()
    for k in range(0, len(text), 3900):                       # Telegram's message limit
        await client.send_message(chat_id, text[k:k + 3900])


async def handle_callback(event, data: str, user_id: int, user_states: dict) -> None:
    """Handles wa_buy, wa_pick_<id>, wa_ok_<id> (users) and wa_admin / wa_a_* (admins)."""
    if data == "wa_admin" or data.startswith("wa_a_"):
        if not await _c["is_admin"](user_id):
            return await event.answer("❌ Unauthorized", alert=True)
        user_states.pop(user_id, None)
        return await admin_callback(event, data, user_id, user_states)
    if data == "wa_buy":
        return await show_list(event)
    if data.startswith("wa_pick_"):
        try:
            acc = await _c["accounts"].find_one({"id": int(data[8:]), "status": "available"})
        except ValueError:
            acc = None
        if acc is None:
            return await event.answer("This account was just sold. Please pick another.", alert=True)
        await event.edit(
            ui_theme.render("Confirm Order", [
                ("row", "Country", f"{ui_theme.flag(acc['country'])} {ui_theme.nice_country(acc['country'])}"),
                ("row", "Number", f"`{acc['display_number']}`"),
                ("row", "Price", ui_theme.money(acc["price"])),
                ui_theme.GAP,
                ("text", "💰 The price is deducted from your wallet now."),
                ("text", "✅ You get the full number and the rules right after.")],
                icon="📱"),
            buttons=[[Button.inline("✅ Confirm order", f"wa_ok_{acc['id']}".encode(), style="success")],
                     [Button.inline("🔙 Back", b"wa_buy", style="primary")]])
        return await event.answer()
    if data.startswith("wa_ok_"):
        try:
            account_id = int(data[6:])
        except ValueError:
            return await event.answer()
        status, order, acc = await create_order(user_id, account_id)
        if status == "no_account":
            return await event.answer("This account was just sold. Please pick another.", alert=True)
        if status == "no_balance":
            return await event.answer(f"❌ Insufficient balance!\nPrice ₹{acc['price']:g}. Add credit and try again.",
                                      alert=True)
        await event.answer("✅ Order confirmed")
        try:
            import asyncio
            left = await _c["accounts"].count_documents({"country": acc["country"], "status": "available"})
            asyncio.create_task(sales_feed.announce("WhatsApp Number", acc["country"], acc["full_number"],
                                                    order["price"], user_id, left))
        except Exception:
            pass
        try:
            await event.delete()
        except Exception:
            pass
        number = acc["full_number"] if SHOW_NUMBER_AFTER_CONFIRM else None
        confirmed_buttons = [r for r in [rich_ui.copy_row(("📋 Copy number", acc["full_number"] if number else None))] if r]
        confirmed_buttons.append([Button.inline("🔙 Main Menu", b"goto_main_new", style="primary")])
        confirmed_md = rich_ui.page(
            "Order Confirmed", icon="✅", intro="Your WhatsApp number is ready.",
            headers=["Order", "Details"], align="ll",
            rows=[["🧾 Order ID", f"`{_ref(order)}`"],
                  ["🌍 Country", f"{ui_theme.flag(acc['country'])} {ui_theme.nice_country(acc['country'])}"],
                  ["📞 Number", f"`{acc['full_number'] if number else acc['display_number']}`"],
                  ["💰 Price", ui_theme.money(order["price"])]],
            notes=["📲 Open WhatsApp with this number and request the code.",
                   "⏳ The admin delivers the OTP right here.",
                   f"📞 Any problem? Contact admin: {_admin_username()}"],
            footer="Read the rules below before you start.")
        if await rich_ui.send(user_id, confirmed_md, confirmed_buttons):
            await _send_rules(event.client, user_id)
            return await _notify_new_order(event, order, acc, user_id)
        await event.client.send_message(
            user_id,
            ui_theme.render("Order Confirmed", [
                ("row", "Order ID", f"`{_ref(order)}`"),
                ("row", "Country", f"{ui_theme.flag(acc['country'])} {ui_theme.nice_country(acc['country'])}"),
                ("row", "Number", f"`{acc['full_number']}`" if number else f"`{acc['display_number']}`"),
                ("row", "Price", ui_theme.money(order["price"])), ui_theme.GAP,
                ("text", "📲 Open WhatsApp with this number and request the code."),
                ("text", "⏳ Send OTP request now — the admin delivers the code here."),
                ("text", f"📞 Any problem? Contact admin: {_admin_username()}"),
                ("text", "After sending OTP, contact admin if any issue.")], icon="✅"),
            buttons=confirmed_buttons)
        await _send_rules(event.client, user_id)               # rules go right below the number
        await _notify_new_order(event, order, acc, user_id)


async def _notify_new_order(event, order: dict, acc: dict, user_id: int) -> None:
    if True:
        await _notify_admins(
            event.client,
            "📱 **New WhatsApp Order**\n"
            f"🧾 Order ID: `{_ref(order)}`\n👤 User ID: `{user_id}`\n"
            f"🌍 Country: {acc['country']}\n📞 Number: `{acc['full_number']}`\n"
            f"💰 Price: {ui_theme.money(order['price'])}\n\nDeliver the code: `/otp {_ref(order)} <otp>` or tap below.",
            [[Button.inline("🔑 Send OTP", f"wa_a_otp_{order['id']}".encode(), style="success")]])


# ----------------------------------------------------------------------------
# Admin panel: WhatsApp Management
# ----------------------------------------------------------------------------
APAGE = 8


async def _counts() -> tuple[int, int, int]:
    active = len(await _c["orders"].find({"status": {"$in": ["pending", "confirmed"]}}).to_list(length=None))
    listed = len(await _c["accounts"].find({"status": "available"}).to_list(length=None))
    sold = len(await _c["accounts"].find({"status": "sold"}).to_list(length=None))
    return active, listed, sold


def _back(data: str = "wa_admin", label: str = "🔙 Back"):
    return [Button.inline(label, data.encode(), style="primary")]


async def _admin_home(event) -> None:
    active, listed, sold = await _counts()
    text = ui_theme.render("WhatsApp Numbers", [
        ("text", "Select a category to view and manage WhatsApp numbers:"), ui_theme.GAP,
        ("row", "🔔 Active Orders", f"`{active}`"), ("row", "📋 Listed Numbers", f"`{listed}`"),
        ("row", "🔴 Sold Numbers", f"`{sold}`")], icon="📱")
    md = ("# 📱 WhatsApp Numbers\nSelect a category to view and manage WhatsApp numbers:\n\n"
          + rich_ui.table(["Category", "Count"], [["🔔 Active Orders", active], ["📋 Listed Numbers", listed],
                                                   ["🔴 Sold Numbers", sold]], "lc"))
    buttons = [[Button.inline(f"🔔 Active Orders ({active})", b"wa_a_active", style="primary"),
                Button.inline(f"📋 Listed Numbers ({listed})", b"wa_a_list_0", style="primary")],
               [Button.inline(f"🔴 Sold Numbers ({sold})", b"wa_a_sold_0", style="primary"),
                Button.inline("➕ Add WA Number", b"wa_a_add", style="success")],
               [Button.inline("📜 Rules Text", b"wa_a_rules", style="primary")],
               _back("admin", "🔙 Admin Panel")]
    await rich_ui.present(event, text, buttons, md)


def _pager(prefix: str, page: int, total: int) -> list:
    nav = []
    if page > 0:
        nav.append(Button.inline("◀️ Prev", f"{prefix}{page - 1}".encode(), style="primary"))
    if (page + 1) * APAGE < total:
        nav.append(Button.inline("Next ▶️", f"{prefix}{page + 1}".encode(), style="primary"))
    return nav


async def _list_screen(event, status: str, page: int) -> None:
    rows = await _c["accounts"].find({"status": status}).sort("id", 1).to_list(length=None)
    chunk = rows[page * APAGE:(page + 1) * APAGE]
    title = "Listed Numbers" if status == "available" else "Sold Numbers"
    lines = [f"`#{a['id']}` {ui_theme.flag(a['country'])} {ui_theme.nice_country(a['country'])} · "
             f"`{a['full_number']}` · {ui_theme.money(a['price'])}" for a in chunk] or ["__Nothing here yet.__"]
    text = ui_theme.render(f"{title} ({len(rows)})", [("text", ln) for ln in lines], icon="📋" if status == "available" else "🔴")
    prefix = "wa_a_list_" if status == "available" else "wa_a_sold_"
    buttons = [[Button.inline(f"#{a['id']} · {a['full_number']} · {ui_theme.money(a['price'])}",
                              f"wa_a_item_{a['id']}".encode(), style="primary")] for a in chunk]
    nav = _pager(prefix, page, len(rows))
    if nav:
        buttons.append(nav)
    buttons.append(_back())
    md = rich_ui.page(
        f"{title} ({len(rows)})", icon="📋" if status == "available" else "🔴",
        intro="Tap a number below to manage it." if chunk else "Nothing here yet.",
        headers=["ID", "🌍 Country", "📞 Number", "💰 Price"] if chunk else None,
        rows=[[f"#{a['id']}", f"{ui_theme.flag(a['country'])} {ui_theme.nice_country(a['country'])}",
               f"`{a['full_number']}`", ui_theme.money(a["price"])] for a in chunk],
        align="llll", footer=f"Page {page + 1} of {max(1, -(-len(rows) // APAGE))}")
    await rich_ui.present(event, text, buttons, md)


async def _item_screen(event, account_id: int) -> None:
    a = await _c["accounts"].find_one({"id": account_id})
    if a is None:
        return await event.answer("Not found.", alert=True)
    rows = [("row", "ID", f"`#{a['id']}`"),
            ("row", "Country", f"{ui_theme.flag(a['country'])} {ui_theme.nice_country(a['country'])}"),
            ("row", "Number", f"`{a['full_number']}`"), ("row", "Price", ui_theme.money(a["price"])),
            ("row", "Status", "🟢 Listed" if a["status"] == "available" else "🔴 Sold")]
    buttons = []
    if a["status"] == "available":
        buttons += [[Button.inline("✏️ Change price", f"wa_a_price_{a['id']}".encode(), style="primary"),
                     Button.inline("🌍 Change country", f"wa_a_country_{a['id']}".encode(), style="primary")],
                    [Button.inline("🗑️ Delete", f"wa_a_del_{a['id']}".encode(), style="danger")]]
        back = "wa_a_list_0"
    else:
        order = await _c["orders"].find_one({"account_id": a["id"], "status": {"$ne": "cancelled"}})
        if order:
            rows.append(("row", "Buyer", f"`{order['user_id']}`"))
            rows.append(("row", "Order", f"`{_ref(order)}` · {order['status']}"))
            buttons.append([Button.inline(f"🧾 Open order {_ref(order)}", f"wa_a_ord_{order['id']}".encode(), style="primary")])
        back = "wa_a_sold_0"
    buttons.append(_back(back))
    await event.edit(ui_theme.render("WhatsApp Number", rows, icon="📞"), buttons=buttons)


async def _order_screen(event, order_id: int) -> None:
    o = await _c["orders"].find_one({"id": order_id})
    if o is None:
        return await event.answer("Not found.", alert=True)
    a = await _c["accounts"].find_one({"id": o["account_id"]}) or {}
    rows = [("row", "Order", f"`{_ref(o)}`"), ("row", "Status", o["status"]), ("row", "User", f"`{o['user_id']}`"),
            ("row", "Number", f"`{a.get('full_number', '?')}`"), ("row", "Price", ui_theme.money(o["price"]))]
    if o.get("otp"):
        rows.append(("row", "OTP sent", f"`{o['otp']}`"))
    buttons = []
    if o["status"] in ("pending", "confirmed", "completed"):
        buttons.append([Button.inline("🔑 Send OTP" if o["status"] != "completed" else "🔁 Send OTP again",
                                      f"wa_a_otp_{o['id']}".encode(), style="success")])
    if o["status"] in ("pending", "confirmed"):
        buttons.append([Button.inline("❌ Cancel & refund", f"wa_a_oc_{o['id']}".encode(), style="danger")])
    buttons.append(_back("wa_a_active"))
    await event.edit(ui_theme.render("WhatsApp Order", rows, icon="🧾"), buttons=buttons)


async def admin_callback(event, data: str, admin_id: int, user_states: dict) -> None:
    def num(prefix: str) -> int | None:
        tail = data[len(prefix):]
        return int(tail) if tail.isdigit() else None

    if data == "wa_admin":
        await _admin_home(event)
    elif data == "wa_a_active":
        orders = await _c["orders"].find({"status": {"$in": ["pending", "confirmed"]}}).sort("id", 1).to_list(length=None)
        buttons = [[Button.inline(f"🧾 {_ref(o)} · user {o['user_id']} · {ui_theme.money(o['price'])}",
                                  f"wa_a_ord_{o['id']}".encode(), style="primary")] for o in orders[:30]]
        buttons.append(_back())
        text = ui_theme.render(f"Active Orders ({len(orders)})",
                               [("text", "Waiting for the OTP. Tap an order to deliver it.")] if orders
                               else [("text", "__No active orders.__")], icon="🔔")
        accs = {a["id"]: a for a in await _c["accounts"].find({}).to_list(length=None)}
        md = rich_ui.page(
            f"Active Orders ({len(orders)})", icon="🔔",
            intro="Waiting for the OTP. Tap an order to deliver it." if orders else "No active orders.",
            headers=["Order", "👤 User", "📞 Number", "💰 Price"] if orders else None,
            rows=[[f"{_ref(o)}", f"`{o['user_id']}`", f"`{accs.get(o['account_id'], {}).get('full_number', '?')}`",
                   ui_theme.money(o["price"])] for o in orders[:30]], align="llll")
        await rich_ui.present(event, text, buttons, md)
    elif data.startswith("wa_a_list_") and num("wa_a_list_") is not None:
        await _list_screen(event, "available", num("wa_a_list_"))
    elif data.startswith("wa_a_sold_") and num("wa_a_sold_") is not None:
        await _list_screen(event, "sold", num("wa_a_sold_"))
    elif data.startswith("wa_a_item_") and num("wa_a_item_") is not None:
        return await _item_screen(event, num("wa_a_item_"))
    elif data.startswith("wa_a_ord_") and num("wa_a_ord_") is not None:
        return await _order_screen(event, num("wa_a_ord_"))
    elif data == "wa_a_add":
        user_states[admin_id] = {"action": "wa_add"}
        await event.respond(
            "➕ **Add WhatsApp numbers**\n\nSend one number per line:\n"
            "`<country> <full_number> <price>`\n\nExample:\n`India +919876543210 350`\n"
            "`Colombia +573001234567 120`",
            buttons=[_back("wa_admin", "✖️ Cancel")])
    elif data.startswith("wa_a_price_") and num("wa_a_price_") is not None:
        user_states[admin_id] = {"action": "wa_price", "id": num("wa_a_price_")}
        await event.respond("✏️ Send the new price (number), e.g. `399`.", buttons=[_back("wa_admin", "✖️ Cancel")])
    elif data.startswith("wa_a_country_") and num("wa_a_country_") is not None:
        user_states[admin_id] = {"action": "wa_country", "id": num("wa_a_country_")}
        await event.respond("🌍 Send the new country name, e.g. `India`.", buttons=[_back("wa_admin", "✖️ Cancel")])
    elif data.startswith("wa_a_del_") and num("wa_a_del_") is not None:
        aid = num("wa_a_del_")
        await event.edit(f"🗑️ Delete number `#{aid}` permanently?",
                         buttons=[[Button.inline("✅ Yes, delete", f"wa_a_delok_{aid}".encode(), style="danger")],
                                  _back(f"wa_a_item_{aid}", "✖️ No")])
    elif data.startswith("wa_a_delok_") and num("wa_a_delok_") is not None:
        res = await _c["accounts"].delete_one({"id": num("wa_a_delok_"), "status": "available"})
        await event.answer("🗑️ Deleted" if res.deleted_count else "Cannot delete (already sold?)", alert=not res.deleted_count)
        return await _list_screen(event, "available", 0)
    elif data.startswith("wa_a_otp_") and num("wa_a_otp_") is not None:
        user_states[admin_id] = {"action": "wa_otp", "id": num("wa_a_otp_")}
        await event.respond(f"🔑 Send the OTP for order `{await _refid(num('wa_a_otp_'))}` (digits only).",
                            buttons=[_back("wa_a_active", "✖️ Cancel")])
    elif data.startswith("wa_a_oc_") and num("wa_a_oc_") is not None:
        oid = num("wa_a_oc_")
        await event.edit(f"❌ Cancel order `{await _refid(oid)}`, refund the buyer and put the number back in stock?",
                         buttons=[[Button.inline("✅ Yes, cancel", f"wa_a_ocok_{oid}".encode(), style="danger")],
                                  _back(f"wa_a_ord_{oid}", "✖️ No")])
    elif data.startswith("wa_a_ocok_") and num("wa_a_ocok_") is not None:
        oid = num("wa_a_ocok_")
        status, order = await cancel_order(oid)
        if status == "ok":
            try:
                await event.client.send_message(order["user_id"], f"❌ Order {_ref(order)} was cancelled. "
                                                f"{ui_theme.money(order['price'])} is back in your wallet.")
            except Exception:
                pass
        await event.answer("Cancelled & refunded" if status == "ok" else "Cannot cancel", alert=status != "ok")
        return await _admin_home(event)
    elif data == "wa_a_rules":
        text = await get_rules()
        await event.edit(f"📜 **Rules shown under every purchased number**\n\n{text[:2500]}"
                         + ("\n\n…" if len(text) > 2500 else ""),
                         buttons=[[Button.inline("✏️ Edit text", b"wa_a_rules_edit", style="success"),
                                   Button.inline("♻️ Reset default", b"wa_a_rules_reset", style="danger")], _back()])
    elif data == "wa_a_rules_edit":
        user_states[admin_id] = {"action": "wa_rules"}
        await event.respond("✏️ Send the new rules text. Bold/italic and emoji are kept; premium emoji are applied "
                            "automatically.", buttons=[_back("wa_admin", "✖️ Cancel")])
    elif data == "wa_a_rules_reset":
        await set_rules(None)
        await event.answer("Default rules restored")
        return await admin_callback(event, "wa_a_rules", admin_id, user_states)
    await event.answer()


async def handle_text(event, state: dict, user_states: dict) -> None:
    """Admin text input for the management screens (state actions wa_add / wa_price / wa_country / wa_otp / wa_rules)."""
    admin_id = event.sender_id
    action = state.get("action")
    text = (getattr(event.message, "raw_text", None) or event.message.text or "").strip()   # raw: ignores bold / code styling
    done = [[Button.inline("📱 WhatsApp Management", b"wa_admin", style="primary")]]

    if action == "wa_add":
        ok, bad = [], []
        for line in text.splitlines():
            if not line.strip():
                continue
            parsed = parse_addwa("/addwa " + line.strip())
            if isinstance(parsed, str):
                bad.append(f"• `{line.strip()[:60]}` - {parsed.splitlines()[0]}")
                continue
            acc = await add_account(*parsed, admin_id)
            (ok if acc else bad).append(f"#{acc['id']} {parsed[1]}" if acc else f"• `{parsed[1]}` (already listed)")
        user_states.pop(admin_id, None)
        msg = f"✅ Added {len(ok)} number(s)." + ("\n" + "\n".join(ok[:20]) if ok else "")
        if bad:
            msg += "\n\n⚠️ Skipped:\n" + "\n".join(bad[:20])
        return await event.respond(msg, buttons=done)

    if action in ("wa_price", "wa_country"):
        aid = state.get("id")
        if action == "wa_price":
            try:
                price = round(float(text), 2)
                if price <= 0:
                    raise ValueError
            except ValueError:
                return await event.respond("❌ Send a number more than 0, e.g. `399`.")
            update = {"price": price}
        else:
            if not text or len(text) > 40:
                return await event.respond("❌ Send a short country name, e.g. `India`.")
            update = {"country": text}
        res = await _c["accounts"].update_one({"id": aid, "status": "available"}, {"$set": update})
        user_states.pop(admin_id, None)
        return await event.respond("✅ Updated." if res.matched_count else "❌ Not found or already sold.",
                                   buttons=[[Button.inline("🔙 Number", f"wa_a_item_{aid}".encode(), style="primary")]] + done)

    if action == "wa_otp":
        oid = state.get("id")
        if not text or len(text) > 20 or " " in text:
            return await event.respond("❌ Send the OTP only, e.g. `847291`.")
        status, order = await deliver_otp(oid, text)
        if status != "ok":
            user_states.pop(admin_id, None)
            return await event.respond(f"❌ Cannot deliver ({status.replace('_', ' ')}).", buttons=done)
        user_states.pop(admin_id, None)
        try:
            await event.client.send_message(
                order["user_id"], f"🔑 **Your WhatsApp OTP**\n\n`{text}`\n\n"
                                  f"__Order {_ref(order)} · if it does not work, contact {_admin_username()}__")
        except Exception:
            return await event.respond("⚠️ OTP saved, but the user could not be messaged.", buttons=done)
        return await event.respond(f"✅ OTP sent to user `{order['user_id']}` · order {_ref(order)} completed.", buttons=done)

    if action == "wa_rules":
        import premium_emoji
        text = premium_emoji.msg_markdown(event.message) or text      # keeps premium emoji typed in the rules
        if len(text) < 20:
            return await event.respond("❌ That is too short. Send the full rules text.")
        if len(premium_emoji.strip_tokens(text)) > 7000:
            return await event.respond("❌ Too long (max 7000 characters).")
        await set_rules(text)
        user_states.pop(admin_id, None)
        return await event.respond("✅ Rules text saved. New buyers will see it under their number.", buttons=done)


# ----------------------------------------------------------------------------
# Admin commands
# ----------------------------------------------------------------------------
def _int(text: str) -> int | None:
    return int(text) if text.isdigit() else None


async def _cmd(event):
    if not event.is_private:
        return
    user_id = event.sender_id
    text = (event.raw_text or "").strip()
    cmd = text.split()[0].split("@")[0].lstrip("/").lower()
    if not await _c["is_admin"](user_id):
        return                                                         # silently ignore everyone else
    args = text.split()[1:]

    if cmd == "addwa":
        parsed = parse_addwa(text)
        if isinstance(parsed, str):
            return await event.respond(parsed)
        country, number, price = parsed
        acc = await add_account(country, number, price, user_id)
        if acc is None:
            return await event.respond("❌ This number is already in the list.")
        return await event.respond(f"✅ Added #{acc['id']} · {ui_theme.flag(country)} {country} · "
                                   f"`{number}` ({acc['display_number']}) · {ui_theme.money(price)}")

    if cmd == "listwa":
        rows = await available_accounts()
        orders = await _c["orders"].find({"status": {"$in": ["pending", "confirmed"]}}).sort("id", 1).to_list(length=20)
        lines = [f"📱 **Available WhatsApp accounts ({len(rows)})**"]
        lines += [f"`#{a['id']}` {ui_theme.flag(a['country'])} {a['country']} · `{a['full_number']}` · "
                  f"{ui_theme.money(a['price'])}" for a in rows[:40]]
        if not rows:
            lines.append("— none —")
        if orders:
            lines.append("\n🧾 **Open orders**")
            lines += [f"`{_ref(o)}` user `{o['user_id']}` · {ui_theme.money(o['price'])} · {o['status']}" for o in orders]
        return await event.respond("\n".join(lines)[:3900])

    oid = await _resolve_order_id(args[0]) if args else None
    ref = args[0].lstrip('#').upper() if args else ''
    if oid is None:
        usage = {"confirm": "/confirm <order code>", "otp": "/otp <order code> <otp>", "cancelwa": "/cancelwa <order code>"}
        return await event.respond(f"Usage: `{usage[cmd]}`")

    if cmd == "confirm":
        status, order = await confirm_order(oid)
        if status != "ok":
            return await event.respond("❌ Order not found." if status == "missing"
                                       else f"❌ Order {ref} is already {status[8:]}.")
        acc = await _c["accounts"].find_one({"id": order["account_id"]})
        try:
            await event.client.send_message(order["user_id"],
                                            confirmed_text(acc["full_number"] if SHOW_NUMBER_AFTER_CONFIRM else None))
        except Exception:
            await event.respond("⚠️ Confirmed, but the user could not be messaged (blocked the bot?).")
        return await event.respond(f"✅ Order {ref} confirmed. Deliver the code with `/otp {ref} <otp>`.")

    if cmd == "otp":
        otp = args[1] if len(args) > 1 else ""
        if not otp:
            return await event.respond("Usage: `/otp <order_id> <otp>`")
        status, order = await deliver_otp(oid, otp)
        if status != "ok":
            return await event.respond({"missing": "❌ Order not found.",
                                        "not_confirmed": f"❌ Confirm the order first: `/confirm {ref}`",
                                        "cancelled": "❌ This order was cancelled."}[status])
        try:
            await event.client.send_message(
                order["user_id"], f"🔑 **Your WhatsApp OTP**\n\n`{otp}`\n\n"
                                  f"__Order {_ref(order)} · if it does not work, contact {_admin_username()}__")
        except Exception:
            return await event.respond("⚠️ OTP saved, but the user could not be messaged.")
        return await event.respond(f"✅ OTP sent to user `{order['user_id']}` · order {_ref(order)} completed.")

    if cmd == "cancelwa":
        status, order = await cancel_order(oid)
        if status != "ok":
            return await event.respond("❌ Order not found." if status == "missing"
                                       else f"❌ Order {ref} is already {status[8:]}.")
        try:
            await event.client.send_message(
                order["user_id"], f"❌ Order {ref} was cancelled. {ui_theme.money(order['price'])} is back in your wallet.")
        except Exception:
            pass
        return await event.respond(f"✅ Order {ref} cancelled, user refunded, account back in stock.")


def register(bot) -> None:
    """Attach the admin commands to the Telethon client."""
    bot.add_event_handler(_cmd, events.NewMessage(incoming=True, pattern=r"(?i)^/(addwa|listwa|confirm|otp|cancelwa)(?:@\w+)?(?:\s|$)"))
