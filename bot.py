import os
import re
import sys
import io
import tempfile
import asyncio
import logging
import random
import time
import aiohttp
from datetime import datetime, timezone, timedelta

IST = timezone(timedelta(hours=5, minutes=30))

def now_ist():
    """Current time in IST, returned as a naive datetime so it stays
    comparable/sortable with existing datetime fields already in MongoDB."""
    return datetime.now(IST).replace(tzinfo=None)
from dotenv import load_dotenv
from telethon import TelegramClient, events, Button, functions
from telethon.sessions import StringSession
from telethon.errors import (
    SessionPasswordNeededError,
    UserNotParticipantError,
    ChatAdminRequiredError,
    ChannelPrivateError,
    AccessTokenInvalidError,
    MessageNotModifiedError
)
from motor.motor_asyncio import AsyncIOMotorClient
import qrcode
from bson import ObjectId
from account_manager import AccountManager
import secure_store
import ui_theme
import menu_config
import menu_admin
import upi_mail
import binance_pay
import sales_feed
import user_control
import rich_ui
import wa_shop
import premium_emoji

# ---------- .env LOAD ----------
load_dotenv()

API_ID = int(os.getenv("API_ID", "0").strip())
API_HASH = os.getenv("API_HASH", "").strip()
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
MONGO_URL = os.getenv("MONGO_URL", "mongodb://localhost:27017").strip()
ADMIN_IDS = [int(x.strip()) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()]
UPI_ID = os.getenv("UPI_ID", "").strip()
PAYEE_NAME = os.getenv("PAYEE_NAME", "").strip()
DEFAULT_PRICE = float(os.getenv("DEFAULT_PRICE", "50").strip())
REFERRAL_BONUS_PERCENT = float(os.getenv("REFERRAL_BONUS_PERCENT", "10").strip())
REFERRAL_BONUS_MAX = float(os.getenv("REFERRAL_BONUS_MAX", "5").strip())
MIN_DEPOSIT = float(os.getenv("MIN_DEPOSIT", "10").strip())



LOGS_CHANNEL_ID = os.getenv("LOGS_CHANNEL_ID", "").strip()
if LOGS_CHANNEL_ID:
    try:
        LOGS_CHANNEL_ID = int(LOGS_CHANNEL_ID)
    except ValueError:
        LOGS_CHANNEL_ID = None
        logging.warning("LOGS_CHANNEL_ID is not a valid integer, logs disabled.")
else:
    LOGS_CHANNEL_ID = None


# ---------- SINGLE BOT CONTEXT ----------
BOT_DISPLAY_NAME = os.getenv("BOT_DISPLAY_NAME", "OTP Shop Bot").strip()

def master_ctx() -> dict:
    return {
        "scope_id": "master",
        "owner_id": None,
        "display_name": BOT_DISPLAY_NAME,
        "admin_ids": ADMIN_IDS,
        "client": bot,
        "is_franchise": False,
    }

def ctx() -> dict:
    return master_ctx()

def set_ctx_from_event(event):
    return master_ctx()

FORCE_JOIN_SINGLE = os.getenv("FORCE_JOIN_CHAT_ID", "").strip()
FORCE_JOIN_LIST_RAW = os.getenv("FORCE_JOIN_CHAT_IDS", "").strip()
if FORCE_JOIN_LIST_RAW:
    RAW_CHAT_IDS = [x.strip() for x in FORCE_JOIN_LIST_RAW.split(",") if x.strip()]
elif FORCE_JOIN_SINGLE:
    RAW_CHAT_IDS = [FORCE_JOIN_SINGLE]
else:
    RAW_CHAT_IDS = []

async def get_force_join_channels() -> list:
    setting = await settings_col.find_one({"key": "force_join_channels"})
    if setting is not None:
        return setting.get("value", [])
    return RAW_CHAT_IDS

async def set_force_join_channels(channels: list):
    await settings_col.update_one(
        {"key": "force_join_channels"},
        {"$set": {"value": channels, "updated_at": now_ist()}},
        upsert=True
    )

if not all([API_ID, API_HASH, BOT_TOKEN, ADMIN_IDS]):
    raise ValueError("❌ .env file incomplete! Check API_ID, API_HASH, BOT_TOKEN, ADMIN_IDS")

# Fail fast if the database-encryption key is missing/invalid.
secure_store.require_key()

logging.basicConfig(level=logging.INFO)

# ---------- MongoDB Setup ----------
mongo_client = AsyncIOMotorClient(MONGO_URL)
MONGO_DB_NAME = os.getenv("MONGO_DB_NAME", "otp_bot").strip() or "otp_bot"
db = mongo_client[MONGO_DB_NAME]

class SimpleCollection:
    """Small Motor wrapper kept for compatibility with existing bot code."""
    def __init__(self, collection):
        self._col = collection

    async def find_one(self, filt=None, *args, **kwargs):
        return await self._col.find_one(filt or {}, *args, **kwargs)

    def find(self, filt=None, *args, **kwargs):
        return self._col.find(filt or {}, *args, **kwargs)

    async def count_documents(self, filt=None, *args, **kwargs):
        return await self._col.count_documents(filt or {}, *args, **kwargs)

    async def insert_one(self, doc, *args, **kwargs):
        return await self._col.insert_one(dict(doc), *args, **kwargs)

    async def update_one(self, filt, update, *args, **kwargs):
        return await self._col.update_one(filt, update, *args, **kwargs)

    async def delete_one(self, filt, *args, **kwargs):
        return await self._col.delete_one(filt, *args, **kwargs)

    def aggregate(self, pipeline, *args, **kwargs):
        return self._col.aggregate(list(pipeline), *args, **kwargs)

    def distinct(self, key, filt=None, *args, **kwargs):
        return self._col.distinct(key, filt or {}, *args, **kwargs)

    def __getattr__(self, name):
        """Anything not wrapped above (find_one_and_update, update_many, create_index ...) goes to Motor itself."""
        if name.startswith("__") or name == "_col":
            raise AttributeError(name)
        return getattr(self._col, name)

_raw_accounts_col = db['accounts']
# Sessions + 2FA passwords are encrypted at rest (see secure_store.py).
accounts_col = secure_store.EncryptedCollection(_raw_accounts_col)
menu_config.init(db)
users_col = SimpleCollection(db['users'])
orders_col = SimpleCollection(db['orders'])
deposits_col = SimpleCollection(db['deposits'])
settings_col = SimpleCollection(db['settings'])
withdrawals_col = SimpleCollection(db['withdrawals'])
balance_adjustments_col = SimpleCollection(db['balance_adjustments'])


async def ensure_database_schema():
    """Make the selected DB compatible with this sale build.

    Older databases may contain a UNIQUE index named userId_1 from a previous
    schema, while this bot correctly stores Telegram IDs as user_id. That old
    index treats every new document as userId=null and causes E11000 after the
    first insert. Remove only that incompatible legacy index and create the
    current sparse unique index.
    """
    raw_users = db["users"]

    try:
        indexes = await raw_users.index_information()

        for index_name, info in indexes.items():
            keys = info.get("key", [])
            # PyMongo may expose this as [('userId', 1)] or SON-like pairs.
            if (
                index_name != "_id_"
                and len(keys) == 1
                and keys[0][0] == "userId"
            ):
                logging.warning(
                    "Removing incompatible legacy users index %s (%s)",
                    index_name,
                    keys,
                )
                await raw_users.drop_index(index_name)

        # If old documents used userId, copy that value to user_id so an
        # existing DB can still be reused without losing those user records.
        legacy_cursor = raw_users.find(
            {
                "user_id": {"$exists": False},
                "userId": {"$exists": True, "$ne": None},
            },
            {"_id": 1, "userId": 1},
        )
        async for legacy_user in legacy_cursor:
            try:
                await raw_users.update_one(
                    {
                        "_id": legacy_user["_id"],
                        "user_id": {"$exists": False},
                    },
                    {"$set": {"user_id": legacy_user["userId"]}},
                )
            except Exception as e:
                logging.warning(
                    "Could not migrate legacy user document %s: %s",
                    legacy_user.get("_id"),
                    e,
                )

        # Current schema: one bot-user document per Telegram user_id.
        # sparse=True also keeps unrelated/legacy documents from blocking startup.
        await raw_users.create_index(
            [("user_id", 1)],
            unique=True,
            sparse=True,
            name="user_id_1",
        )

        logging.info("✅ MongoDB schema verified for database '%s'.", MONGO_DB_NAME)

    except Exception as e:
        # Do not hide the error: if DB permissions do not allow index changes,
        # show an actionable message rather than failing later on /start.
        logging.error(
            "❌ MongoDB schema verification failed for '%s': %s",
            MONGO_DB_NAME,
            e,
        )
        raise


# ---------- BOT INSTANCE ----------
import hashlib
session_name = "bot_session_" + hashlib.md5(BOT_TOKEN.encode()).hexdigest()[:8]
bot = TelegramClient(session_name, API_ID, API_HASH)

# ---------- STATE MACHINE ----------
user_states = {}
pending_otp_requests = {}

# ---------- Bot Username Cache ----------
_bot_username_cache: dict = {}

async def get_bot_username():
    client = ctx()['client']
    if client not in _bot_username_cache:
        me = await client.get_me()
        _bot_username_cache[client] = me.username
    return _bot_username_cache[client]

# ---------- SETTINGS HELPERS ----------
def normalize_support_link(value: str):
    """Normalize/validate URLs used in Telegram URL buttons."""
    raw = str(value or "").strip()
    if not raw:
        return None

    if raw.startswith("@") and len(raw) > 1:
        raw = f"https://t.me/{raw[1:]}"
    elif re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{4,31}", raw):      # bare username: vaultsupport
        raw = f"https://t.me/{raw}"
    elif raw.lower().startswith("t.me/"):
        raw = "https://" + raw

    if not (raw.startswith("https://") or raw.startswith("http://")):
        return None

    try:
        from urllib.parse import urlparse
        parsed = urlparse(raw)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return None
        if any(ch.isspace() for ch in raw):
            return None
    except Exception:
        return None

    return raw


async def get_support_link():
    setting = await settings_col.find_one({"key": "support_link"})
    raw = setting.get("value") if setting else os.getenv("SUPPORT_LINK", "").strip()
    normalized = normalize_support_link(raw)

    if raw and not normalized:
        logging.warning("Ignoring invalid support link: %r", raw)

    return normalized


async def set_support_link(link: str):
    normalized = normalize_support_link(link)
    if not normalized:
        raise ValueError("Invalid support link")

    await settings_col.update_one(
        {"key": "support_link"},
        {"$set": {"value": normalized, "updated_at": now_ist()}},
        upsert=True
    )

async def get_upi_id() -> str:
    setting = await settings_col.find_one({"key": "upi_id"})
    if setting:
        return setting.get("value", "")
    return os.getenv("UPI_ID", "").strip()

async def set_upi_id(value: str):
    await settings_col.update_one(
        {"key": "upi_id"},
        {"$set": {"value": value, "updated_at": now_ist()}},
        upsert=True
    )

async def get_payee_name() -> str:
    setting = await settings_col.find_one({"key": "payee_name"})
    if setting:
        return setting.get("value", "")
    return os.getenv("PAYEE_NAME", "").strip()

async def set_payee_name(value: str):
    await settings_col.update_one(
        {"key": "payee_name"},
        {"$set": {"value": value, "updated_at": now_ist()}},
        upsert=True
    )


async def set_runtime_setting(key: str, value):
    global DEFAULT_PRICE, MIN_DEPOSIT, BOT_DISPLAY_NAME, LOGS_CHANNEL_ID

    await settings_col.update_one(
        {"key": key},
        {"$set": {"value": value, "updated_at": now_ist()}},
        upsert=True
    )

    if key == "default_price":
        DEFAULT_PRICE = float(value)
    elif key == "min_deposit":
        MIN_DEPOSIT = float(value)
    elif key == "bot_display_name":
        BOT_DISPLAY_NAME = str(value).strip() or "OTP Shop Bot"
    elif key == "logs_channel_id":
        raw = str(value).strip()
        if not raw:
            LOGS_CHANNEL_ID = None
        else:
            try:
                LOGS_CHANNEL_ID = int(raw)
            except ValueError:
                LOGS_CHANNEL_ID = raw


async def load_runtime_settings():
    global DEFAULT_PRICE, MIN_DEPOSIT, BOT_DISPLAY_NAME, LOGS_CHANNEL_ID

    for key in ("default_price", "min_deposit", "bot_display_name", "logs_channel_id"):
        doc = await settings_col.find_one({"key": key})
        if not doc:
            continue
        value = doc.get("value")
        try:
            if key == "default_price":
                DEFAULT_PRICE = float(value)
            elif key == "min_deposit":
                MIN_DEPOSIT = float(value)
            elif key == "bot_display_name":
                BOT_DISPLAY_NAME = str(value).strip() or "OTP Shop Bot"
            elif key == "logs_channel_id":
                raw = str(value).strip()
                if not raw:
                    LOGS_CHANNEL_ID = None
                else:
                    try:
                        LOGS_CHANNEL_ID = int(raw)
                    except ValueError:
                        LOGS_CHANNEL_ID = raw
        except Exception as e:
            logging.warning("Invalid saved setting %s=%r: %s", key, value, e)


# ---------- DYNAMIC ADMINS ----------
# ADMIN_IDS from .env are permanent "founding" admins (can't be removed here).
# Anyone else can be added/removed live, from inside the bot, no .env edit or
# restart needed. Stored in settings_col.
async def get_dynamic_admin_ids() -> list:
    setting = await settings_col.find_one({"key": "dynamic_admins"})
    return setting.get("value", []) if setting else []

async def add_dynamic_admin(uid: int):
    ids = await get_dynamic_admin_ids()
    if uid not in ids:
        ids.append(uid)
        await settings_col.update_one(
            {"key": "dynamic_admins"},
            {"$set": {"value": ids, "updated_at": now_ist()}},
            upsert=True
        )

async def remove_dynamic_admin(uid: int):
    ids = await get_dynamic_admin_ids()
    if uid in ids:
        ids.remove(uid)
        await settings_col.update_one(
            {"key": "dynamic_admins"},
            {"$set": {"value": ids, "updated_at": now_ist()}},
            upsert=True
        )

async def is_admin(user_id: int) -> bool:
    if user_id in ctx()['admin_ids']:
        return True
    return user_id in await get_dynamic_admin_ids()

async def get_all_admin_ids() -> list:
    """Founding admins plus dynamically added admins, deduped."""
    return list(set(ctx()['admin_ids']) | set(await get_dynamic_admin_ids()))

async def get_min_withdrawal():
    setting = await settings_col.find_one({"key": "min_withdrawal"})
    if setting:
        return float(setting.get("value", 10.0))
    return 10.0

async def set_min_withdrawal(value: float):
    await settings_col.update_one(
        {"key": "min_withdrawal"},
        {"$set": {"value": value, "updated_at": now_ist()}},
        upsert=True
    )

async def get_referral_bonus_percent() -> float:
    setting = await settings_col.find_one({"key": "referral_bonus_percent"})
    if setting:
        return float(setting.get("value", REFERRAL_BONUS_PERCENT))
    return REFERRAL_BONUS_PERCENT

async def is_referral_enabled() -> bool:
    setting = await settings_col.find_one({"key": "referral_enabled"})
    if setting is not None:
        return bool(setting.get("value", True))
    return True

async def set_referral_enabled(value: bool):
    await settings_col.update_one(
        {"key": "referral_enabled"},
        {"$set": {"value": value, "updated_at": now_ist()}},
        upsert=True
    )

async def get_referral_bonus_max() -> float:
    setting = await settings_col.find_one({"key": "referral_bonus_max"})
    if setting:
        return float(setting.get("value", REFERRAL_BONUS_MAX))
    return REFERRAL_BONUS_MAX

async def set_referral_bonus_percent(value: float):
    await settings_col.update_one(
        {"key": "referral_bonus_percent"},
        {"$set": {"value": value, "updated_at": now_ist()}},
        upsert=True
    )

async def set_referral_bonus_max(value: float):
    await settings_col.update_one(
        {"key": "referral_bonus_max"},
        {"$set": {"value": value, "updated_at": now_ist()}},
        upsert=True
    )

# ---------- LOGS CHANNEL HELPER ----------
def mask_phone(phone: str) -> str:
    """Show only the first 2 and last 2 digits when a masked view is needed."""
    phone = str(phone)
    if len(phone) <= 4:
        return "*" * len(phone)
    return phone[:2] + "*" * (len(phone) - 4) + phone[-2:]

async def get_display_name(user_id: int) -> str:
    """Fetch a readable 'Name (@username)' string for logs, falling back to the raw ID."""
    try:
        entity = await ctx()['client'].get_entity(user_id)
        name = entity.first_name or "Unknown"
        if entity.username:
            return f"{name} (@{entity.username})"
        return name
    except Exception:
        return str(user_id)

async def send_inactive_account_admin_notice(account_doc, reason: str = "Session inactive"):
    """Notify admins with quick actions for an inactive stock account."""
    if not account_doc:
        return

    acc_id = account_doc.get("_id")
    phone = account_doc.get("phone", "N/A")
    country = account_doc.get("country", "N/A")
    price = account_doc.get("price", DEFAULT_PRICE)

    tg_name = str(account_doc.get("tg_name") or "Unknown")
    text = (
        f"⚠️ **Inactive Stock Detected**\n\n"
        f"📱 Number: `{phone}`\n"
        f"👤 Name: **{tg_name}**\n"
        f"🌍 Country: `{country}`\n"
        f"💰 Price: `₹{price}`\n"
        f"❌ Reason: `{str(reason)[:160]}`\n\n"
        "Choose an action:"
    )

    buttons = [
        [Button.inline("♻️ Replace Session", f"inactive_replace_{acc_id}", style="primary")],
        [Button.inline("🗑️ Remove From Stock", f"inactive_remove_{acc_id}", style="danger")],
    ]

    for admin_id in await get_all_admin_ids():
        try:
            await bot.send_message(admin_id, text, buttons=buttons, parse_mode="markdown")
        except Exception as e:
            logging.error(f"Could not send inactive-stock action to {admin_id}: {e}")


async def notify_otp_sent_to_owner(
    *,
    scope_id,
    buyer_id,
    phone,
    otp,
    server_name,
    country="N/A",
    is_refresh=False,
    received_at=None,
):
    try:
        buyer_name = await get_display_name(int(buyer_id))
    except Exception:
        buyer_name = str(buyer_id)

    refresh_line = " (Refresh/Re-request)" if is_refresh else ""
    notify_text = (
        f"✅ **OTP Sent to Buyer{refresh_line}**\n\n"
        f"🖥️ Server: **{server_name}**\n"
        f"👤 Buyer: {buyer_name}\n"
        f"🆔 User ID: `{buyer_id}`\n"
        f"🌍 Country: {country}\n"
        f"📱 Number: `{phone}`\n"
        f"🔐 OTP: `{otp}`\n"
        f"🗓️ OTP Received: `{received_at or now_ist().strftime('%d/%m/%Y %I:%M:%S %p')} IST`"
    )
    for admin_id in await get_all_admin_ids():
        try:
            await bot.send_message(admin_id, notify_text, parse_mode="markdown")
        except Exception as e:
            logging.error(f"Failed OTP-owner notification to {admin_id}: {e}")


async def log_event(text):
    if LOGS_CHANNEL_ID:
        try:
            await bot.send_message(LOGS_CHANNEL_ID, text, parse_mode="markdown")
        except Exception as e:
            logging.error(f"Failed to send log to channel: {e}")

# ---------- SERVER 1 POST-PURCHASE WARRANTY ----------
# A rare Telegram-side account deletion/revocation can happen after the sale
# passed its pre-check but before the buyer receives the first OTP. Keep the
# buyer protected during that window and replace the number automatically.
SERVER1_HEALTH_CHECK_INTERVAL = 15
SERVER1_FAILURES_BEFORE_REPLACE = 2
SERVER1_MAX_AUTO_REPLACEMENTS = 3


async def _server1_send_admin_notice(text: str):
    target_client = ctx()["client"]
    for admin_id in await get_all_admin_ids():
        try:
            await target_client.send_message(admin_id, text, parse_mode="markdown")
        except Exception as e:
            logging.error(f"Server 1 warranty admin notice failed for {admin_id}: {e}")


async def _server1_pick_active_replacement(
    *,
    buyer_id: int,
    country: str,
    original_wholesale: float,
    old_account_id,
):
    """Reserve and validate another Server 1 number.

    Prefer the same wholesale price first. If none survives validation, fall
    back to any available number in the same country. The buyer is never
    charged again for a warranty replacement.
    """
    queries = [
        {"country": country, "status": "available", "price": original_wholesale},
        {"country": country, "status": "available"},
    ]
    seen_ids = set()

    for query in queries:
        cursor = accounts_col.find(query).sort("price", 1)
        async for candidate in cursor:
            cid = candidate["_id"]
            if cid == old_account_id or str(cid) in seen_ids:
                continue
            seen_ids.add(str(cid))

            reserved = await accounts_col.find_one_and_update(
                {"_id": cid, "status": "available"},
                {"$set": {
                    "status": "sold",
                    "buyer_id": buyer_id,
                    "sold_at": now_ist(),
                    "sold_via_scope_id": ctx()["scope_id"],
                    "first_otp_sent": False,
                    "replacement_for_account_id": str(old_account_id),
                }},
            )
            if reserved is None:
                continue

            phone = candidate["phone"]
            ok, reason = await acc_mgr.validate_client(phone)
            if not ok:
                await accounts_col.update_one(
                    {"_id": cid},
                    {"$set": {
                        "status": "inactive",
                        "inactive_reason": str(reason or "health_check_failed")[:180],
                        "inactive_at": now_ist(),
                    }}
                )
                continue

            # find_one_and_update returns the pre-update document by default,
            # so enrich it locally with the new sale binding.
            candidate["status"] = "sold"
            candidate["buyer_id"] = buyer_id
            candidate["sold_via_scope_id"] = ctx()["scope_id"]
            candidate["first_otp_sent"] = False
            return candidate

    return None


async def _server1_refund_after_failed_replacement(
    *,
    buyer_id: int,
    order_id,
    retail_price: float,
    original_wholesale: float,
    old_phone: str,
    reason: str,
):
    """Final fallback only when no healthy replacement is available."""
    order_doc = await orders_col.find_one({"_id": order_id})
    if not order_doc or order_doc.get("status") == "failed_refunded":
        return

    withdrawable_refund = float(order_doc.get("withdrawable_deducted", 0) or 0)
    inc = {"balance": retail_price}
    if withdrawable_refund:
        inc["withdrawable_balance"] = withdrawable_refund

    await users_col.update_one(
        {"user_id": buyer_id},
        {"$inc": inc}
    )

    await orders_col.update_one(
        {"_id": order_id},
        {"$set": {
            "status": "failed_refunded",
            "failure_reason": reason,
            "refunded_at": now_ist(),
        }}
    )

    try:
        await ctx()["client"].send_message(
            buyer_id,
            f"⚠️ **Account became unavailable before OTP delivery.**\n\n"
            f"📱 Previous number: `{old_phone}`\n"
            f"❌ No healthy replacement is available right now.\n"
            f"💰 ₹{retail_price} has been refunded to your bot balance.\n\n"
            f"Please try purchasing again later.",
            parse_mode="markdown",
        )
    except Exception:
        pass

    await _server1_send_admin_notice(
        f"🔴 **Server 1 Purchase Auto-Refunded**\n\n"
        f"👤 Buyer: `{buyer_id}`\n"
        f"📱 Failed number: `{old_phone}`\n"
        f"🌍 Reason: `{reason}`\n"
        f"💰 Refunded: ₹{retail_price}\n"
        f"📦 No healthy replacement stock was available."
    )
    await log_event(
        f"🔴 **Server 1 Auto Refund**\n"
        f"👤 Buyer: `{buyer_id}`\n"
        f"📱 Failed Number: `{old_phone}`\n"
        f"💰 Refund: ₹{retail_price}\n"
        f"❌ Reason: `{reason}`"
    )


async def monitor_server1_purchase_until_first_otp(
    *,
    account_id,
    order_id,
    buyer_id: int,
    country: str,
    original_wholesale: float,
    retail_price: float,
    scope_snapshot: dict,
):
    """Watch a completed Server 1 purchase only until its first OTP arrives.

    Two consecutive failed health checks are required before replacement so a
    brief network hiccup does not consume stock unnecessarily.
    """
    try:
        current_account_id = account_id
        replacement_count = 0
        consecutive_failures = 0

        while True:
            await asyncio.sleep(SERVER1_HEALTH_CHECK_INTERVAL)

            account = await accounts_col.find_one({"_id": current_account_id})
            if not account:
                return

            # OTP delivered -> warranty watcher has completed its job.
            if account.get("first_otp_sent") is True:
                return

            # If another admin flow changed ownership/status, do not interfere.
            if (
                account.get("status") != "sold"
                or str(account.get("buyer_id")) != str(buyer_id)
            ):
                return

            phone = account.get("phone")
            ok, health_reason = await acc_mgr.validate_client(phone)
            if ok:
                consecutive_failures = 0
                continue

            consecutive_failures += 1
            logging.warning(
                "Server 1 post-purchase health failure %s/%s for %s: %s",
                consecutive_failures,
                SERVER1_FAILURES_BEFORE_REPLACE,
                phone,
                health_reason,
            )
            if consecutive_failures < SERVER1_FAILURES_BEFORE_REPLACE:
                continue

            reason = str(health_reason or "session_unavailable")[:180]

            # This sold account died before its first OTP.
            await accounts_col.update_one(
                {"_id": current_account_id},
                {"$set": {
                    "status": "inactive",
                    "inactive_reason": reason,
                    "inactive_at": now_ist(),
                    "replaced_before_first_otp": True,
                }}
            )
            inactive_doc = dict(account)
            inactive_doc["status"] = "inactive"
            await send_inactive_account_admin_notice(inactive_doc, reason)

            try:
                await acc_mgr.remove_client(phone)
            except Exception:
                pass
            pending_otp_requests.pop((buyer_id, phone), None)

            if replacement_count >= SERVER1_MAX_AUTO_REPLACEMENTS:
                await _server1_refund_after_failed_replacement(
                    buyer_id=buyer_id,
                    order_id=order_id,
                    retail_price=retail_price,
                    original_wholesale=original_wholesale,
                    old_phone=phone,
                    reason=f"replacement_limit_reached: {reason}",
                )
                return

            replacement = await _server1_pick_active_replacement(
                buyer_id=buyer_id,
                country=country,
                original_wholesale=original_wholesale,
                old_account_id=current_account_id,
            )

            if not replacement:
                await _server1_refund_after_failed_replacement(
                    buyer_id=buyer_id,
                    order_id=order_id,
                    retail_price=retail_price,
                    original_wholesale=original_wholesale,
                    old_phone=phone,
                    reason=reason,
                )
                return

            new_phone = replacement["phone"]
            new_twofa = replacement.get("twofa_password")
            replacement_count += 1

            await orders_col.update_one(
                {"_id": order_id},
                {
                    "$set": {
                        "account_id": str(replacement["_id"]),
                        "phone": new_phone,
                        "status": "completed",
                        "replacement_count": replacement_count,
                        "last_replaced_at": now_ist(),
                    },
                    "$push": {
                        "replacement_history": {
                            "old_account_id": str(current_account_id),
                            "old_phone": phone,
                            "new_account_id": str(replacement["_id"]),
                            "new_phone": new_phone,
                            "reason": reason,
                            "at": now_ist(),
                        }
                    },
                }
            )

            buyer_msg = (
                "⚠️ **Your previous number became unavailable before OTP delivery.**\n\n"
                "✅ A replacement has been issued automatically at **no extra charge**.\n\n"
                f"📱 **New Number:** `{new_phone}`\n"
            )
            if new_twofa:
                buyer_msg += f"🔒 **2FA Password:** `{new_twofa}`\n"
            buyer_msg += (
                "\nPlease login using this new number. "
                "The OTP will be sent here automatically."
            )

            try:
                await ctx()["client"].send_message(
                    buyer_id,
                    buyer_msg,
                    buttons=[[
                        Button.inline("🔄 Request New OTP", f"resend_{new_phone}", style="primary"),
                    ]],
                    parse_mode="markdown",
                )
            except Exception as e:
                logging.error(f"Could not send replacement number to buyer {buyer_id}: {e}")

            await _server1_send_admin_notice(
                f"♻️ **Server 1 Auto Replacement**\n\n"
                f"👤 Buyer: `{buyer_id}`\n"
                f"🌍 Country: {country}\n"
                f"❌ Old Number: `{phone}`\n"
                f"✅ New Number: `{new_phone}`\n"
                f"🧾 Reason: `{reason}`\n"
                f"💰 Extra charge to buyer: ₹0"
            )
            await log_event(
                f"♻️ **Server 1 Automatic Replacement**\n"
                f"👤 Buyer: `{buyer_id}`\n"
                f"🌍 Country: {country}\n"
                f"❌ Old: `{phone}`\n"
                f"✅ New: `{new_phone}`\n"
                f"🧾 Reason: `{reason}`"
            )

            current_account_id = replacement["_id"]
            consecutive_failures = 0
    except asyncio.CancelledError:
        raise
    except Exception as e:
        logging.exception(f"Server 1 post-purchase watcher crashed: {e}")
# ---------- SINGLE-BOT STOCK PRICING ----------
async def get_account_markup() -> float:
    """Retail markup applied on top of the stored account price."""
    setting = await settings_col.find_one({"key": "account_markup"})
    if setting:
        return float(setting.get("value", 1.0))
    return 1.0

async def set_account_markup(value: float):
    await settings_col.update_one(
        {"key": "account_markup"},
        {"$set": {"value": value, "updated_at": now_ist()}},
        upsert=True
    )


# ---------- HELPER ----------
async def get_existing_countries():
    return await accounts_col.distinct("country", {})

# ---------- FORCE JOIN ----------
def parse_chat_id(raw_id: str):
    raw = raw_id.strip()
    if raw.startswith('@'):
        return raw
    try:
        return int(raw)
    except ValueError:
        logging.error(f"Invalid chat ID format: {raw}")
        return None

async def is_user_member_of(chat_id_raw: str, user_id: int) -> bool:
    parsed = parse_chat_id(chat_id_raw)
    if parsed is None:
        return False
    try:
        entity = await ctx()['client'].get_entity(parsed)
        await ctx()['client'].get_permissions(entity, user_id)
        return True
    except UserNotParticipantError:
        return False
    except (ChatAdminRequiredError, ChannelPrivateError) as e:
        logging.error(f"Cannot verify membership for '{chat_id_raw}': {e}")
        return False
    except Exception as e:
        logging.error(f"Error checking '{chat_id_raw}': {type(e).__name__}: {e}")
        return False

async def is_user_member(user_id: int) -> bool:
    channels = await get_force_join_channels()
    if not channels:
        return True
    for raw_id in channels:
        if not await is_user_member_of(raw_id, user_id):
            return False
    return True

async def send_join_message(event):
    is_callback = isinstance(event, events.CallbackQuery.Event)
    buttons = []
    for raw_id in await get_force_join_channels():
        if await is_user_member_of(raw_id, event.sender_id):
            continue
        title = raw_id
        try:
            parsed = parse_chat_id(raw_id)
            entity = await ctx()['client'].get_entity(parsed)
            title = getattr(entity, 'title', raw_id)
        except Exception as e:
            logging.warning(f"Could not get title for {raw_id}: {e}")
        if raw_id.startswith('@'):
            link = f"https://t.me/{raw_id[1:]}"
            buttons.append([Button.url(f"📢 Join {title}", link, style="primary")])
        else:
            invite_link = None
            try:
                result = await ctx()['client'](functions.messages.ExportChatInviteRequest(
                    peer=entity,
                    expire_date=None,
                    usage_limit=0
                ))
                invite_link = result.link
            except ChatAdminRequiredError:
                logging.error(f"Bot is not admin in '{raw_id}', cannot generate invite link.")
            except Exception as e:
                logging.error(f"Failed to export invite for '{raw_id}': {type(e).__name__}: {e}")
            if invite_link:
                buttons.append([Button.url(f"📢 Join {title}", invite_link, style="primary")])
            else:
                buttons.append([Button.inline(f"🔒 {title} (join manually)", b"noop", style="primary")])
    if not buttons:
        return
    buttons.append([Button.inline("✅ Check Again", b"check_join", style="success")])
    msg = await menu_config.render("join_required")
    if is_callback:
        await event.edit(msg, buttons=buttons)
    else:
        await event.respond(msg, buttons=buttons)

# ---------- WELCOME / MAIN MENU ----------
async def _account_card(user_id: int) -> str:
    """Rich 'welcome back' account table (balance in rupees, tier, live stock)."""
    try:
        user = await users_col.find_one({"user_id": user_id}) or {}
        ref_on = await is_referral_enabled()
        try:
            who = (await ctx()['client'].get_entity(user_id)).first_name or "there"
        except Exception:
            who = "there"
        tg_stock = await accounts_col.count_documents({"status": "available"})
        wa_stock = len(await wa_shop.available_accounts())
        return ui_theme.rich_welcome(
            who, user_id, await is_admin(user_id), user.get("balance", 0),
            user.get("withdrawable_balance", 0) if ref_on else None, tg_stock, wa_stock)
    except Exception:
        logging.exception("account card failed")
        return ""


async def show_welcome_menu(event, user_id):
    welcome_msg = await menu_config.render("welcome", display_name=ctx()['display_name'])
    buttons = await menu_config.build_main_buttons(
        is_admin=await is_admin(user_id),
        referral_on=await is_referral_enabled(),
        support_link=await get_support_link(),
    )
    # an admin-written welcome text (with its own premium emoji) is shown exactly as written, not replaced by the card
    card = None if await menu_config.is_customized("welcome") else await _account_card(user_id)

    if isinstance(event, events.CallbackQuery.Event):
        await rich_ui.present(event, welcome_msg, buttons, card or None)
    else:
        await rich_ui.respond(event, welcome_msg, buttons, card or None)

# ---------- MAIN MENU ----------
async def _build_main_menu(user_id):
    buttons = await menu_config.build_main_buttons(
        is_admin=await is_admin(user_id),
        referral_on=await is_referral_enabled(),
        support_link=await get_support_link(),
    )
    msg = await menu_config.render("main_menu", display_name=ctx()['display_name'])
    if await menu_config.is_customized("main_menu"):
        return msg, buttons, None
    return msg, buttons, (await _account_card(user_id) or None)

async def send_main_menu(event):
    user_id = event.sender_id
    if not await is_user_member(user_id):
        await send_join_message(event)
        return
    msg, buttons, card = await _build_main_menu(user_id)
    if isinstance(event, events.CallbackQuery.Event):
        await rich_ui.present(event, msg, buttons, card)
    else:
        await rich_ui.respond(event, msg, buttons, card)

async def send_main_menu_new(event):
    """Always sends the main menu as a BRAND NEW message — never edits the
    current one. Used from places like the OTP/session views, so those
    messages (and their own buttons) are left completely untouched."""
    user_id = event.sender_id
    if not await is_user_member(user_id):
        await send_join_message(event)
        return
    msg, buttons, card = await _build_main_menu(user_id)
    if not (card and await rich_ui.send(event.chat_id, card, buttons)):
        await ctx()['client'].send_message(event.chat_id, msg, buttons=buttons)

# ---------- BROADCAST COMMAND ----------
@bot.on(events.NewMessage(incoming=True, pattern=r'^/broadcast(?:$|\s)'))
async def broadcast_cmd(event):
    set_ctx_from_event(event)
    user_id = event.sender_id
    if not await is_admin(user_id):
        await event.respond("❌ Unauthorized.")
        return

    args = event.message.text.split()
    is_forward = "--f" in args
    pin_dm = "--p" in args
    pin_logs = "--pin" in args

    msg_parts = [arg for arg in args if not arg.startswith("--")]
    if msg_parts and msg_parts[0] == "/broadcast":
        msg_parts = msg_parts[1:]
    msg_text = " ".join(msg_parts).strip()

    has_reply = event.message.is_reply
    replied = None
    if has_reply:
        replied = await event.message.get_reply_message()
        if not replied:
            await event.respond("❌ Could not get replied message.")
            return

    if is_forward:
        if not has_reply:
            await event.respond("❌ Please reply to a message to forward with --f.")
            return
        forward_mode = True
    else:
        if has_reply and not msg_text:
            if replied.text:
                msg_text = replied.text
                forward_mode = False
            else:
                await event.respond(
                    "❌ Replied message has no text to copy. Use `--f` to forward media.",
                    parse_mode='markdown'
                )
                return
        else:
            forward_mode = False
            if not msg_text:
                await event.respond(
                    "❌ Please provide a message to broadcast, or reply to a message to copy its text."
                )
                return

    cursor = users_col.find({}, {"user_id": 1})
    users = await cursor.to_list(length=None)
    user_ids = [u["user_id"] for u in users]
    if not user_ids:
        await event.respond("❌ No users found.")
        return

    user_states[user_id] = {
        "action": "broadcast_confirm",
        "is_forward": forward_mode,
        "pin_dm": pin_dm,
        "pin_logs": pin_logs,
        "msg_text": msg_text if not forward_mode else None,
        "replied_msg": replied if forward_mode else None,
        "user_ids": user_ids,
        "total": len(user_ids),
    }

    preview = "📢 **Broadcast Preview**\n\n"
    preview += f"👥 **Recipients:** {len(user_ids)} users\n"
    if forward_mode:
        preview += "🔄 **Mode:** Forward (replied message will be forwarded)\n"
        if replied and replied.text:
            preview += f"📝 **Preview of replied message:**\n`{replied.text[:200]}`\n"
        if replied and replied.media:
            preview += "📎 *Media will be forwarded.*\n"
    else:
        preview += "📝 **Mode:** Copy text (sender name not included)\n"
        preview += f"📝 **Message:**\n`{msg_text[:500]}`\n"
    if pin_dm:
        preview += "📌 **DM Pin:** Yes (pin in each user's private chat)\n"
    if pin_logs and LOGS_CHANNEL_ID:
        preview += "📌 **Logs Pin:** Yes (pin in logs channel)\n"
    preview += "\nDo you want to send this broadcast?"

    buttons = [
        [Button.inline("✅ Confirm", b"broadcast_confirm", style="success")],
        [Button.inline("❌ Cancel", b"broadcast_cancel", style="danger")],
    ]
    await event.respond(preview, buttons=buttons)

@bot.on(events.CallbackQuery(pattern=b"^broadcast_(confirm|cancel)$"))
async def broadcast_callback(event):
    set_ctx_from_event(event)
    user_id = event.sender_id
    if not await is_admin(user_id):
        await event.answer("❌ Unauthorized.", alert=True)
        return

    data = event.data.decode()

    if data == "broadcast_cancel":
        state = user_states.pop(user_id, None)
        if state and state.get("action") == "broadcast_confirm":
            await event.edit("❌ Broadcast cancelled.")
            await event.answer("Cancelled", alert=True)
        else:
            await event.answer("No broadcast to cancel.", alert=True)
        return

    state = user_states.get(user_id)
    if not state or state.get("action") != "broadcast_confirm":
        await event.answer("No pending broadcast.", alert=True)
        return

    is_forward = state["is_forward"]
    pin_dm = state["pin_dm"]
    pin_logs = state["pin_logs"]
    msg_text = state["msg_text"]
    replied = state["replied_msg"]
    user_ids = state["user_ids"]
    total = len(user_ids)

    await event.edit("⏳ **Sending broadcast...** (this may take a while)")
    await event.answer("Broadcast started!", alert=True)

    if pin_logs and LOGS_CHANNEL_ID:
        try:
            if is_forward:
                pin_msg = await ctx()['client'].forward_messages(LOGS_CHANNEL_ID, replied)
            else:
                pin_msg = await ctx()['client'].send_message(LOGS_CHANNEL_ID, msg_text, parse_mode="markdown")
            await ctx()['client'].pin_message(LOGS_CHANNEL_ID, pin_msg, notify=False)
            admin_bc_name = await get_display_name(user_id)
            await log_event(
                f"📌 **Broadcast Pinned**\n"
                f"👤 Admin: {admin_bc_name} (`{user_id}`)\n"
                f"🕐 Time: {now_ist().strftime('%d/%m/%Y %H:%M:%S')} IST"
            )
        except Exception as e:
            logging.error(f"Failed to pin broadcast in logs channel: {e}")
            await event.respond(f"⚠️ Could not pin in logs channel: {e}")

    batch_size = 30
    sent_count = 0
    pin_success = 0
    pin_failed = 0

    for i in range(0, total, batch_size):
        batch = user_ids[i:i + batch_size]

        async def send_one(uid):
            if is_forward:
                return await ctx()['client'].forward_messages(uid, replied)
            return await ctx()['client'].send_message(uid, msg_text, parse_mode="markdown")

        results = await asyncio.gather(*(send_one(uid) for uid in batch), return_exceptions=True)

        for uid, res in zip(batch, results):
            if isinstance(res, Exception):
                logging.warning(f"Send failed for {uid}: {res}")
                continue

            sent_count += 1

            if pin_dm:
                try:
                    await ctx()['client'].pin_message(uid, res, notify=False)
                    pin_success += 1
                except Exception as e:
                    pin_failed += 1
                    logging.warning(f"DM pin failed for {uid}: {e}")

        await asyncio.sleep(1)

    final = "✅ **Broadcast completed!**\n"
    final += f"📤 Sent to {sent_count} out of {total} users.\n"
    if pin_dm:
        final += f"📌 DM pins: {pin_success} success, {pin_failed} failed.\n"
    if pin_logs and LOGS_CHANNEL_ID:
        final += "📌 Logs pin: Done (if successful).\n"

    await event.edit(final)
    user_states.pop(user_id, None)

# ============================================================
#  1. ADMIN LIST FUNCTIONS (Accounts, Transactions, Withdrawals)
# ============================================================

# ---------- Accounts: status filter + pagination ----------
PAGE_SIZE = 20


def format_telegram_name(user) -> str:
    """Return a readable Telegram profile name from a Telethon User object."""
    if not user:
        return "Unknown"
    parts = [str(getattr(user, "first_name", "") or "").strip(),
             str(getattr(user, "last_name", "") or "").strip()]
    name = " ".join(x for x in parts if x).strip()
    if name:
        return name
    username = str(getattr(user, "username", "") or "").strip()
    if username:
        return f"@{username}"
    return "Unknown"


async def get_stock_account_name(acc: dict) -> str:
    """Get saved Telegram name; backfill it from the loaded session when possible."""
    saved = str(acc.get("tg_name") or "").strip()
    if saved:
        return saved

    phone = str(acc.get("phone") or "").strip()
    if not phone:
        return "Unknown"

    client = acc_mgr.clients.get(phone) if acc_mgr else None
    if not client:
        return "Unknown"

    try:
        if not client.is_connected():
            await client.connect()
        me = await client.get_me()
        name = format_telegram_name(me)
        fields = {
            "tg_name": name,
            "tg_user_id": getattr(me, "id", None),
            "tg_username": getattr(me, "username", None),
        }
        await accounts_col.update_one({"_id": acc["_id"]}, {"$set": fields})
        acc.update(fields)
        return name
    except Exception as e:
        logging.debug(f"Could not resolve Telegram name for {phone}: {e}")
        return "Unknown"


async def show_all_accounts(event, user_id, status_filter="all", page=0):
    """Show accounts, filtered by status (available/sold/invalid/all), paginated."""
    try:
        query = {}
        if status_filter and status_filter != "all":
            query["status"] = status_filter

        total_count = await accounts_col.count_documents(query)
        total_pages = max(1, (total_count + PAGE_SIZE - 1) // PAGE_SIZE)

        # clamp page within valid range
        page = max(0, min(page, total_pages - 1))
        skip = page * PAGE_SIZE

        cursor = accounts_col.find(query).sort("_id", -1).skip(skip).limit(PAGE_SIZE)
        accounts = await cursor.to_list(length=PAGE_SIZE)

        status_emoji = {
            "available": "🟢",
            "sold": "🔴",
            "invalid": "⚫",
            "inactive": "⚪",
        }

        label = status_filter.capitalize() if status_filter != "all" else "All"

        if not accounts:
            txt = f"📋 **Accounts - {label}**\n\nNo accounts found."
        else:
            lines = []
            for acc in accounts:
                emoji = status_emoji.get(acc.get("status"), "❓")
                buyer = f" (buyer:{acc['buyer_id']})" if acc.get("buyer_id") else ""
                tg_name = await get_stock_account_name(acc)
                lines.append(
                    f"{emoji} `{acc['phone']}` | 👤 {tg_name} | {acc['country']} | "
                    f"₹{acc.get('price', '?')} | {acc.get('status', 'unknown')}{buyer}"
                )
            txt = (
                f"📋 **Accounts - {label}** (Total: {total_count} | Page {page+1}/{total_pages})\n"
                + "\n".join(lines)
            )

        # ---- Filter buttons (row 1 & 2) ----
        def filter_btn(text, status):
            # highlight current filter
            display = f"• {text} •" if status == status_filter else text
            return Button.inline(display, f"admin_accounts|{status}|0".encode(), style="primary")

        filter_row1 = [filter_btn("🟢 Available", "available"), filter_btn("🔴 Sold", "sold")]
        filter_row2 = [filter_btn("⚫ Invalid", "invalid"), filter_btn("📋 All", "all")]

        # ---- Pagination buttons (row 3) ----
        nav_row = []
        if page > 0:
            nav_row.append(Button.inline("⬅️ Prev", f"admin_accounts|{status_filter}|{page-1}".encode(), style="primary"))
        if total_pages > 1:
            nav_row.append(Button.inline(f"{page+1}/{total_pages}", b"noop", style="primary"))
        if page < total_pages - 1:
            nav_row.append(Button.inline("Next ➡️", f"admin_accounts|{status_filter}|{page+1}".encode(), style="primary"))

        buttons = [filter_row1, filter_row2]
        if nav_row:
            buttons.append(nav_row)
        buttons.append([Button.inline("🔙 Back", b"admin", style="primary")])

        await event.edit(txt, buttons=buttons)
    except Exception as e:
        logging.error(f"Error in show_all_accounts: {e}", exc_info=True)
        await event.edit("❌ Error loading accounts. Please try again.", buttons=[[Button.inline("🔙 Back", b"admin", style="primary")]])


# ---------- Transactions: type filter + pagination ----------
TXN_PAGE_SIZE = 20

async def show_all_transactions(event, user_id, type_filter="all", page=0):
    """Show transactions, filtered by type (purchase/deposit/all), paginated."""
    try:
        combined = []
        total_count = 0
        total_pages = 1

        if type_filter == "purchase":
            total_count = await orders_col.count_documents({})
            total_pages = max(1, (total_count + TXN_PAGE_SIZE - 1) // TXN_PAGE_SIZE)
            page = max(0, min(page, total_pages - 1))
            skip = page * TXN_PAGE_SIZE

            cursor = orders_col.find({}).sort("created_at", -1).skip(skip).limit(TXN_PAGE_SIZE)
            orders = await cursor.to_list(length=TXN_PAGE_SIZE)
            for o in orders:
                combined.append({
                    "type": "Purchase",
                    "user_id": o["user_id"],
                    "phone": o.get("phone", "N/A"),
                    "country": o.get("country", "N/A"),
                    "amount": o.get("amount", 0),
                    "date": o["created_at"],
                })

        elif type_filter == "deposit":
            query = {"status": "approved"}
            total_count = await deposits_col.count_documents(query)
            total_pages = max(1, (total_count + TXN_PAGE_SIZE - 1) // TXN_PAGE_SIZE)
            page = max(0, min(page, total_pages - 1))
            skip = page * TXN_PAGE_SIZE

            cursor = deposits_col.find(query).sort("created_at", -1).skip(skip).limit(TXN_PAGE_SIZE)
            deposits = await cursor.to_list(length=TXN_PAGE_SIZE)
            for d in deposits:
                combined.append({
                    "type": "Deposit",
                    "user_id": d["user_id"],
                    "phone": "N/A",
                    "country": "N/A",
                    "amount": d.get("amount", 0),
                    "date": d["created_at"],
                    "txn_id": d.get("txn_id", "N/A"),
                })

        else:  # "all" -> merge both collections, in-memory sort + paginate
            orders_cursor = orders_col.find({}).sort("created_at", -1)
            deposits_cursor = deposits_col.find({"status": "approved"}).sort("created_at", -1)
            orders = await orders_cursor.to_list(length=None)
            deposits = await deposits_cursor.to_list(length=None)

            all_items = []
            for o in orders:
                all_items.append({
                    "type": "Purchase",
                    "user_id": o["user_id"],
                    "phone": o.get("phone", "N/A"),
                    "country": o.get("country", "N/A"),
                    "amount": o.get("amount", 0),
                    "date": o["created_at"],
                })
            for d in deposits:
                all_items.append({
                    "type": "Deposit",
                    "user_id": d["user_id"],
                    "phone": "N/A",
                    "country": "N/A",
                    "amount": d.get("amount", 0),
                    "date": d["created_at"],
                    "txn_id": d.get("txn_id", "N/A"),
                })

            all_items.sort(key=lambda x: x["date"], reverse=True)
            total_count = len(all_items)
            total_pages = max(1, (total_count + TXN_PAGE_SIZE - 1) // TXN_PAGE_SIZE)
            page = max(0, min(page, total_pages - 1))
            skip = page * TXN_PAGE_SIZE

            combined = all_items[skip: skip + TXN_PAGE_SIZE]

        logging.info(f"[DEBUG] type_filter={type_filter} page={page} total_count={total_count} total_pages={total_pages}")

        label = type_filter.capitalize() if type_filter != "all" else "All"

        if not combined:
            txt = f"📜 **Transaction History - {label}**\n\nNo transactions found."
        else:
            lines = []
            for item in combined:
                date_str = item["date"].strftime('%d/%m/%Y %H:%M')
                if item["type"] == "Purchase":
                    display_phone = item['phone']
                    lines.append(
                        f"🛒 User {item['user_id']} | {display_phone} ({item['country']}) | -₹{item['amount']} | {date_str}"
                    )
                else:
                    lines.append(
                        f"💰 User {item['user_id']} | Deposit | +₹{item['amount']} | Txn:{item.get('txn_id','N/A')} | {date_str}"
                    )
            txt = (
                f"📜 **Transaction History - {label}** (Total: {total_count} | Page {page+1}/{total_pages})\n"
                + "\n".join(lines)
            )

        # ---- Filter buttons ----
        def filter_btn(text, t_filter):
            display = f"• {text} •" if t_filter == type_filter else text
            return Button.inline(display, f"admin_transactions|{t_filter}|0".encode(), style="primary")

        filter_row = [
            filter_btn("🛒 Purchase", "purchase"),
            filter_btn("💰 Deposit", "deposit"),
            filter_btn("📋 All", "all"),
        ]

        # ---- Pagination buttons ----
        nav_row = []
        if page > 0:
            nav_row.append(Button.inline("⬅️ Prev", f"admin_transactions|{type_filter}|{page-1}".encode(), style="primary"))
        if total_pages > 1:
            nav_row.append(Button.inline(f"{page+1}/{total_pages}", b"noop", style="primary"))
        if page < total_pages - 1:
            nav_row.append(Button.inline("Next ➡️", f"admin_transactions|{type_filter}|{page+1}".encode(), style="primary"))

        buttons = [filter_row]
        if nav_row:
            buttons.append(nav_row)
        buttons.append([Button.inline("🔙 Back", b"admin", style="primary")])

        await event.edit(txt, buttons=buttons)
    except Exception as e:
        logging.error(f"Error in show_all_transactions: {e}", exc_info=True)
        await event.edit("❌ Error loading transactions.", buttons=[[Button.inline("🔙 Back", b"admin", style="primary")]])


# ---------- Withdrawals: simple list (latest 50) ----------
async def show_all_withdrawals(event, user_id):
    """Show all withdrawal requests (latest 50)."""
    try:
        cursor = withdrawals_col.find({}).sort("created_at", -1)
        withdrawals = await cursor.to_list(length=None)
        if not withdrawals:
            txt = "💸 **Withdrawal History**\n\nNo withdrawals found."
        else:
            lines = []
            for wd in withdrawals[:50]:
                status_emoji = {"pending": "🟡", "approved": "🟢", "rejected": "🔴"}.get(wd.get("status"), "❓")
                date_str = wd["created_at"].strftime('%d/%m/%Y %H:%M')
                lines.append(
                    f"{status_emoji} User {wd['user_id']} | ₹{wd['amount']} | UPI: {wd.get('upi_id','N/A')} | {wd.get('status','unknown')} | {date_str}"
                )
            txt = f"💸 **Withdrawal History** (Latest {len(lines)})\n" + "\n".join(lines)

        await event.edit(txt, buttons=[[Button.inline("🔙 Back", b"admin", style="primary")]])
    except Exception as e:
        logging.error(f"Error in show_all_withdrawals: {e}", exc_info=True)
        await event.edit("❌ Error loading withdrawals.", buttons=[[Button.inline("🔙 Back", b"admin", style="primary")]])


# ============================================================
#  2. CALLBACK HANDLER
# ============================================================

@bot.on(events.CallbackQuery)
async def callback_handler(event):
    try:
        set_ctx_from_event(event)
        data = event.data.decode("utf-8")
        user_id = event.sender_id
        logging.info(f"Callback received: {data} from user {user_id}")

        if user_control.is_banned(user_id) and not await is_admin(user_id):
            await event.answer("🚫 You are blocked from using this bot.", alert=True)
            return

        # Skip broadcast callbacks (handled separately)
        if data.startswith("broadcast_"):
            return

        # ---------- CHECK JOIN ----------
        if data == "check_join":
            if await is_user_member(user_id):
                await show_welcome_menu(event, user_id)
            else:
                await event.answer("You haven't joined all channels yet!", alert=True)
                await send_join_message(event)
            return

        if not await is_user_member(user_id):
            await event.answer("You must join all channels first!", alert=True)
            await send_join_message(event)
            return

        # ---------- ADMIN: Messages & Buttons editor ----------
        if data.startswith("mc:") or data.startswith("pe:"):
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            if data.startswith("mc:"):
                await menu_admin.handle_callback(event, data, user_id, user_states)
            else:
                await premium_emoji.handle_callback(event, data, user_id, user_states)
            return

        # ---------- WHATSAPP ACCOUNTS ----------
        if data.startswith("wa_"):
            await wa_shop.handle_callback(event, data, user_id, user_states)
            return

        if data == "support_unset":
            await event.answer("Support link is not set (or invalid). Admin Panel → Settings → Support Link: "
                               "send @username or a t.me link.", alert=True)
            return

        # ---------- INSTANT UPI (email verified) ----------
        if data.startswith("upim_"):
            await upi_mail.handle_callback(event, data, user_id, user_states, is_admin)
            return

        # ---------- USER CONTROL ----------
        if data.startswith("uc_"):
            await user_control.handle_callback(event, data, user_id, user_states)
            return

        # ---------- SALES PROOF CHANNEL ----------
        if data.startswith("sf_"):
            await sales_feed.handle_callback(event, data, user_id, user_states, is_admin)
            return

        # ---------- BINANCE (API verified) ----------
        if data.startswith("bnb_"):
            async def _dep_prompt():
                return await menu_config.render("deposit_prompt", min_deposit=f"{MIN_DEPOSIT:g}")
            await binance_pay.handle_callback(event, data, user_id, user_states, is_admin, _dep_prompt)
            return

        # ---------- CUSTOM MENU BUTTONS ----------
        if data.startswith("cbtn_"):
            text = await menu_config.custom_text(data[len("cbtn_"):])
            if text is None:
                await event.answer("This button is no longer available.", alert=True)
                return
            await event.edit(text or "…", buttons=[[Button.inline("🔙 Back", b"main", style="primary")]])
            await event.answer()
            return

        # Clear states for menu switches
        if data in ("main", "buy", "wa_buy", "balance", "deposit", "orders", "admin",
                    "admin_add_otp", "admin_add_sess", "admin_add_stock",
                    "admin_addbal", "admin_deposits",
                    "admin_setprice", "admin_support", "withdraw", "admin_minwithdraw",
                    "admin_transactions", "admin_withdrawals", "my_withdrawals",
                    "admin_cat_accounts", "admin_cat_finance", "admin_cat_settings",
                    "admin_referral_settings", "admin_set_ref_percent", "admin_set_ref_max",
                    "admin_account_markup",
                    "admin_manage_admins", "admin_add_admin", "admin_remove_admin",
                    "admin_set_upi", "admin_edit_upi_id", "admin_edit_payee_name",
                    "admin_setting_bot_name", "admin_setting_logs",
                    "admin_setting_default_price", "admin_setting_min_deposit",
                    "admin_startup_config",
                    "goto_main_new", "admin_toggle_referral",
                    "admin_force_join", "admin_set_force_join", "admin_clear_force_join"):
            user_states.pop(user_id, None)

        # ---------- ADMIN ACCOUNTS (filter + pagination) ----------
        if data.startswith("admin_accounts"):
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return

            if data == "admin_accounts":
                status_filter, page = "all", 0
            else:
                try:
                    _, status_filter, page_str = data.split("|")
                    page = int(page_str)
                except (ValueError, IndexError):
                    status_filter, page = "all", 0

            await show_all_accounts(event, user_id, status_filter, page)
            await event.answer()
            return

        # ---------- ADMIN TRANSACTIONS (type filter + pagination) ----------
        if data.startswith("admin_transactions"):
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return

            if data == "admin_transactions":
                type_filter, page = "all", 0
            else:
                try:
                    _, type_filter, page_str = data.split("|")
                    page = int(page_str)
                except (ValueError, IndexError):
                    type_filter, page = "all", 0

            await show_all_transactions(event, user_id, type_filter, page)
            await event.answer()
            return


        # ---------- ADMIN WITHDRAWALS (simple) ----------
        if data == "admin_withdrawals":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            await show_all_withdrawals(event, user_id)
            await event.answer()
            return

        # ---------- NOOP (page indicator, does nothing) ----------
        if data == "noop":
            await event.answer()
            return

        # ---------- USER WITHDRAWALS PAGINATION ----------
        if data.startswith("user_wd_page_"):
            try:
                page = int(data.split("_")[3])
                if page < 1:
                    page = 1
                user_states[user_id] = {"user_wd_page": page}
            except:
                await event.answer("Invalid page", alert=True)
                return
            await show_user_withdrawals(event, user_id)
            await event.answer()
            return

        # ---------- MANAGE SESSIONS ----------
        async def render_sessions(phone):
            auths = await acc_mgr.get_authorizations(phone)
            if auths is None:
                return (f"❌ Could not fetch sessions for `{phone}`. "
                        f"The account's monitoring client may be offline.", None)
            if not auths:
                return f"📱 No active sessions found for `{phone}`.", [
                    [Button.inline("🔙 Close", b"close_sessions", style="primary")]
                ]

            lines = [f"📱 **Active Sessions — ** `{phone}`\n"]
            buttons = []
            for a in auths:
                date_str = a.date_active.strftime('%d/%m/%Y %H:%M') if a.date_active else "N/A"
                tag = " ⭐ *(bot's session — used for OTP delivery)*" if a.current else ""
                lines.append(
                    f"{'⭐' if a.current else '📟'} **{a.device_model or 'Unknown device'}**{tag}\n"
                    f"   App: {a.app_name} {a.app_version}\n"
                    f"   Platform: {a.platform} {a.system_version}\n"
                    f"   Last active: {date_str}\n"
                    f"   IP: {a.ip} ({a.country})\n"
                )
                device_label = (a.device_model or 'device')[:20]
                if a.current:
                    buttons.append([Button.inline(
                        f"⚠️ Terminate Bot's Session",
                        f"termcurr_{phone}_{a.hash}", style="danger"
                    )])
                else:
                    buttons.append([Button.inline(
                        f"❌ Terminate: {device_label}",
                        f"termsess_{phone}_{a.hash}", style="danger"
                    )])

            buttons.append([Button.inline("🔄 Refresh", f"sessions_{phone}", style="primary")])
            buttons.append([Button.inline("🏠 Main Menu", b"goto_main_new", style="success")])
            buttons.append([Button.inline("🔙 Close", b"close_sessions", style="primary")])
            return "\n".join(lines), buttons

        if data == "goto_main_new":
            await send_main_menu_new(event)
            await event.answer()
            return

        if data.startswith("open_sessions_"):
            phone = data[len("open_sessions_"):]
            text, buttons = await render_sessions(phone)
            await ctx()['client'].send_message(event.chat_id, text, buttons=buttons)
            await event.answer()
            return

        if data.startswith("sessions_"):
            phone = data[len("sessions_"):]
            text, buttons = await render_sessions(phone)
            try:
                await event.edit(text, buttons=buttons)
            except MessageNotModifiedError:
                pass
            await event.answer()
            return

        # Terminating the BOT'S OWN session requires an explicit warning + confirmation
        if data.startswith("termcurr_"):
            _, phone, hash_str = data.split("_", 2)
            await event.answer(
                "⚠️ This is the bot's own OTP session! Terminating it stops "
                "further OTPs and disables session management here.",
                alert=True
            )
            confirm_buttons = [
                [Button.inline("⚠️ Yes, Terminate Anyway", f"termcurrok_{phone}_{hash_str}", style="danger")],
                [Button.inline("❌ Cancel", f"sessions_{phone}", style="primary")],
            ]
            new_text = (
                f"⚠️ **Are you sure?**\n\n"
                f"This is the **bot's own session** for `{phone}` — the one used to "
                f"forward OTPs to you.\n\n"
                f"❌ Terminating it means:\n"
                f"• You will **not receive any further OTPs** on this number.\n"
                f"• You will **not be able to manage sessions** here anymore.\n\n"
                f"This action cannot be undone from this bot. Proceed?"
            )
            try:
                await event.edit(new_text, buttons=confirm_buttons)
            except MessageNotModifiedError:
                pass
            return

        if data.startswith("termcurrok_"):
            _, phone, hash_str = data.split("_", 2)
            ok, msg = await acc_mgr.terminate_own_session(phone)
            if ok:
                await event.answer("✅ Bot's session terminated. OTP delivery stopped.", alert=True)
                try:
                    await event.edit(
                        f"🔒 **Bot's session for** `{phone}` **has been terminated.**\n\n"
                        f"You will no longer receive OTPs on this number through this bot, "
                        f"and session management is no longer available here.",
                        buttons=None
                    )
                except MessageNotModifiedError:
                    pass
            else:
                await event.answer((f"❌ {msg}")[:200], alert=True)
            return

        if data.startswith("termsess_"):
            _, phone, hash_str = data.split("_", 2)
            confirm_buttons = [
                [Button.inline("✅ Yes, Terminate", f"termsessok_{phone}_{hash_str}", style="danger")],
                [Button.inline("❌ Cancel", f"sessions_{phone}", style="primary")],
            ]
            new_text = (
                f"⚠️ **Terminate this session?**\n\n"
                f"This device will be logged out of `{phone}` immediately.\n"
                f"This action cannot be undone. Proceed?"
            )
            try:
                await event.edit(new_text, buttons=confirm_buttons)
            except MessageNotModifiedError:
                pass
            await event.answer()
            return

        if data.startswith("termsessok_"):
            _, phone, hash_str = data.split("_", 2)
            try:
                hash_id = int(hash_str)
            except ValueError:
                await event.answer("❌ Invalid session.", alert=True)
                return
            ok, msg = await acc_mgr.terminate_session(phone, hash_id)
            await event.answer((("✅ " if ok else "❌ ") + msg)[:200], alert=True)
            text, buttons = await render_sessions(phone)
            try:
                await event.edit(text, buttons=buttons)
            except MessageNotModifiedError:
                pass
            return

        if data == "close_sessions":
            try:
                await event.delete()
            except Exception:
                pass
            await event.answer()
            return

        # ---------- REFERRAL INFO ----------
        if data == "referral_info":
            if not await is_referral_enabled():
                await event.answer("❌ Referral program is not available here.", alert=True)
                return
            username = await get_bot_username()
            ref_link = f"https://t.me/{username}?start=ref{user_id}" if username else "N/A"
            invited_count = await users_col.count_documents({"referred_by": user_id})
            paid_count = await users_col.count_documents({"referred_by": user_id, "referral_bonus_paid": True})
            user_doc = await users_col.find_one({"user_id": user_id})
            withdrawable = user_doc.get('withdrawable_balance', 0) if user_doc else 0
            total_earned = round(user_doc.get('referral_earnings', 0), 2) if user_doc else 0
            cur_percent = await get_referral_bonus_percent()
            cur_max = await get_referral_bonus_max()
            min_wd = await get_min_withdrawal()

            text = ui_theme.referral(
                ref_link, cur_percent, cur_max, invited_count, paid_count,
                total_earned, withdrawable, min_wd,
            )
            buttons = [
                [Button.inline("💸 Withdraw", b"withdraw", style="primary")],
                [Button.inline("📜 Withdrawal History", b"my_withdrawals", style="primary")],
                [Button.inline("🔙 Back", b"main", style="primary")]
            ]
            html_rows = list(buttons)                    # the copy button lives inside the message in the html version
            copy = rich_ui.copy_row(("📋 Copy my link", ref_link))
            if copy and username:
                buttons.insert(0, copy)
            stats_args = (ref_link, cur_percent, cur_max, invited_count, paid_count, total_earned, withdrawable, min_wd)
            await rich_ui.present(event, text, buttons, ui_theme.rich_referral(*stats_args),
                                  ui_theme.html_referral(*stats_args) if username else None, html_rows)
            await event.answer()
            return

        # ---------- WITHDRAW ----------
        if data == "withdraw":
            user_doc = await users_col.find_one({"user_id": user_id})
            withdrawable = user_doc.get('withdrawable_balance', 0) if user_doc else 0
            min_wd = await get_min_withdrawal()
            if withdrawable <= 0:
                await event.answer(
                    f"❌ You have no withdrawable balance.\nMinimum withdrawal is ₹{min_wd}.",
                    alert=True
                )
                return
            if withdrawable < min_wd:
                await event.answer(
                    f"❌ Your withdrawable balance (₹{withdrawable}) is below the "
                    f"minimum withdrawal of ₹{min_wd}.",
                    alert=True
                )
                return
            user_states[user_id] = {"action": "withdraw", "step": "amount"}
            await event.edit(
                f"💸 **Withdraw**\n\nYour withdrawable balance: ₹{withdrawable}\n"
                f"Minimum withdrawal: ₹{min_wd}\n"
                "Enter the amount you wish to withdraw (in ₹):",
                buttons=[[Button.inline("🔙 Cancel", b"referral_info", style="danger")]]
            )
            await event.answer()
            return

        # ---------- USER WITHDRAWALS HISTORY ----------
        if data == "my_withdrawals":
            await show_user_withdrawals(event, user_id)
            await event.answer()
            return

        # ---------- BUY / COUNTRY / PRICE ----------
        if data == "buy":
            by_country = await accounts_col.aggregate([
                {"$match": {"status": "available"}},
                {"$group": {"_id": "$country", "count": {"$sum": 1}, "min_price": {"$min": "$price"}}},
            ]).to_list(length=None)
            rows = [(r["_id"], r["count"]) for r in by_country if r["_id"]]
            _markup = await get_account_markup()
            _from = {r["_id"]: round((r.get("min_price") if r.get("min_price") is not None else DEFAULT_PRICE) * _markup, 2)
                     for r in by_country if r["_id"]}
            if not rows:
                await event.answer("❌ No accounts available!", alert=True)
                return
            rows.sort(key=lambda r: (-r[1], str(r[0])))
            buttons = [[Button.inline(ui_theme.country_button(c, n), f"country_{c}", style="primary")] for c, n in rows]
            buttons.append([Button.inline("🔙 Back", b"main", style="primary")])
            await rich_ui.present(
                event,
                await menu_config.render("buy_countries", stock_list=ui_theme.stock_list(rows),
                                         total=str(sum(n for _, n in rows))),
                buttons,
                ui_theme.rich_buy_countries([(c, n, _from[c]) for c, n in rows]),
            )
            await event.answer()
            return

        if data.startswith("country_"):
            country = data.split("_", 1)[1]
            total_count = await accounts_col.count_documents({"country": country, "status": "available"})
            if total_count == 0:
                await event.answer("No accounts left.", alert=True)
                return
            pipeline = [
                {"$match": {"country": country, "status": "available"}},
                {"$group": {"_id": "$price", "count": {"$sum": 1}}},
                {"$sort": {"_id": 1}}
            ]
            agg = await accounts_col.aggregate(pipeline).to_list(length=None)
            acct_markup = await get_account_markup()
            btns = []
            rich_rows = []
            for item in agg:
                price = item["_id"] if item["_id"] is not None else DEFAULT_PRICE
                count = item["count"]
                retail = round(price * acct_markup, 2)
                btns.append([Button.inline(ui_theme.price_button(retail, count), f"price_{country}_{price}", style="primary")])
                rich_rows.append((retail, count))
            btns.append([Button.inline("🔙 Back", b"buy", style="primary")])
            await rich_ui.present(event, ui_theme.country_prices(country, total_count), btns,
                                  ui_theme.rich_country_prices(country, rich_rows))
            await event.answer()
            return

        if data.startswith("price_"):
            parts = data.split("_", 2)
            country = parts[1]
            price = float(parts[2])  # wholesale price (matches accounts_col.price)
            acct_markup = await get_account_markup()
            retail_price = round(price * acct_markup, 2)
            stock = await accounts_col.count_documents({"country": country, "status": "available", "price": price})
            user_states[user_id] = {
                "action": "awaiting_confirmation", "country": country,
                "price": price, "retail_price": retail_price
            }
            confirm_text = ui_theme.confirm_purchase(f"{ui_theme.flag(country)} {ui_theme.nice_country(country)}", retail_price, stock)
            buttons = [
                [Button.inline("✅ Confirm Purchase", b"confirm_purchase", style="success")],
                [Button.inline("❌ Cancel", b"cancel_purchase", style="danger")]
            ]
            await rich_ui.present(event, confirm_text, buttons, ui_theme.rich_confirm(country, retail_price, stock))
            await event.answer()
            return

        # ---------- CONFIRM PURCHASE (full logic kept) ----------
        if data == "confirm_purchase":
            state = user_states.get(user_id)
            if not state or state.get("action") != "awaiting_confirmation":
                await event.answer("Session expired. Please start again.", alert=True)
                return
            country = state["country"]
            price = state["price"]
            retail_price = state.get("retail_price", price)  # what the end-user pays

            user = await users_col.find_one({"user_id": user_id})
            try:
                balance = float((user or {}).get("balance") or 0)
            except (TypeError, ValueError):
                balance = 0.0
            if balance < retail_price:
                short = round(retail_price - balance, 2)
                await event.answer(f"❌ Insufficient balance!\nPrice ₹{retail_price:g} · your balance ₹{balance:g}\n"
                                   f"Add ₹{short:g} more to buy this.", alert=True)
                try:
                    await event.respond(
                        ui_theme.render("Insufficient Balance", [
                            ("text", f"Price: ₹{retail_price:g}"), ("text", f"Your balance: ₹{balance:g}"),
                            ("text", f"Please add at least **₹{short:g}** and try again.")], icon="⚠️"),
                        buttons=[[Button.inline("💳 Add Credit", b"deposit", style="success")],
                                 [Button.inline("🔙 Main Menu", b"goto_main_new", style="primary")]])
                except Exception:
                    pass
                return

            cursor = accounts_col.find({"country": country, "status": "available", "price": price})
            accounts = await cursor.to_list(length=None)
            if not accounts:
                await event.answer("❌ No accounts available in this category!", alert=True)
                return

            selected_acc = None
            for acc in accounts:
                updated = await accounts_col.find_one_and_update(
                    {"_id": acc["_id"], "status": "available"},
                    {"$set": {
                        "status": "sold", "buyer_id": user_id, "sold_at": now_ist(),
                        "sold_via_scope_id": ctx()['scope_id'], "first_otp_sent": False,
                    }}
                )
                if updated is None:
                    continue

                phone = acc["phone"]
                valid_session, health_error = await acc_mgr.validate_client(phone)
                if not valid_session:
                    error_msg = str(health_error or "unknown")[:150]
                    logging.warning(f"Session invalid for {phone}: {error_msg}")
                    await accounts_col.update_one(
                        {"_id": updated["_id"]},
                        {"$set": {"status": "inactive", "inactive_reason": error_msg, "inactive_at": now_ist()}}
                    )
                    inactive_doc = dict(acc)
                    inactive_doc["_id"] = updated["_id"]
                    inactive_doc["status"] = "inactive"
                    await send_inactive_account_admin_notice(inactive_doc, error_msg)
                    continue

                selected_acc = updated
                break

            if selected_acc is None:
                await event.answer("❌ No active accounts available! Please try later.", alert=True)
                return

            acc = selected_acc
            phone = acc["phone"]
            twofa_password = acc.get("twofa_password")

            old_withdrawable = float((user or {}).get('withdrawable_balance') or 0)
            new_withdrawable = max(0, old_withdrawable - retail_price)
            deduct_result = await users_col.update_one(
                {"user_id": user_id, "balance": {"$gte": retail_price}},
                {"$inc": {"balance": -retail_price}, "$set": {"withdrawable_balance": new_withdrawable}}
            )
            if deduct_result.modified_count == 0:
                # Balance was insufficient at the moment of deduction (e.g. spent
                # elsewhere concurrently) — release the reserved account back to stock
                # and release the reserved account since the sale did not complete.
                await accounts_col.update_one(
                    {"_id": acc["_id"]},
                    {"$set": {"status": "available"}, "$unset": {"buyer_id": "", "sold_at": ""}}
                )
                await event.answer("❌ Insufficient balance! Please deposit and try again.", alert=True)
                return

            withdrawable_deducted = max(0, old_withdrawable - new_withdrawable)
            order_result = await orders_col.insert_one({
                "user_id": user_id,
                "account_id": str(acc["_id"]),
                "phone": phone,
                "country": country,
                "amount": retail_price,
                "wholesale_amount": price,
                "withdrawable_deducted": withdrawable_deducted,
                "status": "completed",
                "replacement_count": 0,
                "created_at": now_ist()
            })

            success_text = ui_theme.purchase_success(phone, twofa_password)
            await event.edit(
                success_text,
                buttons=[
                    *([r] if (r := rich_ui.copy_row(("📋 Copy number", phone),
                                                    ("📋 Copy 2FA", twofa_password))) else []),
                    [Button.inline("🔄 Request New OTP", f"resend_{phone}", style="primary")],
                    [Button.inline("🔙 Main Menu", b"goto_main_new", style="primary")]
                ]
            )
            user_states.pop(user_id, None)

            # Keep checking this exact Server 1 session until the FIRST OTP is
            # delivered. If Telegram deletes/revokes the account in between,
            # automatically issue another active number from the same country.
            asyncio.create_task(
                monitor_server1_purchase_until_first_otp(
                    account_id=acc["_id"],
                    order_id=order_result.inserted_id,
                    buyer_id=user_id,
                    country=country,
                    original_wholesale=price,
                    retail_price=retail_price,
                    scope_snapshot=dict(ctx()),
                )
            )

            # Admin notification
            try:
                buyer_entity = await ctx()['client'].get_entity(user_id)
                buyer_name = buyer_entity.first_name or buyer_entity.username or str(user_id)
            except:
                buyer_name = str(user_id)
            updated_user = await users_col.find_one({"user_id": user_id})
            new_balance = updated_user["balance"] if updated_user else 0
            wallet_line = ""
            admin_phone = phone
            for admin in await get_all_admin_ids():
                try:
                    await ctx()['client'].send_message(admin,
                        f"🛒 **New Purchase**\n"
                        f"Buyer: `{user_id}` - {buyer_name}\n"
                        f"Phone: `{admin_phone}`\n"
                        f"Country: {country}\n"
                        f"Price: ₹{retail_price}{wallet_line}\n"
                        f"Balance After: ₹{new_balance}"
                    )
                except:
                    pass
            await log_event(
                f"🛒 **New Account Purchase**\n"
                f"🖥️ Server: **Server 1**\n"
                f"👤 Buyer: {buyer_name} (`{user_id}`)\n"
                f"📱 Phone: `{phone}`\n"
                f"🌍 Country: {country}\n"
                f"💰 Price: ₹{retail_price}\n"
                f"👛 Balance After: ₹{new_balance}\n"
                f"🕐 Time: {now_ist().strftime('%d/%m/%Y %H:%M:%S')} IST"
            )
            try:
                left = await accounts_col.count_documents({"country": country, "status": "available"})
            except Exception:
                left = None
            asyncio.create_task(sales_feed.announce("Telegram Account", country, phone, retail_price, user_id, left))
            await event.answer("✅ Purchase successful!", alert=True)
            return

        # ---------- CANCEL PURCHASE ----------
        if data == "cancel_purchase":
            state = user_states.pop(user_id, None)
            if state and state.get("action") == "awaiting_confirmation":
                country = state["country"]
                total_count = await accounts_col.count_documents({"country": country, "status": "available"})
                if total_count == 0:
                    await event.edit("❌ No accounts left in this country.", buttons=[[Button.inline("🔙 Back", b"buy", style="primary")]])
                    return
                pipeline = [
                    {"$match": {"country": country, "status": "available"}},
                    {"$group": {"_id": "$price", "count": {"$sum": 1}}},
                    {"$sort": {"_id": 1}}
                ]
                agg = await accounts_col.aggregate(pipeline).to_list(length=None)
                btns = []
                rich_rows = []
                acct_markup = await get_account_markup()
                for item in agg:
                    price_val = item["_id"] if item["_id"] is not None else DEFAULT_PRICE
                    count = item["count"]
                    retail = round(price_val * acct_markup, 2)
                    btns.append([Button.inline(ui_theme.price_button(retail, count), f"price_{country}_{price_val}", style="primary")])
                    rich_rows.append((retail, count))
                btns.append([Button.inline("🔙 Back", b"buy", style="primary")])
                await rich_ui.present(event, ui_theme.country_prices(country, total_count), btns,
                                      ui_theme.rich_country_prices(country, rich_rows))
            else:
                await event.edit("❌ Cancelled.", buttons=[[Button.inline("🔙 Main Menu", b"main", style="primary")]])
            await event.answer()
            return

        # ---------- RESEND OTP ----------
        if data.startswith("resend_"):
            phone = data.split("_", 1)[1]
            if phone not in acc_mgr.clients:
                await event.answer("❌ Session expired. Contact admin.", alert=True)
                return

            key = (user_id, phone)
            already_waiting = key in pending_otp_requests

            # Keep waiting until Telegram actually sends a new OTP.
            # No short timeout: the request is cleared only after a new OTP
            # is successfully delivered to the buyer.
            pending_otp_requests[key] = True

            if already_waiting:
                await event.answer(
                    "⏳ Already waiting for a new OTP. It will be sent automatically when it arrives.",
                    alert=True,
                )
            else:
                await event.answer(
                    "✅ Please wait for the new OTP. It will be sent automatically as soon as it arrives.",
                    alert=True,
                )
            return

        # ---------- INACTIVE STOCK QUICK ACTIONS ----------
        if data.startswith("inactive_remove_"):
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return

            raw_id = data[len("inactive_remove_"):]
            try:
                oid = ObjectId(raw_id)
            except Exception:
                await event.answer("❌ Invalid account ID.", alert=True)
                return

            account = await accounts_col.find_one({"_id": oid})
            if not account:
                await event.answer("❌ Account already removed/not found.", alert=True)
                return

            phone = account.get("phone", "N/A")
            result = await accounts_col.delete_one({"_id": oid})
            if result.deleted_count:
                try:
                    await acc_mgr.remove_client(phone)
                except Exception:
                    pass
                await event.edit(
                    f"🗑️ **Removed From Stock**\n\n📱 Number: `{phone}`\n✅ Account deleted from database.",
                    buttons=None,
                )
                await event.answer("✅ Removed")
            else:
                await event.answer("❌ Could not remove account.", alert=True)
            return

        if data.startswith("inactive_replace_"):
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return

            raw_id = data[len("inactive_replace_"):]
            try:
                oid = ObjectId(raw_id)
            except Exception:
                await event.answer("❌ Invalid account ID.", alert=True)
                return

            account = await accounts_col.find_one({"_id": oid})
            if not account:
                await event.answer("❌ Account not found.", alert=True)
                return

            user_states[user_id] = {
                "action": "replace_inactive_session",
                "step": "await_session",
                "account_id": str(oid),
            }

            await event.edit(
                "♻️ **Replace Inactive Session**\n\n"
                f"📱 Number: `{account.get('phone', 'N/A')}`\n"
                f"👤 Name: **{account.get('tg_name', 'Unknown')}**\n"
                f"🌍 Country: `{account.get('country', 'N/A')}`\n"
                f"💰 Price: `₹{account.get('price', DEFAULT_PRICE)}`\n\n"
                "Send the **new Telethon StringSession** for this same account.\n\n"
                "The bot will validate it before returning this number to available stock.",
                buttons=[[Button.inline("❌ Cancel", b"admin_accounts", style="danger")]],
            )
            await event.answer()
            return

        # ---------- BALANCE ----------
        if data == "balance":
            user = await users_col.find_one({"user_id": user_id})
            bal = user["balance"] if user else 0
            wd = (user or {}).get("withdrawable_balance", 0) if await is_referral_enabled() else None
            await rich_ui.present(
                event,
                await menu_config.render("balance", balance=f"{bal:g}" if isinstance(bal,(int,float)) else bal),
                [[Button.inline("💳 Add Credit", b"deposit", style="success")],
                 [Button.inline("🔙 Back", b"main", style="primary")]],
                ui_theme.rich_balance(bal, wd),
            )
            await event.answer()
            return

        # ---------- DEPOSIT ----------
        if data == "deposit":
            pending_dep = await deposits_col.find_one(
                {"user_id": user_id, "status": "pending"}
            )
            if pending_dep:
                date_str = pending_dep["created_at"].strftime('%d/%m/%Y %H:%M')
                await event.edit(
                    ui_theme.pending_deposit(pending_dep['amount'], pending_dep.get('txn_id', 'N/A'), date_str),
                    buttons=[
                        [Button.inline("❌ Cancel This Deposit", f"cancel_my_deposit_{pending_dep['_id']}".encode(), style="danger")],
                        [Button.inline("🔙 Back", b"main", style="primary")],
                    ],
                )
                await event.answer()
                return

            async def _dep_prompt():
                return await menu_config.render("deposit_prompt", min_deposit=f"{MIN_DEPOSIT:g}")
            await binance_pay.choose_method(event, user_id, user_states, _dep_prompt)
            try:
                await event.answer()
            except Exception:
                pass
            return

        if data.startswith("cancel_my_deposit_"):
            dep_id = data[len("cancel_my_deposit_"):]
            dep = await deposits_col.find_one({"_id": ObjectId(dep_id)})
            if not dep or dep["user_id"] != user_id:
                await event.answer("❌ Not found.", alert=True)
                return
            if dep["status"] != "pending":
                await event.answer("Already processed — can't cancel now.", alert=True)
                return

            result = await deposits_col.update_one(
                {"_id": ObjectId(dep_id), "status": "pending"},
                {"$set": {"status": "cancelled_by_user"}},
            )
            if result.modified_count == 0:
                await event.answer("Already processed — can't cancel now.", alert=True)
                return

            for ref in dep.get("admin_msg_refs", []):
                try:
                    await bot.edit_message(
                        ref["admin_id"],
                        ref["message_id"],
                        f"🚫 **Deposit Cancelled by User**\nUser: `{user_id}`\n"
                        f"Amount: ₹{dep['amount']}\nTxn ID: `{dep.get('txn_id', 'N/A')}`",
                        buttons=None,
                    )
                except Exception:
                    pass

            await event.answer("✅ Deposit cancelled.")
            try:
                await event.delete()
            except Exception:
                pass

            await bot.send_message(
                event.chat_id,
                "✅ **Deposit cancelled.** You can now submit a new one.",
                buttons=[
                    [Button.inline("💳 New Deposit", b"deposit", style="success")],
                    [Button.inline("🔙 Main Menu", b"main", style="primary")],
                ],
            )
            return

        # ---------- ORDERS ----------
        if data == "orders":
            orders_cursor = orders_col.find({"user_id": user_id}).sort("created_at", -1)
            orders = await orders_cursor.to_list(length=20)
            deposits_cursor = deposits_col.find({"user_id": user_id, "status": "approved"}).sort("created_at", -1)
            deposits = await deposits_cursor.to_list(length=20)
            combined = []
            for o in orders:
                combined.append({
                    "type": "Purchase",
                    "phone": o.get("phone", "N/A"),
                    "country": o.get("country", "N/A"),
                    "amount": o.get("amount", 0),
                    "date": o["created_at"],
                })
            for d in deposits:
                combined.append({
                    "type": "Deposit",
                    "phone": "N/A",
                    "country": "N/A",
                    "amount": d.get("amount", 0),
                    "date": d["created_at"],
                })
            combined.sort(key=lambda x: x["date"], reverse=True)
            combined = combined[:20]
            lines = []
            for item in combined:
                date_str = item["date"].strftime('%d/%m/%Y')
                if item["type"] == "Purchase":
                    lines.append(ui_theme.history_purchase(item['phone'], item['country'], item['amount'], date_str))
                else:
                    lines.append(ui_theme.history_deposit(item['amount'], date_str))
            txt = ui_theme.history(lines)
            rich_items = [(i["type"], i["phone"], i["country"], i["amount"], i["date"].strftime('%d/%m/%Y'))
                          for i in combined]
            await rich_ui.present(event, txt, [[Button.inline("🔙 Back", b"main", style="primary")]],
                                  ui_theme.rich_history(rich_items))
            await event.answer()
            return

        # ---------- MAIN ----------
        if data == "main":
            await send_main_menu(event)
            await event.answer()
            return

        # ---------- ADMIN PANEL ----------
        if data == "admin":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            btns = [
                [Button.inline("📦 Accounts & Stock", b"admin_cat_accounts", style="primary")],
                [Button.inline("💰 Finance & Transactions", b"admin_cat_finance", style="primary")],
                [Button.inline("⚙️ Bot Settings", b"admin_cat_settings", style="primary")],
                [Button.inline("📝 Messages & Buttons", b"mc:home", style="primary")],
                [Button.inline("📱 WhatsApp Management", b"wa_admin", style="success")],
                [Button.inline("🎛 User Control", b"uc_home", style="success")],
            ]
            btns.append([Button.inline("🔙 Back", b"main", style="primary")])
            try:
                stats = [("👥 Users", await users_col.count_documents({})),
                         ("🔐 Telegram accounts in stock", await accounts_col.count_documents({"status": "available"})),
                         ("📱 WhatsApp numbers listed", len(await wa_shop.available_accounts())),
                         ("⏳ Deposits waiting", await deposits_col.count_documents({"status": "pending"}))]
                admin_md = ui_theme.rich_admin_home(stats)
            except Exception:
                admin_md = None
            await rich_ui.present(event, "⚙️ **Admin Panel**\n\nChoose a category:", btns, admin_md)
            await event.answer()
            return

        if data == "admin_cat_accounts":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            btns = [
                [Button.inline("➕ Add Account (OTP)", b"admin_add_otp", style="success")],
                [Button.inline("📥 Add Account (Session)", b"admin_add_sess", style="success")],
                [Button.inline("📦 Add Accounts to Stock", b"admin_add_stock", style="success")],
                [Button.inline("📋 Accounts (List)", b"admin_accounts", style="primary")],
                [Button.inline("💲 Set Stock Price", b"admin_setprice", style="primary")],
                [Button.inline("📈 Set Stock Markup", b"admin_account_markup", style="primary")],
                [Button.inline("🔙 Back to Admin Menu", b"admin", style="primary")],
            ]
            await event.edit("📦 **Accounts & Stock**", buttons=btns)
            await event.answer()
            return

        if data == "admin_account_markup":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            cur = await get_account_markup()
            user_states[user_id] = {"action": "set_account_markup", "step": "await_value"}
            note = "\n\nThis markup is applied on top of Server 1 stock prices. Example: `1.20` = +20%."
            await event.edit(
                f"📈 Current account markup: **{cur}x**\n\n"
                f"Send new multiplier (e.g. `1.2` for 20% markup, `1.0` for none):" + note,
                buttons=[[Button.inline("🔙 Cancel", b"admin_cat_accounts", style="danger")]]
            )
            await event.answer()
            return

        if data == "admin_cat_finance":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            btns = [
                [Button.inline("💰 Add Balance", b"admin_addbal", style="success")],
                [Button.inline("💲 Set Price", b"admin_setprice", style="primary")],
                [Button.inline("🏦 Set UPI ID", b"admin_set_upi", style="primary")],
                [Button.inline("⚡ Instant UPI (Email)", b"upim_admin", style="success")],
                [Button.inline("🪙 Binance Deposits", b"bnb_admin", style="success")],
                [Button.inline("📢 Sales Proof Channel", b"sf_admin", style="success")],
                [Button.inline("🕒 Pending Deposits", b"admin_deposits", style="primary")],
                [Button.inline("📜 Transaction History", b"admin_transactions", style="primary")],
                [Button.inline("📜 Withdrawal History", b"admin_withdrawals", style="primary")],
                [Button.inline("💸 Set Min Withdrawal", b"admin_minwithdraw", style="primary")],
                [Button.inline("🎁 Referral Bonus Settings", b"admin_referral_settings", style="primary")],
                [Button.inline("🔙 Back to Admin Menu", b"admin", style="primary")],
            ]
            await event.edit("💰 **Finance & Transactions**", buttons=btns)
            await event.answer()
            return

        if data == "admin_set_upi":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            cur_upi = await get_upi_id()
            cur_name = await get_payee_name()
            btns = [
                [Button.inline("✏️ Edit UPI ID", b"admin_edit_upi_id", style="primary")],
                [Button.inline("✏️ Edit Payee Name", b"admin_edit_payee_name", style="primary")],
                [Button.inline("🔙 Back", b"admin_cat_settings", style="primary")],
            ]
            await event.edit(
                f"🏦 **UPI Settings**\n\n"
                f"Current UPI ID: `{cur_upi or 'Not set'}`\n"
                f"Current Payee Name: `{cur_name or 'Not set'}`\n\n"
                f"Deposits stay disabled for your customers until you set a UPI ID.",
                buttons=btns
            )
            await event.answer()
            return

        if data == "admin_edit_upi_id":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            user_states[user_id] = {"action": "set_upi_id", "step": "await_value"}
            await event.edit(
                "🏦 Send your UPI ID (e.g. `yourname@upi`):",
                buttons=[[Button.inline("🔙 Cancel", b"admin_set_upi", style="danger")]]
            )
            await event.answer()
            return

        if data == "admin_edit_payee_name":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            user_states[user_id] = {"action": "set_payee_name", "step": "await_value"}
            await event.edit(
                "🏦 Send the payee/business name to show on the QR (e.g. `Rahul's OTP Store`):",
                buttons=[[Button.inline("🔙 Cancel", b"admin_set_upi", style="danger")]]
            )
            await event.answer()
            return

        if data == "admin_referral_settings":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            cur_percent = await get_referral_bonus_percent()
            cur_max = await get_referral_bonus_max()
            enabled = await is_referral_enabled()
            btns = [
                [Button.inline("🔴 Turn OFF" if enabled else "🟢 Turn ON", b"admin_toggle_referral", style="danger" if enabled else "success")],
                [Button.inline("✏️ Edit Bonus %", b"admin_set_ref_percent", style="primary")],
                [Button.inline("✏️ Edit Max Cap (₹)", b"admin_set_ref_max", style="primary")],
                [Button.inline("🔙 Back to Finance Menu", b"admin_cat_finance", style="primary")],
            ]
            await event.edit(
                f"🎁 **Referral Bonus Settings**\n\n"
                f"Status: {'🟢 ON' if enabled else '🔴 OFF'}\n\n" +
                f"Current: **{cur_percent}%** of first deposit, capped at **₹{cur_max}**\n\n"
                f"Example: A ₹100 deposit currently pays a "
                f"₹{round(min(100 * (cur_percent/100), cur_max), 2)} referral bonus.",
                buttons=btns
            )
            await event.answer()
            return

        if data == "admin_toggle_referral":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            new_state = not await is_referral_enabled()
            await set_referral_enabled(new_state)
            await event.answer(f"Referral program turned {'ON' if new_state else 'OFF'}.")
            # Re-render the settings screen with the updated state
            cur_percent = await get_referral_bonus_percent()
            cur_max = await get_referral_bonus_max()
            btns = [
                [Button.inline("🔴 Turn OFF" if new_state else "🟢 Turn ON", b"admin_toggle_referral", style="danger" if new_state else "success")],
                [Button.inline("✏️ Edit Bonus %", b"admin_set_ref_percent", style="primary")],
                [Button.inline("✏️ Edit Max Cap (₹)", b"admin_set_ref_max", style="primary")],
                [Button.inline("🔙 Back to Finance Menu", b"admin_cat_finance", style="primary")],
            ]
            await event.edit(
                f"🎁 **Referral Bonus Settings**\n\n"
                f"Status: {'🟢 ON' if new_state else '🔴 OFF'}\n\n"
                f"Current: **{cur_percent}%** of first deposit, capped at **₹{cur_max}**\n\n"
                f"Example: A ₹100 deposit currently pays a "
                f"₹{round(min(100 * (cur_percent/100), cur_max), 2)} referral bonus.",
                buttons=btns
            )
            return

        if data == "admin_set_ref_percent":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            user_states[user_id] = {"action": "set_ref_percent", "step": "await_value"}
            await event.edit(
                "📈 Send new referral bonus **percentage** (e.g. `10` for 10%):",
                buttons=[[Button.inline("🔙 Cancel", b"admin_referral_settings", style="primary")]]
            )
            await event.answer()
            return

        if data == "admin_set_ref_max":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            user_states[user_id] = {"action": "set_ref_max", "step": "await_value"}
            await event.edit(
                "💸 Send new referral bonus **max cap** in ₹ (e.g. `5`):",
                buttons=[[Button.inline("🔙 Cancel", b"admin_referral_settings", style="primary")]]
            )
            await event.answer()
            return

        if data == "admin_cat_settings":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return

            cur_upi = await get_upi_id()
            cur_name = await get_payee_name()
            cur_support = await get_support_link()
            cur_force = await get_force_join_channels()
            cur_ref = await get_referral_bonus_percent()
            cur_ref_max = await get_referral_bonus_max()
            cur_markup = await get_account_markup()

            logs_display = str(LOGS_CHANNEL_ID) if LOGS_CHANNEL_ID else "Not set"
            force_display = ", ".join(cur_force) if cur_force else "Disabled"

            text = (
                "⚙️ **All Bot Settings**\n\n"
                f"🤖 Bot Name: `{BOT_DISPLAY_NAME}`\n"
                f"💵 Default Stock Price: `₹{DEFAULT_PRICE}`\n"
                f"💳 Minimum Deposit: `₹{MIN_DEPOSIT}`\n"
                f"🏦 UPI ID: `{cur_upi or 'Not set'}`\n"
                f"👤 Payee Name: `{cur_name or 'Not set'}`\n"
                f"📞 Support: `{cur_support or 'Not set'}`\n"
                f"📢 Force Join: `{force_display}`\n"
                f"📝 Logs Channel: `{logs_display}`\n"
                f"🎁 Referral: `{cur_ref}%` (max ₹{cur_ref_max})\n"
                f"📈 Stock Markup: `{cur_markup}`"
            )

            btns = [
                [Button.inline("🤖 Bot Name", b"admin_setting_bot_name", style="primary"),
                 Button.inline("📝 Logs Channel", b"admin_setting_logs", style="primary")],
                [Button.inline("💵 Default Price", b"admin_setting_default_price", style="primary"),
                 Button.inline("💳 Min Deposit", b"admin_setting_min_deposit", style="primary")],
                [Button.inline("🏦 UPI / Payee", b"admin_set_upi", style="primary"),
                 Button.inline("📞 Support Link", b"admin_support", style="primary")],
                [Button.inline("📢 Force Join", b"admin_force_join", style="primary"),
                 Button.inline("🎁 Referral", b"admin_referral_settings", style="primary")],
                [Button.inline("📈 Stock Markup", b"admin_account_markup", style="primary"),
                 Button.inline("💲 Stock Price", b"admin_setprice", style="primary")],
                [Button.inline("👤 Manage Admins", b"admin_manage_admins", style="primary")],
                [Button.inline("🔐 Startup Config", b"admin_startup_config", style="primary")],
                [Button.inline("🔙 Back to Admin Menu", b"admin", style="primary")],
            ]
            await event.edit(text, buttons=btns)
            await event.answer()
            return

        if data == "admin_setting_bot_name":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            user_states[user_id] = {"action": "set_runtime_setting", "key": "bot_display_name"}
            await event.edit(
                f"🤖 **Bot Display Name**\n\nCurrent: `{BOT_DISPLAY_NAME}`\n\nSend the new display name:",
                buttons=[[Button.inline("🔙 Cancel", b"admin_cat_settings", style="danger")]]
            )
            await event.answer()
            return

        if data == "admin_setting_logs":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            current = str(LOGS_CHANNEL_ID) if LOGS_CHANNEL_ID else "Not set"
            user_states[user_id] = {"action": "set_runtime_setting", "key": "logs_channel_id"}
            await event.edit(
                f"📝 **Logs Channel**\n\nCurrent: `{current}`\n\n"
                "Send numeric ID like `-1001234567890`, or `remove` to disable.",
                buttons=[[Button.inline("🔙 Cancel", b"admin_cat_settings", style="danger")]]
            )
            await event.answer()
            return

        if data == "admin_setting_default_price":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            user_states[user_id] = {"action": "set_runtime_setting", "key": "default_price"}
            await event.edit(
                f"💵 **Default Stock Price**\n\nCurrent: `₹{DEFAULT_PRICE}`\n\nSend the new default price:",
                buttons=[[Button.inline("🔙 Cancel", b"admin_cat_settings", style="danger")]]
            )
            await event.answer()
            return

        if data == "admin_setting_min_deposit":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            user_states[user_id] = {"action": "set_runtime_setting", "key": "min_deposit"}
            await event.edit(
                f"💳 **Minimum Deposit**\n\nCurrent: `₹{MIN_DEPOSIT}`\n\nSend the new minimum deposit:",
                buttons=[[Button.inline("🔙 Cancel", b"admin_cat_settings", style="danger")]]
            )
            await event.answer()
            return

        if data == "admin_startup_config":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            await event.edit(
                "🔐 **Startup Config**\n\n"
                "These must stay in `.env` because the bot needs them before startup:\n\n"
                f"• API_ID: `{'Set ✅' if API_ID else 'Missing ❌'}`\n"
                f"• API_HASH: `{'Set ✅' if API_HASH else 'Missing ❌'}`\n"
                f"• BOT_TOKEN: `{'Set ✅' if BOT_TOKEN else 'Missing ❌'}`\n"
                f"• MONGO_URL: `{'Set ✅' if MONGO_URL else 'Missing ❌'}`\n"
                f"• MONGO_DB_NAME: `{MONGO_DB_NAME}`\n"
                f"• ADMIN_IDS: `{', '.join(str(x) for x in ADMIN_IDS) if ADMIN_IDS else 'Missing'}`\n\n"
                "Secret values are not displayed.",
                buttons=[[Button.inline("🔙 Back", b"admin_cat_settings", style="primary")]]
            )
            await event.answer()
            return

        if data == "admin_force_join":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            channels = await get_force_join_channels()
            cur = ", ".join(channels) if channels else "None set"
            btns = [
                [Button.inline("✏️ Set Channels", b"admin_set_force_join", style="primary")],
                [Button.inline("🗑️ Clear (disable)", b"admin_clear_force_join", style="danger")],
                [Button.inline("🔙 Back", b"admin_cat_settings", style="primary")],
            ]
            await event.edit(
                f"📢 **Force-Join Channels**\n\n"
                f"Current: `{cur}`\n\n"
                f"Users must join all of these before they can use this bot. "
                f"Users must join all configured chats before using the bot.",
                buttons=btns
            )
            await event.answer()
            return

        if data == "admin_set_force_join":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            user_states[user_id] = {"action": "set_force_join", "step": "await_value"}
            await event.edit(
                "📢 Send the channels (comma-separated), e.g. `@mychannel, @mygroup` "
                "or numeric chat IDs like `-1001234567890`:",
                buttons=[[Button.inline("🔙 Cancel", b"admin_force_join", style="danger")]]
            )
            await event.answer()
            return

        if data == "admin_clear_force_join":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            await set_force_join_channels([])
            await event.answer("✅ Force-join disabled.")
            await event.edit(
                "📢 **Force-Join Channels**\n\nCurrent: `None set`",
                buttons=[
                    [Button.inline("✏️ Set Channels", b"admin_set_force_join", style="primary")],
                    [Button.inline("🔙 Back", b"admin_cat_settings", style="primary")],
                ]
            )
            return

        if data == "admin_manage_admins":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            dynamic_ids = await get_dynamic_admin_ids()
            lines = ["👑 **Founding Admins** (from .env, permanent):"]
            for aid in ADMIN_IDS:
                name = await get_display_name(aid)
                lines.append(f"• {name} — `{aid}`")
            lines.append("\n👤 **Added Admins** (removable, no restart needed):")
            if dynamic_ids:
                for aid in dynamic_ids:
                    name = await get_display_name(aid)
                    lines.append(f"• {name} — `{aid}`")
            else:
                lines.append("_None yet._")
            btns = [
                [Button.inline("➕ Add Admin", b"admin_add_admin", style="success")],
                [Button.inline("➖ Remove Admin", b"admin_remove_admin", style="danger")],
                [Button.inline("🔙 Back", b"admin_cat_settings", style="primary")],
            ]
            await event.edit("\n".join(lines), buttons=btns)
            await event.answer()
            return

        if data == "admin_add_admin":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            user_states[user_id] = {"action": "add_admin", "step": "await_id"}
            await event.edit(
                "➕ Send the **Telegram user ID** to make admin (ask them to message "
                "@userinfobot to get their ID):",
                buttons=[[Button.inline("🔙 Cancel", b"admin_manage_admins", style="danger")]]
            )
            await event.answer()
            return

        if data == "admin_remove_admin":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            dynamic_ids = await get_dynamic_admin_ids()
            if not dynamic_ids:
                await event.answer("No added admins to remove (founding admins can't be removed here).", alert=True)
                return
            btns = []
            for aid in dynamic_ids:
                name = await get_display_name(aid)
                btns.append([Button.inline(f"❌ {name} ({aid})", f"do_remove_admin_{aid}", style="danger")])
            btns.append([Button.inline("🔙 Back", b"admin_manage_admins", style="primary")])
            await event.edit("➖ **Select an admin to remove:**", buttons=btns)
            await event.answer()
            return

        if data.startswith("do_remove_admin_"):
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            target_id = int(data[len("do_remove_admin_"):])
            await remove_dynamic_admin(target_id)
            await event.answer(f"✅ Removed admin {target_id}.", alert=True)
            dynamic_ids = await get_dynamic_admin_ids()
            btns = []
            for aid in dynamic_ids:
                name = await get_display_name(aid)
                btns.append([Button.inline(f"❌ {name} ({aid})", f"do_remove_admin_{aid}", style="danger")])
            btns.append([Button.inline("🔙 Back", b"admin_manage_admins", style="primary")])
            await event.edit(
                "➖ **Select an admin to remove:**" if dynamic_ids else "➖ No added admins left.",
                buttons=btns if dynamic_ids else [[Button.inline("🔙 Back", b"admin_manage_admins", style="primary")]]
            )
            return

        # ---------- ADMIN ADD ACCOUNTS TO STOCK (BULK) ----------
        if data == "admin_add_stock":
            user_states[user_id] = {"action": "add_stock", "step": "await_bulk"}
            await event.edit(
                "➕ **Add Accounts to Stock**\n\n"
                "Send in this format:\n\n"
                "`CountryName|price|2FA`\n"
                "`account_data_line_1`\n"
                "`account_data_line_2`\n"
                "`....`\n\n"
                "**Example:**\n"
                "`India|55|real1`\n"
                "`session_string_1`\n"
                "`session_string_2`\n"
                "`....`\n\n"
                "First line = country|price|2FA (2FA password, send `none` if accounts have no 2FA), "
                "every line after that = one session string (one account per line).",
                buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]]
            )
            await event.answer()
            return

        # ---------- OTHER ADMIN HANDLERS ----------
        if data == "admin_add_otp":
            await start_add_phone_flow(event)
            await event.answer()
            return
        if data == "admin_add_sess":
            await start_add_session_flow(event)
            await event.answer()
            return
        if data == "admin_addbal":
            user_states[user_id] = {"action": "add_balance", "step": "await_user_id"}
            await event.edit("👤 Send user ID:", buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]])
            await event.answer()
            return
        if data == "admin_deposits":
            cursor = deposits_col.find({"status": "pending"}).sort("created_at", 1)
            pending = await cursor.to_list(length=10)
            if not pending:
                await event.answer("No pending deposits.", alert=True)
                return
            btns = []
            for dep in pending:
                txn_id = dep.get('txn_id', 'N/A')
                tag = ""
                btns.append([
                    Button.inline(f"✅ Approve {tag}₹{dep['amount']} ({txn_id})", f"approve_{dep['_id']}", style="success"),
                    Button.inline(f"❌ Reject", f"reject_{dep['_id']}", style="danger")
                ])
            btns.append([Button.inline("🔙 Back", b"admin", style="primary")])
            await event.edit("🕒 **Pending Manual Deposits**", buttons=btns)
            await event.answer()
            return
        if data.startswith("approve_"):
            dep_id = data.split("_", 1)[1]
            # Atomic: approve only if the deposit is still pending.
            result = await deposits_col.update_one(
                {"_id": ObjectId(dep_id), "status": "pending"},
                {"$set": {"status": "approved", "approved_at": now_ist(), "approved_via": "admin_manual"}}
            )
            if result.modified_count == 0:
                await event.answer("Already processed.", alert=True)
                return
            deposit = await deposits_col.find_one({"_id": ObjectId(dep_id)})
            admin_name = await get_display_name(user_id)
            await finalize_deposit_credit(
                deposit, approver_label=f"{admin_name} (`{user_id}`)",
                admin_click_event=event, admin_user_id=user_id
            )
            await event.answer("✅ Approved")
            return
        if data.startswith("reject_"):
            dep_id = data.split("_", 1)[1]
            result = await deposits_col.update_one(
                {"_id": ObjectId(dep_id), "status": "pending"},
                {"$set": {"status": "rejected"}}
            )
            if result.modified_count == 0:
                await event.answer("Already processed.", alert=True)
                return
            deposit = await deposits_col.find_one({"_id": ObjectId(dep_id)})
            admin_name = await get_display_name(user_id)
            orig_msg = await event.get_message()
            original_caption = (orig_msg.text or orig_msg.message or "") if orig_msg else ""
            new_caption = (
                original_caption
                + f"\n\n❌ **REJECTED** by {admin_name}\n"
                + f"🕐 {now_ist().strftime('%d/%m/%Y %H:%M:%S')} IST"
            )
            try:
                await event.edit(new_caption, buttons=None)
            except MessageNotModifiedError:
                pass
            except Exception as e:
                logging.error(f"Could not edit reject message: {e}")
            try:
                await ctx()['client'].send_message(
                    deposit["user_id"],
                    f"❌ **Deposit Rejected.**\nIf you believe this is a mistake, please contact support."
                )
            except Exception:
                pass
            await event.answer("❌ Rejected")
            return
        if data == "admin_setprice":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return

            available_count = await accounts_col.count_documents({"status": "available"})
            await event.edit(
                "💲 **Server 1 Stock Price Manager**\n\n"
                f"📦 Available stock: **{available_count}**\n\n"
                "Choose what you want to update:",
                buttons=[
                    [Button.inline("📱 One Number", b"admin_price_one", style="primary")],
                    [Button.inline("🌍 Country Stock", b"admin_price_country", style="primary")],
                    [Button.inline("🏷 Current Price Group", b"admin_price_group", style="primary")],
                    [Button.inline("📦 All Available Stock", b"admin_price_all", style="primary")],
                    [Button.inline("⚙️ Default Price Only", b"admin_price_default", style="primary")],
                    [Button.inline("🔙 Back", b"admin_cat_finance", style="primary")],
                ],
            )
            await event.answer()
            return

        if data == "admin_price_one":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            user_states[user_id] = {"action": "set_stock_price", "mode": "one", "step": "await_target"}
            await event.edit(
                "📱 **Change One Account Price**\n\n"
                "Send the phone number exactly as stored in stock.\n"
                "Example: `919876543210`",
                buttons=[[Button.inline("🔙 Cancel", b"admin_setprice", style="danger")]],
            )
            await event.answer()
            return

        if data == "admin_price_country":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            countries = await accounts_col.distinct("country", {"status": "available"})
            preview = ", ".join(str(c) for c in countries[:20]) if countries else "No available stock"
            user_states[user_id] = {"action": "set_stock_price", "mode": "country", "step": "await_target"}
            await event.edit(
                "🌍 **Change Country Stock Price**\n\n"
                "Send the country name exactly as shown in stock.\n\n"
                f"Available: `{preview}`",
                buttons=[[Button.inline("🔙 Cancel", b"admin_setprice", style="danger")]],
            )
            await event.answer()
            return

        if data == "admin_price_group":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            prices = await accounts_col.distinct("price", {"status": "available"})
            prices = sorted([p for p in prices if p is not None])
            preview = ", ".join(f"₹{p}" for p in prices[:25]) if prices else "No available stock"
            user_states[user_id] = {"action": "set_stock_price", "mode": "price_group", "step": "await_target"}
            await event.edit(
                "🏷 **Change Price Group**\n\n"
                "Send the CURRENT price whose available stock you want to change.\n\n"
                f"Current prices: `{preview}`",
                buttons=[[Button.inline("🔙 Cancel", b"admin_setprice", style="danger")]],
            )
            await event.answer()
            return

        if data == "admin_price_all":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            count = await accounts_col.count_documents({"status": "available"})
            if count == 0:
                await event.answer("❌ No available stock.", alert=True)
                return
            user_states[user_id] = {
                "action": "set_stock_price",
                "mode": "all",
                "step": "await_new_price",
                "query": {"status": "available"},
                "matched_count": count,
                "target_label": "all available stock",
            }
            await event.edit(
                f"📦 **All Available Stock**\n\n"
                f"Matched accounts: **{count}**\n\n"
                "Send the NEW price:",
                buttons=[[Button.inline("🔙 Cancel", b"admin_setprice", style="danger")]],
            )
            await event.answer()
            return

        if data == "admin_price_default":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            user_states[user_id] = {"action": "set_price", "step": "await_price"}
            await event.edit(
                "⚙️ **Default Price Only**\n\n"
                "This does NOT modify existing stock.\n"
                "Send new default price (e.g. `50`):",
                buttons=[[Button.inline("🔙 Cancel", b"admin_setprice", style="danger")]],
            )
            await event.answer()
            return

        if data == "admin_price_confirm":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return

            state = user_states.get(user_id)
            if not state or state.get("action") != "set_stock_price" or state.get("step") != "await_confirm":
                await event.answer("❌ Price update session expired. Start again.", alert=True)
                return

            query = state.get("query") or {}
            new_price = state.get("new_price")
            matched_count = await accounts_col.count_documents(query)
            if matched_count <= 0:
                user_states.pop(user_id, None)
                await event.edit(
                    "❌ No matching available stock found anymore.",
                    buttons=[[Button.inline("🔙 Price Manager", b"admin_setprice", style="primary")]],
                )
                await event.answer()
                return

            result = await accounts_col.update_many(
                query,
                {"$set": {"price": new_price, "price_updated_at": now_ist(), "price_updated_by": user_id}},
            )

            admin_name = await get_display_name(user_id)
            target_label = state.get("target_label", "selected stock")
            await log_event(
                f"💲 **Server 1 Stock Price Updated**\n"
                f"👤 Admin: {admin_name} (`{user_id}`)\n"
                f"🎯 Target: {target_label}\n"
                f"💰 New Price: ₹{new_price}\n"
                f"📦 Updated: {result.modified_count} account(s)"
            )

            user_states.pop(user_id, None)
            await event.edit(
                f"✅ **Price Updated**\n\n"
                f"🎯 Target: {target_label}\n"
                f"💰 New price: **₹{new_price}**\n"
                f"📦 Accounts updated: **{result.modified_count}**",
                buttons=[
                    [Button.inline("💲 Change More Prices", b"admin_setprice", style="primary")],
                    [Button.inline("🔙 Admin Menu", b"admin", style="primary")],
                ],
            )
            await event.answer("✅ Stock price updated.")
            return

        if data == "admin_price_cancel_confirm":
            user_states.pop(user_id, None)
            await event.edit(
                "❌ Price change cancelled.",
                buttons=[[Button.inline("🔙 Price Manager", b"admin_setprice", style="primary")]],
            )
            await event.answer()
            return
        if data == "admin_support":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            user_states[user_id] = {"action": "set_support_link", "step": "await_link"}
            await event.edit("📞 Send support link or 'remove':", buttons=[[Button.inline("🔙 Cancel", b"admin_cat_settings", style="danger")]])
            await event.answer()
            return
        if data == "admin_minwithdraw":
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            user_states[user_id] = {"action": "set_min_withdraw", "step": "await_value"}
            await event.edit("💸 Send new minimum withdrawal amount:", buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]])
            await event.answer()
            return
        # ---------- ADD COUNTRY ----------
        if data.startswith("addcountry_"):
            if data == "addcountry_new":
                state = user_states.get(user_id)
                if not state or state.get("action") not in ("add_phone_otp", "add_session"):
                    await event.answer("❌ Session expired. Start again.", alert=True)
                    return
                state["step"] = "country_manual"
                await event.edit("🌍 Send new country code (e.g., IN):", buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]])
            else:
                country = data[len("addcountry_"):]
                state = user_states.get(user_id)
                if not state or state.get("action") not in ("add_phone_otp", "add_session"):
                    await event.answer("❌ Session expired. Start again.", alert=True)
                    return
                state["country"] = country
                state["step"] = "price"
                await event.edit("💵 Send price (e.g., 50):", buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]])
            await event.answer()
            return

        # ---------- APPROVE / REJECT WITHDRAWAL ----------
        if data.startswith("wapprove_") or data.startswith("wreject_"):
            if not await is_admin(user_id):
                await event.answer("❌ Unauthorized", alert=True)
                return
            parts = data.split("_", 1)
            action = parts[0]
            w_id = parts[1]
            withdrawal = await withdrawals_col.find_one({"_id": ObjectId(w_id)})
            if not withdrawal or withdrawal["status"] != "pending":
                await event.answer("Already processed.", alert=True)
                return
            if action == "wapprove":
                # Funds were already reserved (deducted) when the request was
                # submitted — approval just confirms it, no further deduction.
                await withdrawals_col.update_one(
                    {"_id": ObjectId(w_id)},
                    {"$set": {"status": "approved", "processed_at": now_ist()}}
                )
                try:
                    await ctx()['client'].send_message(withdrawal["user_id"], f"✅ Withdrawal of ₹{withdrawal['amount']} approved.")
                except:
                    pass
                await event.edit("✅ Withdrawal approved.", buttons=[[Button.inline("🔙 Admin Menu", b"admin", style="primary")]])
            else:
                # Refund the reserved amount back since the withdrawal did not happen.
                await users_col.update_one(
                    {"user_id": withdrawal["user_id"]},
                    {"$inc": {"balance": withdrawal["amount"], "withdrawable_balance": withdrawal["amount"]}},
                    upsert=True
                )
                await withdrawals_col.update_one(
                    {"_id": ObjectId(w_id)},
                    {"$set": {"status": "rejected", "processed_at": now_ist()}}
                )
                try:
                    await ctx()['client'].send_message(
                        withdrawal["user_id"],
                        f"❌ Withdrawal of ₹{withdrawal['amount']} rejected. "
                        f"The amount has been refunded to your withdrawable balance."
                    )
                except:
                    pass
                await event.edit("❌ Withdrawal rejected (amount refunded to user).",
                                  buttons=[[Button.inline("🔙 Admin Menu", b"admin", style="primary")]])
            await event.answer()
            return

        # ---------- UNKNOWN ----------
        await event.answer("❓ Unknown action. Use menu buttons.", alert=True)

    except Exception as e:
        logging.error(f"❌ Callback error: {e}", exc_info=True)
        await report_error_to_admins(event, data if 'data' in locals() else "?", e)
        try:
            await event.answer("❌ Something went wrong.", alert=True)
        except:
            pass


# ============================================================
#  3. USER WITHDRAWALS HISTORY (pagination)
# ============================================================

async def show_user_withdrawals(event, user_id):
    try:
        state = user_states.get(user_id, {})
        page = state.get("user_wd_page", 1)
        per_page = 10

        query = {"user_id": user_id}
        total = await withdrawals_col.count_documents(query)
        total_pages = max(1, (total + per_page - 1) // per_page)
        if page > total_pages:
            page = total_pages
            state["user_wd_page"] = page
            user_states[user_id] = state

        skip = (page - 1) * per_page
        cursor = withdrawals_col.find(query).sort("created_at", -1).skip(skip).limit(per_page)
        withdrawals = await cursor.to_list(length=per_page)

        if not withdrawals:
            txt = "💸 **Your Withdrawal History**\n\nNo withdrawals found."
        else:
            lines = []
            for wd in withdrawals:
                status_emoji = {"pending": "🟡", "approved": "🟢", "rejected": "🔴"}.get(wd.get("status"), "❓")
                date_str = wd["created_at"].strftime('%d/%m/%Y %H:%M')
                lines.append(
                    f"{status_emoji} ₹{wd['amount']} | UPI: {wd.get('upi_id','N/A')} | {wd.get('status','unknown')} | {date_str}"
                )
            txt = f"💸 **Your Withdrawal History** – Page {page}/{total_pages}\n" + "\n".join(lines)

        btns = []
        page_row = []
        if page > 1:
            page_row.append(Button.inline("⬅️ Prev", f"user_wd_page_{page-1}", style="primary"))
        if page < total_pages:
            page_row.append(Button.inline("Next ➡️", f"user_wd_page_{page+1}", style="primary"))
        if page_row:
            btns.append(page_row)
        btns.append([Button.inline("🔙 Back to Referral", b"referral_info", style="primary")])

        await event.edit(txt, buttons=btns)
    except Exception as e:
        logging.error(f"Error in show_user_withdrawals: {e}", exc_info=True)
        await event.edit("❌ Error loading withdrawals.", buttons=[[Button.inline("🔙 Back", b"referral_info", style="primary")]])


# ============================================================
#  4. ADD PHONE (OTP) AND SESSION FLOWS (existing)
# ============================================================

async def start_add_phone_flow(event):
    user_states[event.sender_id] = {"action": "add_phone_otp", "step": "phone"}
    await event.edit("📱 Send phone (e.g., +919876543210):", buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]])

async def process_phone_otp_step(event):
    user_id = event.sender_id
    state = user_states.get(user_id)
    if not state or state["action"] != "add_phone_otp":
        return
    step = state["step"]
    if step == "phone":
        phone = event.message.text.strip()
        state["phone"] = phone
        temp_client = TelegramClient(StringSession(), API_ID, API_HASH)
        await temp_client.connect()
        try:
            sent = await temp_client.send_code_request(phone)
            state["temp_client"] = temp_client
            state["phone_code_hash"] = sent.phone_code_hash
            state["step"] = "otp"
            await event.respond("✉️ OTP sent! Send code:", buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]])
        except Exception as e:
            await temp_client.disconnect()
            await event.respond(f"❌ Error: {str(e)}", buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]])
            user_states.pop(user_id, None)
    elif step == "otp":
        code = event.message.text.strip()
        temp_client = state["temp_client"]
        try:
            await temp_client.sign_in(state["phone"], code)
        except SessionPasswordNeededError:
            state["step"] = "2fa"
            await event.respond("🔒 2FA password required. Send password:", buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]])
            return
        except Exception as e:
            await temp_client.disconnect()
            await event.respond(f"❌ Login failed: {str(e)}", buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]])
            user_states.pop(user_id, None)
            return
        session_str = temp_client.session.save()
        state["session"] = session_str
        state["step"] = "choose_country"
        existing = await get_existing_countries()
        btns = [[Button.inline(c, f"addcountry_{c}", style="primary")] for c in existing]
        btns.append([Button.inline("➕ New Country", b"addcountry_new", style="primary")])
        btns.append([Button.inline("🔙 Cancel", b"admin", style="danger")])
        await temp_client.disconnect()
        await event.respond("🌍 Select country or add new:", buttons=btns)
    elif step == "2fa":
        password = event.message.text.strip()
        temp_client = state["temp_client"]
        try:
            await temp_client.sign_in(password=password)
            session_str = temp_client.session.save()
            state["session"] = session_str
            state["twofa_password"] = password
            state["step"] = "choose_country"
            existing = await get_existing_countries()
            btns = [[Button.inline(c, f"addcountry_{c}", style="primary")] for c in existing]
            btns.append([Button.inline("➕ New Country", b"addcountry_new", style="primary")])
            btns.append([Button.inline("🔙 Cancel", b"admin", style="danger")])
            await temp_client.disconnect()
            await event.respond("🌍 Select country or add new:", buttons=btns)
        except Exception as e:
            await temp_client.disconnect()
            await event.respond(f"❌ 2FA failed: {str(e)}", buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]])
            user_states.pop(user_id, None)
    elif step == "country_manual":
        country = event.message.text.strip().upper()
        state["country"] = country
        state["step"] = "price"
        await event.respond("💵 Send price (e.g., 50):", buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]])
    elif step == "price":
        try:
            price = float(event.message.text.strip())
            if price <= 0:
                raise ValueError
        except:
            await event.respond("❌ Invalid price. Send positive number:", buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]])
            return
        state["price"] = price
        phone = state["phone"]
        country = state["country"]
        session_str = state["session"]
        twofa_password = state.get("twofa_password")
        insert_data = {
            "phone": phone,
            "country": country,
            "session_string": session_str,
            "status": "available",
            "price": price,
            "tg_name": state.get("tg_name", "Unknown"),
            "tg_user_id": state.get("tg_user_id"),
            "tg_username": state.get("tg_username"),
        }
        if twofa_password:
            insert_data["twofa_password"] = twofa_password
        await accounts_col.insert_one(insert_data)
        await acc_mgr.add_client(phone, session_str)
        await event.respond(f"✅ Account `{phone}` ({country}) added at ₹{price}!", buttons=[[Button.inline("🔙 Admin Menu", b"admin", style="primary")]])
        user_states.pop(user_id, None)

async def start_add_session_flow(event):
    user_states[event.sender_id] = {"action": "add_session", "step": "session"}
    await event.edit("🔑 Send session string:", buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]])

async def process_session_step(event):
    user_id = event.sender_id
    state = user_states.get(user_id)
    if not state or state["action"] != "add_session":
        return
    step = state["step"]
    if step == "session":
        session_str = event.message.text.strip()
        state["session_str"] = session_str
        temp_client = TelegramClient(StringSession(session_str), API_ID, API_HASH)
        try:
            await temp_client.connect()
            if not await temp_client.is_user_authorized():
                await temp_client.disconnect()
                await event.respond("❌ Invalid session.", buttons=[[Button.inline("🔙 Admin Menu", b"admin", style="primary")]])
                user_states.pop(user_id, None)
                return
            me = await temp_client.get_me()
            phone = me.phone
            state["phone"] = phone
            state["tg_name"] = format_telegram_name(me)
            state["tg_user_id"] = getattr(me, "id", None)
            state["tg_username"] = getattr(me, "username", None)
            state["client"] = temp_client
            state["step"] = "ask_2fa"
            await event.respond(f"📱 Number: {phone}\n\n🔐 2FA password? (send or 'skip'):", buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]])
        except Exception as e:
            await temp_client.disconnect()
            await event.respond(f"❌ Error: {str(e)}", buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]])
            user_states.pop(user_id, None)
    elif step == "ask_2fa":
        answer = event.message.text.strip()
        if answer.lower() != "skip":
            state["twofa_password"] = answer
        state["step"] = "choose_country"
        existing = await get_existing_countries()
        btns = [[Button.inline(c, f"addcountry_{c}", style="primary")] for c in existing]
        btns.append([Button.inline("➕ New Country", b"addcountry_new", style="primary")])
        btns.append([Button.inline("🔙 Cancel", b"admin", style="danger")])
        await event.respond("🌍 Select country or add new:", buttons=btns)
    elif step == "country_manual":
        country = event.message.text.strip().upper()
        state["country"] = country
        state["step"] = "price"
        await event.respond("💵 Send price (e.g., 50):", buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]])
    elif step == "price":
        try:
            price = float(event.message.text.strip())
            if price <= 0:
                raise ValueError
        except:
            await event.respond("❌ Invalid price. Send a positive number:", buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]])
            return
        
        phone = state.get("phone")
        country = state.get("country")
        
        # 🔍 DEBUG: print the state to see what's inside
        logging.info(f"[DEBUG] price step - state keys: {list(state.keys())}")
        logging.info(f"[DEBUG] phone: {phone}, country: {country}, session present: {bool(state.get('session_str'))}")
        
        # Try to get session from multiple possible keys
        client = state.get("client")
        session_str = state.get("session_str")
        
        # Fallback: try to get from 'session' key (if any)
        if not session_str and state.get("session"):
            session_str = state["session"]
            logging.info("[DEBUG] Using 'session' key as session_str")
        
        if client:
            new_session = client.session.save()
            await client.disconnect()
        elif session_str:
            new_session = session_str
        else:
            logging.error("[ERROR] No session found in state")
            await event.respond(
                "❌ No session found. Please start again using the 'Add Account (Session File)' option.",
                buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]]
            )
            user_states.pop(user_id, None)
            return
        
        twofa_password = state.get("twofa_password")
        insert_data = {
            "phone": phone,
            "country": country,
            "session_string": new_session,
            "status": "available",
            "price": price,
            "tg_name": state.get("tg_name", "Unknown"),
            "tg_user_id": state.get("tg_user_id"),
            "tg_username": state.get("tg_username"),
        }
        if twofa_password:
            insert_data["twofa_password"] = twofa_password
        await accounts_col.insert_one(insert_data)
        await acc_mgr.add_client(phone, new_session)
        await event.respond(f"✅ Account `{phone}` ({country}) added at ₹{price}!", buttons=[[Button.inline("🔙 Admin Menu", b"admin", style="primary")]])
        user_states.pop(user_id, None)


# ============================================================
#  5. BULK ADD ACCOUNTS TO STOCK
# ============================================================

async def process_add_stock_step(event):
    user_id = event.sender_id
    state = user_states.get(user_id)
    if not state or state["action"] != "add_stock":
        return

    raw_text = event.message.text or ""
    lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]

    if len(lines) < 2:
        await event.respond(
            "❌ Invalid format. Send the header line and at least one session string.\n\n"
            "Example:\n`India|55|real1`\n`session_string_1`",
            buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]]
        )
        return

    header = lines[0]
    parts = [p.strip() for p in header.split("|")]
    if len(parts) < 2:
        await event.respond(
            "❌ Invalid header. Use format: `CountryName|price|2FA`",
            buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]]
        )
        return

    country = parts[0].upper()
    try:
        price = float(parts[1])
        if price <= 0:
            raise ValueError
    except ValueError:
        await event.respond(
            "❌ Invalid price in header. Use format: `CountryName|price|2FA`",
            buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]]
        )
        return
    twofa = parts[2] if len(parts) > 2 and parts[2].lower() not in ("", "none", "skip") else None

    session_lines = lines[1:]
    total = len(session_lines)

    status_msg = await event.respond(f"⏳ Processing 0/{total} accounts...")

    added, failed, duplicates = 0, 0, 0
    fail_reasons = []

    for idx, session_str in enumerate(session_lines, start=1):
        temp_client = TelegramClient(StringSession(session_str), API_ID, API_HASH)
        try:
            await temp_client.connect()
            if not await temp_client.is_user_authorized():
                await temp_client.disconnect()
                failed += 1
                fail_reasons.append(f"Line {idx}: invalid/unauthorized session")
                continue

            me = await temp_client.get_me()
            phone = me.phone
            tg_name = format_telegram_name(me)
            tg_user_id = getattr(me, "id", None)
            tg_username = getattr(me, "username", None)
            new_session = temp_client.session.save()
            await temp_client.disconnect()

            existing = await accounts_col.find_one({"phone": phone})
            if existing and existing.get("status") == "available":
                duplicates += 1
                continue

            insert_data = {
                "phone": phone,
                "country": country,
                "session_string": new_session,
                "status": "available",
                "price": price,
                "tg_name": tg_name,
                "tg_user_id": tg_user_id,
                "tg_username": tg_username,
            }
            if twofa:
                insert_data["twofa_password"] = twofa

            if existing:
                # Existing account but not currently available (e.g. sold/used) -> restock it
                await accounts_col.update_one({"_id": existing["_id"]}, {"$set": insert_data})
            else:
                await accounts_col.insert_one(insert_data)
            await acc_mgr.add_client(phone, new_session)
            added += 1
        except Exception as e:
            try:
                await temp_client.disconnect()
            except Exception:
                pass
            failed += 1
            fail_reasons.append(f"Line {idx}: {str(e)}")

        if idx % 5 == 0 or idx == total:
            try:
                await status_msg.edit(f"⏳ Processing {idx}/{total} accounts...")
            except Exception:
                pass

    summary = (
        f"✅ **Stock Add Complete** ({country} @ ₹{price}{' | 2FA set' if twofa else ' | no 2FA'})\n\n"
        f"➕ Added: {added}\n"
        f"♻️ Duplicates skipped: {duplicates}\n"
        f"❌ Failed: {failed}"
    )
    if fail_reasons:
        shown = "\n".join(fail_reasons[:10])
        summary += f"\n\n**Failure details:**\n{shown}"
        if len(fail_reasons) > 10:
            summary += f"\n...and {len(fail_reasons) - 10} more."

    await event.respond(summary, buttons=[[Button.inline("🔙 Admin Menu", b"admin", style="primary")]])
    admin_name = await get_display_name(user_id)
    await log_event(
        f"📦 **Stock Added**\n"
        f"👤 Admin: {admin_name} (`{user_id}`)\n"
        f"🌍 Country: {country}\n"
        f"💰 Price: ₹{price} {'| 2FA set' if twofa else '| no 2FA'}\n"
        f"➕ Added: {added} | ♻️ Duplicates: {duplicates} | ❌ Failed: {failed}\n"
        f"🕐 Time: {now_ist().strftime('%d/%m/%Y %H:%M:%S')} IST"
    )
    user_states.pop(user_id, None)


# ============================================================
#  7. DEPOSIT FLOW
# ============================================================

async def finalize_deposit_credit(deposit: dict, approver_label: str,
                                   admin_click_event=None, admin_user_id=None):
    """Shared crediting logic for an approved deposit — used by BOTH the
    manual admin Approve button, so
    balance crediting, referral bonuses, user notification, and logging stay
    in exactly one place regardless of which path approved it. Caller is
    responsible for having already atomically flipped the deposit's status
    to 'approved' (to prevent a double-credit race between the two paths)."""
    user_id_dep = deposit["user_id"]
    amount = deposit["amount"]

    await users_col.update_one(
        {"user_id": user_id_dep},
        {"$inc": {"balance": amount}},
        upsert=True
    )

    # ---------- Referral Bonus: % of referred user's FIRST deposit, capped ----------
    user_doc = await users_col.find_one({"user_id": user_id_dep})
    referrer_id = user_doc.get("referred_by") if user_doc else None
    bonus_already_paid = user_doc.get("referral_bonus_paid", False) if user_doc else False

    if referrer_id and not bonus_already_paid and await is_referral_enabled():
        ref_percent = await get_referral_bonus_percent()
        ref_max = await get_referral_bonus_max()
        bonus = round(min(amount * (ref_percent / 100), ref_max), 2)
        if bonus > 0:
            await users_col.update_one(
                {"user_id": referrer_id},
                {"$inc": {"balance": bonus, "withdrawable_balance": bonus, "referral_earnings": bonus}},
                upsert=True
            )
            await users_col.update_one(
                {"user_id": user_id_dep},
                {"$set": {"referral_bonus_paid": True}}
            )
            try:
                await ctx()['client'].send_message(
                    referrer_id,
                    f"🎉 **Referral Bonus Earned!**\n\n"
                    f"Your referral made their first deposit of ₹{amount}.\n"
                    f"💰 You earned: ₹{bonus} ({ref_percent}% up to ₹{ref_max})"
                )
            except Exception:
                pass
            referrer_name = await get_display_name(referrer_id)
            await log_event(
                f"🎁 **Referral Bonus Paid**\n"
                f"👤 Referrer: {referrer_name} (`{referrer_id}`)\n"
                f"👤 Referred User: `{user_id_dep}` (first deposit ₹{amount})\n"
                f"💰 Bonus: ₹{bonus}\n"
                f"🕐 {now_ist().strftime('%d/%m/%Y %H:%M:%S')} IST"
            )
        else:
            # Still mark as paid so we don't re-check every future deposit
            await users_col.update_one(
                {"user_id": user_id_dep},
                {"$set": {"referral_bonus_paid": True}}
            )

    if admin_click_event is not None:
        orig_msg = await admin_click_event.get_message()
        original_caption = (orig_msg.text or orig_msg.message or "") if orig_msg else ""
        new_caption = (
            original_caption
            + f"\n\n✅ **APPROVED** by {approver_label}\n"
            + f"🕐 {now_ist().strftime('%d/%m/%Y %H:%M:%S')} IST"
        )
        try:
            await admin_click_event.edit(new_caption, buttons=None)
        except MessageNotModifiedError:
            pass
        except Exception as e:
            logging.error(f"Could not edit approve message: {e}")
    else:
        # Auto-approved (no button was clicked) — update every admin copy we
        # notified when the deposit came in, so nobody sees a stale "pending".
        for ref in deposit.get("admin_msg_refs", []):
            try:
                client = ctx()['client']
                msg = await client.get_messages(ref["admin_id"], ids=ref["message_id"])
                base_text = (msg.text or msg.message or "") if msg else ""
                await client.edit_message(
                    ref["admin_id"], ref["message_id"],
                    base_text + f"\n\n✅ **AUTO-APPROVED** via {approver_label}\n"
                                 f"🕐 {now_ist().strftime('%d/%m/%Y %H:%M:%S')} IST"
                )
            except Exception:
                pass

    try:
        await ctx()['client'].send_message(
            user_id_dep,
            ui_theme.receipt(
                amount,
                {"upi_mail": "Instant UPI", "binance": "Binance"}.get(deposit.get("provider"), "Manual deposit"),
                deposit.get("txn_id"),
                (user_doc or {}).get("balance"),
            )
        )
    except Exception:
        pass

    dep_name = await get_display_name(user_id_dep)
    await log_event(
        f"💳 **Deposit Approved**\n"
        f"👤 User: {dep_name} (`{user_id_dep}`)\n"
        f"💰 Amount: ₹{amount}\n"
        f"🧾 Ref: `{deposit.get('txn_id') or deposit.get('qr_code_id') or 'N/A'}`\n"
        f"👤 Approved by: {approver_label}\n"
        f"🕐 Time: {now_ist().strftime('%d/%m/%Y %H:%M:%S')} IST"
    )


async def process_deposit_step(event):
    """Add Credit: method (UPI / Binance) is chosen by button, then the user types the amount."""
    user_id = event.sender_id
    state = user_states.get(user_id)
    if not state or state["action"] != "deposit":
        return

    step = state["step"]
    if step == "method":
        await event.respond("👆 Please choose a payment method with the buttons above.")
        return

    if step == "amount":
        try:
            amount = float(event.message.text.strip())
            if amount <= 0 or amount < MIN_DEPOSIT:
                raise ValueError
        except Exception:
            await event.respond(
                f"❌ Invalid. Min ₹{MIN_DEPOSIT}.",
                buttons=[[Button.inline("🔙 Cancel", b"main", style="danger")]],
            )
            return

        method = state.get("method", "upi")
        if method == "binance":
            await binance_pay.start_flow(event, user_id, user_states, amount)
        elif await upi_mail.is_on():
            await upi_mail.start_flow(event, user_id, amount, user_states)
        else:
            user_states.pop(user_id, None)
            await event.respond("⚠️ UPI deposits are switched off right now. Please try again later.",
                                buttons=[[Button.inline("🔙 Main Menu", b"goto_main_new", style="primary")]])


# ============================================================
#  8. HANDLE ALL TEXT MESSAGES (including new pyrogram flow)
# ============================================================

@bot.on(events.NewMessage(incoming=True, func=lambda e: e.is_private and not e.message.text.startswith('/')))
async def handle_message(event):
    set_ctx_from_event(event)
    user_id = event.sender_id
    if user_control.is_banned(user_id) and not await is_admin(user_id):
        await event.respond("🚫 You are blocked from using this bot.")
        return
    if not await is_user_member(user_id):
        await send_join_message(event)
        return
    state = user_states.get(user_id)
    if not state:
        logging.info("TEXT from user %s -> main menu (msg %s)", user_id, getattr(event.message, "id", "?"))
        import time as _t
        if _t.time() - _START_SEEN.get(("t", user_id), 0) < 3:
            return
        _START_SEEN[("t", user_id)] = _t.time()
        await send_main_menu(event)
        return
    action = state.get("action")

    # ---- BULK ADD ACCOUNTS TO STOCK ----
    if action == "add_stock":
        await process_add_stock_step(event)
        return

    # ---- OTHER FLOWS ----
    if action == "add_phone_otp":
        await process_phone_otp_step(event)
    elif action == "add_session":
        await process_session_step(event)
    elif action == "add_balance":
        step = state["step"]
        if step == "await_user_id":
            try:
                uid = int(event.message.text.strip())
            except:
                await event.respond("❌ Invalid ID.", buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]])
                return
            state["uid"] = uid
            state["step"] = "await_amount"
            await event.respond("💵 Send amount to add (send a negative number, e.g. -50, to deduct):", buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]])
        elif step == "await_amount":
            try:
                amt = float(event.message.text.strip())
                if amt == 0:
                    raise ValueError
            except:
                await event.respond("❌ Invalid amount. Send a positive number to add, or a negative number (e.g. -50) to deduct.", buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]])
                return
            uid = state["uid"]
            await users_col.update_one(
                {"user_id": uid},
                {"$inc": {"balance": amt}, "$setOnInsert": {"joined_at": now_ist()}},
                upsert=True
            )
            await balance_adjustments_col.insert_one({
                "user_id": uid,
                "amount": amt,
                "admin_id": user_id,
                "created_at": now_ist()
            })
            if amt >= 0:
                await event.respond(f"✅ Added ₹{amt} to user `{uid}`.", buttons=[[Button.inline("🔙 Admin Menu", b"admin", style="primary")]])
            else:
                await event.respond(f"✅ Deducted ₹{abs(amt)} from user `{uid}`.", buttons=[[Button.inline("🔙 Admin Menu", b"admin", style="primary")]])
            user_states.pop(user_id, None)
    elif action == "deposit":
        await process_deposit_step(event)
    elif action == "upim_txn":
        await upi_mail.handle_txn_text(event, user_states)
    elif action and action.startswith("wa_"):
        if await is_admin(user_id):
            await wa_shop.handle_text(event, state, user_states)
    elif action and action.startswith("uc_"):
        if await is_admin(user_id):
            await user_control.handle_text(event, state, user_states)
    elif action == "sf_chat":
        if await is_admin(user_id):
            await sales_feed.handle_text(event, user_states)
    elif action == "bnb_manual":
        await binance_pay.handle_manual(event, user_states)
    elif action == "bnb_txn":
        await binance_pay.handle_txn_text(event, user_states)
    elif action == "bnb_rate":
        if await is_admin(user_id):
            await binance_pay.handle_rate_text(event, user_states)
    elif action and action.startswith("mc_"):
        if await is_admin(user_id):
            await menu_admin.handle_text(event, state, user_states)
    elif action and action.startswith("pe_"):
        if await is_admin(user_id):
            await premium_emoji.handle_text(event, state, user_states)
    elif action == "withdraw":
        step = state.get("step")
        if step == "amount":
            try:
                amount = float(event.message.text.strip())
                if amount <= 0:
                    raise ValueError
            except:
                await event.respond("❌ Invalid amount.", buttons=[[Button.inline("🔙 Cancel", b"referral_info", style="danger")]])
                return
            user_doc = await users_col.find_one({"user_id": user_id})
            withdrawable = user_doc.get('withdrawable_balance', 0) if user_doc else 0
            if amount > withdrawable:
                await event.respond(f"❌ You have ₹{withdrawable} only.", buttons=[[Button.inline("🔙 Cancel", b"referral_info", style="danger")]])
                return
            min_wd = await get_min_withdrawal()
            if amount < min_wd:
                await event.respond(f"❌ Minimum withdrawal ₹{min_wd}.", buttons=[[Button.inline("🔙 Cancel", b"referral_info", style="danger")]])
                return
            state["amount"] = amount
            state["step"] = "upi"
            await event.respond("💳 Enter UPI ID (e.g., example@upi):", buttons=[[Button.inline("🔙 Cancel", b"referral_info", style="danger")]])
        elif step == "upi":
            upi = event.message.text.strip()
            if not upi or "@" not in upi:
                await event.respond("❌ Invalid UPI. Try again:", buttons=[[Button.inline("🔙 Cancel", b"referral_info", style="danger")]])
                return
            amount = state["amount"]

            # Atomically reserve the funds right now so the same balance can't be
            # used for another withdrawal request or a purchase while this one
            # is pending. Refunded automatically if the admin rejects it.
            reserve_result = await users_col.update_one(
                {"user_id": user_id, "withdrawable_balance": {"$gte": amount}},
                {"$inc": {"balance": -amount, "withdrawable_balance": -amount}}
            )
            if reserve_result.modified_count == 0:
                await event.respond(
                    "❌ Insufficient withdrawable balance (it may have changed). "
                    "Please check your balance and try again.",
                    buttons=[[Button.inline("🔙 Referral Info", b"referral_info", style="primary")]]
                )
                user_states.pop(user_id, None)
                return

            result = await withdrawals_col.insert_one({
                "user_id": user_id,
                "amount": amount,
                "upi_id": upi,
                "status": "pending",
                "created_at": now_ist()
            })
            w_id = result.inserted_id
            for admin in await get_all_admin_ids():
                try:
                    await ctx()['client'].send_message(admin,
                        f"🔔 **Withdrawal Request**\nUser: `{user_id}`\nAmount: ₹{amount}\nUPI: `{upi}`",
                        buttons=[
                            [Button.inline("✅ Approve", f"wapprove_{w_id}", style="success"),
                             Button.inline("❌ Reject", f"wreject_{w_id}", style="danger")]
                        ]
                    )
                except:
                    pass
            await event.respond(
                f"✅ **Withdrawal Submitted**\n💰 Amount: ₹{amount}\n🏦 UPI: `{upi}`",
                buttons=[[Button.inline("🔙 Main Menu", b"goto_main_new", style="primary")]]
            )
            wd_name = await get_display_name(user_id)
            await log_event(
                f"💸 **Withdrawal Request**\n"
                f"👤 User: {wd_name} (`{user_id}`)\n"
                f"💰 Amount: ₹{amount}\n"
                f"🏦 UPI: `{upi}`\n"
                f"🆔 Withdrawal ID: `{w_id}`\n"
                f"🕐 Time: {now_ist().strftime('%d/%m/%Y %H:%M:%S')} IST"
            )
            user_states.pop(user_id, None)
    elif action == "set_support_link":
        step = state.get("step")
        if step == "await_link":
            link = (event.message.text or "").strip()

            if link.lower() == "remove":
                await settings_col.delete_one({"key": "support_link"})
                await event.respond(
                    "✅ Support link removed.",
                    buttons=[[Button.inline("🔙 Bot Settings", b"admin_cat_settings", style="primary")]]
                )
                user_states.pop(user_id, None)
                return

            normalized = normalize_support_link(link)
            if not normalized:
                await event.respond(
                    "❌ Invalid support link.\n\n"
                    "Send one of these formats:\n"
                    "• `https://t.me/username`\n"
                    "• `t.me/username`\n"
                    "• `@username`\n"
                    "• `https://example.com/path`\n\n"
                    "Or send `remove` to disable it."
                )
                return

            await set_support_link(normalized)
            await event.respond(
                f"✅ Support link updated to `{normalized}`.",
                buttons=[[Button.inline("🔙 Bot Settings", b"admin_cat_settings", style="primary")]]
            )
            user_states.pop(user_id, None)
            return

    elif action == "set_force_join":
        step = state.get("step")
        if step == "await_value":
            raw = event.message.text.strip()
            channels = [c.strip() for c in raw.split(",") if c.strip()]
            await set_force_join_channels(channels)
            shown = ", ".join(channels) if channels else "None"
            await event.respond(f"✅ Force-join channels set to: `{shown}`",
                                 buttons=[[Button.inline("🔙 Bot Settings", b"admin_force_join", style="primary")]])
            user_states.pop(user_id, None)

    elif action == "replace_inactive_session":
        if state.get("step") != "await_session":
            return

        session_str = (event.message.text or "").strip()
        if not session_str:
            await event.respond("❌ Empty session. Send a valid Telethon StringSession.")
            return

        try:
            oid = ObjectId(state["account_id"])
        except Exception:
            user_states.pop(user_id, None)
            await event.respond("❌ Account reference expired. Start again from Admin Panel.")
            return

        account = await accounts_col.find_one({"_id": oid})
        if not account:
            user_states.pop(user_id, None)
            await event.respond("❌ Account no longer exists.")
            return

        phone = account.get("phone")
        old_session = account.get("session_string")

        # Test the new session using the AccountManager's existing validator path.
        # Temporarily swap the monitored client, but only commit DB changes after
        # the new session proves authorized.
        try:
            ok = await acc_mgr.add_client(phone, session_str)
        except Exception as e:
            ok = False
            logging.error(f"Replacement session add failed for {phone}: {e}")

        if not ok:
            # Restore the old client if possible; account stays inactive.
            if old_session:
                try:
                    await acc_mgr.add_client(phone, old_session)
                except Exception:
                    pass
            await event.respond(
                "❌ **New session is invalid/expired.**\n\n"
                "The account is still inactive. Send another valid session string:",
                buttons=[[Button.inline("❌ Cancel", b"admin_accounts", style="danger")]],
            )
            return

        health_ok, health_reason = await acc_mgr.validate_client(phone)
        if not health_ok:
            try:
                await acc_mgr.remove_client(phone)
            except Exception:
                pass
            if old_session:
                try:
                    await acc_mgr.add_client(phone, old_session)
                except Exception:
                    pass
            await event.respond(
                f"❌ Session validation failed: `{str(health_reason)[:140]}`\n\n"
                "Send another valid session string:",
                buttons=[[Button.inline("❌ Cancel", b"admin_accounts", style="danger")]],
            )
            return

        replacement_client = acc_mgr.clients.get(phone)
        replacement_me = None
        if replacement_client:
            try:
                replacement_me = await replacement_client.get_me()
            except Exception:
                replacement_me = None

        replacement_name = format_telegram_name(replacement_me)
        replacement_user_id = getattr(replacement_me, "id", None) if replacement_me else None
        replacement_username = getattr(replacement_me, "username", None) if replacement_me else None

        await accounts_col.update_one(
            {"_id": oid},
            {
                "$set": {
                    "session_string": session_str,
                    "status": "available",
                    "tg_name": replacement_name,
                    "tg_user_id": replacement_user_id,
                    "tg_username": replacement_username,
                    "session_replaced_at": now_ist(),
                    "session_replaced_by": user_id,
                },
                "$unset": {
                    "inactive_reason": "",
                    "inactive_at": "",
                    "replaced_before_first_otp": "",
                    "buyer_id": "",
                    "sold_at": "",
                    "first_otp_sent": "",
                    "last_otp_sent": "",
                },
            },
        )

        user_states.pop(user_id, None)

        await event.respond(
            "✅ **Session Replaced Successfully**\n\n"
            f"📱 Number: `{phone}`\n"
            f"👤 Name: **{replacement_name}**\n"
            "🟢 Status: `available`\n\n"
            "This account is back in stock.",
            buttons=[[Button.inline("📦 Accounts", b"admin_accounts", style="primary")]],
        )
        return

    elif action == "set_runtime_setting":
        key = state.get("key")
        raw = (event.message.text or "").strip()

        if key == "bot_display_name":
            if not raw or len(raw) > 64:
                await event.respond("❌ Name must be 1–64 characters.")
                return
            await set_runtime_setting("bot_display_name", raw)
            msg = f"✅ Bot display name set to `{BOT_DISPLAY_NAME}`."

        elif key == "logs_channel_id":
            if raw.lower() in ("remove", "none", "off", "disable"):
                await set_runtime_setting("logs_channel_id", "")
                msg = "✅ Logs channel disabled."
            else:
                try:
                    chat_id = int(raw)
                except ValueError:
                    await event.respond("❌ Invalid channel ID. Example: `-1001234567890`.")
                    return
                try:
                    await bot.get_entity(chat_id)
                except Exception as e:
                    await event.respond(
                        "❌ Bot cannot access that chat/channel. Add the bot there first, then retry."
                    )
                    return
                await set_runtime_setting("logs_channel_id", str(chat_id))
                msg = f"✅ Logs channel set to `{chat_id}`."

        elif key == "default_price":
            try:
                value = float(raw.replace("₹", "").strip())
                if value <= 0:
                    raise ValueError
            except ValueError:
                await event.respond("❌ Send a positive price, e.g. `50`.")
                return
            await set_runtime_setting("default_price", value)
            msg = f"✅ Default stock price set to `₹{DEFAULT_PRICE}`."

        elif key == "min_deposit":
            try:
                value = float(raw.replace("₹", "").strip())
                if value < 0:
                    raise ValueError
            except ValueError:
                await event.respond("❌ Send a valid amount, e.g. `10`.")
                return
            await set_runtime_setting("min_deposit", value)
            msg = f"✅ Minimum deposit set to `₹{MIN_DEPOSIT}`."

        else:
            user_states.pop(user_id, None)
            await event.respond("❌ Unknown setting.")
            return

        user_states.pop(user_id, None)
        await event.respond(
            msg,
            buttons=[[Button.inline("⚙️ Back to All Settings", b"admin_cat_settings", style="primary")]]
        )

    elif action == "set_upi_id":
        step = state.get("step")
        if step == "await_value":
            upi = event.message.text.strip()
            if not upi or "@" not in upi:
                await event.respond("❌ Invalid UPI ID — should look like `name@bank`. Try again:",
                                     buttons=[[Button.inline("🔙 Cancel", b"admin_set_upi", style="danger")]])
                return
            await set_upi_id(upi)
            await event.respond(f"✅ UPI ID set to `{upi}`. Deposits are now enabled for your customers.",
                                 buttons=[[Button.inline("🔙 UPI Settings", b"admin_set_upi", style="primary")]])
            user_states.pop(user_id, None)

    elif action == "set_payee_name":
        step = state.get("step")
        if step == "await_value":
            name = event.message.text.strip()
            if not name:
                await event.respond("❌ Invalid name, try again:",
                                     buttons=[[Button.inline("🔙 Cancel", b"admin_set_upi", style="danger")]])
                return
            await set_payee_name(name)
            await event.respond(f"✅ Payee name set to `{name}`.",
                                 buttons=[[Button.inline("🔙 UPI Settings", b"admin_set_upi", style="primary")]])
            user_states.pop(user_id, None)

    elif action == "set_stock_price":
        mode = state.get("mode")
        step = state.get("step")
        text = (event.message.text or "").strip()

        if step == "await_target":
            if mode == "one":
                # Be forgiving about a leading + while matching the stored phone.
                phone = text.replace(" ", "").lstrip("+")
                doc = await accounts_col.find_one({"phone": phone, "status": "available"})
                if not doc:
                    # Some older records may contain a + prefix.
                    doc = await accounts_col.find_one({"phone": f"+{phone}", "status": "available"})
                if not doc:
                    await event.respond(
                        "❌ This number is not in **available stock**.\n"
                        "Send another stock number:",
                        buttons=[[Button.inline("🔙 Cancel", b"admin_setprice", style="danger")]],
                    )
                    return
                query = {"_id": doc["_id"], "status": "available"}
                target_label = f"{doc.get('phone')} ({doc.get('country', 'N/A')})"
                count = 1

            elif mode == "country":
                # Country matching is case-insensitive but still exact as a value.
                countries = await accounts_col.distinct("country", {"status": "available"})
                matched_country = next(
                    (c for c in countries if str(c).strip().casefold() == text.casefold()),
                    None,
                )
                if matched_country is None:
                    await event.respond(
                        "❌ No available stock found for that country.\n"
                        "Send a valid country name:",
                        buttons=[[Button.inline("🔙 Cancel", b"admin_setprice", style="danger")]],
                    )
                    return
                query = {"country": matched_country, "status": "available"}
                count = await accounts_col.count_documents(query)
                target_label = f"{matched_country} available stock"

            elif mode == "price_group":
                try:
                    old_price = float(text.replace("₹", "").strip())
                    if old_price <= 0:
                        raise ValueError
                except ValueError:
                    await event.respond(
                        "❌ Invalid current price. Example: `50`",
                        buttons=[[Button.inline("🔙 Cancel", b"admin_setprice", style="danger")]],
                    )
                    return
                query = {"price": old_price, "status": "available"}
                count = await accounts_col.count_documents(query)
                if count == 0:
                    await event.respond(
                        f"❌ No available stock currently has price ₹{old_price}.\n"
                        "Send another current price:",
                        buttons=[[Button.inline("🔙 Cancel", b"admin_setprice", style="danger")]],
                    )
                    return
                target_label = f"available stock currently priced ₹{old_price}"

            else:
                user_states.pop(user_id, None)
                await event.respond(
                    "❌ Invalid price-manager state.",
                    buttons=[[Button.inline("🔙 Price Manager", b"admin_setprice", style="primary")]],
                )
                return

            state["query"] = query
            state["matched_count"] = count
            state["target_label"] = target_label
            state["step"] = "await_new_price"
            await event.respond(
                f"🎯 Target: **{target_label}**\n"
                f"📦 Matched accounts: **{count}**\n\n"
                "Now send the **NEW price**:",
                buttons=[[Button.inline("🔙 Cancel", b"admin_setprice", style="danger")]],
            )
            return

        if step == "await_new_price":
            try:
                new_price = float(text.replace("₹", "").strip())
                if new_price <= 0:
                    raise ValueError
            except ValueError:
                await event.respond(
                    "❌ Invalid new price. Send a positive number, e.g. `65`:",
                    buttons=[[Button.inline("🔙 Cancel", b"admin_setprice", style="danger")]],
                )
                return

            query = state.get("query") or {}
            matched_count = await accounts_col.count_documents(query)
            if matched_count <= 0:
                user_states.pop(user_id, None)
                await event.respond(
                    "❌ Matching stock is no longer available. Start again.",
                    buttons=[[Button.inline("🔙 Price Manager", b"admin_setprice", style="primary")]],
                )
                return

            state["new_price"] = new_price
            state["matched_count"] = matched_count
            state["step"] = "await_confirm"

            await event.respond(
                "⚠️ **Confirm Stock Price Change**\n\n"
                f"🎯 Target: **{state.get('target_label', 'selected stock')}**\n"
                f"📦 Accounts: **{matched_count}**\n"
                f"💰 New price: **₹{new_price}**\n\n"
                "Existing **available stock** matching this target will be updated.",
                buttons=[
                    [Button.inline("✅ Confirm Update", b"admin_price_confirm", style="success")],
                    [Button.inline("❌ Cancel", b"admin_price_cancel_confirm", style="danger")],
                ],
            )
            return

    elif action == "set_price":
        step = state.get("step")
        if step == "await_price":
            try:
                new_price = float(event.message.text.strip())
                if new_price <= 0:
                    raise ValueError
            except:
                await event.respond("❌ Invalid price.", buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]])
                return
            await settings_col.update_one(
                {"key": "default_price"},
                {"$set": {"value": new_price, "updated_at": now_ist()}},
                upsert=True
            )

            DEFAULT_PRICE = new_price
            await event.respond(f"✅ Default price ₹{new_price}.", buttons=[[Button.inline("🔙 Admin Menu", b"admin", style="primary")]])
            user_states.pop(user_id, None)
    elif action == "set_min_withdraw":
        step = state.get("step")
        if step == "await_value":
            try:
                val = float(event.message.text.strip())
                if val <= 0:
                    raise ValueError
            except:
                await event.respond("❌ Invalid amount.", buttons=[[Button.inline("🔙 Cancel", b"admin", style="danger")]])
                return
            await set_min_withdrawal(val)
            await event.respond(f"✅ Min withdrawal ₹{val}.", buttons=[[Button.inline("🔙 Admin Menu", b"admin", style="primary")]])
            user_states.pop(user_id, None)

    elif action == "set_ref_percent":
        step = state.get("step")
        if step == "await_value":
            try:
                val = float(event.message.text.strip())
                if val < 0 or val > 100:
                    raise ValueError
            except:
                await event.respond("❌ Invalid percentage. Send a number between 0-100, e.g. `10`.",
                                     buttons=[[Button.inline("🔙 Cancel", b"admin_referral_settings", style="danger")]])
                return
            await set_referral_bonus_percent(val)
            await event.respond(f"✅ Referral bonus percentage set to {val}%.",
                                 buttons=[[Button.inline("🔙 Referral Settings", b"admin_referral_settings", style="primary")]])
            user_states.pop(user_id, None)

    elif action == "set_ref_max":
        step = state.get("step")
        if step == "await_value":
            try:
                val = float(event.message.text.strip())
                if val <= 0:
                    raise ValueError
            except:
                await event.respond("❌ Invalid amount. Send a number like `5`.",
                                     buttons=[[Button.inline("🔙 Cancel", b"admin_referral_settings", style="danger")]])
                return
            await set_referral_bonus_max(val)
            await event.respond(f"✅ Referral bonus max cap set to ₹{val}.",
                                 buttons=[[Button.inline("🔙 Referral Settings", b"admin_referral_settings", style="primary")]])
            user_states.pop(user_id, None)

    elif action == "set_account_markup":
        step = state.get("step")
        if step == "await_value":
            try:
                val = float(event.message.text.strip())
                if val <= 0:
                    raise ValueError
            except:
                await event.respond("❌ Invalid multiplier. Send a number like `1.2`.",
                                     buttons=[[Button.inline("🔙 Cancel", b"admin_cat_accounts", style="danger")]])
                return
            await set_account_markup(val)
            await event.respond(f"✅ Account markup set to {val}x.",
                                 buttons=[[Button.inline("🔙 Accounts Menu", b"admin_cat_accounts", style="primary")]])
            user_states.pop(user_id, None)

    elif action == "add_admin":
        step = state.get("step")
        if step == "await_id":
            id_text = event.message.text.strip()
            if not id_text.isdigit():
                await event.respond("❌ Invalid ID. Send numbers only.",
                                     buttons=[[Button.inline("🔙 Cancel", b"admin_manage_admins", style="danger")]])
                return
            new_admin_id = int(id_text)
            await add_dynamic_admin(new_admin_id)
            new_name = await get_display_name(new_admin_id)
            await event.respond(
                f"✅ {new_name} (`{new_admin_id}`) is now an admin — no restart needed.",
                buttons=[[Button.inline("🔙 Manage Admins", b"admin_manage_admins", style="primary")]]
            )
            try:
                await ctx()['client'].send_message(new_admin_id, "🎉 You've been made an admin of this bot!")
            except Exception:
                pass
            await log_event(
                f"👤 **New Admin Added**\n"
                f"🆔 New Admin: `{new_admin_id}`\n"
                f"👤 By: `{user_id}`\n"
                f"🕐 Time: {now_ist().strftime('%d/%m/%Y %H:%M:%S')} IST"
            )
            user_states.pop(user_id, None)


    else:
        await send_main_menu(event)


# ---------- /info ----------
@bot.on(events.NewMessage(incoming=True, pattern=r'^/info(?:$|\s)'))
async def info_cmd(event):
    set_ctx_from_event(event)
    user_id = event.sender_id
    if not await is_admin(user_id):
        await event.respond("❌ Unauthorized.")
        return

    args = event.message.text.split()
    if len(args) < 2:
        await event.respond("⚠️ Usage: `/info <user_id>`", parse_mode='markdown')
        return
    try:
        target_id = int(args[1])
    except ValueError:
        await event.respond("❌ Invalid user ID.")
        return

    user = await users_col.find_one({"user_id": target_id})
    if not user:
        await event.respond(f"❌ No record found for user `{target_id}`.", parse_mode='markdown')
        return

    display_name = await get_display_name(target_id)
    balance = user.get("balance", 0)
    withdrawable = user.get("withdrawable_balance", 0)
    joined_at = user.get("joined_at")
    joined_str = joined_at.strftime('%d/%m/%Y %H:%M') if joined_at else "N/A"
    referred_by = user.get("referred_by")

    deposits = await deposits_col.find({"user_id": target_id}).sort("created_at", -1).to_list(length=None)
    withdrawals = await withdrawals_col.find({"user_id": target_id}).sort("created_at", -1).to_list(length=None)
    orders = await orders_col.find({"user_id": target_id}).sort("created_at", -1).to_list(length=None)
    adjustments = await balance_adjustments_col.find({"user_id": target_id}).sort("created_at", -1).to_list(length=None)

    approved_deposits = [d for d in deposits if d.get("status") == "approved"]
    pending_deposits = [d for d in deposits if d.get("status") == "pending"]
    approved_withdrawals = [w for w in withdrawals if w.get("status") == "approved"]
    pending_withdrawals = [w for w in withdrawals if w.get("status") == "pending"]

    total_deposited = sum(d.get("amount", 0) for d in approved_deposits)
    total_withdrawn = sum(w.get("amount", 0) for w in approved_withdrawals)
    total_purchases = sum(o.get("amount", 0) for o in orders)
    total_added_manual = sum(a.get("amount", 0) for a in adjustments if a.get("amount", 0) > 0)
    total_deducted_manual = sum(-a.get("amount", 0) for a in adjustments if a.get("amount", 0) < 0)

    text = (
        f"👤 **User Info**\n"
        f"Name: {display_name}\n"
        f"ID: `{target_id}`\n"
        f"Joined: {joined_str}\n"
    )
    if referred_by:
        text += f"Referred by: `{referred_by}`\n"
    text += "\n"
    text += (
        f"💰 **Balance:** ₹{balance}\n"
        f"💸 **Withdrawable:** ₹{withdrawable}\n\n"
        f"📥 **Total Deposited:** ₹{total_deposited} ({len(approved_deposits)} approved, {len(pending_deposits)} pending)\n"
        f"📤 **Total Withdrawn:** ₹{total_withdrawn} ({len(approved_withdrawals)} approved, {len(pending_withdrawals)} pending)\n"
        f"🛒 **Total Purchases:** ₹{total_purchases} ({len(orders)} orders)\n"
        f"➕ **Manually Added:** ₹{total_added_manual} | **Manually Deducted:** ₹{total_deducted_manual} ({len(adjustments)} adjustments)\n"
    )

    combined = []
    for d in deposits:
        status_emoji = {"pending": "🟡", "approved": "🟢", "rejected": "🔴"}.get(d.get("status"), "❓")
        combined.append((d["created_at"], f"{status_emoji} Deposit +₹{d.get('amount', 0)} (Txn: `{d.get('txn_id', 'N/A')}`)"))
    for w in withdrawals:
        status_emoji = {"pending": "🟡", "approved": "🟢", "rejected": "🔴"}.get(w.get("status"), "❓")
        combined.append((w["created_at"], f"{status_emoji} Withdraw -₹{w.get('amount', 0)} (UPI: `{w.get('upi_id', 'N/A')}`)"))
    for o in orders:
        combined.append((o["created_at"], f"🛒 Purchase -₹{o.get('amount', 0)} ({o.get('phone', 'N/A')}, {o.get('country', 'N/A')})"))
    for a in adjustments:
        amt = a.get("amount", 0)
        if amt >= 0:
            combined.append((a["created_at"], f"➕ Manual Add +₹{amt} (by admin `{a.get('admin_id', 'N/A')}`)"))
        else:
            combined.append((a["created_at"], f"➖ Manual Deduct -₹{abs(amt)} (by admin `{a.get('admin_id', 'N/A')}`)"))

    combined.sort(key=lambda x: x[0], reverse=True)
    combined = combined[:25]

    if combined:
        lines = [f"{dt.strftime('%d/%m/%Y %H:%M')} — {line}" for dt, line in combined]
        text += "\n📜 **Recent Transactions (latest 25):**\n" + "\n".join(lines)
    else:
        text += "\n📜 No transactions yet."

    for chunk_start in range(0, len(text), 4000):
        await event.respond(text[chunk_start:chunk_start + 4000], parse_mode='markdown')


# ---------- /start ----------
_START_SEEN: dict = {}


@bot.on(events.NewMessage(incoming=True, pattern='/start'))
async def start_cmd(event):
    set_ctx_from_event(event)
    user_id = event.sender_id
    import time as _t
    _now = _t.time()
    _gap = _now - _START_SEEN.get(user_id, 0)
    _START_SEEN[user_id] = _now
    logging.info("START from user %s (msg %s, %.1fs since their previous /start, sent %s)", user_id,
                 getattr(event.message, "id", "?"), min(_gap, 9999), getattr(event.message, "date", "?"))
    if _gap < 3:                      # a flood of /start (queued taps or a stuck sender) gets one answer, not fifty
        return
    if user_control.is_banned(user_id) and not await is_admin(user_id):
        await event.respond("🚫 You are blocked from using this bot.")
        return
    args = event.message.text.split()
    referrer_id = None
    if len(args) > 1 and args[1].startswith('ref'):
        try:
            referrer_id = int(args[1][3:])
        except:
            pass
    user_data = await users_col.find_one({"user_id": user_id})
    if not user_data:
        await users_col.insert_one({
            "user_id": user_id,
            "balance": 0,
            "joined_at": now_ist(),
            "referred_by": referrer_id,
            "referral_bonus_paid": False,
            "withdrawable_balance": 0
        })
    else:
        if user_data.get("referred_by") is None and referrer_id and referrer_id != user_id:
            await users_col.update_one({"user_id": user_id}, {"$set": {"referred_by": referrer_id}})
        if "referral_bonus_paid" not in user_data:
            await users_col.update_one({"user_id": user_id}, {"$set": {"referral_bonus_paid": False}})
        if "withdrawable_balance" not in user_data:
            await users_col.update_one({"user_id": user_id}, {"$set": {"withdrawable_balance": 0}})

    if not await is_user_member(user_id):
        await send_join_message(event)
        return

    await show_welcome_menu(event, user_id)


_LAST_ERROR_REPORT: dict = {}


async def report_error_to_admins(event, data: str, exc: Exception) -> None:
    """DM the admins a short error line (at most one per error type every 60 s) so a failure is visible at once."""
    try:
        import time as _t
        key = f"{type(exc).__name__}:{data[:20]}"
        if _t.time() - _LAST_ERROR_REPORT.get(key, 0) < 60:
            return
        _LAST_ERROR_REPORT[key] = _t.time()
        line = (f"⚠️ **Bot error**\nUser: `{getattr(event, 'sender_id', '?')}`\nButton: `{data[:60]}`\n"
                f"Error: `{type(exc).__name__}: {str(exc)[:200]}`")
        for admin in await get_all_admin_ids():
            try:
                await ctx()['client'].send_message(admin, line)
            except Exception:
                pass
    except Exception:
        pass


# ---------- COMMAND MENU (the "/" list on the left of the message box) ----------
USER_COMMANDS = [("start", "🏠 Open the main menu")]
ADMIN_COMMANDS = USER_COMMANDS + [
    ("info", "ℹ️ User info (admin)"), ("broadcast", "📣 Broadcast (admin)"), ("addwa", "➕ Add WhatsApp number"),
    ("listwa", "📋 List WhatsApp numbers"), ("confirm", "✅ Confirm WhatsApp order"),
    ("otp", "🔑 Send WhatsApp OTP"), ("cancelwa", "❌ Cancel WhatsApp order"),
]


async def setup_command_menu():
    """Users see /start; admins also see the admin commands. Never stops the bot from starting."""
    from telethon.tl import functions, types as tl_types
    try:
        def cmds(rows):
            return [tl_types.BotCommand(command=c, description=d[:256]) for c, d in rows]
        await bot(functions.bots.SetBotCommandsRequest(
            scope=tl_types.BotCommandScopeDefault(), lang_code="", commands=cmds(USER_COMMANDS)))
        for admin in await get_all_admin_ids():
            try:
                peer = await bot.get_input_entity(admin)
                await bot(functions.bots.SetBotCommandsRequest(
                    scope=tl_types.BotCommandScopePeer(peer=peer), lang_code="", commands=cmds(ADMIN_COMMANDS)))
            except Exception as exc:
                logging.info("admin command menu skipped for %s: %s", admin, exc)
        logging.info("Command menu set")
    except Exception as exc:
        logging.warning("Could not set the command menu: %s", exc)


# ---------- MAIN ----------
async def main():
    if not BOT_TOKEN:
        logging.error("❌ BOT_TOKEN missing! Exiting.")
        sys.exit(1)

    masked = BOT_TOKEN[:6] + "..." + BOT_TOKEN[-4:] if len(BOT_TOKEN) > 12 else "***"
    logging.info(f"Starting with BOT_TOKEN={masked} (len={len(BOT_TOKEN)}), cwd={os.getcwd()}")

    try:
        await bot.connect()
    except Exception as e:
        logging.error(f"❌ Could not connect to Telegram: {e}")
        sys.exit(1)

    try:
        if not await bot.is_user_authorized():
            # Explicit bot sign-in only — never falls back to interactive
            # phone/token input() the way client.start() can on a flaky env.
            await bot.sign_in(bot_token=BOT_TOKEN)
    except AccessTokenInvalidError:
        logging.error("❌ Invalid BOT_TOKEN! Check your .env value against @BotFather.")
        sys.exit(1)
    except Exception as e:
        logging.error(f"❌ Sign-in error: {e}")
        sys.exit(1)


    # Verify/migrate the selected MongoDB database before accepting users.
    await ensure_database_schema()
    await secure_store.migrate_plaintext(_raw_accounts_col)
    await load_runtime_settings()
    await menu_config.ensure_defaults()
    premium_emoji.init(db, settings_col._col)
    logging.info("Premium emoji hooks: %s", premium_emoji.install())
    await premium_emoji.load()
    user_control.init(users_col=users_col, adjustments_col=balance_adjustments_col, orders_col=orders_col,
                      deposits_col=deposits_col, now=now_ist, is_admin=is_admin, display_name=get_display_name)
    await user_control.load_banned()
    sales_feed.init(settings_col=settings_col._col, now=now_ist, client_getter=lambda: bot)
    wa_shop.init(db=db, users_col=users_col._col, now=now_ist, is_admin=is_admin, admin_ids=get_all_admin_ids,
                 settings_col=settings_col._col)
    await wa_shop.ensure_indexes()
    wa_shop.register(bot)
    rich_ui.init(settings_col._col)
    await rich_ui.load()
    rich_ui.install()
    async def _tell_admins(text):
        for admin in await get_all_admin_ids():
            try:
                await bot.send_message(admin, text)
            except Exception:
                pass
    rich_ui.set_notifier(_tell_admins)
    asyncio.create_task(setup_command_menu())

    async def _notify_admins(text):
        for admin in await get_all_admin_ids():
            try:
                await bot.send_message(admin, text)
            except Exception:
                pass

    upi_mail.init(
        payments_col=db["upi_mail_payments"], deposits_col=deposits_col._col, settings_col=settings_col._col,
        now=now_ist, get_upi_id=get_upi_id,
        credit=lambda dep, label: finalize_deposit_credit(dep, approver_label=label),
        notify_admins=_notify_admins, render=menu_config.render, min_deposit=lambda: MIN_DEPOSIT,
        get_payee=get_payee_name,
    )
    await upi_mail.ensure_indexes()
    asyncio.create_task(upi_mail.poller())
    binance_pay.init(
        payments_col=db["binance_payments"], deposits_col=deposits_col._col, settings_col=settings_col._col,
        now=now_ist, credit=lambda dep, label: finalize_deposit_credit(dep, approver_label=label),
        notify_admins=_notify_admins, render=menu_config.render, min_deposit=lambda: MIN_DEPOSIT,
        upi_on=upi_mail.is_on, start_upi=upi_mail.start_flow,
        log_chat=lambda: LOGS_CHANNEL_ID, admin_ids=get_all_admin_ids,
    )
    await binance_pay.ensure_indexes()

    global acc_mgr
    acc_mgr = AccountManager(
        accounts_col,
        bot,
        API_ID,
        API_HASH,
        pending_otp_requests,
        await get_all_admin_ids(),
        otp_sent_notifier=notify_otp_sent_to_owner,
    )
    await acc_mgr.load_all()

    logging.info("🚀 Bot started successfully...")

    # Block forever rather than exiting when just the master's connection has
    # a hiccup — Telethon auto-reconnects individual clients on transient
    # network issues, so a transient connection blip should not stop the bot
    # with it. Only an external stop (Ctrl+C, systemd, etc.) ends the process.
    try:
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        pass

if __name__ == '__main__':
    asyncio.run(main())