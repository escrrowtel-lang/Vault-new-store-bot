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
    # nested form: the payload sits inside a sub-object (e.g. ``type``) -> walk it
    def _walk(o, depth=0):
        if o is None or depth > 4 or isinstance(o, (int, float, bool)):
            return None
        if isinstance(o, (bytes, bytearray)):
            return ("callback_data", bytes(o)) if o else None
        if isinstance(o, str):
            return None
        items = []
        if isinstance(o, dict):
            items = list(o.items())
        else:
            try:
                d = o.to_dict() if hasattr(o, "to_dict") else None
            except Exception:
                d = None
            if isinstance(d, dict):
                items = list(d.items())
            else:
                for n in dir(o):
                    if n.startswith("_"):
                        continue
                    try:
                        v = getattr(o, n)
                    except Exception:
                        continue
                    if not callable(v):
                        items.append((n, v))
        for k, v in items:
            k = str(k).lower()
            if k in ("text", "style", "_"):
                continue
            if isinstance(v, (bytes, bytearray)) and v:
                return "callback_data", bytes(v)
            if isinstance(v, str) and v:
                if "copy" in k:
                    return "copy_text", v
                if k in ("url",) or v.startswith(("http://", "https://", "tg://")):
                    return "url", v
                if any(x in k for x in ("data", "payload")):
                    return "callback_data", v
        for k, v in items:
            if str(k).lower() in ("text", "style"):
                continue
            r = _walk(v, depth + 1)
            if r:
                return r
        return None

    for obj in (b, inner):
        r = _walk(obj)
        if r:
            return r
    # last resort: guess from whatever public fields the object has
    for obj in (b, inner):
        if obj is None:
            continue
        for name in dir(obj):
            if name.startswith("_") or name in ("text", "style"):
                continue
            try:
                val = getattr(obj, name)
            except Exception:
                continue
            if callable(val):
                continue
            if isinstance(val, (bytes, bytearray)) and val:
                return "callback_data", bytes(val)
            if isinstance(val, str) and val:
                if any(k in name.lower() for k in ("data", "payload")):
                    return "callback_data", val
                if val.startswith(("http://", "https://", "tg://")):
                    return "url", val
    return None


import html as _html
import re as _re


def esc(value) -> str:
    return _html.escape(str(value), quote=True)


def when(dt, fmt: str = "dt") -> str:
    """A date-time that Telegram shows in the READER's time zone and language (markdown inline element)."""
    try:
        import zoneinfo
        ts = int(dt.replace(tzinfo=dt.tzinfo or zoneinfo.ZoneInfo("Asia/Calcutta")).timestamp())
    except Exception:
        return dt.strftime("%d %b %Y %H:%M")
    return f"![{dt.strftime('%d %b %H:%M')}](tg://time?unix={ts}&format={fmt})"


def details(summary: str, body_md: str, opened: bool = False) -> str:
    """Collapsible section (markdown): tap to open."""
    return f"<details{' open' if opened else ''}><summary>{esc(summary)}</summary>\n\n{body_md}\n\n</details>"


def checklist(items, done: bool = True) -> str:
    return "\n".join(f"- [{'x' if done else ' '}] {i}" for i in items)


def tg_button(label: str, kind: str = "callback_data", value: str = "", style: str | None = None) -> str:
    """In-text button (HTML rich messages only). kind: callback_data | url | copy_text."""
    attr = {"callback_data": "data", "url": "url", "copy_text": "text"}[kind]
    st = f' style="{style}"' if style in ("success", "danger", "primary", "link") else ""
    return f'<tg-button type="{kind}" {attr}="{esc(value)}"{st}>{esc(label)}</tg-button>'


def html_page(title: str, *, icon: str = "✨", intro: str | None = None, headers=None, rows=None, align=None,
              notes=None, footer: str | None = None, buttons=None, extra: str = "") -> str:
    """HTML twin of page(): bordered striped table, in-text button rows, collapsible extras.
    rows hold ready HTML for each cell (use esc()/<b>/<code>); buttons = list of rows of tg_button() strings."""
    out = [f"<h1>{icon} {esc(title)}</h1>"]
    if intro:
        out.append(f"<blockquote>{intro}</blockquote>")
    if headers:
        al = {"l": "left", "c": "center", "r": "right"}
        al_list = [al[a] for a in (align or "l" * len(headers))]
        t = ["<table bordered striped>", "<tr>" + "".join(f"<th>{esc(h)}</th>" for h in headers) + "</tr>"]
        for r in rows or []:
            t.append("<tr>" + "".join(f'<td align="{al_list[i]}">{c}</td>' for i, c in enumerate(r)) + "</tr>")
        out.append("\n".join(t + ["</table>"]))
    for n in notes or []:
        out.append(f"<p>{n}</p>")
    for row in buttons or []:
        out.append('<tg-button-row align="center">' + "".join(row) + "</tg-button-row>")
    if extra:
        out.append(extra)
    if footer:
        out += ["<hr/>", f"<footer>{esc(footer)}</footer>"]
    return "\n".join(out)


def _degrade(text: str) -> str:
    """Last resort: turn tg://emoji and tg://time images back into their plain alt text."""
    return _re.sub(r"!\[([^\]]*)\]\(tg://(?:emoji|time)[^)]*\)", r"\1", text)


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
    import socket
    # IPv4 only: some VPS have a broken IPv6 route to api.telegram.org, which shows up as random TimeoutErrors
    try:                                          # system resolver: aiohttp's own (aiodns) fails on some VPS DNS setups
        from aiohttp.resolver import ThreadedResolver
        conn = aiohttp.TCPConnector(family=socket.AF_INET, resolver=ThreadedResolver())
    except Exception:
        conn = aiohttp.TCPConnector(family=socket.AF_INET)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=25), connector=conn) as s:
        async with s.post(url, json=payload) as r:
            return await r.json(content_type=None)


def _strip_button_look(kb) -> None:
    for line in kb or []:
        for item in line:
            item.pop("style", None)
            item.pop("icon_custom_emoji_id", None)


async def _try_send(chat_id, body: str, kb, *, premium: bool = True, look: bool = True,
                    is_html: bool = False) -> tuple[dict, str]:
    """One attempt. Returns (Telegram's answer, stage name). Stages degrade: full -> no button look -> no premium emoji."""
    if premium:
        try:
            import premium_emoji
            body = premium_emoji.apply_html(body) if is_html else premium_emoji.apply_markdown(body)
        except Exception:
            log.exception("premium emoji in rich message failed; sending normal emoji")
    elif not is_html:
        body = _degrade(body)
    kb = [[dict(i) for i in line] for line in kb] if kb else kb
    if kb and not look:
        _strip_button_look(kb)
    payload = {"chat_id": chat_id, "rich_message": {"html" if is_html else "markdown": body}}
    if kb:
        payload["reply_markup"] = {"inline_keyboard": kb}
    return await _post("sendRichMessage", payload), ("full" if premium and look else "plain-buttons" if premium else "plain-emoji")


_notifier = {"fn": None, "last": {}}


def set_notifier(fn) -> None:
    """fn(text) is awaited to tell the admins why a rich screen was skipped (at most once per reason / 10 min)."""
    _notifier["fn"] = fn


def _fail(reason: str) -> None:
    _state["last_error"] = reason
    log.warning("rich message skipped: %s", reason)
    fn = _notifier["fn"]
    if fn is None or time.time() - _notifier["last"].get(reason, 0) < 600:
        return
    _notifier["last"][reason] = time.time()
    try:
        import asyncio
        asyncio.get_running_loop().create_task(fn(f"⚠️ **Rich table skipped**\nReason: `{reason[:300]}`\n"
                                                  "The screen was shown as plain text instead."))
    except Exception:
        pass


async def send(chat_id: int, markdown: str, rows=None, html: str | None = None, html_rows=None) -> int | None:
    """Send a rich message. Returns its message id, or None when the caller should use the plain screen."""
    if not enabled():
        if _state["enabled"]:                         # switched OFF by the admin is not worth a message
            _fail("BOT_TOKEN not visible to the bot" if not _token() else "paused after a network/token error")
        else:
            _state["last_error"] = "switched OFF in Theme"
        return None
    kb = keyboard(rows)
    if rows and kb is None:
        kinds = sorted({type(getattr(b, "button", b)).__name__ for r in rows for b in (r if isinstance(r, (list, tuple)) else [r])})
        _fail("a button type that rich messages cannot carry: " + ", ".join(kinds))
        return None
    res, stage = {}, ""
    try:
        if html:                                  # richest version first: in-text buttons, collapsible parts
            hkb = keyboard(html_rows if html_rows is not None else rows) if (html_rows if html_rows is not None else rows) else None
            for premium, look in ((True, True), (False, False)):
                res, stage = await _try_send(chat_id, html, hkb, premium=premium, look=look, is_html=True)
                if res.get("ok") or res.get("error_code") not in (400,):
                    break
                log.info("rich html refused at stage %s: %s", stage, str(res.get("description"))[:160])
            if res.get("ok"):
                mid = (res.get("result") or {}).get("message_id")
                if mid:
                    _sent.append((chat_id, mid))
                return mid
        for premium, look in ((True, True), (True, False), (False, False)):
            res, stage = await _try_send(chat_id, markdown, kb, premium=premium, look=look)
            if res.get("ok") or res.get("error_code") not in (400,):
                break
            log.info("rich message refused at stage %s: %s", stage, str(res.get("description"))[:160])
    except Exception as exc:                      # never log the exception text: it can contain the bot token
        log.warning("rich message failed (%s); using plain text", type(exc).__name__)
        _fail(f"network error ({type(exc).__name__})")
        _state["fails"] = _state.get("fails", 0) + 1
        if _state["fails"] >= 3:                  # one slow answer is no reason to drop every table
            _state["paused_until"] = time.time() + 30
            _state["fails"] = 0
        return None
    if not res.get("ok"):
        _fail(f"Telegram refused it: {res.get('error_code')} {str(res.get('description'))[:160]}")
        if res.get("error_code") in (401, 404, 405):     # method unknown / bad token: stop trying for a while
            _state["paused_until"] = time.time() + 600
        return None
    _state["fails"] = 0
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


async def respond(event, text: str, buttons, rich_md: str | None = None, html: str | None = None,
                  html_rows=None) -> None:
    """Answer a normal message: rich version when possible, else the plain text."""
    chat_id = getattr(event, "chat_id", None)
    if rich_md and chat_id and await send(chat_id, rich_md, buttons, html, html_rows):
        return
    await event.respond(text, buttons=buttons)


async def present(event, text: str, buttons, rich_md: str | None = None, html: str | None = None,
                  html_rows=None) -> None:
    """Show a screen for a button press: the rich version when possible, else edit the text message."""
    chat_id = getattr(event, "chat_id", None)
    if rich_md and chat_id and await send(chat_id, rich_md, buttons, html, html_rows):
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
