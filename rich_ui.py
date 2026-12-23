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

_state = {"enabled": True, "paused_until": 0.0, "last_error": ""}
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


def _payload(b) -> tuple[str, object] | None:
    """('callback_data'|'url'|'copy_text', value) for any Telethon button flavour (old wrapper, raw TL type, new
    KeyboardInlineButton ...). Probes the usual attribute names, then the object's own dict."""
    inner = getattr(b, "button", None)
    for obj in (b, inner):
        if obj is None:
            continue
        for name in ("data", "callback_data", "payload"):
            val = getattr(obj, name, None)
            if val is not None:
                return "callback_data", val
        if getattr(obj, "copy_text", None):
            return "copy_text", obj.copy_text
        if getattr(obj, "url", None):
            return "url", obj.url
    for obj in (b, inner):
        try:
            d = obj.to_dict() if hasattr(obj, "to_dict") else dict(vars(obj))
        except Exception:
            continue
        for name in ("data", "callback_data", "payload"):
            if d.get(name) is not None:
                return "callback_data", d[name]
        if d.get("copy_text"):
            return "copy_text", d["copy_text"]
        if d.get("url"):
            return "url", d["url"]
    return None


def keyboard(rows) -> list[list[dict]] | None:
    """Convert Telethon button rows to inline_keyboard. Returns None if a button cannot be converted."""
    out = []
    for row in rows or []:
        line = []
        for b in (row if isinstance(row, (list, tuple)) else [row]):
            item = {"text": b.text}
            found = _payload(b)
            if found is None:
                log.warning("rich keyboard: unknown button %s with fields %s", type(b).__name__,
                            sorted(getattr(b, "__dict__", {}) or dir(b))[:40])
                return None
            kind, val = found
            if kind == "callback_data":
                item["callback_data"] = val.decode() if isinstance(val, (bytes, bytearray)) else str(val)
            elif kind == "copy_text":
                item["copy_text"] = {"text": getattr(val, "text", val) if not isinstance(val, str) else val}
            else:
                item["url"] = val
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


def _strip_button_look(kb) -> None:
    for line in kb or []:
        for item in line:
            item.pop("style", None)
            item.pop("icon_custom_emoji_id", None)


async def _try_send(chat_id, markdown: str, kb, *, premium: bool = True, look: bool = True) -> tuple[dict, str]:
    """One attempt. Returns (Telegram's answer, stage name). Stages degrade: full -> no button look -> no premium emoji."""
    if premium:
        try:
            import premium_emoji
            markdown = premium_emoji.apply_markdown(markdown)
        except Exception:
            log.exception("premium emoji in rich message failed; sending normal emoji")
    kb = [[dict(i) for i in line] for line in kb] if kb else kb
    if kb and not look:
        _strip_button_look(kb)
    payload = {"chat_id": chat_id, "rich_message": {"markdown": markdown}}
    if kb:
        payload["reply_markup"] = {"inline_keyboard": kb}
    return await _post("sendRichMessage", payload), ("full" if premium and look else "plain-buttons" if premium else "plain-emoji")


async def send(chat_id: int, markdown: str, rows=None) -> int | None:
    """Send a rich message. Returns its message id, or None when the caller should use the plain screen."""
    if not enabled():
        _state["last_error"] = ("switched OFF in Theme" if not _state["enabled"] else
                                "BOT_TOKEN not visible to the bot" if not _token() else "paused after a network/token error")
        return None
    kb = keyboard(rows)
    if rows and kb is None:
        kinds = sorted({type(getattr(b, "button", b)).__name__ for r in rows for b in (r if isinstance(r, (list, tuple)) else [r])})
        _state["last_error"] = "a button type that rich messages cannot carry: " + ", ".join(kinds)
        log.warning("rich message skipped: %s", _state["last_error"])
        return None
    res, stage = {}, ""
    try:
        for premium, look in ((True, True), (True, False), (False, False)):
            res, stage = await _try_send(chat_id, markdown, kb, premium=premium, look=look)
            if res.get("ok") or res.get("error_code") not in (400,):
                break
            log.info("rich message refused at stage %s: %s", stage, str(res.get("description"))[:160])
    except Exception as exc:                      # never log the exception text: it can contain the bot token
        log.warning("rich message failed (%s); using plain text", type(exc).__name__)
        _state["last_error"] = f"network error ({type(exc).__name__})"
        _state["paused_until"] = time.time() + 120
        return None
    if not res.get("ok"):
        _state["last_error"] = f"{res.get('error_code')} {str(res.get('description'))[:160]}"
        log.warning("rich message refused: %s", _state["last_error"])
        if res.get("error_code") in (401, 404, 405):     # method unknown / bad token: stop trying for a while
            _state["paused_until"] = time.time() + 600
        return None
    if stage != "full":
        _state["last_error"] = f"worked only after dropping fancy parts ({stage})"
    mid = (res.get("result") or {}).get("message_id")
    if mid:
        _sent.append((chat_id, mid))
    return mid


async def test(chat_id: int) -> tuple[bool, str]:
    """Send a screen like the real ones (premium emoji + coloured button) and report Telegram's exact answer."""
    if not _token():
        return False, "BOT_TOKEN is not set."
    md = ("# 🛒 Rich message test\n\n"
          + table(["#", "🌍 Country", "📦 Stock"], [[1, "🇮🇳 India", 5], [2, "🇨🇴 Colombia", 1]], "cll"))
    try:
        from telethon import Button
        kb = keyboard([[Button.inline("🔙 Back", b"noop", style="primary")]])
    except Exception:
        kb = None
    try:
        for premium, look in ((True, True), (True, False), (False, False)):
            res, stage = await _try_send(chat_id, md, kb, premium=premium, look=look)
            if res.get("ok"):
                _state["paused_until"] = 0.0
                _state["last_error"] = ""
                note = "" if stage == "full" else f"\n⚠️ It only worked at stage '{stage}': Telegram refused the fancier version."
                return True, "Telegram accepted it. If you do not see a table, your Telegram app is too old." + note
            last = f"{res.get('error_code')} {str(res.get('description'))[:200]}"
            if res.get("error_code") != 400:
                break
        return False, last
    except Exception as exc:
        return False, f"Network error ({type(exc).__name__})"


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
    from telethon.errors import MessageNotModifiedError
    try:
        await event.edit(text, buttons=buttons)
    except MessageNotModifiedError:          # a double tap on the same button: nothing to change
        pass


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
