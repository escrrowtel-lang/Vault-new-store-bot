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
    order   : pending -> confirmed -> completed        (cancelled by /cancelwa)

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
    """'/addwa South Africa +27123456789 150' -> (country, number, price) or an error string."""
    parts = text.split()[1:]
    if len(parts) < 3:
        return "Usage: `/addwa <country> <full_number> <price>`\nExample: `/addwa India +919876543210 350`"
    try:
        price = float(parts[-1])
    except ValueError:
        return "❌ Price must be a number, e.g. `350`."
    if price <= 0:
        return "❌ Price must be more than 0."
    number = parts[-2]
    if not NUMBER_RE.match(number):
        return "❌ The number must be in international format, e.g. `+919876543210`."
    country = " ".join(parts[:-2]).strip()
    if not country:
        return "❌ Country is missing."
    return country, number, round(price, 2)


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
def init(*, db, users_col, now, is_admin, admin_ids) -> None:
    _c.update(accounts=db["whatsapp_accounts"], orders=db["wa_orders"], users=users_col, now=now,
              is_admin=is_admin, admin_ids=admin_ids)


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


async def create_order(user_id: int, account_id: int) -> tuple[str, dict | None, dict | None]:
    """Buy an account: charge the wallet, mark the account sold, create the pending order.
    Returns (status, order, account) with status ok | no_account | no_balance."""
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
        "user_id": user_id, "account_id": account_id, "price": price, "status": "pending", "otp": None,
        "created_at": _c["now"](), "confirmed_at": None, "completed_at": None})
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


async def _notify_admins(client, text: str) -> None:
    for admin in await _c["admin_ids"]():
        try:
            await client.send_message(admin, text)
        except Exception:
            pass


async def handle_callback(event, data: str, user_id: int) -> None:
    """Handles wa_buy, wa_pick_<id>, wa_ok_<id>."""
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
                ("text", "✅ After admin confirmation you get the number and can request the OTP.")],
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
            return await event.answer("❌ Not enough balance. Add credit first.", alert=True)
        await event.edit(
            ui_theme.render("Order Placed", [
                ("row", "Order ID", f"`#{order['id']}`"), ("row", "Number", f"`{acc['display_number']}`"),
                ("row", "Price", ui_theme.money(order["price"])), ui_theme.GAP,
                ("text", "⏳ Waiting for admin confirmation. You will get a message here.")], icon="🧾"),
            buttons=[[Button.inline("🔙 Main Menu", b"goto_main_new", style="primary")]])
        await event.answer("✅ Order placed")
        await _notify_admins(
            event.client,
            "📱 **New WhatsApp Order**\n"
            f"🧾 Order ID: `{order['id']}`\n👤 User ID: `{user_id}`\n"
            f"🌍 Country: {acc['country']}\n📞 Number: `{acc['full_number']}`\n"
            f"💰 Price: {ui_theme.money(order['price'])}\n\nConfirm with `/confirm {order['id']}`")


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
            lines += [f"`#{o['id']}` user `{o['user_id']}` · {ui_theme.money(o['price'])} · {o['status']}" for o in orders]
        return await event.respond("\n".join(lines)[:3900])

    oid = _int(args[0]) if args else None
    if oid is None:
        usage = {"confirm": "/confirm <order_id>", "otp": "/otp <order_id> <otp>", "cancelwa": "/cancelwa <order_id>"}
        return await event.respond(f"Usage: `{usage[cmd]}`")

    if cmd == "confirm":
        status, order = await confirm_order(oid)
        if status != "ok":
            return await event.respond("❌ Order not found." if status == "missing"
                                       else f"❌ Order #{oid} is already {status[8:]}.")
        acc = await _c["accounts"].find_one({"id": order["account_id"]})
        try:
            await event.client.send_message(order["user_id"],
                                            confirmed_text(acc["full_number"] if SHOW_NUMBER_AFTER_CONFIRM else None))
        except Exception:
            await event.respond("⚠️ Confirmed, but the user could not be messaged (blocked the bot?).")
        return await event.respond(f"✅ Order #{oid} confirmed. Deliver the code with `/otp {oid} <otp>`.")

    if cmd == "otp":
        otp = args[1] if len(args) > 1 else ""
        if not otp:
            return await event.respond("Usage: `/otp <order_id> <otp>`")
        status, order = await deliver_otp(oid, otp)
        if status != "ok":
            return await event.respond({"missing": "❌ Order not found.",
                                        "not_confirmed": f"❌ Confirm the order first: `/confirm {oid}`",
                                        "cancelled": "❌ This order was cancelled."}[status])
        try:
            await event.client.send_message(
                order["user_id"], f"🔑 **Your WhatsApp OTP**\n\n`{otp}`\n\n"
                                  f"__Order #{oid} · if it does not work, contact {_admin_username()}__")
        except Exception:
            return await event.respond("⚠️ OTP saved, but the user could not be messaged.")
        return await event.respond(f"✅ OTP sent to user `{order['user_id']}` · order #{oid} completed.")

    if cmd == "cancelwa":
        status, order = await cancel_order(oid)
        if status != "ok":
            return await event.respond("❌ Order not found." if status == "missing"
                                       else f"❌ Order #{oid} is already {status[8:]}.")
        try:
            await event.client.send_message(
                order["user_id"], f"❌ Order #{oid} was cancelled. {ui_theme.money(order['price'])} is back in your wallet.")
        except Exception:
            pass
        return await event.respond(f"✅ Order #{oid} cancelled, user refunded, account back in stock.")


def register(bot) -> None:
    """Attach the admin commands to the Telethon client."""
    bot.add_event_handler(_cmd, events.NewMessage(pattern=r"(?i)^/(addwa|listwa|confirm|otp|cancelwa)(?:@\w+)?(?:\s|$)"))
