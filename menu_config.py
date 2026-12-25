"""Admin-editable main-menu buttons and message texts (stored in MongoDB).

Collections
-----------
button_configs    {key, label, emoji, row, position, enabled, kind, target, style}
message_templates {key, text}

Built-in buttons keep their behaviour; the admin can rename them, change the
emoji / colour, move them (left, right, row up, row down) or hide them.  Custom
buttons show a message when tapped.  Message texts use {placeholders}.
"""

from __future__ import annotations

import secrets
import re
import string
from collections.abc import Mapping

from telethon import Button

import premium_emoji
import ui_theme

# key, emoji, label, row, position, style
BUILTIN_BUTTONS = [
    ("buy", "🛒", "Buy Account", 0, 0, "success"),
    ("balance", "💰", "My Balance", 0, 1, "primary"),
    ("deposit", "💳", "Deposit", 1, 0, "primary"),
    ("orders", "📜", "Order History", 1, 1, "primary"),
    ("referral", "👥", "Referral Program", 2, 0, "primary"),
    ("admin", "⚙️", "Admin Panel", 2, 1, "primary"),
    ("support", "📞", "Support", 3, 0, "primary"),
    ("buy_wa", "📱", "Buy WhatsApp Account", 4, 0, "success"),
]
CALLBACKS = {"buy": b"buy", "balance": b"balance", "deposit": b"deposit", "orders": b"orders",
             "referral": b"referral_info", "admin": b"admin", "buy_wa": b"wa_buy"}
STYLES = ("", "primary", "success", "danger")

# template key -> allowed placeholders
TEMPLATE_FIELDS = {
    "welcome": {"display_name"},
    "main_menu": {"display_name"},
    "join_required": set(),
    "buy_countries": {"stock_list", "total"},
    "balance": {"balance"},
    "deposit_prompt": {"min_deposit"},
    "instant_upi_pay": {"amount", "upi_id", "minutes"},
    "binance_pay": {"amount", "usdt", "rate", "coin", "methods", "minutes"},
}
SAMPLE = {"display_name": "OTP Shop Bot", "balance": "250", "min_deposit": "10",
          "amount": "100", "upi_id": "name@bank", "minutes": "10", "stock_list": "🇮🇳 **India** · `12` in stock", "total": "12",
          "usdt": "1.09", "rate": "92", "coin": "USDT", "methods": "Binance Pay ID · `123456`"}

_DEFAULT_BUILDERS = {
    "welcome": lambda: ui_theme.welcome("{display_name}"),
    "main_menu": lambda: ui_theme.main_menu("{display_name}"),
    "join_required": ui_theme.join_required,
    "buy_countries": lambda: ui_theme.buy_countries("{stock_list}", "{total}"),
    "balance": lambda: ui_theme.balance("{balance}"),
    "deposit_prompt": lambda: ui_theme.deposit_prompt("{min_deposit}"),
    "instant_upi_pay": lambda: ui_theme.instant_upi_pay("{amount}", "{upi_id}", "{minutes}"),
    "binance_pay": lambda: ui_theme.binance_pay("{amount}", "{usdt}", "{rate}", "{coin}", "{methods}", "{minutes}"),
}


class _Defaults(Mapping):
    """Default texts, built on demand so theme changes (divider/bullet) show up."""

    def __getitem__(self, key):
        return _DEFAULT_BUILDERS[key]()

    def __iter__(self):
        return iter(_DEFAULT_BUILDERS)

    def __len__(self):
        return len(_DEFAULT_BUILDERS)


DEFAULT_TEMPLATES = _Defaults()
TEMPLATE_TITLES = {
    "welcome": "Welcome screen", "main_menu": "Main menu title", "join_required": "Join channels prompt",
    "buy_countries": "Buy: choose country", "balance": "My balance", "deposit_prompt": "Deposit: ask amount",
    "instant_upi_pay": "Instant UPI instructions", "binance_pay": "Binance deposit instructions",
}

_cols: dict = {}


def init(db) -> None:
    _cols["buttons"] = db["button_configs"]
    _cols["templates"] = db["message_templates"]


# ----------------------------------------------------------------------------
# Message texts
# ----------------------------------------------------------------------------
class _Safe(dict):
    def __missing__(self, key):
        return "{" + key + "}"


_PH = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _norm(text: str) -> str:
    """{DISPLAY_NAME} works like {display_name}."""
    return _PH.sub(lambda m: "{" + m.group(1).lower() + "}", text)


def fill(text: str, **values) -> str:
    text = _norm(text)
    try:
        return string.Formatter().vformat(text, (), _Safe(values))
    except (ValueError, IndexError, KeyError, AttributeError):
        return text


def check_template(key: str, text: str) -> str | None:
    """Error message, or None when the template is valid for this key."""
    if not text.strip():
        return "The message can't be empty."
    if len(premium_emoji.strip_tokens(text)) > 3500:
        return "Too long (max 3500 characters)."
    text = _norm(text)
    try:
        fields = [f for _, f, _, _ in string.Formatter().parse(text) if f is not None]
    except ValueError as e:
        return f"Broken placeholder syntax: {e}"
    if "" in fields or any(f.isdigit() for f in fields):
        return "Empty placeholders like {} are not allowed."
    allowed = TEMPLATE_FIELDS.get(key, set())
    unknown = {f.split(".")[0].split("[")[0] for f in fields} - allowed
    if unknown:
        shown = ", ".join("{" + a + "}" for a in sorted(allowed)) or "none"
        return ("Unknown placeholders: " + ", ".join("{" + u + "}" for u in sorted(unknown))
                + f". Allowed here: {shown}")
    return None


def placeholders(key: str) -> str:
    return ", ".join("{" + a + "}" for a in sorted(TEMPLATE_FIELDS.get(key, set()))) or "none"


async def get_template(key: str) -> str:
    row = await _cols["templates"].find_one({"key": key})
    return row["text"] if row and row.get("text") else DEFAULT_TEMPLATES[key]


async def is_customized(key: str) -> bool:
    """True when the admin saved their own text for this screen (then it must be shown as written)."""
    row = await _cols["templates"].find_one({"key": key})
    return bool(row and row.get("text"))


async def render(key: str, **values) -> str:
    return fill(await get_template(key), **values)


async def save_template(key: str, text: str) -> None:
    await _cols["templates"].update_one({"key": key}, {"$set": {"text": text}}, upsert=True)


async def reset_template(key: str) -> None:
    await _cols["templates"].delete_one({"key": key})


# ----------------------------------------------------------------------------
# Buttons
# ----------------------------------------------------------------------------
async def ensure_defaults() -> None:
    """Create missing built-in buttons (existing edits are never overwritten)."""
    col = _cols["buttons"]
    await col.create_index("key", unique=True)
    for key, emoji, label, row, pos, style in BUILTIN_BUTTONS:
        if await col.find_one({"key": key}) is None:
            await col.insert_one({"key": key, "label": label, "emoji": emoji, "row": row, "position": pos,
                                  "enabled": True, "kind": "builtin", "target": None, "style": style})


async def list_buttons() -> list[dict]:
    cur = _cols["buttons"].find({}).sort([("row", 1), ("position", 1), ("_id", 1)])
    return await cur.to_list(length=None)


async def get_button(key: str) -> dict | None:
    return await _cols["buttons"].find_one({"key": key})


def _label(b: dict) -> str:
    return f"{b.get('emoji') or ''} {b.get('label') or ''}".strip()


def _kwargs(b: dict) -> dict:
    kw = {"style": b["style"]} if b.get("style") in ("primary", "success", "danger") else {}
    kw.update(premium_emoji.icon_kwargs(b.get("icon_doc"), b.get("emoji")))
    return kw


async def build_main_buttons(*, is_admin: bool, referral_on: bool, support_link: str | None) -> list:
    """Telethon button rows for the main menu, following the admin's layout."""
    rows: dict[int, list] = {}
    for b in await list_buttons():
        if not b.get("enabled", True):
            continue
        key = b["key"]
        if key == "admin" and not is_admin:
            continue
        if key == "referral" and not referral_on:
            continue
        if key == "support":
            if not support_link:
                if not is_admin:
                    continue                      # nothing to open for users; admins get a hint button
                btn = Button.inline(_label(b), b"support_unset", **_kwargs(b))
            else:
                btn = Button.url(_label(b), support_link, **_kwargs(b))
        elif b.get("kind") == "custom":
            btn = Button.inline(_label(b), f"cbtn_{key}".encode(), **_kwargs(b))
        elif key in CALLBACKS:
            btn = Button.inline(_label(b), CALLBACKS[key], **_kwargs(b))
        else:
            continue
        rows.setdefault(b.get("row", 0), []).append(btn)
    return [rows[r] for r in sorted(rows)]


async def custom_text(key: str) -> str | None:
    b = await get_button(key)
    if not b or b.get("kind") != "custom" or not b.get("enabled", True):
        return None
    return b.get("target") or ""


async def set_field(key: str, field: str, value) -> bool:
    if field not in ("label", "emoji", "style", "target", "icon_doc"):
        return False
    res = await _cols["buttons"].update_one({"key": key}, {"$set": {field: value}})
    return res.matched_count == 1


async def toggle(key: str) -> bool:
    b = await get_button(key)
    if not b:
        return False
    await _cols["buttons"].update_one({"key": key}, {"$set": {"enabled": not b.get("enabled", True)}})
    return True


async def move(key: str, direction: str) -> bool:
    """left/right = order inside the row; up/down = move to the previous/next row (placed last)."""
    col = _cols["buttons"]
    b = await get_button(key)
    if not b:
        return False
    if direction in ("left", "right"):
        same = await col.find({"row": b["row"]}).sort([("position", 1), ("_id", 1)]).to_list(length=None)
        idx = next(i for i, x in enumerate(same) if x["key"] == key)
        j = idx - 1 if direction == "left" else idx + 1
        if 0 <= j < len(same):
            same[idx], same[j] = same[j], same[idx]
            for i, x in enumerate(same):
                await col.update_one({"key": x["key"]}, {"$set": {"position": i}})
    else:
        new_row = max(0, b["row"] + (-1 if direction == "up" else 1))
        if new_row != b["row"]:
            last = await col.find({"row": new_row}).sort("position", -1).to_list(length=1)
            await col.update_one({"key": key}, {"$set": {"row": new_row,
                                                         "position": (last[0]["position"] + 1) if last else 0}})
    return True


async def add_custom(label: str, target: str) -> str:
    col = _cols["buttons"]
    top = await col.find({}).sort("row", -1).to_list(length=1)
    key = f"custom_{secrets.token_hex(3)}"
    await col.insert_one({"key": key, "label": label, "emoji": "", "row": (top[0]["row"] + 1) if top else 0,
                          "position": 0, "enabled": True, "kind": "custom", "target": target, "style": ""})
    return key


async def delete_custom(key: str) -> bool:
    res = await _cols["buttons"].delete_one({"key": key, "kind": "custom"})
    return res.deleted_count == 1
