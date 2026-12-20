Inactive stock quick-action build.

When a Server 1 session becomes inactive, admins now receive buttons:
- Replace Session
- Remove From Stock

Replace Session:
- asks for a fresh Telethon StringSession
- validates authorization/session health
- if valid, updates the same stock record and marks it available
- clears old inactive/sold OTP state
- if invalid, account stays inactive

Remove From Stock:
- deletes the inactive account record
- disconnects its monitored client if loaded

All earlier OTP-only, centralized settings, and deposit single-proof fixes are retained.

Telegram profile name in stock:
- New session accounts save tg_name, tg_user_id and tg_username.
- Bulk-added sessions also save the profile name.
- Admin Accounts/Stock list shows the Telegram profile name next to the number.
- Existing stock without a saved name is backfilled automatically when its loaded session is available.
- Inactive and replacement screens also show the saved Telegram profile name.

OTP timestamp:
- Buyer OTP message now shows exact Telegram message arrival date/time in IST.
- Admin OTP notification shows the same arrival timestamp.
- Account record stores last_otp_received_at.

Sold-status redeploy fix:
- Invalid session + status=available -> inactive.
- Invalid session + status=sold -> stays sold.
- Already inactive/other history records keep their status.

Sold invalid-session no-repeat fix:
- If a sold account's stored session is invalid on startup, the sale record remains status=sold.
- The dead session_string is removed and monitor_disabled=true is stored.
- load_all() excludes monitor_disabled sold records.
- Therefore the same sold invalid account is not checked/notified again on every restart.

ButtonUrlInvalidError fix:
- Invalid legacy Support URLs are ignored instead of crashing /start.
- @username and t.me/username are normalized to https://t.me/username.
- Admin Settings rejects malformed Support URLs before saving.
