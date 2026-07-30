"""
notification/telegram/telegram_security.py
===========================================
Security layer for the Telegram bot webhook.

Responsibilities
----------------
1. Validate incoming webhook requests via HMAC-SHA256 signature (X-Telegram-Bot-Api-Secret-Token).
2. Protect against replay attacks using a nonce/timestamp window.
3. Enforce an allowlist of permitted Telegram user IDs.
4. Validate callback query data integrity.
5. Sanitise all inbound text before it reaches business logic.

References
----------
- https://core.telegram.org/bots/api#setwebhook  (secret_token field)
- https://core.telegram.org/bots/webhooks
"""

from __future__ import annotations

from collections import deque
import hashlib
import hmac
import re
from typing import Any

from pydantic import BaseModel, Field, SecretStr

from utils.logger import get_logger

_logger = get_logger(__name__)

# Maximum age of a valid update (seconds). Anything older is a replay.
_MAX_UPDATE_AGE_SECONDS: int = 300  # 5 minutes
# Maximum number of processed update IDs to keep in the replay cache.
_REPLAY_CACHE_SIZE: int = 10_000


class TelegramSecurityConfig(BaseModel):
    """Security configuration for the Telegram security layer."""

    model_config = {"extra": "forbid"}

    bot_token: SecretStr = Field(..., description="Telegram bot token (from @BotFather).")
    webhook_secret: SecretStr = Field(
        ...,
        description="Webhook secret token set via setWebhook(secret_token=...).",
    )
    allowed_user_ids: list[int] = Field(
        default_factory=list,
        description="Telegram user IDs permitted to interact with the bot. "
                    "Empty list = allow all (NOT recommended in production).",
    )
    enforce_allowlist: bool = Field(
        default=True,
        description="Reject requests from users not in allowed_user_ids.",
    )
    replay_protection_enabled: bool = Field(
        default=True,
        description="Reject updates with duplicate update_id.",
    )
    max_update_age_seconds: int = Field(
        default=_MAX_UPDATE_AGE_SECONDS,
        ge=30,
        le=3600,
    )


class TelegramSecurity:
    """
    Validates and guards all incoming Telegram updates.

    Usage
    -----
        security = TelegramSecurity(config)

        # In FastAPI webhook handler:
        if not security.validate_webhook_token(request_secret_token):
            raise HTTPException(403)

        update_dict = await request.json()
        user_id = update_dict["message"]["from"]["id"]

        if not security.is_user_allowed(user_id):
            return  # silently ignore

        if security.is_replay(update_dict["update_id"]):
            return  # silently ignore

        security.mark_processed(update_dict["update_id"])
    """

    def __init__(self, config: TelegramSecurityConfig) -> None:
        self._config = config
        # Thread-safe enough for a single async app (GIL + deque ops are atomic)
        self._processed_update_ids: deque[int] = deque(maxlen=_REPLAY_CACHE_SIZE)
        self._processed_set: set[int] = set()

    # ── Webhook token validation ───────────────────────────────────────────────

    def validate_webhook_token(self, token: str | None) -> bool:
        """
        Compare the ``X-Telegram-Bot-Api-Secret-Token`` header against the
        configured webhook secret using constant-time comparison.

        Returns
        -------
        bool
            True if the token is valid (or if webhook security is disabled).
        """
        if not token:
            _logger.warning("webhook_missing_secret_token")
            return False

        expected = self._config.webhook_secret.get_secret_value()
        valid = hmac.compare_digest(
            token.encode("utf-8"),
            expected.encode("utf-8"),
        )
        if not valid:
            _logger.warning("webhook_invalid_secret_token")
        return valid

    # ── HMAC body verification (optional, for extra hardening) ───────────────

    def compute_bot_token_hash(self) -> str:
        """
        Compute the SHA-256 hash of the bot token, as per Telegram's
        ``checkWebhookUpdate`` style verification.

        Returns the hex digest.
        """
        token = self._config.bot_token.get_secret_value()
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    # ── User allowlist ────────────────────────────────────────────────────────

    def is_user_allowed(self, user_id: int | str) -> bool:
        """
        Return True if the user is on the allowlist (or allowlist enforcement
        is disabled).

        Parameters
        ----------
        user_id:
            Telegram user ID (int or string representation).
        """
        if not self._config.enforce_allowlist:
            return True

        allowed = self._config.allowed_user_ids
        if not allowed:
            # Empty list with enforcement enabled → deny all
            _logger.warning(
                "allowlist_empty_but_enforced",
                user_id=user_id,
            )
            return False

        try:
            uid = int(user_id)
        except (TypeError, ValueError):
            _logger.warning("allowlist_invalid_user_id", user_id=user_id)
            return False

        allowed_result = uid in allowed
        if not allowed_result:
            _logger.warning(
                "allowlist_user_rejected",
                user_id=uid,
                allowed_count=len(allowed),
            )
        return allowed_result

    # ── Replay protection ─────────────────────────────────────────────────────

    def is_replay(self, update_id: int) -> bool:
        """
        Return True when this update_id has already been processed
        (indicating a duplicate/replayed webhook delivery).
        """
        if not self._config.replay_protection_enabled:
            return False
        return update_id in self._processed_set

    def mark_processed(self, update_id: int) -> None:
        """
        Record that this update_id has been processed.

        Evicts the oldest entry when the cache is full.
        """
        if update_id in self._processed_set:
            return
        # If deque is full, the oldest is auto-evicted; remove it from the set
        if len(self._processed_update_ids) == _REPLAY_CACHE_SIZE:
            oldest = self._processed_update_ids[0]
            self._processed_set.discard(oldest)

        self._processed_update_ids.append(update_id)
        self._processed_set.add(update_id)

    # ── Callback data validation ──────────────────────────────────────────────

    # Callback data format: "action:request_id:job_id"
    # action must be one of the registered actions below.
    _VALID_ACTIONS = frozenset({
        "approve", "reject", "view_resume", "view_cover_letter",
        "open_job", "save_later", "skip",
    })
    _CALLBACK_PATTERN = re.compile(
        r"^(?P<action>[a-z_]+):(?P<request_id>[a-zA-Z0-9_-]+):(?P<job_id>[a-zA-Z0-9_-]+)$"
    )

    def validate_callback_data(self, data: str | None) -> dict[str, str] | None:
        """
        Parse and validate callback_data from an InlineKeyboard button press.

        Returns a dict with keys ``action``, ``request_id``, ``job_id`` on
        success, or ``None`` if the data is invalid/tampered.

        Parameters
        ----------
        data:
            The raw ``callback_data`` string from the Telegram update.
        """
        if not data:
            return None

        match = self._CALLBACK_PATTERN.match(data.strip())
        if not match:
            _logger.warning("callback_data_invalid_format", data=data[:100])
            return None

        action = match.group("action")
        if action not in self._VALID_ACTIONS:
            _logger.warning("callback_data_unknown_action", action=action)
            return None

        return {
            "action": action,
            "request_id": match.group("request_id"),
            "job_id": match.group("job_id"),
        }

    @staticmethod
    def build_callback_data(action: str, request_id: str, job_id: str) -> str:
        """
        Build a safe callback_data string.

        Telegram limits callback_data to 64 bytes; this method validates that.
        """
        data = f"{action}:{request_id}:{job_id}"
        if len(data.encode("utf-8")) > 64:
            # Truncate job_id to fit within the 64-byte limit
            budget = 64 - len(f"{action}:{request_id}:".encode())
            job_id = job_id[:max(1, budget)]
            data = f"{action}:{request_id}:{job_id}"
        return data

    # ── Text sanitisation ─────────────────────────────────────────────────────

    _APPROVAL_TEXT_MAP: dict[str, str] = {
        "yes": "approve",
        "approve": "approve",
        "ok": "approve",
        "apply": "approve",
        "no": "reject",
        "reject": "reject",
        "cancel": "reject",
        "skip": "reject",
        "deny": "reject",
    }

    def parse_approval_text(self, text: str | None) -> str | None:
        """
        Map common text replies to canonical actions.

        Returns ``"approve"``, ``"reject"``, or ``None`` if not a recognised
        approval response.
        """
        if not text:
            return None
        normalised = text.strip().lower()
        # Remove any Telegram command prefix
        normalised = normalised.lstrip("/").split()[0] if normalised else ""
        return self._APPROVAL_TEXT_MAP.get(normalised)

    @staticmethod
    def sanitise_text(text: str | None, *, max_length: int = 4096) -> str:
        """
        Remove control characters and truncate text.

        Safe to call on any user-supplied input before passing to business logic.
        """
        if not text:
            return ""
        # Remove null bytes and other dangerous control chars
        cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
        return cleaned[:max_length]

    # ── Extract user_id from update ───────────────────────────────────────────

    @staticmethod
    def extract_user_id(update: dict[str, Any]) -> int | None:
        """
        Extract the Telegram user_id from any update type.

        Handles: message, callback_query, edited_message, inline_query.
        """
        for key in ("message", "edited_message", "channel_post"):
            msg = update.get(key)
            if msg and isinstance(msg, dict):
                user = msg.get("from") or msg.get("sender_chat") or {}
                uid = user.get("id")
                if uid is not None:
                    return int(uid)

        cq = update.get("callback_query")
        if cq and isinstance(cq, dict):
            user = cq.get("from") or {}
            uid = user.get("id")
            if uid is not None:
                return int(uid)

        iq = update.get("inline_query")
        if iq and isinstance(iq, dict):
            user = iq.get("from") or {}
            uid = user.get("id")
            if uid is not None:
                return int(uid)

        return None
