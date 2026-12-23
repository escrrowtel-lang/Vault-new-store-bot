"""Telegram *Rich Messages* (tables, headings) for the shop screens.

Telegram's Bot API (10.1+) can send "rich messages" with real tables.  Telethon
cannot create them yet, so they are sent over the plain Bot API with the bot token
and the same inline buttons.  Anything that goes wrong (old Telegram, method not
available, network) silently falls back to the normal text screens, and after a
hard failure rich messages are paused for 10 minutes.

Admin switch: Messages & Buttons -> Premium Emoji & Theme -> Theme -> Rich tables.
"""

from __future__ import annotations

import logging
import os
import time
from collections import deque

log = logging.getLogger(__name__)

_state = {"enabled": True, "paused_until": 0.0}
_sent: deque = deque(maxlen=500)          # (chat_id, message_id) of rich messages we sent
_cols: dict = {}


def init(settings_col) -> None:
    _cols["settings"] = settings_col


async def load() -> None:
    row = await _cols["settings"].find_one({"key": "rich_messages"})
    _state["enabled"] = not (row and str(row.get("value")) == "0")


async def set_enabled(on: bool) -> None:
    _state["enabled"] = on
    _state["paused_until"] = 0.0
    await _cols["settings"].update_one({"key": "rich_messages"}, {"$set": {"value": "1" if on else "0"}}, upsert=True)


def enabled() -> bool:
    return bool(_state["enabled"]) and time.time() >= _state["paused_until"] and bool(_token())


def _token() -> str:
    return os.getenv("BOT_TOKEN", "").strip()


# ----------------------------------------------------------------------------
# markdown helpers
# ----------------------------------------------------------------------------
def cell(value) -> str:
    """Make any value safe inside a markdown table cell."""
    return str(value).replace("|", "/").replace("\n", " ").replace("\r", " ").strip()


def table(headers: list[str], rows: list[list], align: str | None = None) -> str:
    """GitHub-style table. align: one char per column from 'l', 'c', 'r'."""
    align = align or "l" * len(headers)
    sep = {"l": ":---", "c": ":---:", "r": "---:"}
    out = ["| " + " | ".join(cell(h) for h in headers) + " |",
           "|" + "|".join(sep[a] for a in align) + "|"]
    out += ["| " + " | ".join(cell(c) for c in r) + " |" for r in rows]
    return "\n".join(out)


def page(title: str, *, icon: str = "✨", intro: str | None = None, headers=None, rows=None, align=None,
         notes=None, footer: str | None = None) -> str:
    """Common look of every rich screen: heading, quoted intro, table, notes, rule and a small footer."""
    out = [f"# {icon} {title}"]
    if intro:
        out += [f"> {intro}"]
    if headers:
        out += ["", table(headers, rows or [], align)]
    for n in notes or []:
        out += ["", n]
    if footer:
        out += ["", "---", f"_{footer}_"]
    return "\n".join(out)


def copy_button(label: str, text: str):
    """Inline 'copy to clipboard' button, or None when this Telethon is too old (callers skip None)."""
    try:
        from telethon.tl.types import KeyboardButtonCopy
    except Exception:
        return None
    return KeyboardButtonCopy(text=label[:64], copy_text=str(text)[:256])


def copy_row(*pairs):
    """[(label, text), ...] -> one keyboard row of copy buttons (empty list when unsupported)."""
    return [b for b in (copy_button(label, text) for label, text in pairs if text) if b is not None]


# ----------------------------------------------------------------------------
# buttons: Telethon buttons -> Bot API inline_keyboard
# ----------------------------------------------------------------------------
def _style_of(btn) -> tuple[str | None, str | None]:
    st = getattr(btn, "style", None)
    if st is None:
        return None, None
    if isinstance(st, str):
        return (st if st in ("primary", "success", "danger") else None), None
    name = next((n for f, n in (("bg_primary", "primary"), ("bg_success", "success"), ("bg_danger", "danger"))
                 if getattr(st, f, None)), None)
    icon = getattr(st, "icon", None)
    return name, (str(icon) if icon else None)


def keyboard(rows) -> list[list[dict]] | None:
    """Convert Telethon button rows to inline_keyboard. Returns None if a button cannot be converted."""
    out = []
    for row in rows or []:
        line = []
        for b in (row if isinstance(row, (list, tuple)) else [row]):
            item = {"text": b.text}
            if getattr(b, "data", None) is not None:
                data = b.data.decode() if isinstance(b.data, (bytes, bytearray)) else str(b.data)
                item["callback_data"] = data
            elif getattr(b, "copy_text", None):
                item["copy_text"] = {"text": b.copy_text}
            elif getattr(b, "url", None):
                item["url"] = b.url
            else:
                return None
            style, icon = _style_of(b)
            if style:
                item["style"] = style
            if icon:
                item["icon_custom_emoji_id"] = icon
            line.append(item)
        out.append(line)
    return out


# ----------------------------------------------------------------------------
# sending
# ----------------------------------------------------------------------------
async def _post(method: str, payload: dict) -> dict:
    import aiohttp

    url = f"https://api.telegram.org/bot{_token()}/{method}"
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as s:
        async with s.post(url, json=payload) as r:
            return await r.json(content_type=None)


async def send(chat_id: int, markdown: str, rows=None) -> int | None:
    """Send a rich message. Returns its message id, or None when the caller should use the plain screen."""
    if not enabled():
        return None
    kb = keyboard(rows)
    if rows and kb is None:
        return None
    try:
        import premium_emoji
        markdown = premium_emoji.apply_markdown(markdown)
    except Exception:
        log.exception("premium emoji in rich message failed; sending normal emoji")
    payload = {"chat_id": chat_id, "rich_message": {"markdown": markdown}}
    if kb:
        payload["reply_markup"] = {"inline_keyboard": kb}
    try:
        res = await _post("sendRichMessage", payload)
        desc = str(res.get("description", "")).lower()
        if not res.get("ok") and kb and any(w in desc for w in ("style", "icon", "button")):
            for line in kb:                      # older servers may not know colours / icons
                for item in line:
                    item.pop("style", None)
                    item.pop("icon_custom_emoji_id", None)
            res = await _post("sendRichMessage", payload)
    except Exception as exc:                      # never log the exception text: it can contain the bot token
        log.warning("rich message failed (%s); using plain text", type(exc).__name__)
        _state["paused_until"] = time.time() + 600
        return None
    if not res.get("ok"):
        log.warning("rich message refused: %s %s", res.get("error_code"), str(res.get("description"))[:160])
        if res.get("error_code") in (400, 404, 405):
            _state["paused_until"] = time.time() + 600
        return None
    mid = (res.get("result") or {}).get("message_id")
    if mid:
        _sent.append((chat_id, mid))
    return mid


async def test(chat_id: int) -> tuple[bool, str]:
    """Send a small table right now and report Telegram's exact answer (used by the admin test button)."""
    if not _token():
        return False, "BOT_TOKEN is not set."
    md = "# ✅ Rich message test\n\n" + table(["#", "Country", "Stock"], [[1, "🇮🇳 India", 5], [2, "🇨🇴 Colombia", 1]], "cll")
    try:
        res = await _post("sendRichMessage", {"chat_id": chat_id, "rich_message": {"markdown": md}})
    except Exception as exc:
        return False, f"Network error ({type(exc).__name__})"
    if res.get("ok"):
        _state["paused_until"] = 0.0
        return True, "Telegram accepted it. If you do not see a table, your Telegram app is too old."
    return False, f"{res.get('error_code')} {str(res.get('description'))[:200]}"


async def respond(event, text: str, buttons, rich_md: str | None = None) -> None:
    """Answer a normal message: rich version when possible, else the plain text."""
    chat_id = getattr(event, "chat_id", None)
    if rich_md and chat_id and await send(chat_id, rich_md, buttons):
        return
    await event.respond(text, buttons=buttons)


async def present(event, text: str, buttons, rich_md: str | None = None) -> None:
    """Show a screen for a button press: the rich version when possible, else edit the text message."""
    chat_id = getattr(event, "chat_id", None)
    if rich_md and chat_id and await send(chat_id, rich_md, buttons):
        try:
            await event.delete()
        except Exception:
            pass
        return
    await event.edit(text, buttons=buttons)


def install() -> None:
    """Make event.edit() survive on rich messages: if editing fails, replace the message instead."""
    from telethon import events
    from telethon.errors import MessageNotModifiedError

    ev_cls = events.CallbackQuery.Event
    orig = ev_cls.edit
    if getattr(orig, "_rich_patched", False):
        return

    async def edit(self, *args, **kwargs):
        key = (getattr(self, "chat_id", None), getattr(self, "message_id", None))
        try:
            return await orig(self, *args, **kwargs)
        except MessageNotModifiedError:
            raise
        except Exception:
            if key not in _sent:
                raise
            log.info("edit of a rich message failed; sending a new message instead")
            try:
                await self.delete()
            except Exception:
                pass
            return await self.respond(*args, **kwargs)

    edit._rich_patched = True
    ev_cls.edit = edit
