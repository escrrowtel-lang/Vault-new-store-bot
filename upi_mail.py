"""Instant UPI: automatic payment verification from the shop's Gmail inbox.

How it works
------------
1. The user enters an amount; the bot shows the exact rupee amount + UPI ID and
   gives 10 minutes to pay.
2. The user pays and sends the UTR (or transaction id) from their UPI app.
3. The bot reads the "payment received" e-mail from the inbox (IMAP, Gmail App
   Password), matches the UTR and the exact amount, and credits the balance.

Safety rules
------------
* The e-mail must come from the trusted sender (``UPI_MAIL_SENDER``) AND pass
  the DKIM check done by Gmail, so a faked "From" does not count.
* A payment e-mail can be used for ONE deposit only (unique txn, atomic claim).
* The payment must have been made AFTER the deposit was requested (e-mail date
  is checked), so an old UTR cannot be replayed.
* The exact amount must match; otherwise nothing is credited and admins are told.

Required .env keys: UPI_MAIL_USER, UPI_MAIL_APP_PASSWORD, UPI_MAIL_SENDER
(a word that appears in the sender address, e.g. ``famapp``).  Optional:
UPI_MAIL_HOST (default imap.gmail.com), UPI_MAIL_REQUIRE_DKIM (default 1).
"""

from __future__ import annotations

import asyncio
import email
import imaplib
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime

from bson import ObjectId
from pymongo.errors import DuplicateKeyError
from telethon import Button

log = logging.getLogger(__name__)

PROVIDER = "upi_mail"
PENDING = "instant_pending"
WINDOW_MINUTES = 10
POLL_SECONDS = 60
IST = timezone(timedelta(hours=5, minutes=30))

# ----------------------------------------------------------------------------
# Pure helpers (no I/O)  -- easy to test
# ----------------------------------------------------------------------------
_NUM = r"([0-9][0-9,]*(?:\.[0-9]{1,2})?)"
_CUR = r"(?:\u20b9|rs\.?|inr)\s*"
_AMOUNT_PATTERNS = [
    re.compile(r"received\s*(?:of\s*)?" + _CUR + _NUM, re.I),
    re.compile(_CUR + _NUM + r"\s*(?:has\s+been\s+|was\s+)?(?:credited|received)", re.I),
    re.compile(r"credited\s*(?:with|by|for)?\s*" + _CUR + _NUM, re.I),
]
_TXN = re.compile(
    r"(?:transaction\s*id|txn\s*id|upi\s*(?:ref(?:erence)?)?\s*(?:no\.?|number|id)?|"
    r"ref(?:erence)?\s*(?:no\.?|number|id)?|rrn)\s*[:\-#]?\s*([A-Za-z0-9]{6,40})",
    re.I,
)
_UTR = re.compile(r"\butr\b\s*(?:no\.?|number|ref(?:erence)?)?\s*[:\-#]?\s*([A-Za-z0-9]{8,40})", re.I)
_OUTGOING = re.compile(r"\b(debited|sent\s+to|paid\s+to|withdrawn)\b", re.I)


def _first_with_digit(pattern: re.Pattern, text: str) -> str | None:
    for m in pattern.finditer(text or ""):
        value = m.group(1)
        if any(c.isdigit() for c in value):
            return value.upper()
    return None


def parse(subject: str, body: str) -> dict | None:
    """{'amount': Decimal, 'txn': str, 'utr': str|None} or None if it is not a payment-received mail."""
    text = f"{subject or ''}\n{body or ''}"
    if _OUTGOING.search(subject or "") and "received" not in (subject or "").lower():
        return None
    amount = None
    for pat in _AMOUNT_PATTERNS:
        m = pat.search(text)
        if m:
            try:
                amount = Decimal(m.group(1).replace(",", "")).quantize(Decimal("0.01"))
            except InvalidOperation:
                amount = None
            break
    if amount is None or amount <= 0:
        return None
    utr = _first_with_digit(_UTR, text)
    txn = _first_with_digit(_TXN, text) or utr
    if not txn:
        return None
    return {"amount": amount, "txn": txn, "utr": utr}


def sender_ok(from_header: str, auth_results: str, keyword: str, require_dkim: bool = True) -> bool:
    """From must contain the keyword; Gmail must have verified DKIM (a plain From header can be faked)."""
    kw = (keyword or "").strip().lower()
    if not kw or kw not in (from_header or "").lower():
        return False
    return (not require_dkim) or "dkim=pass" in (auth_results or "").lower()


def valid_utr(raw: str) -> str | None:
    val = (raw or "").strip().upper()
    return val if re.fullmatch(r"[A-Z0-9]{10,40}", val) else None   # 10-digit, 12-digit UTR, 20-digit app ids...


def amounts_equal(a, b) -> bool:
    return Decimal(str(a)).quantize(Decimal("0.01")) == Decimal(str(b)).quantize(Decimal("0.01"))


def mail_date_ist(date_header: str) -> datetime | None:
    """Mail 'Date' header -> naive IST datetime (same convention as the bot's now_ist())."""
    try:
        dt = parsedate_to_datetime(date_header)
    except Exception:
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(IST).replace(tzinfo=None)


# ----------------------------------------------------------------------------
# Config
# ----------------------------------------------------------------------------
def _user() -> str:
    return os.getenv("UPI_MAIL_USER", "").strip()


def _password() -> str:
    return os.getenv("UPI_MAIL_APP_PASSWORD", "").replace(" ", "").strip()


def _sender() -> str:
    return os.getenv("UPI_MAIL_SENDER", "").strip()


def _host() -> str:
    return os.getenv("UPI_MAIL_HOST", "imap.gmail.com").strip() or "imap.gmail.com"


def _require_dkim() -> bool:
    return os.getenv("UPI_MAIL_REQUIRE_DKIM", "1").strip() not in ("0", "false", "no")


def configured() -> bool:
    return bool(_user() and _password() and _sender())


# Injected by bot.py (keeps this module independent of the big bot file).
_c: dict = {}


def init(*, payments_col, deposits_col, settings_col, now, get_upi_id, credit, notify_admins, render, min_deposit,
         get_payee=None):
    """credit(deposit_doc, label) -> credits balance + referral + user message (bot.finalize_deposit_credit).
    notify_admins(text) -> awaitable.  render(key, **kw) -> awaitable str.  min_deposit() -> float."""
    _c.update(payments=payments_col, deposits=deposits_col, settings=settings_col, now=now,
              get_upi_id=get_upi_id, credit=credit, notify=notify_admins, render=render, min_deposit=min_deposit,
              get_payee=get_payee)


async def ensure_indexes() -> None:
    await _c["payments"].create_index("txn", unique=True)
    await _c["deposits"].create_index(
        "provider_ref", unique=True, partialFilterExpression={"provider_ref": {"$type": "string"}},
        name="provider_ref_unique_str")


async def is_enabled() -> bool:
    row = await _c["settings"].find_one({"key": "upi_mail_enabled"})
    return bool(row and str(row.get("value")) == "1")


async def set_enabled(on: bool) -> None:
    await _c["settings"].update_one(
        {"key": "upi_mail_enabled"}, {"$set": {"value": "1" if on else "0", "updated_at": _c["now"]()}}, upsert=True)


async def is_on() -> bool:
    return configured() and await is_enabled() and bool(await _c["get_upi_id"]())


# ----------------------------------------------------------------------------
# Deposits
# ----------------------------------------------------------------------------
async def start_deposit(user_id: int, amount: float) -> tuple[str, str]:
    """Create a waiting deposit. Returns (deposit_id, upi_id)."""
    now = _c["now"]()
    # any older waiting instant deposit of this user is replaced by the new one
    await _c["deposits"].update_many(
        {"user_id": user_id, "provider": PROVIDER, "status": PENDING}, {"$set": {"status": "expired"}})
    res = await _c["deposits"].insert_one({
        "user_id": user_id, "amount": round(float(amount), 2), "provider": PROVIDER, "status": PENDING,
        "provider_ref": None, "created_at": now, "expires_at": now + timedelta(minutes=WINDOW_MINUTES)})
    return str(res.inserted_id), await _c["get_upi_id"]()


async def _credit(dep_id: ObjectId, payment_txn: str) -> str:
    """Atomically claim the payment, flip the deposit to approved, then credit. Returns 'credited' or a reason."""
    claim = await _c["payments"].update_one(
        {"txn": payment_txn, "used_deposit_id": None}, {"$set": {"used_deposit_id": str(dep_id)}})
    if claim.modified_count != 1:
        return "payment_already_used"
    dep = await _c["deposits"].find_one_and_update(
        {"_id": dep_id, "status": PENDING},
        {"$set": {"status": "approved", "approved_at": _c["now"](), "approved_via": "upi_mail",
                  "txn_id": payment_txn}})
    if dep is None:
        await _c["payments"].update_one({"txn": payment_txn, "used_deposit_id": str(dep_id)},
                                        {"$set": {"used_deposit_id": None}})
        return "deposit_not_waiting"
    dep = dict(dep)
    dep.update({"status": "approved", "txn_id": payment_txn})
    await _c["credit"](dep, "Instant UPI (email)")
    return "credited"


async def record_payment(amount: Decimal, txn: str, utr: str | None, mail_at: datetime | None) -> None:
    """Store a payment e-mail. If a waiting deposit already carries this UTR/txn, credit it now."""
    try:
        await _c["payments"].insert_one({
            "txn": txn, "utr": utr, "amount": float(amount), "mail_at": mail_at,
            "created_at": _c["now"](), "used_deposit_id": None})
    except DuplicateKeyError:
        return
    keys = [k for k in {txn, utr} if k]
    dep = await _c["deposits"].find_one({
        "provider": PROVIDER, "status": PENDING, "provider_ref": {"$in": keys},
        "expires_at": {"$gte": _c["now"]()}})
    if dep is None:
        return  # nobody waiting yet; the user's UTR will find it
    if amounts_equal(dep["amount"], amount):
        await _credit(dep["_id"], txn)
    else:
        await _c["notify"](
            f"⚠️ UPI payment `{txn}` is ₹{amount}, but deposit of user `{dep['user_id']}` expects "
            f"₹{dep['amount']}. Not credited — check it manually.")


async def _find_payment(val: str) -> dict | None:
    return await _c["payments"].find_one({"$or": [{"txn": val}, {"utr": val}]})


async def submit_txn(user_id: int, dep_id: str, raw: str) -> str:
    """User sent a UTR / txn id. Verify it against the payment e-mails. Returns the reply text."""
    val = valid_utr(raw)
    if not val:
        return "❌ Send the UTR / transaction ID exactly as your UPI app shows it (10 to 20 digits)."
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
        return ("⌛ Time is over. Payments must be made within 10 minutes of the request. "
                "This deposit has expired — please start a new one.")
    try:
        await _c["deposits"].update_one({"_id": oid, "status": PENDING}, {"$set": {"provider_ref": val}})
    except DuplicateKeyError:
        return "❌ This UTR / transaction ID was already used for another deposit."

    pay = await _find_payment(val)
    if pay is None:
        # The poller only reads unread mail; an already-opened mail is found by searching the inbox.
        matches, note = await find_in_mail(val)
        if note:
            log.warning("UPI verify fallback: %s", note)
        for m in matches or []:
            await record_payment(m["amount"], m["txn"], m["utr"], m["mail_at"])
        pay = await _find_payment(val)
    if pay is None:
        return ("🕓 Payment not found yet. The payment e-mail can take a few minutes — "
                "wait a little and send the same UTR again.")
    if pay.get("used_deposit_id") == str(oid):
        return "✅ Payment verified and credited."
    if pay.get("used_deposit_id"):
        return "❌ This payment was already credited to another deposit."
    paid_at = pay.get("mail_at") or pay["created_at"]
    if paid_at < dep["created_at"] - timedelta(minutes=1):
        return "❌ This payment was made before this deposit was requested. Please contact support."
    if not amounts_equal(pay["amount"], dep["amount"]):
        return (f"❌ This payment is ₹{pay['amount']}, but this deposit is for ₹{dep['amount']}. "
                "Pay the exact amount shown, or contact support.")
    outcome = await _credit(oid, pay["txn"])
    return "✅ Payment verified and credited." if outcome == "credited" else f"❌ Not credited ({outcome})."


# ----------------------------------------------------------------------------
# IMAP (blocking; always run through asyncio.to_thread)
# ----------------------------------------------------------------------------
def _header(value) -> str:
    try:
        return str(make_header(decode_header(value or "")))
    except Exception:
        return str(value or "")


def _body(msg) -> str:
    plain, html = [], []
    for part in msg.walk():
        if part.get_content_maintype() != "text":
            continue
        payload = part.get_payload(decode=True) or b""
        text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        (html if part.get_content_subtype() == "html" else plain).append(text)
    if plain:
        return "\n".join(plain)
    return re.sub(r"<[^>]+>", " ", "\n".join(html))


class _Box:
    def __enter__(self):
        self.box = imaplib.IMAP4_SSL(_host())
        self.box.login(_user(), _password())
        return self.box

    def __exit__(self, *exc):
        try:
            self.box.logout()
        except Exception:
            pass


def _trusted(msg) -> bool:
    return sender_ok(_header(msg.get("From")), msg.get("Authentication-Results", ""), _sender(), _require_dkim())


def _item(msg, parsed) -> dict:
    return {"amount": parsed["amount"], "txn": parsed["txn"], "utr": parsed["utr"],
            "mail_at": mail_date_ist(msg.get("Date", "")), "date": _header(msg.get("Date"))[:31]}


def _fetch_unseen() -> tuple[list[dict], int]:
    """Unread INBOX mails -> (parsed payments, count of trusted mails that could not be parsed)."""
    out, unparsed = [], 0
    with _Box() as box:
        box.select("INBOX")
        _, data = box.search(None, "UNSEEN")
        for num in (data[0] or b"").split():
            _, parts = box.fetch(num, "(RFC822)")
            msg = email.message_from_bytes(parts[0][1])
            if not _trusted(msg):
                continue
            parsed = parse(_header(msg.get("Subject")), _body(msg))
            if parsed is None:
                unparsed += 1
                continue
            out.append(_item(msg, parsed))
    return out, unparsed


def _search_mail(txn: str, days: int = 3) -> list[dict]:
    since = (datetime.now() - timedelta(days=days)).strftime("%d-%b-%Y")
    out = []
    with _Box() as box:
        box.select("INBOX", readonly=True)  # never marks mail as seen
        _, data = box.search(None, "SINCE", since, "TEXT", f'"{txn}"')
        for num in (data[0] or b"").split():
            _, parts = box.fetch(num, "(RFC822)")
            msg = email.message_from_bytes(parts[0][1])
            if not _trusted(msg):
                continue
            parsed = parse(_header(msg.get("Subject")), _body(msg))
            if parsed is None or txn not in (parsed["txn"], parsed["utr"]):
                continue
            out.append(_item(msg, parsed))
    return out


def _list_mails(days: int = 7, limit: int = 15) -> tuple[list[dict], int]:
    since = (datetime.now() - timedelta(days=days)).strftime("%d-%b-%Y")
    out, unparsed = [], 0
    with _Box() as box:
        box.select("INBOX", readonly=True)
        _, data = box.search(None, "SINCE", since)
        for num in reversed((data[0] or b"").split()):
            _, parts = box.fetch(num, "(RFC822)")
            msg = email.message_from_bytes(parts[0][1])
            if not _trusted(msg):
                continue
            parsed = parse(_header(msg.get("Subject")), _body(msg))
            if parsed is None:
                unparsed += 1
                continue
            out.append(_item(msg, parsed))
            if len(out) >= limit:
                break
    return out, unparsed


def _test_login() -> str:
    with _Box() as box:
        _, data = box.select("INBOX", readonly=True)
        return f"Login OK. Inbox opened ({(data[0] or b'0').decode()} mails)."


def _hint(err: str) -> str:
    e = err.lower()
    if "application-specific" in e:
        return "Gmail needs an App Password, not the normal password: myaccount.google.com/apppasswords (2-Step Verification must be ON)."
    if "invalid credentials" in e or "authenticationfailed" in e:
        return "Email or App Password is wrong. Use the 16-letter App Password made for the same Gmail, then restart the bot."
    if "web login" in e or "browser" in e:
        return "Gmail blocked the login. Open that Gmail once in a browser, approve the sign-in and make sure IMAP is enabled."
    if "timed out" in e or "name or service" in e or "connection" in e:
        return "Could not reach imap.gmail.com. Try again in a minute."
    return "Unknown error."


def _scrub(text: str) -> str:
    pw = _password()
    return text.replace(pw, "***") if pw else text


async def test_connection() -> str:
    if not _user() or not _password():
        return "Not set: UPI_MAIL_USER and/or UPI_MAIL_APP_PASSWORD is empty in .env"
    if not _sender():
        return "Not set: UPI_MAIL_SENDER is empty in .env"
    try:
        return await asyncio.to_thread(_test_login)
    except Exception as e:
        raw = _scrub(str(e))[:300]
        return f"Failed ({type(e).__name__}): {raw}\nFix: {_hint(raw)}"


async def find_in_mail(txn: str) -> tuple[list[dict] | None, str]:
    if not configured():
        return None, "Instant UPI mail is not configured."
    try:
        return await asyncio.to_thread(_search_mail, txn), ""
    except Exception as e:
        log.warning("UPI mail search failed (%s): %s", type(e).__name__, _scrub(str(e))[:200])
        return None, f"Gmail check failed ({type(e).__name__})."


async def list_recent() -> tuple[list[dict] | None, int, str]:
    if not configured():
        return None, 0, "Instant UPI mail is not configured."
    try:
        items, unparsed = await asyncio.to_thread(_list_mails)
        return items, unparsed, ""
    except Exception as e:
        return None, 0, f"Gmail check failed ({type(e).__name__}). Use the Test button."


async def process_once() -> int:
    if not configured():
        return 0
    try:
        mails, unparsed = await asyncio.to_thread(_fetch_unseen)
    except Exception as e:
        log.warning("UPI mail check failed (%s): %s", type(e).__name__, _scrub(str(e))[:200])
        return 0
    if unparsed:
        log.info("UPI mail: %d trusted mail(s) could not be parsed (format differs?)", unparsed)
    for m in mails:
        await record_payment(m["amount"], m["txn"], m["utr"], m["mail_at"])
    return len(mails)


async def poller() -> None:
    while True:
        try:
            await _c["deposits"].update_many(
                {"provider": PROVIDER, "status": PENDING, "expires_at": {"$lt": _c["now"]()}},
                {"$set": {"status": "expired"}})
            if configured() and await is_enabled():
                await process_once()
        except Exception:
            log.exception("instant UPI poller iteration failed")
        await asyncio.sleep(POLL_SECONDS)


# ----------------------------------------------------------------------------
# Telegram UI
# ----------------------------------------------------------------------------
def make_qr(upi_id: str, payee: str, amount, note: str):
    """PNG QR for a UPI payment with the amount filled in. Returns a BytesIO, or None when qrcode is missing."""
    try:
        import io
        from urllib.parse import quote

        import qrcode
    except ImportError:
        return None
    uri = f"upi://pay?pa={quote(upi_id, safe='@.-_')}&pn={quote(payee or 'Shop')}&am={float(amount):.2f}&cu=INR&tn={quote(note)}"
    buf = io.BytesIO()
    qrcode.make(uri).save(buf, format="PNG")
    buf.seek(0)
    buf.name = "upi_qr.png"
    return buf


async def start_flow(event, user_id: int, amount: float, user_states: dict | None = None) -> None:
    """Show QR + UPI ID for the exact amount, then wait for the user's UTR (no extra button press)."""
    dep_id, upi_id = await start_deposit(user_id, amount)
    text = await _c["render"]("instant_upi_pay", amount=f"{round(float(amount), 2):g}", upi_id=upi_id,
                              minutes=str(WINDOW_MINUTES))
    if user_states is not None:
        user_states[user_id] = {"action": "upim_txn", "dep_id": dep_id}
    import rich_ui
    cancel = [r for r in [rich_ui.copy_row(("📋 Copy UPI ID", upi_id), ("📋 Copy amount", f"{round(float(amount), 2):g}"))] if r]
    cancel.append([Button.inline("❌ Cancel", b"goto_main_new", style="danger")])
    payee = await _c["get_payee"]() if _c.get("get_payee") else ""
    qr = make_qr(upi_id, payee, amount, f"DEP{dep_id[-6:]}")
    if qr is None:
        return await event.respond(text, buttons=cancel)
    if len(text) <= 1000:
        await event.client.send_file(event.chat_id, qr, caption=text, force_document=False, buttons=cancel)
    else:
        await event.client.send_file(event.chat_id, qr, force_document=False)
        await event.respond(text, buttons=cancel)


RETRY_PREFIXES = ("🕓", "❌ Send the UTR")


async def handle_txn_text(event, user_states: dict) -> None:
    user_id = event.sender_id
    state = user_states.get(user_id) or {}
    dep_id = state.get("dep_id", "")
    if not dep_id:
        user_states.pop(user_id, None)
        await event.respond("❌ Session expired. Start the deposit again.")
        return
    result = await submit_txn(user_id, dep_id, event.message.text or "")
    if not result.startswith(RETRY_PREFIXES):      # final answer -> done; otherwise keep waiting for another try
        user_states.pop(user_id, None)
    await event.respond(result, buttons=[[Button.inline("🔙 Main Menu", b"goto_main_new", style="primary")]])


def _admin_buttons(enabled: bool):
    return [
        [Button.inline("🔴 Turn OFF" if enabled else "🟢 Turn ON", b"upim_admin_toggle",
                       style="danger" if enabled else "success")],
        [Button.inline("🔌 Test Gmail login", b"upim_admin_test", style="primary"),
         Button.inline("📧 Recent payment mails", b"upim_admin_recent", style="primary")],
        [Button.inline("🔙 Back", b"admin_cat_finance", style="primary")],
    ]


async def _admin_home_text() -> tuple[str, list]:
    enabled = await is_enabled()
    upi = await _c["get_upi_id"]()
    lines = [
        "⚡ **Instant UPI (Email verify)**", "━━━━━━━━━━━━━━━━━━━━",
        f"▸ **Status** · {'🟢 ON' if enabled else '🔴 OFF'}",
        f"▸ **Gmail config** · {'✅ set' if configured() else '❌ missing in .env'}",
        f"▸ **UPI ID** · {'`' + upi + '`' if upi else '❌ not set (Finance → Set UPI ID)'}",
        f"▸ **Trusted sender word** · `{_sender() or '—'}`",
        f"▸ **Payment window** · {WINDOW_MINUTES} min", "━━━━━━━━━━━━━━━━━━━━",
        "__Users pay the exact amount, send the UTR, and the balance is added automatically.__",
    ]
    return "\n".join(lines), _admin_buttons(enabled)


async def handle_callback(event, data: str, user_id: int, user_states: dict, is_admin) -> None:
    """Handles every callback starting with 'upim_'."""
    from telethon.errors import MessageNotModifiedError

    async def edit(text, buttons):
        try:
            await event.edit(text, buttons=buttons)
        except MessageNotModifiedError:
            pass

    if data.startswith("upim_admin"):
        if not await is_admin(user_id):
            return await event.answer("❌ Unauthorized", alert=True)
        if data == "upim_admin_toggle":
            await set_enabled(not await is_enabled())
        elif data == "upim_admin_test":
            await event.answer("Checking Gmail…")
            result = await test_connection()
            return await event.respond(f"🔌 **Gmail test**\n`{result[:900]}`")
        elif data == "upim_admin_recent":
            items, unparsed, note = await list_recent()
            if items is None:
                return await event.answer(note[:190], alert=True)
            lines = [f"📧 **Recent payment mails (7 days)**\nParsed: {len(items)} · Not understood: {unparsed}\n"]
            for it in items:
                lines.append(f"• ₹{it['amount']} · `{it['txn']}` · {it['date'][:22]}")
            if unparsed:
                lines.append("\n⚠️ Some trusted mails could not be read — the e-mail format may differ. Send a sample to the developer.")
            await event.answer()
            return await event.respond("\n".join(lines)[:3900])
        text, buttons = await _admin_home_text()
        await edit(text, buttons)
        return await event.answer()

    if data.startswith("upim_tx_"):      # kept for old messages that still carry the button
        dep_id = data[len("upim_tx_"):]
        user_states[user_id] = {"action": "upim_txn", "dep_id": dep_id}
        await event.respond(
            "🔑 Send your **UTR / transaction ID** from your UPI app.",
            buttons=[[Button.inline("❌ Cancel", b"goto_main_new", style="danger")]])
        return await event.answer()
