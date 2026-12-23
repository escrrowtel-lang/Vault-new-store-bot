"""Sales proof feed: every sold number is announced in a channel / group as a small table.

The number is masked (country code + last 2 digits) and the buyer's user ID is shown as proof of the sale.
The admin sets the channel from Admin -> Sales Proof Channel (the bot must be an admin of a channel, or a member of a
group).  Falls back to a plain text card whenever rich tables are unavailable.
"""
from __future__ import annotations

import logging
import os
import re

from telethon import Button

import rich_ui
import ui_theme

log = logging.getLogger(__name__)
_c: dict = {}
KEY = "proof_channel"


def init(*, settings_col, now, client_getter) -> None:
    _c.update(settings=settings_col, now=now, client=client_getter)


def mask_phone(phone: str) -> str:
    """+573001234567 -> '+57 ••••••••67' (country code and the last two digits only)."""
    digits = re.sub(r"\D", "", str(phone))
    if not digits:
        return "••••"
    cc = next((digits[:n] for n in (3, 2, 1) if digits[:n] in ui_theme._DIAL), digits[:2])
    rest = digits[len(cc):]
    if len(rest) <= 2:
        return f"+{cc} " + "•" * len(rest)
    return f"+{cc} " + "•" * (len(rest) - 2) + rest[-2:]


def parse_chat(raw: str):
    """'-1001234567890' -> int, '@mychannel' / 't.me/mychannel' -> '@mychannel', otherwise None."""
    val = (raw or "").strip()
    if re.fullmatch(r"-?\d{5,20}", val):
        return int(val)
    m = re.fullmatch(r"(?:https?://)?(?:t\.me/|telegram\.me/)?@?([A-Za-z][A-Za-z0-9_]{3,31})", val)
    return f"@{m.group(1)}" if m else None


async def get_chat():
    row = await _c["settings"].find_one({"key": KEY})
    if row is not None:
        val = str(row.get("value") or "")
    else:
        val = os.getenv("PROOF_CHANNEL_ID", "").strip()
    return parse_chat(val) if val else None


async def set_chat(raw: str | None) -> bool:
    chat = parse_chat(raw) if raw else None
    if raw and chat is None:
        return False
    await _c["settings"].update_one({"key": KEY}, {"$set": {"value": "" if chat is None else str(chat)}}, upsert=True)
    return True


def build(kind: str, country: str, phone: str, price, user_id: int, left=None) -> tuple[str, str]:
    """Returns (rich markdown, plain text) of one sale card."""
    place = f"{ui_theme.flag(country)} {ui_theme.nice_country(country)}"
    when = _c["now"]().strftime("%d %b %Y · %H:%M")
    rows = [["🛍 Item", kind], ["🌍 Country", place], ["📞 Number", f"`{mask_phone(phone)}`"],
            ["👤 Buyer ID", f"`{user_id}`"], ["💰 Price", f"**{ui_theme.money(price)}**"]]
    if left is not None:
        rows.append(["📦 Stock left", str(left)])
    md_rows = rows + [["🕐 Time", rich_ui.when(_c["now"]())]]
    md = rich_ui.page("New Sale", icon="✅", intro="Delivered instantly · verified sale", headers=["Detail", "Info"],
                      rows=md_rows, align="ll", footer="Verified by the bot")
    plain = ui_theme.render("New Sale", [("text", f"{r[0]}: {r[1]}".replace("`", "").replace("**", "")) for r in rows],
                            footer=f"{when} IST", icon="✅")
    return md, plain


async def announce(kind: str, country: str, phone: str, price, user_id: int, left=None) -> bool:
    """Post the sale proof. Never raises: a broken channel must not break a purchase."""
    try:
        chat = await get_chat()
        if not chat:
            return False
        md, plain = build(kind, country, phone, price, user_id, left)
        if await rich_ui.send(chat, md):
            return True
        await _c["client"]().send_message(chat, plain)
        return True
    except Exception as exc:
        log.warning("sales proof post failed: %s", exc)
        return False


# ----------------------------------------------------------------------------
# admin screen
# ----------------------------------------------------------------------------

async def _home(event, note: str = "") -> None:
    chat = await get_chat()
    text = ui_theme.render("Sales Proof Channel", [
        ("text", f"Status: {'🟢 ON' if chat else '🔴 OFF'}"),
        ("text", f"Channel: `{chat}`" if chat else "Channel: not set"),
        ("text", "Every sale is posted with a hidden number and the buyer's user ID."),
    ] + ([("text", note)] if note else []), icon="📢")
    buttons = [[Button.inline("✏️ Set channel / group", b"sf_set", style="primary")],
               [Button.inline("🧪 Send test post", b"sf_test", style="success")]]
    if chat:
        buttons.append([Button.inline("🚫 Turn off", b"sf_off", style="danger")])
    buttons.append([Button.inline("🔙 Back", b"admin", style="primary")])
    try:
        await event.edit(text, buttons=buttons)
    except Exception:
        await event.respond(text, buttons=buttons)


async def handle_callback(event, data: str, user_id: int, user_states: dict, is_admin) -> None:
    if not await is_admin(user_id):
        return await event.answer("❌ Unauthorized", alert=True)
    if data == "sf_set":
        user_states[user_id] = {"action": "sf_chat"}
        await event.respond(
            "📢 Send the **channel / group** where sales should be posted:\n"
            "• `@yourchannel`\n• or the numeric id like `-1001234567890`\n\n"
            "Add this bot there as an **admin** (channel) or member (group) first.",
            buttons=[[Button.inline("❌ Cancel", b"sf_admin", style="danger")]])
        return await event.answer()
    if data == "sf_off":
        await set_chat(None)
        await event.answer("Turned off")
    elif data == "sf_test":
        if not await get_chat():
            return await event.answer("Set a channel first.", alert=True)
        ok = await announce("Test sale", "India", "+919876543210", 99, user_id, left=7)
        return await event.answer("✅ Posted" if ok else "❌ Could not post - is the bot an admin there?", alert=True)
    user_states.pop(user_id, None)
    await _home(event)
    try:
        await event.answer()
    except Exception:
        pass


async def handle_text(event, user_states: dict) -> None:
    user_states.pop(event.sender_id, None)
    ok = await set_chat(event.message.text or "")
    if not ok:
        return await event.respond("❌ I could not read that. Send `@channelname` or a numeric id like `-100…`.",
                                   buttons=[[Button.inline("🔙 Back", b"sf_admin", style="primary")]])
    await event.respond("✅ Saved. Tap **Send test post** to check it.",
                        buttons=[[Button.inline("📢 Open", b"sf_admin", style="primary")]])
