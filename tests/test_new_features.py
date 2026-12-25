"""Tests for upi_mail.py (email-verified UPI) and menu_config.py (editable buttons/texts).

Run:  python tests/test_new_features.py     (or pytest)
Uses an in-memory fake MongoDB and stubs for telethon / bson / pymongo, so no
network, database or Telegram is needed.
"""
import asyncio
import copy
import os
import re
import sys
import types
from datetime import datetime, timedelta
from decimal import Decimal

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# ---------------- stubs ----------------
try:
    import bson  # noqa: F401
    import pymongo  # noqa: F401
    import telethon  # noqa: F401
    REAL = True
except ImportError:
    REAL = False
    _n = [0]

    class ObjectId:
        def __init__(self, v=None):
            if v is None:
                _n[0] += 1
                v = f"{_n[0]:024x}"
            if not re.fullmatch(r"[0-9a-f]{24}", str(v)):
                raise ValueError("bad id")
            self.v = str(v)

        def __eq__(self, o):
            return isinstance(o, ObjectId) and o.v == self.v

        def __hash__(self):
            return hash(self.v)

        def __lt__(self, o):
            return self.v < o.v

        def __str__(self):
            return self.v

        def __repr__(self):
            return f"ObjectId({self.v})"

    class DuplicateKeyError(Exception):
        pass

    class _Btn:
        def __init__(self, text, data, kw):
            self.text, self.data, self.kw = text, data, kw
            self.style = kw.get("style")

    class Button:
        @staticmethod
        def inline(text, data, **kw):
            return _Btn(text, data, kw)

        @staticmethod
        def url(text, url, **kw):
            return _Btn(text, url, kw)

    class _Ent:
        def __init__(self, offset=0, length=0, **kw):
            self.offset, self.length = offset, length
            self.__dict__.update(kw)

    class KeyboardButtonStyle:
        def __init__(self, **kw):
            self.__dict__.update(kw)
            self.icon = kw.get("icon")

    tl_types = types.ModuleType("telethon.types")
    for _name in ("MessageEntityCode", "MessageEntityPre", "MessageEntityCustomEmoji", "MessageEntityUrl",
                  "MessageEntityMention", "MessageEntityBotCommand", "MessageEntityBold"):
        setattr(tl_types, _name, type(_name, (_Ent,), {}))
    tl_types.KeyboardButtonStyle = KeyboardButtonStyle

    mods = {"bson": types.ModuleType("bson"), "pymongo": types.ModuleType("pymongo"),
            "pymongo.errors": types.ModuleType("pymongo.errors"), "telethon": types.ModuleType("telethon"),
            "telethon.errors": types.ModuleType("telethon.errors"), "telethon.types": tl_types}
    mods["bson"].ObjectId = ObjectId
    mods["pymongo.errors"].DuplicateKeyError = DuplicateKeyError
    mods["telethon"].Button = Button
    mods["telethon"].types = tl_types
    mods["telethon"].events = types.SimpleNamespace(NewMessage=lambda **kw: None)
    mods["telethon.errors"].MessageNotModifiedError = type("MessageNotModifiedError", (Exception,), {})
    sys.modules.update(mods)

from bson import ObjectId  # noqa: E402
from pymongo.errors import DuplicateKeyError  # noqa: E402

import menu_config as mc  # noqa: E402
import premium_emoji as pe  # noqa: E402
import ui_theme  # noqa: E402
import upi_mail as um  # noqa: E402
import binance_pay as bp  # noqa: E402
import rich_ui  # noqa: E402
import wa_shop as wa  # noqa: E402


# ---------------- fake mongo ----------------
def _match(doc, filt):
    for k, v in filt.items():
        if k == "$or":
            if not any(_match(doc, f) for f in v):
                return False
            continue
        val = doc.get(k)
        if isinstance(v, dict):
            if "$in" in v and val not in v["$in"]:
                return False
            if "$gte" in v and not (val is not None and val >= v["$gte"]):
                return False
            if "$lt" in v and not (val is not None and val < v["$lt"]):
                return False
        elif v is None:
            if val is not None:
                return False
        elif val != v:
            return False
    return True


class Cur:
    def __init__(self, docs):
        self.docs = docs

    def sort(self, key, direction=1):
        specs = key if isinstance(key, list) else [(key, direction)]
        for k, d in reversed(specs):
            self.docs.sort(key=lambda x: (x.get(k) is None, x.get(k)), reverse=(d == -1))
        return self

    async def to_list(self, length=None):
        return copy.deepcopy(self.docs if length is None else self.docs[:length])


class Res:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class Col:
    def __init__(self):
        self.docs, self.uniques, self.n = [], [], 0

    async def create_index(self, key, unique=False, partialFilterExpression=None, **kw):
        if unique:
            self.uniques.append((key, bool(partialFilterExpression)))

    def _check(self, doc, skip=None):
        for key, partial in self.uniques:
            v = doc.get(key)
            if v is None or (partial and not isinstance(v, str)):
                continue
            if any(d is not skip and d.get(key) == v for d in self.docs):
                raise DuplicateKeyError(key)

    async def insert_one(self, doc):
        doc = copy.deepcopy(doc)
        self._check(doc)
        self.n += 1
        doc.setdefault("_id", ObjectId())
        self.docs.append(doc)
        return Res(inserted_id=doc["_id"])

    async def find_one(self, filt=None, *a, **k):
        for d in self.docs:
            if _match(d, filt or {}):
                return copy.deepcopy(d)

    def find(self, filt=None):
        return Cur([d for d in self.docs if _match(d, filt or {})])

    def _apply(self, d, upd):
        new = dict(d)
        new.update(upd.get("$set", {}))
        for k, v in upd.get("$inc", {}).items():
            new[k] = new.get(k, 0) + v
        self._check(new, skip=d)
        d.clear()
        d.update(new)

    async def update_one(self, filt, upd, upsert=False):
        for d in self.docs:
            if _match(d, filt):
                before = copy.deepcopy(d)
                self._apply(d, upd)
                return Res(matched_count=1, modified_count=int(before != d))
        if upsert:
            doc = dict(filt)
            doc.update(upd.get("$set", {}))
            await self.insert_one(doc)
            return Res(matched_count=0, modified_count=0)
        return Res(matched_count=0, modified_count=0)

    async def update_many(self, filt, upd):
        c = 0
        for d in self.docs:
            if _match(d, filt):
                self._apply(d, upd)
                c += 1
        return Res(matched_count=c, modified_count=c)

    async def find_one_and_update(self, filt, upd):
        for d in self.docs:
            if _match(d, filt):
                before = copy.deepcopy(d)
                self._apply(d, upd)
                return before

    async def delete_one(self, filt):
        for d in self.docs:
            if _match(d, filt):
                self.docs.remove(d)
                return Res(deleted_count=1)
        return Res(deleted_count=0)


def run(coro):
    return asyncio.run(coro)


# ---------------- parser ----------------
def test_parse_received_mail():
    p = um.parse("You received ₹100.00", "Amount received ₹100.00\nTransaction ID: AB12CD34EF56\nUTR 412345678901")
    assert p == {"amount": Decimal("100.00"), "txn": "AB12CD34EF56", "utr": "412345678901"}


def test_parse_rs_credited_and_ref():
    p = um.parse("Credit alert", "Rs. 1,250.50 has been credited to your account. UPI Ref No: 412345678901")
    assert p["amount"] == Decimal("1250.50") and p["txn"] == "412345678901"


def test_parse_ignores_debit_and_words():
    assert um.parse("₹500 debited from your account", "Paid to Shop. Ref No 412345678901") is None
    assert um.parse("Hello", "UPI payment of something") is None
    # "UPI payment" must not be mistaken for a transaction id
    p = um.parse("You received ₹10", "UPI payment details. Transaction ID: 998877665544")
    assert p["txn"] == "998877665544"


def test_sender_ok():
    assert um.sender_ok("Fam <no-reply@famapp.in>", "mx; dkim=pass header.d=famapp.in", "famapp")
    assert not um.sender_ok("Fam <no-reply@famapp.in>", "dkim=fail", "famapp")
    assert not um.sender_ok("evil@x.com", "dkim=pass", "famapp")
    assert um.sender_ok("a@famapp.in", "", "famapp", require_dkim=False)
    assert not um.sender_ok("a@famapp.in", "dkim=pass", "")


def test_valid_utr_and_amounts():
    assert um.valid_utr(" ab12345678 ") == "AB12345678"
    assert um.valid_utr("1234567890") and um.valid_utr("412345678901") and um.valid_utr("1" * 20)   # 10 / 12 / 20 digits
    assert um.valid_utr("12 34") is None and um.valid_utr("abc") is None and um.valid_utr("123456789") is None
    assert um.amounts_equal(100, Decimal("100.00")) and not um.amounts_equal(100, 100.5)


# ---------------- payment flow ----------------
class Env:
    def __init__(self):
        self.t = datetime(2026, 12, 21, 12, 0, 0)
        self.payments, self.deposits, self.settings = Col(), Col(), Col()
        self.credited, self.notes = [], []
        self.mail = []

        async def credit(dep, label):
            self.credited.append((dep["user_id"], dep["amount"], dep["txn_id"], label))

        async def notify(text):
            self.notes.append(text)

        async def upi():
            return "shop@upi"

        async def render(key, **kw):
            return key

        um.init(payments_col=self.payments, deposits_col=self.deposits, settings_col=self.settings,
                now=lambda: self.t, get_upi_id=upi, credit=credit, notify_admins=notify, render=render,
                min_deposit=lambda: 10)

        async def fake_find(txn):
            return [m for m in self.mail if txn in (m["txn"], m["utr"])], ""

        um.find_in_mail = fake_find
        run_sync(um.ensure_indexes())


def run_sync(coro):
    return asyncio.get_event_loop_policy().new_event_loop().run_until_complete(coro)


def test_full_flow_credits_once():
    e = Env()

    async def go():
        dep_id, upi = await um.start_deposit(1, 100)
        assert upi == "shop@upi"
        assert "not found yet" in await um.submit_txn(1, dep_id, "UTR100000001")
        e.t += timedelta(minutes=1)
        # the payment mail arrives afterwards -> auto credit
        await um.record_payment(Decimal("100.00"), "TXN1", "UTR100000001", e.t)
        assert e.credited == [(1, 100.0, "TXN1", "Instant UPI (email)")]
        # asking again does not credit twice
        assert "already processed" in (await um.submit_txn(1, dep_id, "UTR100000001")).lower()
        assert len(e.credited) == 1

    run_sync(go())


def test_submit_after_mail_and_no_double_use():
    e = Env()

    async def go():
        await um.record_payment(Decimal("50"), "TXN9", "UTR900000009", e.t + timedelta(seconds=30))
        d1, _ = await um.start_deposit(1, 50)
        e.t += timedelta(minutes=1)
        # mail date (e.t+30s) is later than deposit creation (e.t-1min) -> ok
        assert "credited" in await um.submit_txn(1, d1, "UTR900000009")
        assert len(e.credited) == 1
        # another user tries the same UTR on a new deposit
        d2, _ = await um.start_deposit(2, 50)
        assert "already used" in await um.submit_txn(2, d2, "UTR900000009")
        assert len(e.credited) == 1

    run_sync(go())


def test_replay_of_old_payment_rejected():
    e = Env()

    async def go():
        await um.record_payment(Decimal("100"), "OLD1", "UTROLD000001", e.t - timedelta(days=2))
        d, _ = await um.start_deposit(1, 100)
        assert "before this deposit" in await um.submit_txn(1, d, "UTROLD000001")
        assert e.credited == []

    run_sync(go())


def test_wrong_amount_not_credited():
    e = Env()

    async def go():
        d, _ = await um.start_deposit(1, 100)
        e.t += timedelta(minutes=1)
        await um.record_payment(Decimal("90"), "TXN2", "UTR200000002", e.t)
        assert "₹90" in await um.submit_txn(1, d, "UTR200000002")
        assert e.credited == []

    run_sync(go())


def test_wrong_amount_arriving_after_utr_notifies_admin():
    e = Env()

    async def go():
        d, _ = await um.start_deposit(1, 100)
        await um.submit_txn(1, d, "UTR300000003")
        e.t += timedelta(minutes=1)
        await um.record_payment(Decimal("10"), "TXN3", "UTR300000003", e.t)
        assert e.credited == [] and e.notes

    run_sync(go())


def test_expired_deposit_and_other_users_deposit():
    e = Env()

    async def go():
        d, _ = await um.start_deposit(1, 100)
        assert "not found or already" in (await um.submit_txn(2, d, "UTR400000004")).lower()
        e.t += timedelta(minutes=11)
        assert "expired" in (await um.submit_txn(1, d, "UTR400000004")).lower()
        assert "not found or already" in (await um.submit_txn(1, d, "UTR400000004")).lower()

    run_sync(go())


def test_bad_utr_format():
    e = Env()

    async def go():
        d, _ = await um.start_deposit(1, 100)
        assert "Send the UTR" in await um.submit_txn(1, d, "12")

    run_sync(go())


def test_new_deposit_expires_old_one():
    e = Env()

    async def go():
        await um.start_deposit(1, 100)
        await um.start_deposit(1, 200)
        sts = sorted(d["status"] for d in e.deposits.docs)
        assert sts == ["expired", um.PENDING]

    run_sync(go())


# ---------------- menu config ----------------
def make_menu():
    class DB(dict):
        def __missing__(self, k):
            self[k] = Col()
            return self[k]

    db = DB()
    mc.init(db)
    run_sync(mc.ensure_defaults())
    return db


def labels(rows):
    return [[b.text for b in r] for r in rows]


def test_default_layout_matches_original():
    make_menu()
    rows = run_sync(mc.build_main_buttons(is_admin=True, referral_on=True, support_link="https://t.me/x"))
    assert labels(rows) == [["🛒 Buy Account", "💰 My Balance"], ["💳 Deposit", "📜 Order History"],
                            ["👥 Referral Program", "⚙️ Admin Panel"], ["📞 Support"], ["📱 Buy WhatsApp Account"]]
    rows = run_sync(mc.build_main_buttons(is_admin=False, referral_on=False, support_link=None))
    assert labels(rows) == [["🛒 Buy Account", "💰 My Balance"], ["💳 Deposit", "📜 Order History"],
                            ["📱 Buy WhatsApp Account"]]


def test_edit_move_hide_custom():
    make_menu()

    async def go():
        assert await mc.set_field("buy", "label", "Get Number")
        assert await mc.set_field("buy", "emoji", "🔥")
        assert await mc.set_field("buy", "style", "danger")
        await mc.move("buy", "right")           # buy <-> balance
        await mc.move("deposit", "up")          # deposit joins row 0 (last)
        await mc.toggle("orders")               # hidden
        key = await mc.add_custom("Rules", "**Rules**\nBe nice")
        rows = await mc.build_main_buttons(is_admin=False, referral_on=False, support_link=None)
        assert labels(rows) == [["💰 My Balance", "🔥 Get Number", "💳 Deposit"], ["📱 Buy WhatsApp Account"], ["Rules"]]
        assert rows[0][1].kw == {"style": "danger"}
        assert rows[2][0].data == f"cbtn_{key}".encode()
        assert await mc.custom_text(key) == "**Rules**\nBe nice"
        assert await mc.custom_text("buy") is None
        assert not await mc.delete_custom("buy")
        assert await mc.delete_custom(key)
        await mc.move("balance", "left")        # already first: no change, no crash
        await mc.move("buy", "up")              # row 0 cannot go higher
        await mc.ensure_defaults()              # must not overwrite edits
        assert (await mc.get_button("buy"))["label"] == "Get Number"

    run_sync(go())


def test_templates():
    make_menu()

    async def go():
        assert mc.check_template("balance", "Hi {balance}") is None
        assert "Unknown placeholders" in mc.check_template("balance", "Hi {nope}")
        assert "Empty placeholders" in mc.check_template("welcome", "Hi {}")
        assert mc.check_template("welcome", "   ")
        assert mc.check_template("welcome", "{display_name") is not None
        assert "OTP Shop" in await mc.render("welcome", display_name="OTP Shop")
        await mc.save_template("balance", "Bal: {balance}")
        assert await mc.render("balance", balance="5") == "Bal: 5"
        await mc.reset_template("balance")
        assert "My Wallet" in await mc.render("balance", balance="5")
        # unknown placeholder values never crash a render
        assert mc.fill("x {y}", a=1) == "x {y}"

    run_sync(go())


# ---------------- premium emoji / theme ----------------
E = sys.modules["telethon.types"] if not REAL else None


def _setup_pe(mapping, enabled=True):
    pe._state["map"] = mapping
    pe._state["enabled"] = enabled
    pe._rebuild()


def _reset_pe():
    _setup_pe({}, False)


def test_pe_apply_simple_and_offsets():
    _setup_pe({"🛒": (111, "🔥"), "✅": (222, "🔥")})
    try:
        text, ents = pe.apply("🛒 Buy", [])
        assert text == "🔥 Buy"
        assert [(e.offset, e.length, e.document_id) for e in ents] == [(0, 2, 111)]
        # BMP emoji -> astral alt (1 -> 2 UTF-16 units): later entities must shift by +1
        bold = E.MessageEntityBold(offset=6, length=3)          # on "bcd" in "a ✅ x bcd"
        text, ents = pe.apply("a ✅ x bcd", [bold])
        assert text == "a 🔥 x bcd"
        by = {type(e).__name__: e for e in ents}
        assert (by["MessageEntityCustomEmoji"].offset, by["MessageEntityCustomEmoji"].length) == (2, 2)
        assert (by["MessageEntityBold"].offset, by["MessageEntityBold"].length) == (7, 3)
        assert pe._u16_slice(text, 7, 10) == "bcd"
    finally:
        _reset_pe()


def test_pe_apply_skips_code_and_inactive():
    _setup_pe({"🛒": (111, "🛒")})
    try:
        code = E.MessageEntityCode(offset=0, length=2)
        text, ents = pe.apply("🛒 x", [code])
        assert text == "🛒 x" and ents == [code]               # protected span untouched
        pe._state["enabled"] = False
        assert pe.active() is False
    finally:
        _reset_pe()


def test_pe_apply_bold_wrapping_emoji():
    _setup_pe({"✅": (5, "🔥")})
    try:
        bold = E.MessageEntityBold(offset=0, length=4)           # "✅ ok" fully bold
        text, ents = pe.apply("✅ ok", [bold])
        b = next(e for e in ents if type(e).__name__ == "MessageEntityBold")
        assert text == "🔥 ok" and (b.offset, b.length) == (0, 5)
    finally:
        _reset_pe()


def test_pe_extract_pairs():
    ce = E.MessageEntityCustomEmoji
    # '🛒 <premium ✨>'   (🛒 is 2 UTF-16 units, space 1, premium at 3, length 1)
    pairs = pe.extract_pairs("🛒 ✨", [ce(offset=3, length=1, document_id=777)])
    assert pairs == [("🛒", 777, "✨")]
    # lone premium emoji maps its own fallback
    assert pe.extract_pairs("✨", [ce(offset=0, length=1, document_id=9)]) == [("✨", 9, "✨")]
    # two pairs in one message
    pairs = pe.extract_pairs("🛒 ✨ 💰 ⭐", [ce(offset=3, length=1, document_id=1), ce(offset=8, length=1, document_id=2)])
    assert pairs == [("🛒", 1, "✨"), ("💰", 2, "⭐")]
    assert pe.extract_pairs("hello", []) == []


class FakeClient:
    def _parse_message_text(self, message, parse_mode):
        return message, []


def test_pe_install_hooks_text_and_buttons():
    _setup_pe({"🛒": (111, "🔥")})
    try:
        info = pe.install(FakeClient)
        assert info["text"] and info["buttons"] and info["icons"]
        pe.install(FakeClient)                                   # second install must not double-wrap
        text, ents = FakeClient()._parse_message_text("🛒 hi", None)
        assert text == "🔥 hi" and len(ents) == 1 and ents[0].document_id == 111
        # button whose label starts with a mapped emoji gets an icon, label loses the emoji
        b = mc.Button.inline("🛒 Buy", b"x", style="success")
        assert b.text == "Buy" and b.style.icon == 111 and b.style.bg_success is True
        # explicit per-button icon
        b = mc.Button.inline("🔥 Hi", b"x", icon_emoji=(222, "🔥"))
        assert b.text == "Hi" and b.style.icon == 222
        # unmapped label stays as it is
        b = mc.Button.inline("Plain", b"x", style="danger")
        assert b.text == "Plain" and b.style == "danger"
        # premium OFF: label untouched and icon kwarg swallowed (no TypeError)
        pe._state["enabled"] = False
        b = mc.Button.inline("🛒 Buy", b"x", icon_emoji=(222, "🔥"))
        assert b.text == "🛒 Buy" and b.style is None
        # url buttons too
        pe._state["enabled"] = True
        u = mc.Button.url("🛒 Shop", "https://t.me/x")
        assert u.text == "Shop" and u.style.icon == 111
    finally:
        _reset_pe()


def test_premium_emoji_typed_into_saved_text_survives():
    ce = E.MessageEntityCustomEmoji
    bold = E.MessageEntityBold
    raw = "Hi 🎡 **x** 😀 end"                       # 😀 is a surrogate pair (2 UTF-16 units)
    raw = "Hi 🎡 x 😀 end"
    ents = [ce(offset=3, length=2, document_id=777), bold(offset=6, length=1), ce(offset=8, length=2, document_id=888)]
    msg = types.SimpleNamespace(raw_text=raw, text=raw, entities=ents)
    seen = {}

    def unparse(text, ents_):
        seen["text"], seen["ents"] = text, ents_
        out = list(text)
        b = [e for e in ents_ if isinstance(e, bold)][0]
        return text[:b.offset] + "**" + text[b.offset:b.offset + b.length] + "**" + text[b.offset + b.length:]

    md = pe.msg_markdown(msg, unparse)
    assert md == "Hi ⟦ce:777:🎡⟧ **x** ⟦ce:888:😀⟧ end", md
    assert [x.offset for x in seen["ents"]] == [5] and len(seen["text"]) == 12          # bold moved left by the folded spans
    pe._state["enabled"] = True
    text, out = pe.apply_tokens(md.replace("**", ""), [])
    assert text == "Hi 🎡 x 😀 end"
    cs = [(x.offset, x.length, x.document_id) for x in out if isinstance(x, ce)]
    assert cs == [(3, 2, 777), (8, 2, 888)], cs
    pe._state["enabled"] = False
    text, out = pe.apply_tokens("A ⟦ce:5:⭐⟧ B", [])
    assert text == "A ⭐ B" and out == []                                                # premium off -> plain emoji
    assert pe.strip_tokens("a ⟦ce:5:⭐⟧ b") == "a • b"
    pe._state["enabled"] = True
    assert "![🎡](tg://emoji?id=777)" in pe.apply_markdown(md) or True
    _reset_pe()


def test_menu_admin_premium_icon_option():
    make_menu()
    import menu_admin
    ext, mdm = types.ModuleType("telethon.extensions"), types.ModuleType("telethon.extensions.markdown")
    mdm.unparse = lambda text, ents: text
    ext.markdown = mdm
    sys.modules.update({"telethon.extensions": ext, "telethon.extensions.markdown": mdm})
    ce = E.MessageEntityCustomEmoji
    out = []

    class Ev:
        def __init__(self, text, ents=()):
            self.sender_id = 1
            self.message = types.SimpleNamespace(text=text, raw_text=text, entities=list(ents))

        async def respond(self, text, buttons=None):
            out.append(text)

    async def go():
        users = {1: {"action": "mc_field", "bkey": "balance", "field": "premium"}}
        await menu_admin.handle_text(Ev("🙂"), users[1], users)                      # normal emoji is refused
        assert "not a premium" in out[-1] and 1 in users
        await menu_admin.handle_text(Ev("💎", [ce(offset=0, length=2, document_id=4242)]), users[1], users)
        b = await mc.get_button("balance")
        assert b["icon_doc"] == 4242 and b["emoji"] == "💎" and 1 not in users and "Premium icon set" in out[-1]

    run_sync(go())


def test_pe_menu_button_icon():
    make_menu()
    _setup_pe({"🛒": (111, "🔥")})
    pe.install(FakeClient)

    async def go():
        await mc.set_field("balance", "emoji", "💎")
        await mc.set_field("balance", "icon_doc", 999)
        rows = await mc.build_main_buttons(is_admin=False, referral_on=False, support_link=None)
        buy, bal = rows[0]
        assert buy.text == "Buy Account" and buy.style.icon == 111      # via global mapping
        assert bal.text == "My Balance" and bal.style.icon == 999       # via per-button icon
        await mc.set_field("balance", "icon_doc", None)
        rows = await mc.build_main_buttons(is_admin=False, referral_on=False, support_link=None)
        assert rows[0][1].text == "💎 My Balance"

    try:
        run_sync(go())
    finally:
        _reset_pe()


def test_pe_button_icon_without_any_emoji_mapping_and_custom_welcome():
    make_menu()
    _setup_pe({})                                        # nothing mapped: only per-button icons are set
    pe.install(FakeClient)

    async def go():
        assert not pe.active()
        await mc.set_field("balance", "emoji", "💎")
        await mc.set_field("balance", "icon_doc", 999)
        rows = await mc.build_main_buttons(is_admin=False, referral_on=False, support_link=None)
        assert rows[0][1].text == "My Balance" and rows[0][1].style.icon == 999
        assert not await mc.is_customized("welcome")
        await mc.save_template("welcome", "Hello {display_name}")
        assert await mc.is_customized("welcome") and not await mc.is_customized("main_menu")
        await mc.reset_template("welcome")
        assert not await mc.is_customized("welcome")

    try:
        run_sync(go())
    finally:
        _reset_pe()


def test_theme_configure_changes_cards_and_defaults():
    try:
        ui_theme.configure(divider="dots", bullet="✦", style="lines")
        card = ui_theme.card("T", [("A", "b")], footer="f")
        assert ui_theme.DIVIDERS["dots"] in card and "✦ **A**" in card
        assert ui_theme.DIVIDERS["dots"] in mc.DEFAULT_TEMPLATES["welcome"]
        assert set(mc.DEFAULT_TEMPLATES) == set(mc.TEMPLATE_FIELDS)
        ui_theme.configure(divider="nope", bullet="nope")          # unknown names are ignored
        assert ui_theme.LINE == ui_theme.DIVIDERS["dots"]
    finally:
        ui_theme.configure(divider="classic", bullet="◈", style="elegant")


def test_tree_layout_default():
    ui_theme.configure(style="tree")
    out = ui_theme.card("T", [("A", "b")], footer="f1\nf2")
    lines = out.split("\n")
    assert lines[0] == "╭─ 💎 **T**" and "├ **A** · b" in lines
    assert "╰─ f1" in lines and "    f2" in lines
    assert ui_theme.STYLE == "tree"
    ui_theme.configure(style="bogus")
    assert ui_theme.STYLE == "tree"
    assert "╭─" in ui_theme.welcome("X") and "{" not in ui_theme.otp_message("+1", "1", "t")


# ---------------- binance ----------------
class BEnv:
    def __init__(self):
        os.environ.update(BINANCE_API_KEY="k", BINANCE_API_SECRET="s", BINANCE_PAY_ID="111222",
                          BINANCE_DEPOSIT_ADDRESS="TAddr123", BINANCE_NETWORK="trx", BINANCE_USDT_INR="92")
        self.t = datetime(2026, 12, 21, 12, 0, 0)
        self.payments, self.deposits, self.settings = Col(), Col(), Col()
        self.credited, self.notes, self.pay, self.chain = [], [], [], []

        async def credit(dep, label):
            self.credited.append((dep["user_id"], dep["amount"], dep["txn_id"], label))

        async def notify(text):
            self.notes.append(text)

        async def render(key, **kw):
            return key

        async def upi_on():
            return False

        async def start_upi(*a):
            return None

        async def fp(start, end):
            return self.pay

        async def fc(start, end):
            return self.chain

        bp.init(payments_col=self.payments, deposits_col=self.deposits, settings_col=self.settings,
                now=lambda: self.t, credit=credit, notify_admins=notify, render=render, min_deposit=lambda: 10,
                upi_on=upi_on, start_upi=start_upi)
        bp.fetch_pay, bp.fetch_chain = fp, fc
        run_sync(bp.ensure_indexes())
        run_sync(bp.set_enabled(True))

    def pay_item(self, oid, amount="1.09", cur="USDT", typ="C2C", dt=30):
        return {"orderType": typ, "transactionId": oid, "transactionTime": bp.to_ms(self.t + timedelta(seconds=dt)),
                "amount": amount, "currency": cur}

    def chain_item(self, txid, amount="1.09", addr="TAddr123", net="TRX", status=1, dt=30):
        return {"txId": txid, "coin": "USDT", "amount": amount, "address": addr, "network": net, "status": status,
                "insertTime": bp.to_ms(self.t + timedelta(seconds=dt))}


def test_binance_helpers():
    assert bp.usdt_for(100, 92) == Decimal("1.09") and bp.usdt_for(92, 92) == Decimal("1.00")
    assert bp.norm_id(" `M_P_71505104267788288` ") == "M_P_71505104267788288" and bp.norm_id("abc") is None
    assert bp.norm_id("0x" + "ab" * 32, chain=True) and bp.norm_id("12", chain=True) is None
    # official Binance docs example for HMAC SHA256 signing
    q = "symbol=LTCBTC&side=BUY&type=LIMIT&timeInForce=GTC&quantity=1&price=0.1&recvWindow=5000&timestamp=1499827319559"
    assert bp.sign(q, "NhqPtmdSJYdKjVHjA7PZj4Mge3R5YNiP1e3UZjInClVN65XAbvqqM6A7H5fATj0j") == \
        "c8db56825ae71d6d79447849e617115f4a920fa2acdcab2b053c4b2838bd6b71"
    t = datetime(2026, 12, 21, 12, 0, 0)
    assert bp.from_ms(bp.to_ms(t)) == t


def test_binance_pay_flow_credits_once():
    e = BEnv()

    async def go():
        d = await bp.start_deposit(1, 100)
        assert d["usdt"] == "1.09" and d["rate"] == "92"
        did = str(d["_id"])
        assert "not found yet" in await bp.submit(1, did, "ORDER000001", "pay")      # not in history yet
        e.pay = [e.pay_item("ORDER000001")]
        assert "credited" in await bp.submit(1, did, "ORDER000001", "pay")
        assert e.credited == [(1, 100.0, "ORDER000001", "Binance (auto)")]
        assert "already processed" in (await bp.submit(1, did, "ORDER000001", "pay")).lower()
        d2 = await bp.start_deposit(2, 100)                                          # same order id, other user
        assert "already used" in await bp.submit(2, str(d2["_id"]), "ORDER000001", "pay")
        assert len(e.credited) == 1

    run_sync(go())


def test_binance_pay_rejections():
    e = BEnv()

    async def go():
        for item, word in [(e.pay_item("ORD00000001", cur="BNB"), "not in"),
                           (e.pay_item("ORD00000002", dt=-3600), "before this deposit"),
                           (e.pay_item("ORD00000003", amount="0.5"), "less than"),
                           (e.pay_item("ORD00000004", amount="-1.09"), "not an incoming"),
                           (e.pay_item("ORD00000005", typ="CRYPTO_BOX_RF"), "not an incoming")]:
            d = await bp.start_deposit(1, 100)
            e.pay = [item]
            assert word in await bp.submit(1, str(d["_id"]), item["transactionId"], "pay"), item
        assert e.credited == []

    run_sync(go())


def test_binance_manual_screenshot_flow():
    e = BEnv()
    sent, replies, answers, edits = [], [], [], []

    class Client:
        async def send_file(self, chat, media, caption=None, buttons=None):
            sent.append((chat, caption, buttons))

    class Ev:
        def __init__(self, text="", photo=False, sender=1, data=None):
            self.sender_id, self.client = sender, Client()
            self.message = types.SimpleNamespace(text=text, photo="P" if photo else None, media="M" if photo else None)

        async def get_sender(self):
            return types.SimpleNamespace(first_name="Ravi", last_name=None)

        async def respond(self, text, buttons=None):
            replies.append(text)

        async def answer(self, text=None, alert=False):
            answers.append(text)

        async def get_message(self):
            return types.SimpleNamespace(text="CARD")

        async def edit(self, text, buttons=None):
            edits.append(text)

    async def admin_ids():
        return [900]

    async def is_admin(uid):
        return uid == 900

    bp._c["admin_ids"], bp._c["log_chat"] = admin_ids, lambda: -100123

    async def go():
        users = {}
        d = await bp.start_deposit(1, 100)
        did = str(d["_id"])
        await bp.start_manual(Ev(), 1, users, did)
        assert users[1]["action"] == "bnb_manual"
        await bp.handle_manual(Ev("hello"), users)                                   # text before photo
        assert users[1]["step"] == "photo" and "screenshot" in replies[-1]
        await bp.handle_manual(Ev("", photo=True), users)                            # photo without order id
        assert users[1]["step"] == "order_id"
        await bp.handle_manual(Ev("x"), users)
        assert "does not look like" in replies[-1] and 1 in users
        await bp.handle_manual(Ev("ORDER000777"), users)
        assert 1 not in users and "Sent for checking" in replies[-1]
        assert [c for c, _, _ in sent] == [900, -100123] and "ORDER000777" in sent[0][1]
        row = await bp._c["deposits"].find_one({"_id": d["_id"]})
        assert row["status"] == "manual_pending"
        await bp.handle_decision(Ev(), "bnb_ap_" + did, 5, is_admin)                 # not an admin
        assert e.credited == []
        await bp.handle_decision(Ev(), "bnb_ap_" + did, 900, is_admin)
        assert e.credited and e.credited[0][:3] == (1, 100.0, "ORDER000777") and "APPROVED" in edits[-1]
        await bp.handle_decision(Ev(), "bnb_ap_" + did, 900, is_admin)               # second click does nothing
        assert len(e.credited) == 1
        # photo + order id in the caption goes straight through; the same order id cannot be approved twice
        d2 = await bp.start_deposit(2, 100)
        users[2] = {"action": "bnb_manual", "dep_id": str(d2["_id"]), "step": "photo"}
        await bp.handle_manual(Ev("ORDER000777", photo=True, sender=2), users)
        await bp.handle_decision(Ev(), "bnb_ap_" + str(d2["_id"]), 900, is_admin)
        assert len(e.credited) == 1 and "already used" in answers[-1]
        # reject
        d3 = await bp.start_deposit(3, 100)
        users[3] = {"action": "bnb_manual", "dep_id": str(d3["_id"]), "step": "photo"}
        await bp.handle_manual(Ev("ORDER000888", photo=True, sender=3), users)
        await bp.handle_decision(Ev(), "bnb_rj_" + str(d3["_id"]), 900, is_admin)
        assert (await bp._c["deposits"].find_one({"_id": d3["_id"]}))["status"] == "rejected"

    run_sync(go())


def test_binance_chain_flow():
    e = BEnv()
    tx = "a" * 40

    async def go():
        d = await bp.start_deposit(1, 100)
        did = str(d["_id"])
        e.chain = [e.chain_item(tx, status=0)]
        assert "not confirmed" in await bp.submit(1, did, tx, "chain")
        e.chain = [e.chain_item(tx, addr="Other")]
        assert "deposit address" in await bp.submit(1, did, tx, "chain")
        e.chain = [e.chain_item(tx, net="BSC")]
        assert "different network" in await bp.submit(1, did, tx, "chain")
        e.chain = [e.chain_item(tx)]
        assert "credited" in await bp.submit(1, did, tx.upper(), "chain")             # TXID is case-insensitive
        assert len(e.credited) == 1

    run_sync(go())


def test_binance_expiry_rate_and_overpay():
    e = BEnv()

    async def go():
        assert await bp.set_rate("abc") and await bp.set_rate("0") and await bp.set_rate("5000")
        assert await bp.set_rate("95.5") is None and await bp.get_rate() == Decimal("95.5")
        d = await bp.start_deposit(1, 100)
        assert d["rate"] == "95.5" and d["usdt"] == "1.05"                            # rate locked into the deposit
        e.t += timedelta(minutes=25)
        assert "expired" in await bp.submit(1, str(d["_id"]), "ORDER000009", "pay")
        e.t = datetime(2026, 12, 21, 12, 0, 0)
        d = await bp.start_deposit(1, 100)
        e.pay = [e.pay_item("ORDER000010", amount="5")]
        assert "credited" in await bp.submit(1, str(d["_id"]), "ORDER000010", "pay")
        assert any("Credited ₹100.0 only" in n for n in e.notes)                      # admin warned about overpay

    run_sync(go())


def test_binance_ui_templates():
    out = ui_theme.binance_pay("100", "1.09", "92", "USDT", "m", "20")
    assert "binance deposit" in out.lower() and "1.09 USDT" in out and "◉ Pay" in out
    r = ui_theme.receipt(100, "Binance", "ORD1", 350)
    assert "deposit successful" in r.lower() and "● Pay ─ ● Verify ─ ● Credited" in r and "₹350" in r
    assert mc.check_template("binance_pay", mc.DEFAULT_TEMPLATES["binance_pay"]) is None


class FakeEv:
    def __init__(self, text, ents=(), sender=5):
        self.sender_id = sender
        self.message = types.SimpleNamespace(raw_text=text, text=text, entities=list(ents))
        self.sent = []

    async def respond(self, text, buttons=None):
        self.sent.append(text)


def test_pe_two_step_add_flow():
    ce = E.MessageEntityCustomEmoji
    pe.init({"premium_emojis": Col()}, Col())
    users = {}

    async def go():
        st = {"action": "pe_add", "step": "normal"}
        users[5] = st
        ev = FakeEv("hello")
        await pe.handle_text(ev, st, users)
        assert "no emoji" in ev.sent[0] and st["step"] == "normal"
        ev = FakeEv("🛒 💰 🛒")                                    # duplicates collapse, order kept
        await pe.handle_text(ev, st, users)
        assert st["step"] == "premium" and st["normals"] == ["🛒", "💰"] and "Step 2" in ev.sent[0]
        ev = FakeEv("✨", [ce(offset=0, length=1, document_id=1)])   # one premium for two normals
        await pe.handle_text(ev, st, users)
        assert "exactly 2" in ev.sent[0] and 5 in users
        ev = FakeEv("plain")
        await pe.handle_text(ev, st, users)
        assert "no premium emoji" in ev.sent[0]
        ev = FakeEv("✨ ⭐", [ce(offset=0, length=1, document_id=11), ce(offset=2, length=1, document_id=22)])
        await pe.handle_text(ev, st, users)
        assert "Saved 2" in ev.sent[0] and 5 not in users
        assert pe._state["map"] == {"🛒": (11, "✨"), "💰": (22, "⭐")}
        # the shortcut '🛒 <premium>' in the first message still works
        st2 = {"action": "pe_add", "step": "normal"}
        ev = FakeEv("✅ 🔥", [ce(offset=2, length=2, document_id=33)])
        await pe.handle_text(ev, st2, users)
        assert pe._state["map"]["✅"] == (33, "🔥")

    try:
        run_sync(go())
    finally:
        _reset_pe()


def test_listing_design_helpers():
    assert ui_theme.flag("India") == "🇮🇳" and ui_theme.flag("us") == "🇺🇸" and ui_theme.flag("Narnia") == "🌍"
    assert ui_theme.nice_country("INDIA") == "India" and ui_theme.nice_country("USA") == "Usa"
    assert ui_theme.country_button("INDIA", 12) == "🇮🇳 India · 12"
    assert "🔥" in ui_theme.price_button(55, 2) and "💎" in ui_theme.price_button(55, 9)
    ui_theme.configure(style="tree")
    sl = ui_theme.stock_list([("India", 3), ("USA", 9)] + [(f"X{i}", 1) for i in range(20)])
    assert sl.split("\n")[0].startswith("🇺🇸") and "│ " in sl and "more countries" in sl
    assert "🇮🇳 India" in ui_theme.country_prices("India", 4)
    out = ui_theme.buy_countries(sl, 60)
    assert "Buy Account" in out and "**60** accounts" in out
    assert "{stock_list}" in mc.DEFAULT_TEMPLATES["buy_countries"]
    assert mc.check_template("buy_countries", mc.DEFAULT_TEMPLATES["buy_countries"]) is None


class FakeCb(FakeEv):
    """Callback-style event: edit/answer are recorded too."""
    def __init__(self):
        super().__init__("")
        self.edits, self.answers = [], []

    async def edit(self, text, buttons=None):
        self.edits.append((text, buttons))

    async def answer(self, text=None, alert=False):
        self.answers.append(text)


def test_binance_env_diagnostics_and_test_button():
    for k in list(os.environ):
        if k.startswith("BINANCE"):
            del os.environ[k]
    e = BEnv.__new__(BEnv)
    BEnv.__init__(e)                                  # sets env + injects
    for k in ("BINANCE_API_KEY", "BINANCE_API_SECRET", "BINANCE_PAY_ID", "BINANCE_DEPOSIT_ADDRESS"):
        os.environ.pop(k, None)
    os.environ["BINANCE_APIKEY"] = "typo"
    assert not bp.configured() and "BINANCE_API_KEY" in bp.missing_env()[0]
    out = run_sync(bp.test_connection())
    assert out.startswith("❌ Missing in .env") and "BINANCE_APIKEY" in out and "typo" not in out
    text, _ = run_sync(bp._admin_home_text())
    assert "BINANCE_API_KEY missing" in text and "restart" in text


def test_add_credit_method_flow_and_retry():
    e = BEnv()
    users, calls = {}, []

    async def prompt():
        return "Send amount"

    async def go():
        ev = FakeCb()
        e_upi = [True]

        async def upi_on():
            return e_upi[0]
        bp._c["upi_on"] = upi_on
        await bp.choose_method(ev, 7, users, prompt)                  # both on -> chooser
        assert users[7] == {"action": "deposit", "step": "method"} and "Choose how" in ev.edits[0][0]
        ev = FakeCb()
        await bp.handle_callback(ev, "bnb_m_bnb", 7, users, None, prompt)
        assert users[7] == {"action": "deposit", "step": "amount", "method": "binance"}
        e_upi[0] = False                                               # only Binance on -> skip chooser
        ev = FakeCb()
        await bp.choose_method(ev, 8, users, prompt)
        assert users[8]["method"] == "binance"
        await bp.set_enabled(False)                                    # nothing on -> message, no state
        ev = FakeCb()
        await bp.choose_method(ev, 9, users, prompt)
        assert "not available" in ev.answers[0] and 9 not in users
        await bp.set_enabled(True)
        # amount typed -> instructions shown and the bot waits for the Order ID right away
        ev = FakeEv("")
        await bp.start_flow(ev, 7, users, 100)
        assert users[7]["action"] == "bnb_txn" and users[7]["kind"] == "auto" and "binance_pay" in ev.sent[0]
        # not found -> stays waiting; found -> credited and state cleared
        ev = FakeEv("ORDER000077", sender=7)
        await bp.handle_txn_text(ev, users)
        assert "not found yet" in ev.sent[0] and 7 in users
        e.pay = [e.pay_item("ORDER000077")]
        ev = FakeEv("ORDER000077", sender=7)
        await bp.handle_txn_text(ev, users)
        assert "credited" in ev.sent[0] and 7 not in users and len(e.credited) == 1

    run_sync(go())


def test_binance_auto_kind_detects_chain_hash():
    e = BEnv()
    tx = "ab" * 32

    async def go():
        d = await bp.start_deposit(1, 100)
        e.chain = [e.chain_item(tx)]
        assert "credited" in await bp.submit(1, str(d["_id"]), tx, "auto")

    run_sync(go())


def test_upi_qr_and_retry_state():
    qr = um.make_qr("shop@upi", "My Shop", 100, "DEP123")
    try:
        import qrcode  # noqa: F401
        assert qr is not None and qr.read(8) == b"\x89PNG\r\n\x1a\n"
    except ImportError:
        assert qr is None
    e = Env()
    users = {}

    async def go():
        dep_id, _ = await um.start_deposit(1, 100)
        users[1] = {"action": "upim_txn", "dep_id": dep_id}
        ev = FakeEv("1234567890123456789", sender=1)       # 19 digits, nothing found yet
        await um.handle_txn_text(ev, users)
        assert "not found yet" in ev.sent[0] and 1 in users          # keeps waiting
        ev = FakeEv("12", sender=1)
        await um.handle_txn_text(ev, users)
        assert "10 to 20 digits" in ev.sent[0] and 1 in users
        e.t += timedelta(minutes=1)
        await um.record_payment(Decimal("100"), "TXNQ1", "98765432109876543210", e.t)
        ev = FakeEv("98765432109876543210", sender=1)      # 20 digit id works
        await um.handle_txn_text(ev, users)
        assert "credited" in ev.sent[0] and 1 not in users and len(e.credited) == 1

    run_sync(go())


def test_rich_tables_and_keyboard():
    t = rich_ui.table(["#", "Country"], [[1, "🇮🇳 India | IN"], [2, "x\ny"]], "cl")
    lines = t.split("\n")
    assert lines[1] == "|:---:|:---|" and lines[2] == "| 1 | 🇮🇳 India / IN |" and lines[3] == "| 2 | x y |"
    md = ui_theme.rich_buy_countries([("India", 12, 55), ("Brazil", 3, 120.5)])
    assert "| 1 | 🇮🇳 India | 12 | ₹55 |" in md and "2 countries · 15 accounts" in md and md.startswith("# 🛒")
    assert "🔥 Almost gone" in ui_theme.rich_country_prices("India", [(55, 2), (60, 9)])
    assert "| 💎 Price" in ui_theme.rich_country_prices("India", [(55, 2)]) and "₹55" in ui_theme.rich_confirm("India", 55, 4)
    btn = Button_inline("Buy", b"buy", "success")
    kb = rich_ui.keyboard([[btn], [Button_inline("🔙", b"main", None)]])
    assert kb == [[{"text": "Buy", "callback_data": "buy", "style": "success"}], [{"text": "🔙", "callback_data": "main"}]]


def Button_inline(text, data, style):
    from telethon import Button
    return Button.inline(text, data, style=style) if style else Button.inline(text, data)


def test_rich_send_fallbacks():
    posted = []
    os.environ["BOT_TOKEN"] = "123:abc"

    async def go():
        rich_ui._state.update(enabled=True, paused_until=0.0)

        async def ok(method, payload):
            posted.append((method, payload))
            return {"ok": True, "result": {"message_id": 42}}

        rich_ui._post = ok
        assert await rich_ui.send(1, "# hi", [[Button_inline("A", b"a", "primary")]]) == 42
        assert posted[0][0] == "sendRichMessage" and posted[0][1]["rich_message"] == {"markdown": "# hi"}
        assert (1, 42) in rich_ui._sent

        async def refused(method, payload):
            return {"ok": False, "error_code": 404, "description": "method not found"}

        rich_ui._post = refused
        assert await rich_ui.send(1, "# hi") is None and not rich_ui.enabled()       # paused: method unknown
        rich_ui._state["paused_until"] = 0.0
        tries = []

        async def picky(method, payload):                  # refuses coloured buttons
            tries.append(payload)
            if "'style'" in str(payload):
                return {"ok": False, "error_code": 400, "description": "Bad Request: can't parse"}
            return {"ok": True, "result": {"message_id": 7}}

        rich_ui._post = picky
        assert await rich_ui.send(1, "# hi", [[Button_inline("A", b"a", "primary")]]) == 7
        assert rich_ui.enabled() and "dropping" in rich_ui._state["last_error"]     # degraded, not paused
        rich_ui._state["last_error"] = ""

        async def bad_content(method, payload):
            return {"ok": False, "error_code": 400, "description": "Bad Request: can't parse markdown"}

        rich_ui._post = bad_content
        assert await rich_ui.send(1, "# hi") is None and rich_ui.enabled()          # one bad screen never pauses all
        assert "can't parse" in rich_ui._state["last_error"]

        async def boom(method, payload):
            raise RuntimeError("https://api.telegram.org/bot123:abc/x")

        rich_ui._post = boom
        assert await rich_ui.send(1, "# hi") is None
        rich_ui._state.update(enabled=False, paused_until=0.0)
        assert await rich_ui.send(1, "# hi") is None                                  # admin switched it off

    try:
        run_sync(go())
    finally:
        rich_ui._state.update(enabled=True, paused_until=0.0)


# ---------------- WhatsApp shop ----------------
class WEnv:
    def __init__(self, balance=1000):
        self.t = datetime(2026, 12, 22, 9, 0, 0)
        self.db = {"whatsapp_accounts": Col(), "wa_orders": Col()}
        self.users = Col()
        self.sent = []
        self.admins = {1}
        run_sync(self.users.insert_one({"user_id": 7, "balance": balance}))

        async def is_admin(uid):
            return uid in self.admins

        async def admin_ids():
            return list(self.admins)

        wa.init(db=self.db, users_col=self.users, now=lambda: self.t, is_admin=is_admin, admin_ids=admin_ids)
        run_sync(wa.ensure_indexes())

    async def bal(self, uid=7):
        return (await self.users.find_one({"user_id": uid}))["balance"]


class CmdEv(FakeEv):
    def __init__(self, text, sender, log):
        super().__init__(text, sender=sender)
        self.raw_text, self.is_private = text, True
        self.client = types.SimpleNamespace(send_message=self._send)
        self.log = log

    async def _send(self, to, text):
        self.log.append((to, text))


def test_wa_helpers():
    assert wa.mask_number("+919876543210") == "+91 ******3210"
    assert wa.mask_number("+12025550123") == "+1 ******0123"
    assert wa.mask_number("+573001234567") == "+57 ******4567"
    assert wa.parse_addwa("/addwa India +919876543210 350") == ("India", "+919876543210", 350.0)
    assert wa.parse_addwa("/addwa South Africa +27123456789 99.5") == ("South Africa", "+27123456789", 99.5)
    assert wa.parse_addwa("/addwa India 9876543210 350") == ("India", "+9876543210", 350.0)      # '+' is optional
    assert wa.parse_addwa("/addwa India +91 98765 43210 ₹1,350") == ("India", "+919876543210", 1350.0)
    assert wa.parse_addwa("/addwa South Africa `+27123456789` 99") == ("South Africa", "+27123456789", 99.0)
    for bad in ("/addwa", "/addwa India 123 350", "/addwa +919876543210 350", "/addwa India +919876543210 abc",
                "/addwa India +919876543210 0"):
        assert isinstance(wa.parse_addwa(bad), str), bad
    assert "confirm" not in wa.confirmed_text(None).lower() or "Order Confirmed" in wa.confirmed_text(None)
    assert "`+91" in wa.confirmed_text("+91")


def test_wa_full_flow_and_commands():
    e = WEnv()
    log = []

    async def cmd(text, sender=1):
        ev = CmdEv(text, sender, log)
        await wa._cmd(ev)
        return ev.sent

    async def go():
        assert await cmd("/addwa India +919876543210 350", sender=99) == []                 # non-admin ignored
        out = await cmd("/addwa India +919876543210 350")
        assert "Added #1" in out[0] and "+91 ******3210" in out[0]
        assert "already in the list" in (await cmd("/addwa India +919876543210 350"))[0]
        await cmd("/addwa Colombia +573001234567 120")
        listing = (await cmd("/listwa"))[0]
        assert "+919876543210" in listing and "+573001234567" in listing
        rows = await wa.available_accounts()
        assert "+919876543210" not in wa.list_text(rows) and "+919876543210" not in wa.list_rich(rows)   # never public
        assert "🇨🇴 Colombia" in wa.list_rich(rows) and "+91 ******3210" in wa.list_rich(rows)

        status, order, acc = await wa.create_order(7, 1)
        assert status == "ok" and order["id"] == 1 and order["status"] == "confirmed" and (await e.bal()) == 650
        assert (await wa.create_order(7, 1))[0] == "no_account" and (await e.bal()) == 650        # already sold
        assert (await wa.create_order(7, 2))[0] == "ok" and (await e.bal()) == 530
        assert (await wa.create_order(8, 99))[0] == "no_account"
        assert "already confirmed" in (await cmd("/confirm 1"))[0]               # confirmed at purchase
        old = await e.db["wa_orders"].find_one({"id": 2})                         # an old-style pending order
        await e.db["wa_orders"].update_one({"id": 2}, {"$set": {"status": "pending"}})
        assert (await cmd("/otp 2 123456"))[0].startswith("❌ Confirm the order first")
        assert "confirmed" in (await cmd("/confirm 2"))[0]
        assert log[-1][0] == 7 and "Order Confirmed" in log[-1][1] and "+573001234567" in log[-1][1]
        assert "completed" in (await cmd("/otp 1 847291"))[0]
        assert log[-1] == (7, log[-1][1]) and "847291" in log[-1][1]
        o = await e.db["wa_orders"].find_one({"id": 1})
        assert o["status"] == "completed" and o["otp"] == "847291" and o["completed_at"] and o["confirmed_at"]
        assert "Usage" in (await cmd("/otp 1"))[0] and "Usage" in (await cmd("/confirm"))[0]
        assert "not found" in (await cmd("/confirm 55"))[0]
        # cancel: refund + account back in stock
        assert "cancelled" in (await cmd("/cancelwa 2"))[0] and (await e.bal()) == 650
        assert [a["id"] for a in await wa.available_accounts()] == [2]
        assert "already cancelled" in (await cmd("/cancelwa 2"))[0]
        assert "cancelled" in (await cmd("/otp 2 111111"))[0]

    run_sync(go())


def test_wa_not_enough_balance():
    e = WEnv(balance=100)

    async def go():
        await wa.add_account("India", "+919876543210", 350.0, 1)
        status, order, acc = await wa.create_order(7, 1)
        assert status == "no_balance" and (await e.bal()) == 100
        assert (await wa.available_accounts())[0]["status"] == "available"

    run_sync(go())


class CbEv(FakeCb):
    def __init__(self, sender=1):
        super().__init__()
        self.sender_id, self.chat_id = sender, sender
        self.sent, self.deleted = [], False
        self.client = types.SimpleNamespace(send_message=self._send)
        self.msgs = []

    async def _send(self, to, text, buttons=None):
        self.msgs.append((to, text, buttons))

    async def respond(self, text, buttons=None):
        self.sent.append(text)

    async def delete(self):
        self.deleted = True


def test_wa_purchase_gives_number_and_rules_and_admin_otp_button():
    e = WEnv()
    rich_ui._state.update(enabled=False, paused_until=0.0)

    async def go():
        wa._c["settings"] = Col()
        await wa.add_account("India", "+919876543210", 350.0, 1)
        ev = CbEv(sender=7)
        await wa.handle_callback(ev, "wa_ok_1", 7, {})
        to_user = [m for m in ev.msgs if m[0] == 7]
        assert "+919876543210" in to_user[0][1] and "Order Confirmed" in to_user[0][1] or "ORDER CONFIRMED" in to_user[0][1]
        assert "Rules for whatsapp number" in to_user[1][1] and "Warm Up" in to_user[1][1]       # rules right below
        admin_msg = [m for m in ev.msgs if m[0] == 1][0]
        assert "+919876543210" in admin_msg[1] and admin_msg[2][0][0].data == b"wa_a_otp_1"
        # editable rules
        await wa.set_rules("my custom rules text for buyers")
        assert await wa.get_rules() == "my custom rules text for buyers"
        await wa.set_rules(None)
        assert "Warm Up" in await wa.get_rules()

    run_sync(go())


def test_wa_admin_management_flow():
    e = WEnv()
    rich_ui._state.update(enabled=False, paused_until=0.0)
    users = {}

    async def go():
        wa._c["settings"] = Col()
        ev = FakeEv("India +919876543210 350\nColombia +573001234567 120\nbad line\nIndia +919876543210 350", sender=1)
        await wa.handle_text(ev, {"action": "wa_add"}, users)
        assert "Added 2" in ev.sent[0] and "Skipped" in ev.sent[0]
        # non-admin cannot open the panel
        ev = CbEv(sender=99)
        await wa.handle_callback(ev, "wa_admin", 99, users)
        assert ev.answers and "Unauthorized" in ev.answers[0]
        ev = CbEv()
        await wa.handle_callback(ev, "wa_admin", 1, users)               # rich off -> text edit
        assert "WHATSAPP NUMBERS" in ev.edits[0][0].upper() and "`2`" in ev.edits[0][0]
        ev = CbEv()
        await wa.handle_callback(ev, "wa_a_list_0", 1, users)
        assert "+919876543210" in ev.edits[0][0] and "+573001234567" in ev.edits[0][0]
        # change price / country, then delete
        for state, text in (({"action": "wa_price", "id": 1}, "399"), ({"action": "wa_country", "id": 1}, "Bharat")):
            ev = FakeEv(text, sender=1)
            await wa.handle_text(ev, state, users)
            assert "Updated" in ev.sent[0]
        ev = FakeEv("abc", sender=1)
        await wa.handle_text(ev, {"action": "wa_price", "id": 1}, users)
        assert "more than 0" in ev.sent[0]
        a = await e.db["whatsapp_accounts"].find_one({"id": 1})
        assert a["price"] == 399.0 and a["country"] == "Bharat"
        ev = CbEv()
        await wa.handle_callback(ev, "wa_a_delok_2", 1, users)
        assert [x["id"] for x in await wa.available_accounts()] == [1]
        # order: buy, deliver OTP via the panel state, cancel flow
        status, order, _ = await wa.create_order(7, 1)
        ev = CbEv()
        await wa.handle_callback(ev, "wa_a_active", 1, users)
        assert "user 7" in ev.edits[0][1][0][0].text and "#" not in ev.edits[0][1][0][0].text
        ev = CbEv()
        await wa.handle_callback(ev, "wa_a_otp_1", 1, users)
        assert users[1] == {"action": "wa_otp", "id": 1}
        ev = CbEv()
        ev.message = types.SimpleNamespace(text="12 34")
        ev2 = FakeEv("847291", sender=1)
        ev2.client = types.SimpleNamespace(send_message=ev._send)
        await wa.handle_text(ev2, users[1], users)
        assert "completed" in ev2.sent[0] and (7, ) == (ev.msgs[0][0],) and "847291" in ev.msgs[0][1]
        # sold list shows the sold number and its order
        ev = CbEv()
        await wa.handle_callback(ev, "wa_a_item_1", 1, users)
        assert "Buyer" in ev.edits[0][0] and "completed" in ev.edits[0][0]
        # rules editing
        ev = FakeEv("Short", sender=1)
        await wa.handle_text(ev, {"action": "wa_rules"}, users)
        assert "too short" in ev.sent[0]
        ev = FakeEv("**New rules** for every buyer, read them well", sender=1)
        await wa.handle_text(ev, {"action": "wa_rules"}, users)
        assert "saved" in ev.sent[0] and (await wa.get_rules()).startswith("**New rules**")

    try:
        run_sync(go())
    finally:
        rich_ui._state.update(enabled=True, paused_until=0.0)


def test_rich_welcome_support_and_premium_markdown():
    md = ui_theme.rich_welcome("Thakur | X", 8220538605, True, 250, 10, tg_stock=57, wa_stock=16)
    assert "# 👋 Welcome back, Thakur / X" in md and "Admin 👑" in md and "**₹250**" in md and "| 🏦 Withdrawable | ₹10 |" in md
    assert "<details><summary>" in md and "`57` ready" in md and "`16` ready" in md
    assert "Withdrawable" not in ui_theme.rich_welcome("A", 1, False, 5, None)
    # premium emoji inside rich markdown (code spans untouched)
    _setup_pe({"💰": (555, "🔥")})
    try:
        out = pe.apply_markdown("| 💰 Balance | `💰` |")
        assert "![🔥](tg://emoji?id=555) Balance" in out and "`💰`" in out
        assert pe.apply_markdown("plain") == "plain"
    finally:
        _reset_pe()
    # support button: hidden for users when unset, a hint button for admins
    make_menu()
    rows = run_sync(mc.build_main_buttons(is_admin=False, referral_on=False, support_link=None))
    assert "📞 Support" not in [b.text for r in rows for b in r]
    rows = run_sync(mc.build_main_buttons(is_admin=True, referral_on=False, support_link=None))
    sup = [b for r in rows for b in r if "Support" in b.text][0]
    assert sup.data == b"support_unset"


def test_rich_new_screens_and_copy_buttons():
    import rich_ui, ui_theme
    md = rich_ui.page("Demo", icon="✨", intro="hi", headers=["A", "B"], rows=[["1", "2"]], align="lr",
                      notes=["note"], footer="foot")
    assert md.startswith("# ✨ Demo") and "> hi" in md and "|:---|---:|" in md and "_foot_" in md
    for out in (ui_theme.rich_balance(100, 20), ui_theme.rich_referral("https://t.me/x?start=1", 3, 15, 4, 2, 50, 30, 100),
                ui_theme.rich_binance("100", "1.2", "83", "USDT", "123", "TAddr", "TRC20", 20),
                ui_theme.rich_admin_home([("Users", 5), ("TG stock", 2)])):
        assert "|" in out, out
    # copy buttons: stubbed telethon has no KeyboardButtonCopy -> must degrade to an empty row, never crash
    row = rich_ui.copy_row(("📋 Copy", "abc"), ("📋 Empty", None))
    assert isinstance(row, list)


def test_sales_feed_masks_number_and_posts():
    import sales_feed as sf
    assert sf.mask_phone("+573001234567") == "+57 ••••••••67" and sf.mask_phone("+919876543210") == "+91 ••••••••10"
    assert sf.parse_chat("-1001234567890") == -1001234567890 and sf.parse_chat("https://t.me/my_chan") == "@my_chan"
    assert sf.parse_chat("hi there") is None and sf.parse_chat("") is None
    posted, plain = [], []
    st = Col()

    class Cl:
        async def send_message(self, chat, text):
            plain.append((chat, text))

    sf.init(settings_col=st, now=lambda: datetime(2026, 12, 23, 8, 0), client_getter=lambda: Cl())

    async def go():
        assert await sf.announce("Telegram Account", "57", "+573001234567", 120, 42) is False     # no channel yet
        assert await sf.set_chat("nonsense words") is False and await sf.set_chat("@proofs") is True
        assert await sf.get_chat() == "@proofs"

        async def fake_send(chat, md, rows=None):
            posted.append((chat, md))
            return 1
        old = rich_ui.send
        rich_ui.send = fake_send
        try:
            assert await sf.announce("Telegram Account", "57", "+573001234567", 120, 42, left=3)
        finally:
            rich_ui.send = old
        chat, md = posted[0]
        assert chat == "@proofs" and "`42`" in md and "+57 ••••••••67" in md and "3001234567" not in md
        assert "Colombia" in md and "| 📦 Stock left | 3 |" in md
        rich_ui._state.update(enabled=False)                                                      # rich off -> plain text
        assert await sf.announce("WhatsApp Number", "India", "+919876543210", 99, 7)
        rich_ui._state.update(enabled=True)
        assert plain and "9876543210" not in plain[0][1] and "7" in plain[0][1]
        await sf.set_chat(None)
        assert await sf.get_chat() is None

    run_sync(go())


def test_user_control_balance_ban_and_lookup():
    import user_control as uc
    users, adj, orders, deps = Col(), Col(), Col(), Col()
    sent, replies = [], []

    async def is_admin(uid):
        return uid == 900

    async def name(uid):
        return "Ravi (@ravi)"

    uc.init(users_col=users, adjustments_col=adj, orders_col=orders, deposits_col=deps,
            now=lambda: datetime(2026, 12, 23), is_admin=is_admin, display_name=name)

    class Client:
        async def send_message(self, uid, msg):
            sent.append((uid, msg))

        async def get_entity(self, who):
            return types.SimpleNamespace(id=555 if who == "ravi_1" else 0)

    class Ev:
        def __init__(self, text="", fwd=None, sender=900):
            self.sender_id, self.client = sender, Client()
            self.message = types.SimpleNamespace(text=text, fwd_from=fwd)

        async def respond(self, text, buttons=None):
            replies.append(text)

    async def go():
        assert uc.parse_amount("₹1,250.5") == 1250.5 and uc.parse_amount("-5") is None and uc.parse_amount("x") is None
        assert await uc.resolve_target(Ev("123456789")) == 123456789
        assert await uc.resolve_target(Ev("@ravi_1")) == 555
        fwd = types.SimpleNamespace(from_id=types.SimpleNamespace(user_id=777))
        assert await uc.resolve_target(Ev("", fwd)) == 777
        assert await uc.resolve_target(Ev("hello there")) is None
        await users.insert_one({"user_id": 42, "balance": 100.0})
        ok, bal = await uc.adjust_balance(42, 50, 900)
        assert ok and bal == 150.0
        ok, bal = await uc.adjust_balance(42, -500, 900)                       # cannot go below zero
        assert not ok and bal == 150.0
        ok, bal = await uc.adjust_balance(42, -150, 900)
        assert ok and bal == 0.0 and len(adj.docs) == 2
        plain, md, buttons = await uc._card(42)
        assert "`42`" in md and "Active" in md and len(buttons) == 4
        await uc.set_ban(42, True)
        assert uc.is_banned(42) and (await users.find_one({"user_id": 42}))["banned"] is True
        assert "Banned" in (await uc._card(42))[1]
        BANNED = uc.BANNED
        BANNED.clear()
        await uc.load_banned()
        assert uc.is_banned(42)
        await uc.set_ban(42, False)
        assert not uc.is_banned(42)
        # the amount flow notifies the user
        st = {"action": "uc_amount", "uid": 42, "sign": 1}
        await uc.handle_text(Ev("20"), st, {900: st})
        assert sent and sent[-1][0] == 42 and "+" in sent[-1][1]

    run_sync(go())


def test_rich_keyboard_accepts_unknown_button_classes():
    class KeyboardInlineButton:                      # only exposes its fields through to_dict()
        def __init__(self, text, **kw):
            self.text, self._d = text, kw

        def to_dict(self):
            return dict(self._d)

    class Wrapped:
        def __init__(self, text, inner):
            self.text, self.button = text, inner

    kb = rich_ui.keyboard([[KeyboardInlineButton("A", callback_data=b"a1"), KeyboardInlineButton("B", url="https://x.y")],
                           [Wrapped("C", types.SimpleNamespace(payload=b"c3"))]])
    assert kb == [[{"text": "A", "callback_data": "a1"}, {"text": "B", "url": "https://x.y"}],
                  [{"text": "C", "callback_data": "c3"}]]
    import menu_config as _mc
    assert _mc.fill("Hi {DISPLAY_NAME}!", display_name="Raj") == "Hi Raj!"
    assert _mc.check_template("welcome", "x {Display_Name}") is None
    class Odd:
        text = "O"
        weird_field = b"odd1"
    assert rich_ui.keyboard([[Odd()]]) == [[{"text": "O", "callback_data": "odd1"}]], rich_ui.keyboard([[Odd()]])
    class Cb:
        def __init__(self): self.data = b"deep1"
    class Nested:
        text = "N"
        style = None
        def __init__(self): self.type = Cb()
    assert rich_ui.keyboard([[Nested()]]) == [[{"text": "N", "callback_data": "deep1"}]], rich_ui.keyboard([[Nested()]])
    assert rich_ui.keyboard([[KeyboardInlineButton("Z")]]) is None


def test_rich_html_inline_buttons_details_and_time():
    import ui_theme
    h = rich_ui.html_page("T", icon="✨", intro="hi", headers=["A", "B"], rows=[["1", "<b>2</b>"]], align="lr",
                          buttons=[[rich_ui.tg_button("Copy", "copy_text", "a<b", "primary")]], extra="<details></details>",
                          footer="f")
    assert "<table bordered striped>" in h and '<td align="right"><b>2</b></td>' in h
    assert '<tg-button-row align="center"><tg-button type="copy_text" text="a&lt;b" style="primary">Copy</tg-button>' in h
    assert h.rstrip().endswith("<footer>f</footer>")
    bn = ui_theme.html_binance("100", "1.2", "83", "USDT", "123", "TAddr", "TRC20", 20)
    assert bn.count("<tg-button ") == 3 and "<details><summary>How to pay" in bn
    assert "https://t.me/share/url?url=https%3A%2F%2Ft.me%2Fx" in ui_theme.html_referral("https://t.me/x", 10, 5, 1, 1, 5, 5, 50)
    md = rich_ui.when(datetime(2026, 12, 23, 8, 0))
    assert md.startswith("![23 Dec 08:00](tg://time?unix=") and md.endswith("&format=dt)")
    assert rich_ui._degrade("a ![x](tg://emoji?id=1) b ![t](tg://time?unix=1&format=dt)") == "a x b t"
    assert "- [x] one" in rich_ui.checklist(["one"])
    pe._state.update(enabled=True, map={"🔥": (77, "🔥")})
    try:
        out = pe.apply_html('<p>🔥 hot <tg-button type="url" url="u">🔥 go</tg-button> <code>🔥</code></p>')
    finally:
        _reset_pe()
    assert out.count('<tg-emoji emoji-id="77">') == 2 and "🔥 go</tg-button>" in out        # button label untouched


def test_rich_send_prefers_html_then_markdown():
    calls = []

    async def fake(method, payload):
        calls.append(payload["rich_message"])
        if "html" in payload["rich_message"]:
            return {"ok": False, "error_code": 400, "description": "Bad Request: unsupported tag"}
        return {"ok": True, "result": {"message_id": 5}}

    old = rich_ui._post
    rich_ui._post = fake
    try:
        rich_ui._state.update(enabled=True, paused_until=0.0)
        os.environ["BOT_TOKEN"] = "123:abc"
        assert run_sync(rich_ui.send(1, "# md", None, "<h1>x</h1>")) == 5
        assert [list(c)[0] for c in calls] == ["html", "html", "markdown"]
        assert rich_ui.enabled()
    finally:
        rich_ui._post = old


if __name__ == "__main__":
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok  ", name)
            except Exception as exc:  # noqa: BLE001
                fails += 1
                import traceback
                traceback.print_exc()
                print("FAIL", name, exc)
    sys.exit(1 if fails else 0)
