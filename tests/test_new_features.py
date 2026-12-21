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
    mods["telethon.errors"].MessageNotModifiedError = type("MessageNotModifiedError", (Exception,), {})
    sys.modules.update(mods)

from bson import ObjectId  # noqa: E402
from pymongo.errors import DuplicateKeyError  # noqa: E402

import menu_config as mc  # noqa: E402
import premium_emoji as pe  # noqa: E402
import ui_theme  # noqa: E402
import upi_mail as um  # noqa: E402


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
        self._check(new, skip=d)
        d.update(upd.get("$set", {}))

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
    assert um.valid_utr(" ab123456 ") == "AB123456"
    assert um.valid_utr("12 34") is None and um.valid_utr("abc") is None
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
                            ["👥 Referral Program", "⚙️ Admin Panel"], ["📞 Support"]]
    rows = run_sync(mc.build_main_buttons(is_admin=False, referral_on=False, support_link=None))
    assert labels(rows) == [["🛒 Buy Account", "💰 My Balance"], ["💳 Deposit", "📜 Order History"]]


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
        assert labels(rows) == [["💰 My Balance", "🔥 Get Number", "💳 Deposit"], ["Rules"]]
        assert rows[0][1].kw == {"style": "danger"}
        assert rows[1][0].data == f"cbtn_{key}".encode()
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
        ui_theme.configure(divider="classic", bullet="▸", style="tree")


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
