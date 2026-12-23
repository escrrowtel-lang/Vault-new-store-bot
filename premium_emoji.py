"""Premium (custom) emoji system + decorative theme settings.

What it does
------------
* The admin maps a normal emoji (e.g. 🛒) to a Telegram Premium custom emoji.
  From then on EVERY outgoing message and every button label that contains
  that normal emoji shows the premium emoji instead - no other code changes.
* A single button can also get its own premium icon (Messages & Buttons).
* Divider line and bullet style of the premium cards can be picked here too.

Requirements (Telegram rules)
-----------------------------
* The Telegram account that OWNS the bot must have Telegram Premium
  (Bot API 9.4, Feb 2026).  Without it Telegram simply shows the normal emoji.
* A custom-emoji entity must wrap exactly the emoji stored as the premium
  emoji's fallback ("alt"), so a replacement swaps the normal emoji for that alt.
* Button icons need a Telethon that knows layer 222+ (``KeyboardButtonStyle``).

Safety: the feature is OFF until the admin turns it on, and turning it on first
sends a real test message + test button; if Telegram rejects it, it stays OFF.
"""

from __future__ import annotations

import inspect
import logging
import re

from telethon import Button
from telethon import types as tl

import ui_theme
import rich_ui

log = logging.getLogger(__name__)

# ----------------------------------------------------------------------------
# Emoji detection (used only to read the admin's input)
# ----------------------------------------------------------------------------
_EMOJI_RE = re.compile(
    r"(?:[\U0001F1E6-\U0001F1FF]{2}"
    r"|[0-9#*]\uFE0F?\u20E3"
    r"|[\U0001F300-\U0001FAFF\u2600-\u27BF\u2300-\u23FF\u2B00-\u2BFF\u2190-\u21FF"
    r"\u00A9\u00AE\u203C\u2049\u2122\u2139\u3030\u303D\u3297\u3299]"
    r"[\uFE0E\uFE0F]?[\U0001F3FB-\U0001F3FF]?"
    r"(?:\u200D[\U0001F300-\U0001FAFF\u2600-\u27BF\u2640\u2642\u2695\u2696\u2708\u2764]"
    r"[\uFE0E\uFE0F]?[\U0001F3FB-\U0001F3FF]?)*)"
)
MAX_CUSTOM_PER_MESSAGE = 100

_state: dict = {"map": {}, "enabled": False, "regex": None,
                "hook_text": False, "hook_buttons": False}
_cols: dict = {}


def u16len(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def _u16_slice(text: str, start: int, end: int) -> str:
    return text.encode("utf-16-le")[start * 2:end * 2].decode("utf-16-le", errors="ignore")


# ----------------------------------------------------------------------------
# State / storage
# ----------------------------------------------------------------------------
def icons_supported() -> bool:
    return hasattr(tl, "KeyboardButtonStyle")


def active() -> bool:
    return bool(_state["enabled"] and _state["map"])


def _variants(key: str) -> list[str]:
    bare = key.replace("\ufe0f", "")
    return list({key, bare, bare + "\ufe0f"}) if bare else [key]


def _rebuild() -> None:
    mapping = {}
    for normal, val in list(_state["map"].items()):
        for v in _variants(normal):
            mapping.setdefault(v, val)
    _state["lookup"] = mapping
    keys = sorted(mapping, key=len, reverse=True)
    _state["regex"] = re.compile("|".join(re.escape(k) for k in keys)) if keys else None


def init(db, settings_col) -> None:
    _cols["map"] = db["premium_emojis"]
    _cols["settings"] = settings_col


async def load() -> None:
    rows = await _cols["map"].find({}).to_list(length=None)
    _state["map"] = {r["normal"]: (int(r["doc_id"]), r.get("alt") or r["normal"]) for r in rows}
    row = await _cols["settings"].find_one({"key": "premium_emoji_enabled"})
    _state["enabled"] = bool(row and str(row.get("value")) == "1")
    _rebuild()
    theme = await _cols["settings"].find_one({"key": "ui_theme"})
    if theme:
        # a layout saved before the "elegant" redesign (no style_v) is ignored so everyone gets the new look once
        ui_theme.configure(divider=theme.get("divider"), bullet=theme.get("bullet"),
                           style=theme.get("style") if theme.get("style_v") == 2 else None)


async def _save_enabled(on: bool) -> None:
    _state["enabled"] = on
    await _cols["settings"].update_one({"key": "premium_emoji_enabled"},
                                       {"$set": {"value": "1" if on else "0"}}, upsert=True)


async def add_mappings(pairs) -> None:
    for normal, doc_id, alt in pairs:
        await _cols["map"].update_one({"normal": normal}, {"$set": {"doc_id": int(doc_id), "alt": alt}}, upsert=True)
    await load()


async def remove_mapping(normal: str) -> bool:
    res = await _cols["map"].delete_one({"normal": normal})
    await load()
    return res.deleted_count == 1


# ----------------------------------------------------------------------------
# Applying premium emoji to outgoing text (pure; unit-tested)
# ----------------------------------------------------------------------------
_PROTECTED = (tl.MessageEntityCode, tl.MessageEntityPre, tl.MessageEntityCustomEmoji,
              tl.MessageEntityUrl, tl.MessageEntityMention, tl.MessageEntityBotCommand)


def apply(text, entities, mapping=None, regex=None):
    """Replace mapped normal emoji by premium ones. Returns (text, entities)."""
    mapping = _state.get("lookup", {}) if mapping is None else mapping
    regex = _state["regex"] if regex is None else regex
    if not text or not mapping or regex is None:
        return text, entities
    ents = list(entities or [])
    offs = [0]
    for ch in text:
        offs.append(offs[-1] + (2 if ord(ch) > 0xFFFF else 1))
    protected = [(e.offset, e.offset + e.length) for e in ents if isinstance(e, _PROTECTED)]

    repls = []  # (py_start, py_end, u16_start, u16_end, alt, doc_id)
    for m in regex.finditer(text):
        s, e = offs[m.start()], offs[m.end()]
        if any(s < pe and e > ps for ps, pe in protected):
            continue
        doc_id, alt = mapping[m.group(0)]
        repls.append((m.start(), m.end(), s, e, alt, doc_id))
        if len(repls) >= MAX_CUSTOM_PER_MESSAGE:
            break
    if not repls:
        return text, entities

    out, last = [], 0
    for ps, pe, *_ in repls:
        out.append(text[last:ps])
        out.append(None)  # placeholder, filled below
        last = pe
    out.append(text[last:])
    for i, r in enumerate(repls):
        out[2 * i + 1] = r[4]
    new_text = "".join(out)

    deltas = [u16len(r[4]) - (r[3] - r[2]) for r in repls]

    def shift(pos):  # pos is at or outside a replaced span
        return pos + sum(d for r, d in zip(repls, deltas) if r[3] <= pos)

    new_ents = []
    for e in ents:
        start, end = e.offset, e.offset + e.length
        e.offset = shift(start)
        e.length = shift(end) - e.offset
        new_ents.append(e)
    run = 0
    for r, d in zip(repls, deltas):
        new_ents.append(tl.MessageEntityCustomEmoji(offset=r[2] + run, length=u16len(r[4]), document_id=r[5]))
        run += d
    new_ents.sort(key=lambda x: (x.offset, -x.length))
    return new_text, new_ents


# Premium emoji that an admin typed INTO a saved text (welcome, rules, button messages) are stored as a token
# "⟦ce:<document_id>:<fallback emoji>⟧" so they survive the markdown round trip whatever the Telethon version.
TOKEN_RE = re.compile(r"⟦ce:(\d+):([^⟧]{0,16})⟧")


def strip_tokens(text: str) -> str:
    return TOKEN_RE.sub("•", text or "")


def apply_tokens(text, entities):
    """Turn stored tokens into real custom-emoji entities (or plain fallback emoji when premium is off)."""
    if not text or "⟦ce:" not in text:
        return text, entities
    ents = list(entities or [])
    offs = [0]
    for ch in text:
        offs.append(offs[-1] + (2 if ord(ch) > 0xFFFF else 1))
    repls = [(m.start(), m.end(), offs[m.start()], offs[m.end()], m.group(2) or "⭐", int(m.group(1)))
             for m in TOKEN_RE.finditer(text)][:MAX_CUSTOM_PER_MESSAGE]
    if not repls:
        return text, entities
    out, last = [], 0
    for ps, pe, _, _, alt, _ in repls:
        out += [text[last:ps], alt]
        last = pe
    out.append(text[last:])
    new_text = "".join(out)
    deltas = [u16len(r[4]) - (r[3] - r[2]) for r in repls]

    def shift(pos):
        return pos + sum(d for r, d in zip(repls, deltas) if r[3] <= pos)

    new_ents = []
    for e in ents:
        start, end = e.offset, e.offset + e.length
        e.offset = shift(start)
        e.length = shift(end) - e.offset
        new_ents.append(e)
    if _state["enabled"]:
        run = 0
        for r, d in zip(repls, deltas):
            new_ents.append(tl.MessageEntityCustomEmoji(offset=r[2] + run, length=u16len(r[4]), document_id=r[5]))
            run += d
    new_ents.sort(key=lambda x: (x.offset, -x.length))
    return new_text, new_ents


def msg_markdown(msg, unparse=None) -> str:
    """Markdown of an admin's message that keeps the premium emoji in it (as tokens)."""
    entities = list(getattr(msg, "entities", None) or [])
    customs = sorted((e for e in entities if isinstance(e, tl.MessageEntityCustomEmoji)), key=lambda e: e.offset)
    if not customs:
        return (msg.text or "").strip()
    if unparse is None:
        from telethon.extensions import markdown as _md
        unparse = _md.unparse
    raw = msg.raw_text or ""
    units = raw.encode("utf-16-le")
    units = [int.from_bytes(units[i:i + 2], "little") for i in range(0, len(units), 2)]
    new_units, cuts, i = [], [], 0          # cuts: (start, end, new_start, token)
    for n, c in enumerate(customs):
        if c.offset < i:
            continue                         # overlapping: ignore
        new_units += units[i:c.offset]
        alt = bytes(b for u in units[c.offset:c.offset + c.length] for b in u.to_bytes(2, "little")).decode("utf-16-le")
        ph = 0xE000 + len(cuts)
        cuts.append((c.offset, c.offset + c.length, len(new_units), f"⟦ce:{int(c.document_id)}:{alt}⟧", chr(ph)))
        new_units.append(ph)
        i = c.offset + c.length
    new_units += units[i:]
    new_text = b"".join(u.to_bytes(2, "little") for u in new_units).decode("utf-16-le")

    def mp(pos):
        return pos - sum((c[1] - c[0]) - 1 for c in cuts if c[1] <= pos)

    import copy
    others = []
    for e in entities:
        if isinstance(e, tl.MessageEntityCustomEmoji):
            continue
        e2 = copy.copy(e)
        e2.offset = mp(e.offset)
        e2.length = max(0, mp(e.offset + e.length) - e2.offset)
        others.append(e2)
    md = unparse(new_text, others)
    for c in cuts:
        md = md.replace(c[4], c[3])
    return md.strip()


def extract_pairs(text: str, entities) -> list[tuple[str, int, str]]:
    """Read (normal_emoji, document_id, alt) from an admin message.

    '🛒 <premium>' maps 🛒 -> premium.  A lone '<premium>' maps its own fallback emoji."""
    customs = sorted((e for e in entities or [] if isinstance(e, tl.MessageEntityCustomEmoji)),
                     key=lambda e: e.offset)
    pairs, pos = {}, 0
    for e in customs:
        between = _u16_slice(text, pos, e.offset)
        found = _EMOJI_RE.findall(between)
        normal = None
        if found and between.rstrip().endswith(found[-1]):
            normal = found[-1]
        alt = _u16_slice(text, e.offset, e.offset + e.length)
        pairs[normal or alt] = (normal or alt, int(e.document_id), alt)
        pos = e.offset + e.length
    return list(pairs.values())


def apply_markdown(md: str) -> str:
    """Rich-message markdown: swap mapped normal emoji for premium ones ( ![e](tg://emoji?id=..) ).
    Code spans and link targets are left alone."""
    if md and "⟦ce:" in md:
        md = TOKEN_RE.sub(lambda m: (f"![{m.group(2)}](tg://emoji?id={m.group(1)})" if _state["enabled"]
                                     else m.group(2)), md)
    if not md or not active():
        return md
    keys = sorted(_state["map"], key=len, reverse=True)
    pat = re.compile("|".join(re.escape(k) for k in keys))

    def swap(chunk: str) -> str:
        return pat.sub(lambda m: f"![{_state['map'][m.group(0)][1]}](tg://emoji?id={_state['map'][m.group(0)][0]})", chunk)

    parts = re.split(r"(`[^`\n]*`|!\[[^\]]*\]\([^)]*\)|\]\([^)]*\))", md)
    return "".join(p if i % 2 else swap(p) for i, p in enumerate(parts))


def apply_html(doc: str) -> str:
    """Rich-message HTML: mapped normal emoji become <tg-emoji>. Tags, attribute values and button labels are skipped."""
    if doc and "⟦ce:" in doc:
        doc = TOKEN_RE.sub(lambda m: (f'<tg-emoji emoji-id="{m.group(1)}">{m.group(2)}</tg-emoji>' if _state["enabled"]
                                      else m.group(2)), doc)
    if not doc or not active():
        return doc
    keys = sorted(_state["map"], key=len, reverse=True)
    pat = re.compile("|".join(re.escape(k) for k in keys))

    def swap(chunk: str) -> str:
        return pat.sub(lambda m: f'<tg-emoji emoji-id="{_state["map"][m.group(0)][0]}">{_state["map"][m.group(0)][1]}</tg-emoji>',
                       chunk)

    parts = re.split(r"(<tg-button\b[^>]*>.*?</tg-button>|<tg-emoji\b[^>]*>.*?</tg-emoji>|<[^>]+>)", doc, flags=re.S)
    return "".join(p if i % 2 else swap(p) for i, p in enumerate(parts))


# ----------------------------------------------------------------------------
# Buttons
# ----------------------------------------------------------------------------
def _attach_icon(btn, doc_id: int):
    """Give a Telethon button a premium icon, keeping its colour style."""
    try:
        old = getattr(btn, "style", None)
        flags = {}
        if isinstance(old, str):
            flags = {"bg_" + old: True} if old in ("primary", "success", "danger") else {}
        elif old is not None:
            flags = {f: True for f in ("bg_primary", "bg_danger", "bg_success") if getattr(old, f, None)}
        btn.style = tl.KeyboardButtonStyle(icon=int(doc_id), **flags)
    except Exception:
        log.exception("could not attach premium icon to button")
    return btn


def _lookup_leading(text: str):
    if not text or not active():
        return None
    for key in sorted(_state.get("lookup", {}), key=len, reverse=True):
        if text.startswith(key):
            return key
    return None


def _wrap_button_factory(orig):
    def wrapper(text, *args, **kwargs):
        icon = kwargs.pop("icon_emoji", None)  # (doc_id, alt) for one specific button
        use = active() and icons_supported()
        doc = None
        if icon and _state["enabled"] and icons_supported():      # a button's own premium icon needs no emoji map
            doc, alt = icon
            if alt and text.startswith(alt):
                text = text[len(alt):].lstrip()
        elif use and icon:
            doc, alt = icon
            if alt and text.startswith(alt):
                text = text[len(alt):].lstrip()
        elif use:
            key = _lookup_leading(text)
            if key:
                doc = _state["lookup"][key][0]
                text = text[len(key):].lstrip()
        btn = orig(text, *args, **kwargs)
        return _attach_icon(btn, doc) if doc else btn

    return staticmethod(wrapper)


def icon_kwargs(doc_id, alt) -> dict:
    """kwargs for Button.inline/url once the button patch is installed."""
    return {"icon_emoji": (int(doc_id), alt or "")} if doc_id and _state["hook_buttons"] else {}


def install(client_cls=None) -> dict:
    """Hook outgoing text and button creation. Safe to call twice."""
    if client_cls is None:
        from telethon import TelegramClient as client_cls  # noqa: N813
    orig = getattr(client_cls, "_parse_message_text", None)
    if orig is None:
        log.warning("premium emoji: Telethon has no _parse_message_text; message emoji disabled")
    elif not getattr(orig, "_pe_patched", False):
        def _safe(text, ents):
            try:
                text, ents = apply_tokens(text, ents)
                return apply(text, ents)
            except Exception:
                log.exception("premium emoji apply failed")
                return text, ents

        if inspect.iscoroutinefunction(orig):
            async def patched(self, message, parse_mode):
                text, ents = await orig(self, message, parse_mode)
                return _safe(text, ents)
        else:
            def patched(self, message, parse_mode):
                text, ents = orig(self, message, parse_mode)
                return _safe(text, ents)
        patched._pe_patched = True
        client_cls._parse_message_text = patched
    _state["hook_text"] = orig is not None

    if not getattr(Button.inline, "_pe_patched", False):
        for name in ("inline", "url"):
            raw = Button.__dict__.get(name)
            if raw is None:
                continue
            fn = raw.__func__ if isinstance(raw, staticmethod) else raw
            wrapped = _wrap_button_factory(fn)
            wrapped.__func__._pe_patched = True
            setattr(Button, name, wrapped)
    _state["hook_buttons"] = True
    return {"text": _state["hook_text"], "buttons": _state["hook_buttons"], "icons": icons_supported()}


# ----------------------------------------------------------------------------
# Admin UI  (callbacks start with 'pe:')
# ----------------------------------------------------------------------------
def _b(text, data, style="primary"):
    return Button.inline(text, data.encode(), style=style)


async def _edit(event, text, buttons):
    from telethon.errors import MessageNotModifiedError
    try:
        await event.edit(text, buttons=buttons)
    except MessageNotModifiedError:
        pass


async def _home(event):
    on = _state["enabled"]
    lines = [
        "✨ **Premium Emoji & Theme**", ui_theme.LINE,
        f"{ui_theme.BULLET} **Premium emoji** · {'🟢 ON' if on else '🔴 OFF'}",
        f"{ui_theme.BULLET} **Mapped emoji** · `{len(_state['map'])}`",
        f"{ui_theme.BULLET} **Text hook** · {'✅' if _state['hook_text'] else '❌'}  "
        f"**Button icons** · {'✅' if icons_supported() and _state['hook_buttons'] else '❌ (update Telethon)'}",
        ui_theme.LINE,
        "__Needs Telegram Premium on the account that owns the bot. "
        "Turning ON sends a test message first.__",
    ]
    await _edit(event, "\n".join(lines), [
        [_b("🔴 Turn OFF" if on else "🟢 Turn ON", "pe:toggle", "danger" if on else "success")],
        [_b("➕ Add premium emoji", "pe:add", "success"), _b(f"📋 My emoji ({len(_state['map'])})", "pe:list")],
        [_b("🎨 Theme (layout, lines & bullets)", "pe:theme")],
        [_b("🔙 Back", "mc:home")],
    ])


async def _list(event):
    rows = [[_b(f"{n}  →  {a}   ✖", f"pe:d:{n}", "danger")] for n, (_, a) in list(_state["map"].items())[:40]]
    text = "📋 **Mapped emoji**\nTap one to remove it." if rows else "📋 No emoji mapped yet."
    await _edit(event, text, rows + [[_b("➕ Add", "pe:add", "success")], [_b("🔙 Back", "pe:home")]])


async def _theme(event):
    cur_d = next((k for k, v in ui_theme.DIVIDERS.items() if v == ui_theme.LINE), "custom")
    preview = ui_theme.card("Preview", [("Balance", "`₹250`"), ("Status", "Active")],
                            footer="__This is how cards will look.__", icon="💎")
    drows = [[_b(("✅ " if k == cur_d else "") + k.title(), f"pe:dv:{k}") for k in list(ui_theme.DIVIDERS)[i:i + 3]]
             for i in range(0, len(ui_theme.DIVIDERS), 3)]
    brow = [_b(("✅" if s == ui_theme.BULLET else s), f"pe:bl:{i}") for i, s in enumerate(ui_theme.BULLETS)]
    srow = [_b(("✅ " if k == ui_theme.STYLE else "") + k.title(), f"pe:st:{k}") for k in ui_theme.STYLES]
    rich_row = [_b(f"📊 Rich tables: {'🟢 ON' if rich_ui._state['enabled'] else '🔴 OFF'}", "pe:rich"),
                _b("🧪 Test", "pe:richtest")]
    err = rich_ui._state.get("last_error") or ""
    paused = rich_ui._state.get("paused_until", 0) > __import__("time").time()
    status = ("\n🔴 Rich tables are paused for a few minutes after a hard error." if paused else "") + \
             (f"\n⚠️ Last rich-table problem: `{err[:150]}`" if err else "")
    await _edit(event, f"🎨 **Theme**\n{ui_theme.LINE}\n{preview}\n{ui_theme.LINE}\n"
                       "__Pick a layout. Divider applies to the Lines layout, the bullet to Elegant and Lines.__" + status,
                [rich_row, srow] + drows + [brow[:4], brow[4:]] + [[_b("🔙 Back", "pe:home")]])


async def _save_theme(divider=None, bullet=None, style=None):
    ui_theme.configure(divider=divider, bullet=bullet, style=style)
    cur_d = next((k for k, v in ui_theme.DIVIDERS.items() if v == ui_theme.LINE), "classic")
    await _cols["settings"].update_one({"key": "ui_theme"},
                                       {"$set": {"divider": cur_d, "bullet": ui_theme.BULLET, "style": ui_theme.STYLE, "style_v": 2}}, upsert=True)


async def _send_test(event) -> str | None:
    """Real send with premium on. Returns an error text, or None when Telegram accepted it."""
    if not _state["map"]:
        return "Add at least one premium emoji first."
    normal = next(iter(_state["map"]))
    prev = _state["enabled"]
    _state["enabled"] = True
    try:
        await event.client.send_message(
            event.chat_id,
            f"{normal} **Premium emoji test**\nIf the first emoji here and the icon on the button below "
            "look premium, everything works.",
            buttons=[[Button.inline(f"{normal} Test button", b"pe:home")]])
        return None
    except Exception as e:  # noqa: BLE001
        _state["enabled"] = prev
        return f"{type(e).__name__}: {str(e)[:200]}"


async def handle_callback(event, data: str, user_id: int, user_states: dict) -> None:
    parts = data.split(":", 2)
    act = parts[1] if len(parts) > 1 else "home"
    arg = parts[2] if len(parts) > 2 else None
    user_states.pop(user_id, None)

    if act == "home":
        await _home(event)
        return await event.answer()
    if act == "list":
        await _list(event)
        return await event.answer()
    if act == "theme":
        await _theme(event)
        return await event.answer()
    if act == "richtest":
        await event.answer("Sending test…")
        ok, detail = await rich_ui.test(event.chat_id)
        return await event.respond(("✅ " if ok else "❌ ") + f"**Rich message test**\n`{detail}`")
    if act == "rich":
        await rich_ui.set_enabled(not rich_ui._state["enabled"])
        await _theme(event)
        return await event.answer("Rich tables ON" if rich_ui._state["enabled"] else "Rich tables OFF")
    if act == "st" and arg in ui_theme.STYLES:
        await _save_theme(style=arg)
        await _theme(event)
        return await event.answer("Saved")
    if act == "dv" and arg in ui_theme.DIVIDERS:
        await _save_theme(divider=arg)
        await _theme(event)
        return await event.answer("Saved")
    if act == "bl" and arg and arg.isdigit() and int(arg) < len(ui_theme.BULLETS):
        await _save_theme(bullet=ui_theme.BULLETS[int(arg)])
        await _theme(event)
        return await event.answer("Saved")
    if act == "d" and arg:
        await remove_mapping(arg)
        await _list(event)
        return await event.answer("Removed")
    if act == "add":
        user_states[user_id] = {"action": "pe_add", "step": "normal"}
        await event.respond(
            "✨ **Add premium emoji** · step 1 of 2\n"
            "Send the **normal emoji** you want to replace (for example 🛒).\n"
            "You can send several in one message, e.g. `🛒 💰 ✅`.",
            buttons=[[_b("✖️ Cancel", "pe:home", "danger")]])
        return await event.answer()
    if act == "toggle":
        if _state["enabled"]:
            await _save_enabled(False)
            await _home(event)
            return await event.answer("Premium emoji OFF")
        await event.answer("Sending a test…")
        err = await _send_test(event)
        if err:
            return await event.respond(
                f"❌ Telegram did not accept premium emoji, so it stays OFF.\n`{err}`\n"
                "Check: the bot owner needs Telegram Premium, and Telethon must be up to date "
                "(`pip install -U telethon`).")
        await _save_enabled(True)
        await _home(event)
        return await event.respond("🟢 Premium emoji is ON. If the test message above shows the normal emoji "
                                   "(not premium), the bot owner account has no Telegram Premium.")
    await event.answer("Unknown option.", alert=True)


async def handle_text(event, state: dict, user_states: dict) -> None:
    """Two steps: 1) the admin sends the normal emoji, 2) sends the premium emoji for them.

    A message that already holds premium emoji ('🛒 <premium>') is still understood in step 1."""
    user_id = event.sender_id
    if state.get("action") != "pe_add":
        return
    msg = event.message
    text, ents = msg.raw_text or "", msg.entities or []
    customs = sorted((e for e in ents if isinstance(e, tl.MessageEntityCustomEmoji)), key=lambda e: e.offset)

    async def save(pairs):
        await add_mappings(pairs)
        user_states.pop(user_id, None)
        shown = "\n".join(f"{n} → {a}" for n, _d, a in pairs)
        note = "" if _state["enabled"] else "\n\nPremium emoji is still OFF — turn it ON in the menu."
        await event.respond(f"✅ Saved {len(pairs)} emoji. From now on they are replaced everywhere "
                            f"(messages and button icons):\n{shown}{note}",
                            buttons=[[_b("➕ Add more", "pe:add", "success"), _b("✨ Premium Emoji", "pe:home")]])

    if state.get("step") == "premium":
        normals = state.get("normals", [])
        if not customs:
            return await event.respond("❌ I found no premium emoji in that message. Pick it from your emoji keyboard "
                                       "(this needs Telegram Premium) and send it again.")
        if len(customs) != len(normals):
            return await event.respond(
                f"❌ You chose {len(normals)} normal emoji ({' '.join(normals)}) but sent {len(customs)} premium "
                f"emoji. Send exactly {len(normals)}, in the same order.")
        pairs = [(n, int(c.document_id), _u16_slice(text, c.offset, c.offset + c.length))
                 for n, c in zip(normals, customs)]
        return await save(pairs)

    if customs:  # shortcut: '🛒 <premium>' in one message
        pairs = extract_pairs(text, ents)
        if pairs:
            return await save(pairs)
    normals = list(dict.fromkeys(_EMOJI_RE.findall(text)))
    if not normals:
        return await event.respond("❌ I found no emoji. Send the normal emoji you want to replace, e.g. 🛒")
    if len(normals) > 20:
        return await event.respond("❌ Send at most 20 emoji at a time.")
    state.update(step="premium", normals=normals)
    user_states[user_id] = state
    await event.respond(
        f"✨ Step 2 of 2\nNow send the **premium emoji** for {' '.join(normals)}"
        + (" — in the same order." if len(normals) > 1 else "."),
        buttons=[[_b("✖️ Cancel", "pe:home", "danger")]])
