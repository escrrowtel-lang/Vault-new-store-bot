"""Admin UI: Messages & Buttons editor (callbacks start with 'mc:')."""

from __future__ import annotations

from telethon import Button
from telethon.errors import MessageNotModifiedError

import menu_config as mc

STYLE_NAMES = {"": "default", "primary": "blue", "success": "green", "danger": "red"}


def _b(text, data, style="primary"):
    return Button.inline(text, data.encode(), style=style)


async def _edit(event, text, buttons, parse_mode="md"):
    try:
        await event.edit(text, buttons=buttons, parse_mode=parse_mode)
    except MessageNotModifiedError:
        pass


# ---------------- screens ----------------
async def _home(event):
    await _edit(event, "📝 **Messages & Buttons**\n━━━━━━━━━━━━━━━━━━━━\n"
                       "Change the bot's texts and the main-menu buttons.",
                [[_b("✉️ Message texts", "mc:t")], [_b("🔘 Buttons & layout", "mc:b")],
                 [_b("✨ Premium Emoji & Theme", "pe:home", "success")],
                 [_b("🔙 Admin Menu", "admin")]])


async def _templates(event):
    rows = [[_b(mc.TEMPLATE_TITLES[k], f"mc:te:{k}")] for k in mc.DEFAULT_TEMPLATES]
    await _edit(event, "✉️ **Message texts**\nPick one to view, edit or reset.", rows + [[_b("🔙 Back", "mc:home")]])


async def _template_view(event, key):
    text = await mc.get_template(key)
    body = (f"✉️ {mc.TEMPLATE_TITLES[key]}\n\nCurrent text (raw):\n\n{text}\n\n"
            f"Placeholders: {mc.placeholders(key)}")
    await _edit(event, body[:3900],
                [[_b("✏️ Edit", f"mc:tx:{key}"), _b("👁 Preview", f"mc:tp:{key}", "success")],
                 [_b("♻️ Reset to default", f"mc:tr:{key}", "danger")], [_b("🔙 Back", "mc:t")]],
                parse_mode=None)


def _btn_line(b: dict) -> str:
    hidden = "" if b.get("enabled", True) else " (hidden)"
    return f"r{b['row']} · {(b.get('emoji') or '')} {b['label']}{hidden}".replace("  ", " ")


async def _buttons_list(event):
    rows = [[_b(_btn_line(b), f"mc:be:{b['key']}"), _b("💎" if b.get("icon_doc") else "➕💎", f"mc:bp:{b['key']}", "success")]
            for b in await mc.list_buttons()]
    await _edit(event, "🔘 **Main menu buttons**\nRow numbers set the layout; buttons in a row keep their order.\n"
                "Tap **💎** next to a button to give it a premium icon straight away.",
                rows + [[_b("➕ Add custom button", "mc:ba", "success")], [_b("🔙 Back", "mc:home")]])


async def _button_view(event, key):
    b = await mc.get_button(key)
    if not b:
        return await event.answer("Button not found.", alert=True)
    text = (f"🔘 **{b['label']}**\nKey: `{key}` · {b.get('kind', 'builtin')}\n"
            f"Row {b['row']} · position {b['position']} · {'shown' if b.get('enabled', True) else 'hidden'}\n"
            f"Colour: {STYLE_NAMES.get(b.get('style', ''), 'default')}\n"
            f"Premium icon: {'✅ set' if b.get('icon_doc') else 'none'}")
    rows = [[_b("💎 Set premium icon", f"mc:bp:{key}", "success"), _b("🧹 Clear premium icon", f"mc:bi:{key}")],
            [_b("✏️ Label", f"mc:bf:{key}:label"), _b("😀 Emoji", f"mc:bf:{key}:emoji")],
            [_b("🎨 Colour", f"mc:bf:{key}:style")],
            [_b("◀️ Left", f"mc:bm:{key}:left"), _b("▶️ Right", f"mc:bm:{key}:right")],
            [_b("🔼 Row up", f"mc:bm:{key}:up"), _b("🔽 Row down", f"mc:bm:{key}:down")],
            [_b("🔁 Show / Hide", f"mc:bt:{key}")]]
    if b.get("kind") == "custom":
        text += f"\n\nMessage shown:\n{b.get('target') or ''}"
        rows.insert(2, [_b("✏️ Message", f"mc:bf:{key}:target"), _b("🗑 Delete", f"mc:bd:{key}", "danger")])
    rows.append([_b("🔙 Buttons", "mc:b")])
    await _edit(event, text[:3900], rows)


# ---------------- callbacks ----------------
async def handle_callback(event, data: str, user_id: int, user_states: dict) -> None:
    parts = data.split(":")
    act = parts[1] if len(parts) > 1 else "home"
    arg = parts[2] if len(parts) > 2 else None

    if act in ("home", "t", "b"):
        user_states.pop(user_id, None)
        await {"home": _home, "t": _templates, "b": _buttons_list}[act](event)
        return await event.answer()

    if act == "te" and arg in mc.DEFAULT_TEMPLATES:
        user_states.pop(user_id, None)
        await _template_view(event, arg)
        return await event.answer()

    if act == "tp" and arg in mc.DEFAULT_TEMPLATES:
        text = mc.fill(await mc.get_template(arg), **mc.SAMPLE)
        await event.respond(text)
        return await event.answer()

    if act == "tx" and arg in mc.DEFAULT_TEMPLATES:
        user_states[user_id] = {"action": "mc_text", "key": arg}
        await event.respond(
            f"Send the new text for **{mc.TEMPLATE_TITLES[arg]}**.\n"
            f"Bold, italic, code and links work (format it in Telegram).\n"
            f"Placeholders: {mc.placeholders(arg)}\nI'll show a preview before saving.",
            buttons=[[_b("✖️ Cancel", f"mc:te:{arg}", "danger")]])
        return await event.answer()

    if act == "ts":
        st = user_states.get(user_id) or {}
        if st.get("action") != "mc_confirm":
            return await event.answer("Nothing to save.", alert=True)
        await mc.save_template(st["key"], st["pending"])
        user_states.pop(user_id, None)
        await event.respond("✅ Saved.", buttons=[[_b("✉️ Message texts", "mc:t")]])
        return await event.answer()

    if act == "tr" and arg in mc.DEFAULT_TEMPLATES:
        await mc.reset_template(arg)
        await event.answer("Reset to default", alert=True)
        return await _template_view(event, arg)

    if act == "be" and arg:
        user_states.pop(user_id, None)
        await _button_view(event, arg)
        return await event.answer()

    if act == "bf" and arg and len(parts) > 3:
        field = parts[3]
        if field not in ("label", "emoji", "style", "target"):
            return await event.answer("Unknown field.", alert=True)
        user_states[user_id] = {"action": "mc_field", "bkey": arg, "field": field}
        hint = {"label": "the button label (1–40 characters)",
                "emoji": "one emoji (a **premium emoji** gives the button a premium icon), or `-` for none",
                "style": "a colour: `primary` (blue), `success` (green), `danger` (red), or `-` for default",
                "target": "the message shown when the button is tapped (max 3000 characters)"}[field]
        await event.respond(f"Send {hint}:", buttons=[[_b("✖️ Cancel", f"mc:be:{arg}", "danger")]])
        return await event.answer()

    if act == "bp" and arg:
        if not await mc.get_button(arg):
            return await event.answer("Button not found.", alert=True)
        user_states[user_id] = {"action": "mc_field", "bkey": arg, "field": "premium"}
        await event.respond("💎 Send **one premium emoji** now. It becomes this button's icon (shown on the button "
                            "itself, in front of the label).",
                            buttons=[[_b("✖️ Cancel", f"mc:be:{arg}", "danger")]])
        return await event.answer()

    if act == "bm" and arg and len(parts) > 3 and parts[3] in ("left", "right", "up", "down"):
        if not await mc.move(arg, parts[3]):
            return await event.answer("Button not found.", alert=True)
        await _button_view(event, arg)
        return await event.answer("Moved")

    if act == "bi" and arg:
        await mc.set_field(arg, "icon_doc", None)
        await _button_view(event, arg)
        return await event.answer("Premium icon cleared")

    if act == "bt" and arg:
        if not await mc.toggle(arg):
            return await event.answer("Button not found.", alert=True)
        await _button_view(event, arg)
        return await event.answer("Updated")

    if act == "bd" and arg:
        if not await mc.delete_custom(arg):
            return await event.answer("Only custom buttons can be deleted.", alert=True)
        await _buttons_list(event)
        return await event.answer("Deleted")

    if act == "ba":
        user_states[user_id] = {"action": "mc_new_label"}
        await event.respond("Send the label for the new button (1–40 characters):",
                            buttons=[[_b("✖️ Cancel", "mc:b", "danger")]])
        return await event.answer()

    await event.answer("Unknown option.", alert=True)


# ---------------- text input ----------------
async def handle_text(event, state: dict, user_states: dict) -> None:
    user_id = event.sender_id
    action = state.get("action")
    msg = event.message
    import premium_emoji
    md_text = premium_emoji.msg_markdown(msg)   # markdown that keeps the admin's formatting AND premium emoji
    plain = (msg.raw_text or "").strip()

    if action == "mc_text":
        key = state["key"]
        err = mc.check_template(key, md_text)
        if err:
            return await event.respond(f"❌ {err}")
        preview = mc.fill(md_text, **mc.SAMPLE)
        try:
            await event.respond(preview)
        except Exception as e:
            return await event.respond(f"❌ Telegram rejected the formatting: {e}")
        user_states[user_id] = {"action": "mc_confirm", "key": key, "pending": md_text}
        return await event.respond("Save this text?", buttons=[[_b("💾 Save", "mc:ts", "success")],
                                                              [_b("✖️ Discard", f"mc:te:{key}", "danger")]])

    if action == "mc_field":
        key, field = state["bkey"], state["field"]
        value = plain
        if field == "label" and not 1 <= len(plain) <= 40:
            return await event.respond("❌ Label must be 1–40 characters.")
        if field == "premium":
            import premium_emoji
            pairs = premium_emoji.extract_pairs(msg.raw_text or "", msg.entities or [])
            if not pairs:
                return await event.respond("❌ That is not a premium emoji. Send a **premium** (animated / custom) emoji.",
                                           buttons=[[_b("✖️ Cancel", f"mc:be:{key}", "danger")]])
            _, doc_id, alt = pairs[0]
            await mc.set_field(key, "icon_doc", doc_id)
            await mc.set_field(key, "emoji", alt)
            user_states.pop(user_id, None)
            return await event.respond("✅ Premium icon set on this button.", buttons=[[_b("🔙 Button", f"mc:be:{key}")]])
        if field == "emoji":
            import premium_emoji
            pairs = premium_emoji.extract_pairs(msg.raw_text or "", msg.entities or [])
            if pairs:
                _, doc_id, alt = pairs[0]
                await mc.set_field(key, "icon_doc", doc_id)
                value = alt
            else:
                value = "" if plain == "-" else plain
                if len(value) > 8:
                    return await event.respond("❌ Send a single emoji, or `-`.")
                await mc.set_field(key, "icon_doc", None)
        if field == "style":
            value = "" if plain == "-" else plain.lower()
            if value not in mc.STYLES:
                return await event.respond("❌ Send primary, success, danger, or `-`.")
        if field == "target":
            value = md_text
            if not value or len(premium_emoji.strip_tokens(value)) > 3000:
                return await event.respond("❌ Message must be 1–3000 characters.")
        if not await mc.set_field(key, field, value):
            user_states.pop(user_id, None)
            return await event.respond("Button not found.")
        user_states.pop(user_id, None)
        return await event.respond("✅ Saved.", buttons=[[_b("🔙 Button", f"mc:be:{key}")]])

    if action == "mc_new_label":
        if not 1 <= len(plain) <= 40:
            return await event.respond("❌ Label must be 1–40 characters.")
        user_states[user_id] = {"action": "mc_new_target", "label": plain}
        return await event.respond("Now send the message shown when it is tapped (max 3000 characters).")

    if action == "mc_new_target":
        if not md_text or len(premium_emoji.strip_tokens(md_text)) > 3000:
            return await event.respond("❌ Message must be 1–3000 characters.")
        try:
            await event.respond(md_text)  # preview: catches broken formatting before saving
        except Exception as e:
            return await event.respond(f"❌ Telegram rejected the formatting: {e}")
        label = state["label"]
        key = await mc.add_custom(label, md_text)
        user_states.pop(user_id, None)
        return await event.respond(f"✅ Button **{label}** added on its own row. Arrange it in the buttons list.",
                                   buttons=[[_b("🔘 Buttons", "mc:b")]])
