"""Binance deposits (USDT) with automatic verification through the Binance API.

Two ways to pay, both verified by the bot itself (no admin click):

  * **Binance Pay** - the user sends USDT to the shop's Binance Pay ID and
    gives the *Order ID* shown in the Binance app.  Checked against
    ``GET /sapi/v1/pay/transactions``.
  * **On-chain**   - the user sends USDT to the shop's deposit address and gives
    the *TXID*.  Checked against ``GET /sapi/v1/capital/deposit/hisrec``.

Safety rules
------------
* Use a **read-only** API key (only "Enable Reading") and restrict it to the
  VPS IP.  The bot can never move funds with it.
* The Order ID / TXID is looked up in the shop's OWN Binance history, so a
  fake id never verifies.
* One payment can credit ONE deposit only (unique ref, atomic claim).
* The payment must be made after the deposit was requested, in the right coin,
  to the right address / network, and be at least the requested USDT amount.
* The rupee amount is converted at the rate (INR per USDT) fixed when the
  deposit is created, so a rate change cannot be abused.

.env keys: BINANCE_API_KEY, BINANCE_API_SECRET, and at least one of
BINANCE_PAY_ID / BINANCE_DEPOSIT_ADDRESS (+ BINANCE_NETWORK, e.g. TRX or BSC).
Optional: BINANCE_COIN (USDT), BINANCE_USDT_INR (default rate), BINANCE_BASE_URL.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from urllib.parse import urlencode

from bson import ObjectId
from pymongo.errors import DuplicateKeyError
from telethon import Button

log = logging.getLogger(__name__)

PROVIDER = "binance"
PENDING = "binance_pending"
WINDOW_MINUTES = 20
IST = timezone(timedelta(hours=5, minutes=30))
PAY_TYPES = {"C2C", "PAY", "C2C_HOLDING"}
TOLERANCE = Decimal("0.01")      # USDT
SKEW = timedelta(minutes=1)


# ----------------------------------------------------------------------------
# Config
# ----------------------------------------------------------------------------
def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip() or default


def _key() -> str:
    return _env("BINANCE_API_KEY")


def _secret() -> str:
    return _env("BINANCE_API_SECRET")


def pay_id() -> str:
    return _env("BINANCE_PAY_ID")


def address() -> str:
    return _env("BINANCE_DEPOSIT_ADDRESS")


def network() -> str:
    return _env("BINANCE_NETWORK").upper()


def coin() -> str:
    return _env("BINANCE_COIN", "USDT").upper()


def _base() -> str:
    return _env("BINANCE_BASE_URL", "https://api.binance.com").rstrip("/")


def configured() -> bool:
    return bool(_key() and _secret() and (pay_id() or address()))


def missing_env() -> list[str]:
    """Names of the .env keys still missing (a Pay ID or a deposit address is enough, not both)."""
    out = [n for n, v in (("BINANCE_API_KEY", _key()), ("BINANCE_API_SECRET", _secret())) if not v]
    if not (pay_id() or address()):
        out.append("BINANCE_PAY_ID (or BINANCE_DEPOSIT_ADDRESS)")
    return out


def seen_env() -> list[str]:
    """Names (never values) of every BINANCE_* variable the bot actually sees - helps to spot typos."""
    return sorted(k for k in os.environ if k.upper().startswith("BINANCE"))


# ----------------------------------------------------------------------------
# Pure helpers (no I/O)
# ----------------------------------------------------------------------------
def usdt_for(inr, rate) -> Decimal:
    """Rupees -> USDT, rounded UP to 2 decimals (never under-charges)."""
    r = Decimal(str(rate))
    if r <= 0:
        raise ValueError("rate must be positive")
    return (Decimal(str(inr)) / r).quantize(Decimal("0.01"), rounding=ROUND_CEILING)


def norm_id(raw: str, chain: bool = False) -> str | None:
    """Clean an Order ID / TXID typed by the user. None when it cannot be one."""
    val = (raw or "").strip().strip("`").strip()
    if chain and val.lower().startswith("0x"):
        pat = r"0x[0-9A-Fa-f]{64}"
    elif chain:
        pat = r"[A-Za-z0-9]{20,100}"
    else:
        pat = r"[A-Za-z0-9_\-]{8,64}"
    return val if re.fullmatch(pat, val) else None


def sign(query: str, secret: str) -> str:
    return hmac.new(secret.encode(), query.encode(), hashlib.sha256).hexdigest()


def to_ms(dt: datetime) -> int:
    """Naive IST datetime (the bot's clock) -> epoch milliseconds."""
    return int(dt.replace(tzinfo=IST).timestamp() * 1000)


def from_ms(ms) -> datetime:
    return datetime.fromtimestamp(int(ms) / 1000, tz=IST).replace(tzinfo=None)


def _dec(v) -> Decimal | None:
    try:
        return Decimal(str(v))
    except (InvalidOperation, ValueError):
        return None


def match_pay(items: list, order_id: str, dep: dict, want_coin: str) -> tuple[str, dict | None]:
    """Find an incoming Binance Pay transfer. Returns (status, payment) where status is
    ok | missing | wrong_coin | too_early | too_low | not_incoming."""
    for it in items or []:
        if str(it.get("transactionId")) != order_id:
            continue
        amt = _dec(it.get("amount"))
        if amt is None or amt <= 0 or it.get("orderType") not in PAY_TYPES:
            return "not_incoming", None
        if str(it.get("currency", "")).upper() != want_coin:
            return "wrong_coin", None
        when = from_ms(it.get("transactionTime", 0))
        if when < dep["created_at"] - SKEW:
            return "too_early", None
        if amt + TOLERANCE < Decimal(str(dep["usdt"])):
            return "too_low", {"amount": amt}
        return "ok", {"ref": order_id, "amount": amt, "kind": "pay", "at": when}
    return "missing", None


def match_chain(items: list, txid: str, dep: dict, want_coin: str, want_addr: str, want_net: str) -> tuple[str, dict | None]:
    """Find an on-chain deposit. status: ok | missing | pending | wrong_coin | wrong_address |
    wrong_network | too_early | too_low."""
    for it in items or []:
        if str(it.get("txId", "")).lower() != txid.lower():
            continue
        if str(it.get("coin", "")).upper() != want_coin:
            return "wrong_coin", None
        if want_addr and str(it.get("address", "")).lower() != want_addr.lower():
            return "wrong_address", None
        if want_net and str(it.get("network", "")).upper() != want_net:
            return "wrong_network", None
        if int(it.get("status", 0)) != 1:
            return "pending", None
        when = from_ms(it.get("insertTime", 0))
        if when < dep["created_at"] - SKEW:
            return "too_early", None
        amt = _dec(it.get("amount"))
        if amt is None or amt + TOLERANCE < Decimal(str(dep["usdt"])):
            return "too_low", {"amount": amt}
        return "ok", {"ref": str(it["txId"]).lower(), "amount": amt, "kind": "chain", "at": when}
    return "missing", None


REASONS = {
    "missing": "🕓 Payment not found yet. Binance can take a minute or two - wait a little and send the same ID again.",
    "pending": "⏳ Your transfer is on the way but not confirmed on the network yet. Send the same TXID again in a few minutes.",
    "wrong_coin": "❌ This payment is not in {coin}.",
    "wrong_address": "❌ This transfer did not go to the shop's deposit address.",
    "wrong_network": "❌ This transfer used a different network than the one shown.",
    "too_early": "❌ This payment was made before this deposit was requested. Please contact support.",
    "too_low": "❌ The paid amount is less than the {usdt} {coin} requested. Contact support with your ID.",
    "not_incoming": "❌ This ID is not an incoming payment to the shop.",
}


# ----------------------------------------------------------------------------
# Binance API (signed GET)
# ----------------------------------------------------------------------------
class BinanceError(Exception):
    pass


def _hint(code, msg: str) -> str:
    if code in (-2015, -2014):
        return "API key rejected: wrong key, 'Enable Reading' is off, or this server's IP is not in the key's IP list."
    if code == -1021:
        return "Server clock is out of sync - run `sudo timedatectl set-ntp true`."
    if code == -1022:
        return "Wrong API secret."
    return msg


async def _api_get(path: str, params: dict) -> object:
    import aiohttp

    q = dict(params)
    q["timestamp"] = int(time.time() * 1000)
    q["recvWindow"] = 10000
    qs = urlencode(q)
    url = f"{_base()}{path}?{qs}&signature={sign(qs, _secret())}"
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
            async with s.get(url, headers={"X-MBX-APIKEY": _key()}) as r:
                data = await r.json(content_type=None)
    except Exception as exc:  # network problem; never include the URL (it carries the signature)
        raise BinanceError(f"Cannot reach Binance ({type(exc).__name__}).") from None
    if isinstance(data, dict) and data.get("code") not in (None, "000000", 0, 200):
        raise BinanceError(_hint(data.get("code"), str(data.get("msg") or data.get("message"))[:200]))
    return data


async def fetch_pay(start: datetime, end: datetime) -> list:
    data = await _api_get("/sapi/v1/pay/transactions",
                          {"startTime": to_ms(start), "endTime": to_ms(end), "limit": 100})
    return (data or {}).get("data") or []


async def fetch_chain(start: datetime, end: datetime) -> list:
    data = await _api_get("/sapi/v1/capital/deposit/hisrec",
                          {"coin": coin(), "startTime": to_ms(start), "endTime": to_ms(end), "limit": 1000})
    return data if isinstance(data, list) else []


async def test_connection() -> str:
    if not configured():
        seen = ", ".join(seen_env()) or "none"
        return (f"❌ Missing in .env: {', '.join(missing_env())}\n"
                f"Variables the bot can see: {seen}\n"
                "Fix the names in /opt/vault-bot/.env, then run: sudo systemctl restart vault-bot")
    try:
        now = datetime.now(IST).replace(tzinfo=None)
        out = []
        if pay_id():
            n = len(await fetch_pay(now - timedelta(days=1), now))
            out.append(f"Pay history OK ({n} items in 24h)")
        if address():
            n = len(await fetch_chain(now - timedelta(days=1), now))
            out.append(f"Deposit history OK ({n} items in 24h)")
        return "✅ " + " · ".join(out)
    except BinanceError as exc:
        return f"❌ {exc}"


# ----------------------------------------------------------------------------
# State / injected dependencies
# ----------------------------------------------------------------------------
_c: dict = {}


def init(*, payments_col, deposits_col, settings_col, now, credit, notify_admins, render, min_deposit,
         upi_on, start_upi=None, log_chat=None, admin_ids=None):
    """credit(dep, label) -> bot.finalize_deposit_credit; render(key, **kw) -> awaitable str;
    upi_on() -> awaitable bool; start_upi(event, user_id, amount) -> awaitable."""
    _c.update(payments=payments_col, deposits=deposits_col, settings=settings_col, now=now, credit=credit,
              notify=notify_admins, render=render, min_deposit=min_deposit, upi_on=upi_on, start_upi=start_upi,
              log_chat=log_chat or (lambda: None), admin_ids=admin_ids)


async def ensure_indexes() -> None:
    await _c["payments"].create_index("ref", unique=True)


async def _setting(key: str):
    row = await _c["settings"].find_one({"key": key})
    return row.get("value") if row else None


async def _set(key: str, value) -> None:
    await _c["settings"].update_one({"key": key}, {"$set": {"value": value, "updated_at": _c["now"]()}}, upsert=True)


async def is_enabled() -> bool:
    return str(await _setting("binance_enabled")) == "1"


async def set_enabled(on: bool) -> None:
    await _set("binance_enabled", "1" if on else "0")


async def get_rate() -> Decimal | None:
    for raw in (await _setting("binance_rate"), os.getenv("BINANCE_USDT_INR")):
        d = _dec(raw) if raw not in (None, "") else None
        if d and d > 0:
            return d
    return None


async def set_rate(value: str) -> str | None:
    """Returns an error text, or None when saved."""
    d = _dec((value or "").strip())
    if d is None or d < 1 or d > 1000:
        return "❌ Send the price of 1 USDT in rupees, e.g. `92.5`."
    await _set("binance_rate", str(d.normalize()))
    return None


async def is_on() -> bool:
    return configured() and await is_enabled() and await get_rate() is not None


# ----------------------------------------------------------------------------
# Deposits
# ----------------------------------------------------------------------------
async def start_deposit(user_id: int, amount: float) -> dict:
    rate = await get_rate()
    now = _c["now"]()
    await _c["deposits"].update_many(
        {"user_id": user_id, "provider": PROVIDER, "status": PENDING}, {"$set": {"status": "expired"}})
    usdt = usdt_for(amount, rate)
    doc = {"user_id": user_id, "amount": round(float(amount), 2), "provider": PROVIDER, "status": PENDING,
           "provider_ref": None, "rate": str(rate), "usdt": str(usdt), "created_at": now,
           "expires_at": now + timedelta(minutes=WINDOW_MINUTES)}
    res = await _c["deposits"].insert_one(doc)
    doc["_id"] = res.inserted_id
    return doc


async def _credit(dep_id, ref: str) -> str:
    claim = await _c["payments"].update_one({"ref": ref, "used_deposit_id": None}, {"$set": {"used_deposit_id": str(dep_id)}})
    if claim.modified_count != 1:
        return "payment_already_used"
    dep = await _c["deposits"].find_one_and_update(
        {"_id": dep_id, "status": PENDING},
        {"$set": {"status": "approved", "approved_at": _c["now"](), "approved_via": PROVIDER, "txn_id": ref}})
    if dep is None:
        await _c["payments"].update_one({"ref": ref, "used_deposit_id": str(dep_id)}, {"$set": {"used_deposit_id": None}})
        return "deposit_not_waiting"
    dep = dict(dep)
    dep.update({"status": "approved", "txn_id": ref})
    await _c["credit"](dep, "Binance (auto)")
    return "credited"


async def submit(user_id: int, dep_id: str, raw: str, kind: str) -> str:
    """The user sent an Order ID (kind='pay') or TXID (kind='chain'). Returns the reply text."""
    raw = (raw or "").strip().strip("`").strip()
    if kind == "auto":   # a 64-character hash is an on-chain TXID, anything else is a Binance Pay Order ID
        kind = "chain" if address() and re.fullmatch(r"(0x)?[0-9A-Fa-f]{64}", raw) else "pay"
    chain = kind == "chain"
    val = norm_id(raw, chain=chain)
    if not val:
        return "❌ That does not look like an Order ID. Copy it exactly from the payment details in Binance."
    try:
        oid = ObjectId(dep_id)
    except Exception:
        return "❌ Deposit not found or already processed."
    now = _c["now"]()
    dep = await _c["deposits"].find_one({"_id": oid, "user_id": user_id, "provider": PROVIDER})
    if dep is None or dep.get("status") != PENDING:
        return "❌ Deposit not found or already processed."
    if dep["expires_at"] < now:
        await _c["deposits"].update_one({"_id": oid, "status": PENDING}, {"$set": {"status": "expired"}})
        return f"⌛ Time is over ({WINDOW_MINUTES} minutes). This deposit has expired - please start a new one."
    ref_key = f"bn:{val.lower() if chain else val}"
    try:
        await _c["deposits"].update_one({"_id": oid, "status": PENDING}, {"$set": {"provider_ref": ref_key}})
    except DuplicateKeyError:
        return "❌ This ID was already used for another deposit."

    start = dep["created_at"] - timedelta(minutes=5)
    try:
        items = await (fetch_chain if chain else fetch_pay)(start, now + timedelta(minutes=5))
    except BinanceError as exc:
        log.warning("Binance lookup failed: %s", exc)
        await _c["notify"](f"⚠️ Binance lookup failed: {exc}")
        return "⚠️ Could not reach Binance right now. Please try again in a minute."
    if chain:
        status, pay = match_chain(items, val, dep, coin(), address(), network())
    else:
        status, pay = match_pay(items, val, dep, coin())
    if status != "ok":
        # let the same user retry with the same id (or another one)
        await _c["deposits"].update_one({"_id": oid, "status": PENDING}, {"$set": {"provider_ref": None}})
        return REASONS[status].format(coin=coin(), usdt=dep["usdt"])
    try:
        await _c["payments"].insert_one({"ref": pay["ref"], "kind": pay["kind"], "amount": str(pay["amount"]),
                                         "paid_at": pay["at"], "created_at": now, "used_deposit_id": None})
    except DuplicateKeyError:
        pass
    outcome = await _credit(oid, pay["ref"])
    if outcome != "credited":
        return f"❌ Not credited ({outcome.replace('_', ' ')})."
    extra = pay["amount"] - Decimal(str(dep["usdt"]))
    if extra > Decimal("0.5"):
        await _c["notify"](f"ℹ️ User `{user_id}` paid {pay['amount']} {coin()} for a {dep['usdt']} {coin()} deposit "
                           f"(ref `{pay['ref']}`). Credited ₹{dep['amount']} only - check if a refund is due.")
    return "✅ Payment verified and credited."


# ----------------------------------------------------------------------------
# Telegram UI
# ----------------------------------------------------------------------------
def _methods_text() -> str:
    lines = []
    if pay_id():
        lines.append(f"⚡ **Binance Pay ID** · `{pay_id()}`")
    if address():
        net = network()
        lines.append(f"⛓️ **{net or 'Network'} address** · `{address()}`")
    from ui_theme import STYLE
    return ("\n│ " if STYLE == "tree" else "\n").join(lines)


async def _show_instructions(event, user_id: int, user_states: dict, amount: float) -> None:
    dep = await start_deposit(user_id, amount)
    text = await _c["render"]("binance_pay", amount=f"{round(float(amount), 2):g}", usdt=dep["usdt"],
                              rate=dep["rate"], coin=coin(), methods=_methods_text(), minutes=str(WINDOW_MINUTES))
    user_states[user_id] = {"action": "bnb_txn", "dep_id": str(dep["_id"]), "kind": "auto"}
    import rich_ui
    import ui_theme
    buttons = [r for r in (rich_ui.copy_row(("📋 Amount", dep["usdt"]), ("📋 Pay ID", pay_id())),
                           rich_ui.copy_row(("📋 Address", address()))) if r]
    buttons.append([Button.inline("📸 Manual - send screenshot", f"bnb_manual_{dep['_id']}".encode(), style="primary")])
    buttons.append([Button.inline("❌ Cancel", b"goto_main_new", style="danger")])
    md = ui_theme.rich_binance(f"{round(float(amount), 2):g}", dep["usdt"], dep["rate"], coin(), pay_id(),
                               address(), network(), WINDOW_MINUTES)
    html = ui_theme.html_binance(f"{round(float(amount), 2):g}", dep["usdt"], dep["rate"], coin(), pay_id(),
                                 address(), network(), WINDOW_MINUTES)
    await rich_ui.respond(event, text, buttons, md, html, html_rows=[buttons[-2], buttons[-1]])


async def start_flow(event, user_id: int, user_states: dict, amount: float) -> None:
    """The user chose Binance and typed the amount: show the Pay ID / address and wait for the Order ID."""
    if not await is_on():
        return await event.respond("⚠️ Binance deposits are switched off right now.")
    await _show_instructions(event, user_id, user_states, amount)


async def choose_method(event, user_id: int, user_states: dict, render_prompt) -> None:
    """First screen of Add Credit: UPI or Binance (a single available method skips this screen)."""
    upi, bn = await _c["upi_on"](), await is_on()
    if upi and bn:
        user_states[user_id] = {"action": "deposit", "step": "method"}
        return await event.edit(
            "💳 **Add Credit**\n\nChoose how you want to pay:",
            buttons=[[Button.inline("⚡ UPI (QR)", b"bnb_m_upi", style="primary"),
                      Button.inline("🪙 Binance", b"bnb_m_bnb", style="success")],
                     [Button.inline("🔙 Back", b"main", style="primary")]])
    if not upi and not bn:
        return await event.answer("❌ Deposits are not available right now. Please contact support.", alert=True)
    await ask_amount(event, user_id, user_states, render_prompt, "upi" if upi else "binance")


async def ask_amount(event, user_id: int, user_states: dict, render_prompt, method: str) -> None:
    user_states[user_id] = {"action": "deposit", "step": "amount", "method": method}
    head = "⚡ **UPI**" if method == "upi" else "🪙 **Binance**"
    await event.edit(f"{head}\n\n{await render_prompt()}",
                     buttons=[[Button.inline("🔙 Cancel", b"main", style="danger")]])


async def handle_txn_text(event, user_states: dict) -> None:
    user_id = event.sender_id
    state = user_states.get(user_id) or {}
    if not state.get("dep_id"):
        user_states.pop(user_id, None)
        return await event.respond("❌ Session expired. Start the deposit again.")
    result = await submit(user_id, state["dep_id"], event.message.text or "", state.get("kind", "auto"))
    if not result.startswith(RETRY_PREFIXES):      # final answer -> done; otherwise keep waiting for another try
        user_states.pop(user_id, None)
    await event.respond(result, buttons=[[Button.inline("🔙 Main Menu", b"goto_main_new", style="primary")]])


MANUAL = "manual_pending"
_BACK = lambda: [[Button.inline("🔙 Main Menu", b"goto_main_new", style="primary")]]


async def start_manual(event, user_id: int, user_states: dict, dep_id: str) -> None:
    """User tapped 'Manual - send screenshot' on the Binance screen."""
    try:
        oid = ObjectId(dep_id)
    except Exception:
        return await event.answer("Deposit not found.", alert=True)
    dep = await _c["deposits"].find_one({"_id": oid, "user_id": user_id, "provider": PROVIDER})
    if dep is None or dep.get("status") not in (PENDING, "expired"):
        return await event.answer("This deposit is not waiting any more. Start a new one.", alert=True)
    user_states[user_id] = {"action": "bnb_manual", "dep_id": dep_id, "step": "photo"}
    await event.respond(
        "📸 **Manual verification**\n\n"
        f"Pay **{dep['usdt']} {coin()}** first, then send the **screenshot** of the payment here.\n"
        "You can write the **Order ID** in the photo caption, or send it in the next message.\n"
        "An admin will check it and credit your balance.",
        buttons=[[Button.inline("❌ Cancel", b"goto_main_new", style="danger")]])
    await event.answer()


def _manual_caption(dep: dict, order_id: str, name: str) -> str:
    return ("🪙 **Binance manual deposit - check needed**\n"
            f"👤 {name} (`{dep['user_id']}`)\n"
            f"💰 Amount: ₹{dep['amount']:g}  ·  expected **{dep['usdt']} {coin()}**\n"
            f"🧾 Order ID: `{order_id}`\n"
            f"🆔 Deposit: `{dep['_id']}`\n"
            f"🕐 {_c['now']().strftime('%d/%m/%Y %H:%M:%S')} IST")


async def handle_manual(event, user_states: dict) -> None:
    """Photo (+ optional Order ID in caption), then the Order ID text. Then it goes to admins and the log channel."""
    user_id = event.sender_id
    state = user_states.get(user_id) or {}
    try:
        oid = ObjectId(state.get("dep_id"))
    except Exception:
        user_states.pop(user_id, None)
        return await event.respond("❌ Session expired. Start the deposit again.", buttons=_BACK())
    cancel = [[Button.inline("❌ Cancel", b"goto_main_new", style="danger")]]
    text = (event.message.text or "").strip()

    if state.get("step") == "photo":
        if not getattr(event.message, "photo", None):
            return await event.respond("📸 Please send the payment **screenshot** as a photo.", buttons=cancel)
        state["photo_msg"] = event.message
        oid_txt = norm_id(text) if text else None
        if not oid_txt:
            state["step"] = "order_id"
            return await event.respond("✅ Screenshot received.\n\n🧾 Now send the **Binance Pay Order ID** "
                                       "(copy it exactly from the payment details).", buttons=cancel)
        order_id = oid_txt
    else:
        order_id = norm_id(text)
        if not order_id:
            return await event.respond("❌ That does not look like an Order ID. Copy it exactly and send it again.",
                                       buttons=cancel)

    dep = await _c["deposits"].find_one_and_update(
        {"_id": oid, "user_id": user_id, "provider": PROVIDER, "status": {"$in": [PENDING, "expired"]}},
        {"$set": {"status": MANUAL, "manual_order_id": order_id, "manual_at": _c["now"]()}})
    if dep is None:
        user_states.pop(user_id, None)
        return await event.respond("❌ Deposit not found or already processed.", buttons=_BACK())
    dep = dict(dep)
    dep["manual_order_id"] = order_id
    user_states.pop(user_id, None)

    sender = await event.get_sender()
    name = " ".join(x for x in (getattr(sender, "first_name", None), getattr(sender, "last_name", None)) if x) or str(user_id)
    caption = _manual_caption(dep, order_id, name)
    buttons = [[Button.inline("✅ Approve", f"bnb_ap_{dep['_id']}".encode(), style="success"),
                Button.inline("❌ Reject", f"bnb_rj_{dep['_id']}".encode(), style="danger")]]
    photo = state["photo_msg"].media
    targets = list(await _c["admin_ids"]()) if _c.get("admin_ids") else []
    log_chat = _c["log_chat"]()
    if log_chat:
        targets.append(log_chat)
    sent = 0
    for chat in targets:
        try:
            await event.client.send_file(chat, photo, caption=caption, buttons=buttons)
            sent += 1
        except Exception as exc:
            logging.warning("manual binance deposit: could not send to %s: %s", chat, exc)
    if not sent:
        await _c["notify"](caption)
    await event.respond("✅ **Sent for checking.**\nAn admin will verify your payment and credit your balance soon.",
                        buttons=_BACK())


async def handle_decision(event, data: str, user_id: int, is_admin) -> None:
    """Admin tapped Approve / Reject on a manual Binance deposit."""
    if not await is_admin(user_id):
        return await event.answer("❌ Unauthorized", alert=True)
    approve = data.startswith("bnb_ap_")
    try:
        oid = ObjectId(data.split("_", 2)[2])
    except Exception:
        return await event.answer("Deposit not found.", alert=True)
    dep = await _c["deposits"].find_one({"_id": oid, "provider": PROVIDER})
    if dep is None or dep.get("status") != MANUAL:
        return await event.answer("Already handled by another admin.", alert=True)
    who = f"admin `{user_id}`"
    stamp = _c["now"]().strftime("%d/%m/%Y %H:%M:%S")

    async def _stamp(line: str):
        try:
            msg = await event.get_message()
            await event.edit(((msg.text or "") if msg else "") + f"\n\n{line}\n🕐 {stamp} IST", buttons=None)
        except Exception:
            pass

    if not approve:
        done = await _c["deposits"].find_one_and_update(
            {"_id": oid, "status": MANUAL}, {"$set": {"status": "rejected", "rejected_at": _c["now"]()}})
        if done is None:
            return await event.answer("Already handled by another admin.", alert=True)
        await _stamp(f"❌ **REJECTED** by {who}")
        try:
            await event.client.send_message(
                dep["user_id"], "❌ **Deposit rejected**\nWe could not verify your Binance payment. "
                                "Contact support if you already paid.", buttons=_BACK())
        except Exception:
            pass
        return await event.answer("Rejected")

    ref = dep.get("manual_order_id") or str(oid)
    try:                                   # the same Order ID can never be credited twice (auto or manual)
        await _c["payments"].insert_one({"ref": ref, "used_deposit_id": None, "manual": True})
    except DuplicateKeyError:
        pass
    claim = await _c["payments"].update_one({"ref": ref, "used_deposit_id": None}, {"$set": {"used_deposit_id": str(oid)}})
    if claim.modified_count != 1:
        return await event.answer("⚠️ This Order ID was already used for another deposit.", alert=True)
    done = await _c["deposits"].find_one_and_update(
        {"_id": oid, "status": MANUAL},
        {"$set": {"status": "approved", "approved_at": _c["now"](), "approved_via": "binance_manual", "txn_id": ref}})
    if done is None:
        await _c["payments"].update_one({"ref": ref, "used_deposit_id": str(oid)}, {"$set": {"used_deposit_id": None}})
        return await event.answer("Already handled by another admin.", alert=True)
    dep = dict(done)
    dep.update({"status": "approved", "txn_id": ref})
    await _stamp(f"✅ **APPROVED** by {who}")
    await _c["credit"](dep, f"Binance (manual) by {user_id}")
    await event.answer("✅ Credited")


RETRY_PREFIXES = ("🕓", "⏳", "❌ That does not look like", "⚠️")


async def handle_rate_text(event, user_states: dict) -> None:
    user_states.pop(event.sender_id, None)
    err = await set_rate(event.message.text or "")
    await event.respond(err or "✅ Rate saved.", buttons=[[Button.inline("🔙 Binance panel", b"bnb_admin", style="primary")]])


async def _admin_home_text() -> tuple[str, list]:
    enabled, rate = await is_enabled(), await get_rate()
    miss = missing_env()
    lines = [
        "🪙 **Binance Deposits**", "━━━━━━━━━━━━━━━━━━━━",
        f"▸ **Status** · {'🟢 ON' if enabled else '🔴 OFF'}"
        + ("  ⚠️ not visible to users yet" if enabled and (miss or not rate) else ""),
        f"▸ **API key** · {'✅ set' if _key() else '❌ BINANCE_API_KEY missing'}",
        f"▸ **API secret** · {'✅ set' if _secret() else '❌ BINANCE_API_SECRET missing'}",
        f"▸ **Pay ID** · {'`' + pay_id() + '`' if pay_id() else '— (BINANCE_PAY_ID)'}",
        f"▸ **Deposit address** · {'`' + address() + '`' if address() else '— (BINANCE_DEPOSIT_ADDRESS)'}  {network()}",
        f"▸ **Rate** · {'₹' + format(rate, 'f') + ' per ' + coin() if rate else '❌ not set (💱 Set rate)'}",
        f"▸ **Payment window** · {WINDOW_MINUTES} min", "━━━━━━━━━━━━━━━━━━━━",
    ]
    if miss:
        lines.append("⚠️ Missing in .env: " + ", ".join(miss) + "\nAfter editing .env restart the bot: "
                     "`sudo systemctl restart vault-bot`")
    else:
        lines.append("__Users pay in USDT, send the Order ID, and the balance is added automatically.__")
    return "\n".join(lines), [
        [Button.inline("🔴 Turn OFF" if enabled else "🟢 Turn ON", b"bnb_admin_toggle",
                       style="danger" if enabled else "success")],
        [Button.inline("💱 Set rate", b"bnb_admin_rate", style="primary"),
         Button.inline("🔌 Test API", b"bnb_admin_test", style="primary")],
        [Button.inline("🔙 Back", b"admin_cat_finance", style="primary")],
    ]


async def handle_callback(event, data: str, user_id: int, user_states: dict, is_admin, render_prompt=None) -> None:
    """Handles every callback starting with 'bnb_'."""
    from telethon.errors import MessageNotModifiedError

    if data.startswith("bnb_admin"):
        if not await is_admin(user_id):
            return await event.answer("❌ Unauthorized", alert=True)
        if data == "bnb_admin_toggle":
            await set_enabled(not await is_enabled())
        elif data == "bnb_admin_rate":
            user_states[user_id] = {"action": "bnb_rate"}
            await event.respond("💱 Send the price of **1 USDT in rupees** (e.g. `92.5`).",
                                buttons=[[Button.inline("❌ Cancel", b"bnb_admin", style="danger")]])
            return await event.answer()
        elif data == "bnb_admin_test":
            await event.answer("Checking Binance…")
            return await event.respond(f"🔌 **Binance test**\n{(await test_connection())[:900]}")
        user_states.pop(user_id, None)
        text, buttons = await _admin_home_text()
        try:
            await event.edit(text, buttons=buttons)
        except MessageNotModifiedError:
            pass
        return await event.answer()

    if data.startswith("bnb_manual_"):
        return await start_manual(event, user_id, user_states, data[len("bnb_manual_"):])
    if data.startswith(("bnb_ap_", "bnb_rj_")):
        return await handle_decision(event, data, user_id, is_admin)

    if data in ("bnb_m_upi", "bnb_m_bnb"):
        method = "upi" if data == "bnb_m_upi" else "binance"
        ok = await _c["upi_on"]() if method == "upi" else await is_on()
        if not ok:
            return await event.answer("This payment method is not available right now.", alert=True)
        await ask_amount(event, user_id, user_states, render_prompt, method)
        return await event.answer()
