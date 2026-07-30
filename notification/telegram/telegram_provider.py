"""Concrete polling Telegram provider for the existing notification interface."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, SecretStr
from telegram import Update
from telegram.ext import Application, CallbackQueryHandler, ContextTypes

from notification.base_provider import (
    ApprovalDecision,
    ApprovalRequest,
    ApprovalResult,
    BaseNotificationProvider,
    MessageType,
    NotificationMessage,
    NotificationResult,
    NotificationStatus,
)
from notification.telegram.telegram_message_builder import TelegramMessageBuilder
from utils.logger import get_logger

_logger = get_logger(__name__)


class TelegramProviderConfig(BaseModel):
    bot_token: SecretStr
    allowed_user_ids: list[int] = []
    polling_enabled: bool = True


class TelegramNotificationProvider(BaseNotificationProvider):
    """python-telegram-bot implementation with inline approval callbacks."""

    def __init__(self, config: TelegramProviderConfig | dict[str, Any]) -> None:
        super().__init__(TelegramProviderConfig.model_validate(config))
        self._application: Application[Any, Any, Any, Any, Any, Any] | None = None
        self._pending: dict[str, tuple[ApprovalRequest, asyncio.Future[ApprovalResult]]] = {}
        self._builder = TelegramMessageBuilder()

    @property
    def provider_name(self) -> str:
        return "telegram"

    @property
    def is_ready(self) -> bool:
        return self._application is not None

    async def initialize(self) -> None:
        if self._application is not None:
            return
        token = self._config.bot_token.get_secret_value()
        application = Application.builder().token(token).build()
        application.add_handler(CallbackQueryHandler(self._handle_callback))
        await application.initialize()
        await application.start()
        if self._config.polling_enabled and application.updater is not None:
            await application.updater.start_polling(drop_pending_updates=False)
        self._application = application

    async def shutdown(self) -> None:
        application, self._application = self._application, None
        if application is None:
            return
        if application.updater is not None and application.updater.running:
            await application.updater.stop()
        if application.running:
            await application.stop()
        await application.shutdown()
        for request, future in self._pending.values():
            if not future.done():
                future.set_result(self._result(request, ApprovalDecision.TIMED_OUT, "shutdown"))
        self._pending.clear()

    async def send(self, message: NotificationMessage) -> NotificationResult:
        if self._application is None:
            return self._failed(message, "Telegram provider is not initialized.")
        try:
            payload = self._builder.build(message)
            sent = await self._application.bot.send_message(
                chat_id=message.recipient_id,
                text=payload.text,
                parse_mode=payload.parse_mode,
                reply_markup=payload.reply_markup,
                disable_web_page_preview=payload.disable_web_page_preview,
            )
            return NotificationResult(
                success=True,
                provider=self.provider_name,
                message_type=message.message_type,
                recipient_id=message.recipient_id,
                status=NotificationStatus.SENT,
                provider_message_id=str(sent.message_id),
                provider_chat_id=str(sent.chat_id),
            )
        except Exception as exc:
            _logger.warning("telegram_send_failed", error=str(exc))
            return self._failed(message, str(exc))

    async def send_approval_request(self, request: ApprovalRequest) -> NotificationResult:
        message = NotificationMessage(
            message_type=MessageType.APPROVAL_REQUEST,
            recipient_id=request.recipient_id,
            run_id=request.run_id,
            job_payload=request.job,
        )
        if self._application is None:
            return self._failed(message, "Telegram provider is not initialized.")
        loop = asyncio.get_running_loop()
        self._pending[request.request_id] = (request, loop.create_future())
        payload = self._builder.build(message, request_id=request.request_id)
        try:
            sent = await self._application.bot.send_message(
                chat_id=request.recipient_id,
                text=payload.text,
                parse_mode=payload.parse_mode,
                reply_markup=payload.reply_markup,
                disable_web_page_preview=True,
            )
            return NotificationResult(
                success=True,
                provider=self.provider_name,
                message_type=MessageType.APPROVAL_REQUEST,
                recipient_id=request.recipient_id,
                status=NotificationStatus.SENT,
                provider_message_id=str(sent.message_id),
                provider_chat_id=str(sent.chat_id),
            )
        except Exception as exc:
            self._pending.pop(request.request_id, None)
            return self._failed(message, str(exc))

    async def wait_for_approval(
        self, request_id: str, *, timeout_seconds: float = 1800.0
    ) -> ApprovalResult:
        item = self._pending.get(request_id)
        if item is None:
            raise KeyError(f"Unknown approval request: {request_id}")
        request, future = item
        try:
            return await asyncio.wait_for(future, timeout_seconds)
        except TimeoutError:
            return self._result(request, ApprovalDecision.TIMED_OUT, "timed_out")
        finally:
            self._pending.pop(request_id, None)

    async def _handle_callback(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        del context
        query = update.callback_query
        if query is None or not query.data:
            return
        user_id = query.from_user.id
        if self._config.allowed_user_ids and user_id not in self._config.allowed_user_ids:
            await query.answer("You are not authorized.", show_alert=True)
            return
        parts = query.data.split(":")
        if len(parts) < 2 or parts[0] not in {"approve", "reject"}:
            return
        request_id = parts[1]
        item = self._pending.get(request_id)
        if item is None:
            await query.answer("This request is no longer pending.", show_alert=True)
            return
        request, future = item
        decision = (
            ApprovalDecision.APPROVED
            if parts[0] == "approve"
            else ApprovalDecision.REJECTED
        )
        if not future.done():
            future.set_result(self._result(request, decision, str(user_id)))
        await query.answer(f"Application {decision.value}.")

    @staticmethod
    def _result(
        request: ApprovalRequest, decision: ApprovalDecision, decided_by: str
    ) -> ApprovalResult:
        return ApprovalResult(
            request_id=request.request_id,
            run_id=request.run_id,
            job_id=request.job.job_id,
            decision=decision,
            decided_by=decided_by,
            decided_at=datetime.now(UTC).isoformat(),
        )

    def _failed(self, message: NotificationMessage, error: str) -> NotificationResult:
        return NotificationResult(
            success=False,
            provider=self.provider_name,
            message_type=message.message_type,
            recipient_id=message.recipient_id,
            status=NotificationStatus.FAILED,
            error=error,
            retryable=True,
        )
