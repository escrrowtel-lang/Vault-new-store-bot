"""Admin -> User Control.

The admin sends a user ID, an @username, or just FORWARDS a message from that person; the bot opens a control card
(balance, deposits, purchases, ban state) with one-tap actions: add / deduct balance, ban / unban, send a message.
Banned users are blocked everywhere (checked in memory, no database call per message).
"""
from __future__ import annotations

import logging
import re

from telethon import Button

import rich_ui
import ui_theme

log = logging.getLogger(__name__)
_c: dict = {}
BANNED: set[int] = set()


def init(*, users_col, adjustments_col, orders_col, deposits_col, now, is_admin, display_name) -> None:
    _c.update(users=users_col, adj=adjustments_col, orders=orders_col, deposits=deposits_col, now=now,
              is_admin=is_admin, name=display_name)


async def load_banned() -> None:
    BANNED.clear()
    for row in await _c["users"].find({"banned": True}).to_list(length=None):
        BANNED.add(int(row["user_id"]))


def is_banned(user_id: int) -> bool:
    return user_id in BANNED


def parse_amount(text: str) -> float | None:
    try:
        val = round(float((text or "").strip().replace("₹", "").replace(",", "")), 2)
    except ValueError:
        return None
    return val if 0 < val <= 10_000_000 else None


async def resolve_target(event) -> int | None:
    """User ID from: a forwarded message, a numeric ID, or an @username."""
    msg = event.message
    fwd = getattr(msg, "fwd_from", None)
    if fwd is not None:
        peer = getattr(fwd, "from_id", None)
        uid = getattr(peer, "user_id", None)
        if uid:
            return int(uid)
    text = (msg.text or "").strip()
    if re.fullmatch(r"\d{5,15}", text):
        return int(text)
    m = re.fullmatch(r"(?:https?://t\.me/)?@?([A-Za-z][A-Za-z0-9_]{3,31})", text)
    if m:
        try:
            ent = await event.client.get_entity(m.group(1))
            return int(ent.id)
        except Exception:
            return None
    return None


async def _card(uid: int) -> tuple[str, str, list]:
    user = await _c["users"].find_one({"user_id": uid})
    name = await _c["name"](uid)
    banned = uid in BANNED
    bal = float((user or {}).get("balance", 0) or 0)
    wd = float((user or {}).get("withdrawable_balance", 0) or 0)
    joined = (user or {}).get("joined_at")
    orders = await _c["orders"].find({"user_id": uid}).to_list(length=None)
    deps = await _c["deposits"].find({"user_id": uid, "status": "approved"}).to_list(length=None)
    spent = sum(o.get("amount", 0) for o in orders)
    added = sum(d.get("amount", 0) for d in deps)
    rows = [["🆔 User ID", f"`{uid}`"], ["👤 Name", rich_ui.cell(name)],
            ["📅 Joined", joined.strftime("%d %b %Y") if joined else "—"],
            ["💰 Balance", f"**{ui_theme.money(bal)}**"], ["🏦 Withdrawable", ui_theme.money(wd)],
            ["📥 Deposited", f"{ui_theme.money(added)} · {len(deps)} deposits"],
            ["🛒 Purchases", f"{ui_theme.money(spent)} · {len(orders)} orders"],
            ["🚦 Status", "🚫 **Banned**" if banned else "✅ Active"]]
    if user is None:
        rows.append(["ℹ️ Note", "Never opened the bot yet"])
    md = rich_ui.page("User Control", icon="🎛", intro="Everything about this user in one place.",
                      headers=["Detail", "Info"], rows=rows, align="ll")
    plain = ui_theme.render("User Control", [("text", f"{r[0]}: {r[1]}".replace("`", "").replace("**", "")) for r in rows],
                            icon="🎛")
    buttons = [
        [Button.inline("➕ Add balance", f"uc_add_{uid}".encode(), style="success"),
         Button.inline("➖ Deduct", f"uc_ded_{uid}".encode(), style="danger")],
        [Button.inline("✅ Unban" if banned else "🚫 Ban", f"uc_ban_{uid}".encode(), style="success" if banned else "danger"),
         Button.inline("✉️ Message", f"uc_msg_{uid}".encode(), style="primary")],
        [Button.inline("🔄 Refresh", f"uc_open_{uid}".encode(), style="primary"),
         Button.inline("🔎 Other user", b"uc_home", style="primary")],
        [Button.inline("🔙 Admin", b"admin", style="primary")]]
    return plain, md, buttons


async def show_card(event, uid: int, edit: bool) -> None:
    plain, md, buttons = await _card(uid)
    if edit:
        await rich_ui.present(event, plain, buttons, md)
    else:
        await rich_ui.respond(event, plain, buttons, md)


async def adjust_balance(uid: int, amount: float, admin_id: int) -> tuple[bool, float]:
    """amount > 0 adds, amount < 0 deducts (never below zero). Returns (ok, new balance)."""
    users = _c["users"]
    if amount < 0:
        res = await users.update_one({"user_id": uid, "balance": {"$gte": -amount}}, {"$inc": {"balance": amount}})
        if res.modified_count != 1:
            row = await users.find_one({"user_id": uid})
            return False, float((row or {}).get("balance", 0) or 0)
    else:
        await users.update_one({"user_id": uid}, {"$inc": {"balance": amount}}, upsert=True)
    await _c["adj"].insert_one({"user_id": uid, "amount": amount, "admin_id": admin_id, "created_at": _c["now"]()})
    row = await users.find_one({"user_id": uid})
    return True, float((row or {}).get("balance", 0) or 0)


async def set_ban(uid: int, banned: bool) -> None:
    await _c["users"].update_one({"user_id": uid}, {"$set": {"banned": banned}}, upsert=True)
    (BANNED.add if banned else BANNED.discard)(uid)


def _cancel(uid):
    return [[Button.inline("❌ Cancel", f"uc_open_{uid}".encode(), style="danger")]]


async def handle_callback(event, data: str, admin_id: int, user_states: dict) -> None:
    if not await _c["is_admin"](admin_id):
        return await event.answer("❌ Unauthorized", alert=True)
    if data == "uc_home":
        user_states[admin_id] = {"action": "uc_find"}
        await event.respond("🎛 **User Control**\n\nSend the **user ID**, the **@username**, or simply "
                            "**forward any message** from that person.",
                            buttons=[[Button.inline("🔙 Admin", b"admin", style="primary")]])
        return await event.answer()
    m = re.fullmatch(r"uc_(open|add|ded|ban|msg)_(\d+)", data)
    if not m:
        return await event.answer()
    act, uid = m.group(1), int(m.group(2))
    user_states.pop(admin_id, None)
    if act == "open":
        await show_card(event, uid, edit=True)
        return await event.answer()
    if act in ("add", "ded"):
        user_states[admin_id] = {"action": "uc_amount", "uid": uid, "sign": 1 if act == "add" else -1}
        await event.respond(f"{'➕ Add' if act == 'add' else '➖ Deduct'} how much (₹) for `{uid}`? Send the amount.",
                            buttons=_cancel(uid))
        return await event.answer()
    if act == "msg":
        user_states[admin_id] = {"action": "uc_message", "uid": uid}
        await event.respond(f"✉️ Send the message for `{uid}` (text, photo or file). It is delivered as the bot.",
                            buttons=_cancel(uid))
        return await event.answer()
    if act == "ban":
        if await _c["is_admin"](uid):
            return await event.answer("You cannot ban an admin.", alert=True)
        now_banned = uid not in BANNED
        await set_ban(uid, now_banned)
        try:
            await event.client.send_message(uid, "🚫 Your access to this bot has been blocked by the admin."
                                            if now_banned else "✅ Your access to this bot is active again.")
        except Exception:
            pass
        await show_card(event, uid, edit=True)
        return await event.answer("Banned" if now_banned else "Unbanned")


async def handle_text(event, state: dict, user_states: dict) -> None:
    admin_id = event.sender_id
    action = state.get("action")
    if action == "uc_find":
        uid = await resolve_target(event)
        if uid is None:
            return await event.respond(
                "❌ I could not find that user. Send a numeric ID, an @username, or forward a message "
                "(if they hide forwards, use their ID).",
                buttons=[[Button.inline("🔙 Admin", b"admin", style="primary")]])
        user_states.pop(admin_id, None)
        return await show_card(event, uid, edit=False)
    uid = state.get("uid")
    if action == "uc_amount":
        amount = parse_amount(event.message.text or "")
        if amount is None:
            return await event.respond("❌ Send a valid amount, for example `100`.", buttons=_cancel(uid))
        ok, bal = await adjust_balance(uid, amount * state["sign"], admin_id)
        user_states.pop(admin_id, None)
        if not ok:
            await event.respond(f"❌ Not enough balance to deduct. Current balance: {ui_theme.money(bal)}")
        else:
            await event.respond(f"✅ Done. New balance: **{ui_theme.money(bal)}**")
            try:
                sign = "+" if state["sign"] > 0 else "-"
                await event.client.send_message(
                    uid, f"💰 Your balance was updated by the admin: {sign}{ui_theme.money(amount)}\n"
                         f"Current balance: {ui_theme.money(bal)}")
            except Exception:
                pass
        return await show_card(event, uid, edit=False)
    if action == "uc_message":
        user_states.pop(admin_id, None)
        try:
            await event.client.send_message(uid, event.message)
            await event.respond("✅ Message delivered.")
        except Exception as exc:
            await event.respond(f"❌ Could not deliver: {exc}")
        return await show_card(event, uid, edit=False)
