"""
notification/telegram/telegram_message_builder.py
===================================================
Builds Telegram-formatted messages and InlineKeyboard layouts for every
one of the 14 MessageTypes.

Every public method returns a ``TelegramMessagePayload`` — a simple dataclass
holding the HTML-formatted text plus the optional InlineKeyboardMarkup.

HTML is used (not Markdown) because it's more predictable with special
characters in job titles, company names, and URLs.

Emoji legend
------------
🆕 New job       📊 Score/stats    📄 Document
✅ Approve       ❌ Reject         ⭐ Save
⏭ Skip           🌐 Open           ⚠️ Warning
🎉 Success       ❗ Error          📅 Date
💰 Salary        📍 Location       🏢 Company
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from notification.base_provider import (
    ErrorPayload,
    JobPayload,
    MessageType,
    NotificationMessage,
    ReminderPayload,
    SummaryPayload,
)
from notification.telegram.telegram_security import TelegramSecurity
from utils.logger import get_logger

_logger = get_logger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# Output payload
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class TelegramMessagePayload:
    """Ready-to-send Telegram message components."""
    text: str
    reply_markup: InlineKeyboardMarkup | None = None
    parse_mode: str = "HTML"
    disable_web_page_preview: bool = True
    extra: dict[str, Any] = field(default_factory=dict)


# ─────────────────────────────────────────────────────────────────────────────
# Builder
# ─────────────────────────────────────────────────────────────────────────────

class TelegramMessageBuilder:
    """
    Builds Telegram message text and inline keyboards for all MessageTypes.

    Stateless — safe to share as a singleton.
    """

    def build(
        self,
        message: NotificationMessage,
        *,
        request_id: str | None = None,
    ) -> TelegramMessagePayload:
        """
        Build a TelegramMessagePayload from a NotificationMessage.

        Parameters
        ----------
        message:
            Provider-agnostic message envelope.
        request_id:
            Approval request ID — required for APPROVAL_REQUEST messages
            so callback_data can reference the correct pending request.
        """
        mt = message.message_type
        job = message.job_payload
        summary = message.summary_payload
        error = message.error_payload
        reminder = message.reminder_payload
        rid = request_id or "no_request"

        handlers = {
            MessageType.NEW_JOB_FOUND:          lambda: self._new_job(job, rid),
            MessageType.RESUME_OPTIMIZED:       lambda: self._resume_optimized(job, rid),
            MessageType.ATS_SCORE:              lambda: self._ats_score(job, rid),
            MessageType.MATCH_SCORE:            lambda: self._match_score(job, rid),
            MessageType.MISSING_SKILLS:         lambda: self._missing_skills(job, rid),
            MessageType.COVER_LETTER_READY:     lambda: self._cover_letter_ready(job, rid),
            MessageType.APPROVAL_REQUEST:       lambda: self._approval_request(job, rid),
            MessageType.APPLICATION_SUBMITTED:  lambda: self._application_submitted(job, rid),
            MessageType.APPLICATION_FAILED:     lambda: self._application_failed(job, rid),
            MessageType.APPLICATION_SUCCESSFUL: lambda: self._application_successful(job, rid),
            MessageType.REMINDER:               lambda: self._reminder(reminder, rid),
            MessageType.DAILY_SUMMARY:          lambda: self._daily_summary(summary),
            MessageType.WEEKLY_SUMMARY:         lambda: self._weekly_summary(summary),
            MessageType.SYSTEM_ERROR:           lambda: self._system_error(error),
        }

        handler = handlers.get(mt)
        if handler is None:
            _logger.warning("unknown_message_type", message_type=mt.value)
            return TelegramMessagePayload(text=f"⚠️ Unknown message type: {mt.value}")

        return handler()

    # ─────────────────────────────────────────────────────────────────────────
    # Individual message builders
    # ─────────────────────────────────────────────────────────────────────────

    def _new_job(self, job: JobPayload | None, request_id: str) -> TelegramMessagePayload:
        if not job:
            return TelegramMessagePayload(text="🆕 New job found (no details available).")
        text = (
            f"🆕 <b>New Job Found!</b>\n\n"
            f"🏢 <b>{_e(job.company)}</b>\n"
            f"💼 {_e(job.title)}\n"
            f"📍 {_e(job.location or 'Not specified')}\n"
            f"🌐 {_e(_work_mode(job.work_mode))}\n"
            f"📋 {_e(job.employment_type or 'Not specified')}\n"
        )
        if job.posted_at:
            text += f"📅 Posted: {_e(job.posted_at)}\n"
        if job.salary_text:
            text += f"💰 Salary: {_e(job.salary_text)}\n"
        if job.match_score is not None:
            text += f"\n📊 <b>AI Match Score: {job.match_score:.0f}/100</b>\n"
        if job.ai_recommendation:
            text += f"\n🤖 <i>{_e(job.ai_recommendation)}</i>\n"
        if job.provider:
            text += f"\n🔍 Source: {_e(job.provider)}\n"
        return TelegramMessagePayload(
            text=text,
            reply_markup=self._job_action_keyboard(job, request_id, show_approval=False),
        )

    def _resume_optimized(self, job: JobPayload | None, request_id: str) -> TelegramMessagePayload:
        if not job:
            return TelegramMessagePayload(text="📄 Resume optimized.")
        text = (
            f"📄 <b>Resume Optimized</b>\n\n"
            f"Your resume has been tailored for:\n"
            f"🏢 <b>{_e(job.company)}</b> — {_e(job.title)}\n"
        )
        if job.ats_score is not None:
            text += f"\n📊 ATS Score: <b>{job.ats_score:.0f}/100</b>\n"
        if job.match_score is not None:
            text += f"🎯 Match Score: <b>{job.match_score:.0f}/100</b>\n"
        return TelegramMessagePayload(
            text=text,
            reply_markup=self._job_action_keyboard(job, request_id, show_approval=False),
        )

    def _ats_score(self, job: JobPayload | None, request_id: str) -> TelegramMessagePayload:
        if not job:
            return TelegramMessagePayload(text="📊 ATS score analysis complete.")
        score = job.ats_score or 0.0
        emoji = "🟢" if score >= 70 else ("🟡" if score >= 50 else "🔴")
        text = (
            f"📊 <b>ATS Compatibility Report</b>\n\n"
            f"🏢 {_e(job.company)} — {_e(job.title)}\n\n"
            f"{emoji} <b>ATS Score: {score:.0f}/100</b>\n"
        )
        if score >= 70:
            text += "\n✅ Your resume is ATS-friendly for this role.\n"
        elif score >= 50:
            text += "\n⚠️ Minor optimizations could improve your score.\n"
        else:
            text += "\n❗ Significant ATS issues detected. Consider optimizing.\n"
        return TelegramMessagePayload(
            text=text,
            reply_markup=self._job_action_keyboard(job, request_id, show_approval=False),
        )

    def _match_score(self, job: JobPayload | None, request_id: str) -> TelegramMessagePayload:
        if not job:
            return TelegramMessagePayload(text="🎯 Match score calculated.")
        score = job.match_score or 0.0
        emoji = "🟢" if score >= 70 else ("🟡" if score >= 50 else "🔴")
        text = (
            f"🎯 <b>AI Match Score</b>\n\n"
            f"🏢 <b>{_e(job.company)}</b> — {_e(job.title)}\n"
            f"📍 {_e(job.location or 'Remote/Unknown')}\n\n"
            f"{emoji} <b>Match Score: {score:.0f}/100</b>\n"
        )
        if job.missing_skills:
            top_missing = job.missing_skills[:5]
            text += f"\n⚠️ Missing skills: {', '.join(_e(s) for s in top_missing)}\n"
        if job.ai_recommendation:
            text += f"\n🤖 <i>{_e(job.ai_recommendation)}</i>\n"
        return TelegramMessagePayload(
            text=text,
            reply_markup=self._job_action_keyboard(job, request_id, show_approval=False),
        )

    def _missing_skills(self, job: JobPayload | None, request_id: str) -> TelegramMessagePayload:
        if not job:
            return TelegramMessagePayload(text="⚠️ Skills gap analysis complete.")
        skills = job.missing_skills or []
        text = (
            f"📋 <b>Skills Gap Analysis</b>\n\n"
            f"🏢 {_e(job.company)} — {_e(job.title)}\n\n"
        )
        if skills:
            text += "⚠️ <b>Missing Skills:</b>\n"
            for skill in skills[:10]:
                text += f"  • {_e(skill)}\n"
        else:
            text += "✅ No significant skill gaps detected!\n"
        return TelegramMessagePayload(
            text=text,
            reply_markup=self._job_action_keyboard(job, request_id, show_approval=False),
        )

    def _cover_letter_ready(self, job: JobPayload | None, request_id: str) -> TelegramMessagePayload:
        if not job:
            return TelegramMessagePayload(text="📄 Cover letter is ready.")
        text = (
            f"📄 <b>Cover Letter Ready</b>\n\n"
            f"A personalised cover letter has been generated for:\n"
            f"🏢 <b>{_e(job.company)}</b> — {_e(job.title)}\n\n"
            f"✅ Resume: {'Updated' if job.resume_updated else 'Original'}\n"
            f"📄 Cover Letter: Ready\n"
        )
        if job.match_score is not None:
            text += f"🎯 Match Score: {job.match_score:.0f}/100\n"
        return TelegramMessagePayload(
            text=text,
            reply_markup=self._job_action_keyboard(job, request_id, show_approval=False),
        )

    def _approval_request(self, job: JobPayload | None, request_id: str) -> TelegramMessagePayload:
        """Full job card with Approve/Reject and all action buttons."""
        if not job:
            return TelegramMessagePayload(text="✅ Approval required — no job details available.")
        score = job.match_score or 0.0
        score_bar = _score_bar(score)
        text = (
            f"🔔 <b>Application Approval Required</b>\n\n"
            f"🏢 <b>{_e(job.company)}</b>\n"
            f"💼 {_e(job.title)}\n"
            f"📍 {_e(job.location or 'Not specified')}\n"
            f"🌐 {_e(_work_mode(job.work_mode))}\n"
            f"📋 {_e(job.employment_type or 'Not specified')}\n"
        )
        if job.posted_at:
            text += f"📅 Posted: {_e(job.posted_at)}\n"
        if job.salary_text:
            text += f"💰 {_e(job.salary_text)}\n"
        if job.provider:
            text += f"🔍 Source: {_e(job.provider)}\n"
        text += (
            f"\n{score_bar}\n"
            f"🎯 <b>Match Score: {score:.0f}/100</b>\n"
        )
        if job.ats_score is not None:
            text += f"📊 ATS Score: {job.ats_score:.0f}/100\n"
        if job.missing_skills:
            top_missing = job.missing_skills[:4]
            text += f"⚠️ Missing: {', '.join(_e(s) for s in top_missing)}\n"
        text += (
            f"\n✅ Resume: {'Updated ✓' if job.resume_updated else 'Original'}\n"
            f"📄 Cover Letter: {'Ready ✓' if job.cover_letter_ready else 'Not generated'}\n"
        )
        if job.ai_recommendation:
            text += f"\n🤖 <b>AI Recommendation:</b>\n<i>{_e(job.ai_recommendation)}</i>\n"
        text += "\n<b>Do you want to apply to this job?</b>"

        return TelegramMessagePayload(
            text=text,
            reply_markup=self._approval_keyboard(job, request_id),
        )

    def _application_submitted(self, job: JobPayload | None, request_id: str) -> TelegramMessagePayload:
        if not job:
            return TelegramMessagePayload(text="📤 Application submitted.")
        text = (
            f"📤 <b>Application Submitted!</b>\n\n"
            f"🏢 <b>{_e(job.company)}</b> — {_e(job.title)}\n"
            f"📍 {_e(job.location or 'Unknown')}\n\n"
            f"Your application has been submitted successfully.\n"
            f"I'll notify you when there's an update. 🤞\n"
        )
        keyboard = None
        if job.apply_url:
            keyboard = InlineKeyboardMarkup([[
                InlineKeyboardButton("🌐 View Application", url=job.apply_url),
            ]])
        return TelegramMessagePayload(text=text, reply_markup=keyboard)

    def _application_failed(self, job: JobPayload | None, request_id: str) -> TelegramMessagePayload:
        if not job:
            return TelegramMessagePayload(text="❌ Application failed.")
        text = (
            f"❌ <b>Application Failed</b>\n\n"
            f"🏢 {_e(job.company)} — {_e(job.title)}\n\n"
            f"The application could not be submitted automatically.\n"
            f"You may want to apply manually.\n"
        )
        keyboard = None
        if job.apply_url:
            keyboard = InlineKeyboardMarkup([[
                InlineKeyboardButton("🌐 Apply Manually", url=job.apply_url),
            ]])
        return TelegramMessagePayload(text=text, reply_markup=keyboard)

    def _application_successful(self, job: JobPayload | None, request_id: str) -> TelegramMessagePayload:
        if not job:
            return TelegramMessagePayload(text="🎉 Application successful!")
        text = (
            f"🎉 <b>Application Confirmed!</b>\n\n"
            f"🏢 <b>{_e(job.company)}</b> — {_e(job.title)}\n\n"
            f"Your application has been acknowledged. 🤞\n"
            f"Good luck!\n"
        )
        return TelegramMessagePayload(text=text)

    def _reminder(self, reminder: ReminderPayload | None, request_id: str) -> TelegramMessagePayload:
        if not reminder:
            return TelegramMessagePayload(text="🔔 Reminder: A job approval is pending.")
        job = reminder.job
        text = (
            f"🔔 <b>Reminder #{reminder.reminder_number}</b>\n\n"
            f"Your approval is still pending for:\n\n"
            f"🏢 <b>{_e(job.company)}</b> — {_e(job.title)}\n"
            f"📍 {_e(job.location or 'Unknown')}\n"
        )
        if job.match_score is not None:
            text += f"🎯 Match Score: {job.match_score:.0f}/100\n"
        remaining = reminder.max_reminders - reminder.reminder_number
        if remaining > 0:
            text += f"\n⏳ {remaining} reminder(s) remaining before this is auto-skipped.\n"
        else:
            text += "\n⚠️ This is the final reminder. No response = auto-skip.\n"
        return TelegramMessagePayload(
            text=text,
            reply_markup=self._approval_keyboard(job, request_id),
        )

    def _daily_summary(self, summary: SummaryPayload | None) -> TelegramMessagePayload:
        if not summary:
            return TelegramMessagePayload(text="📅 Daily summary — no data available.")
        text = (
            f"📅 <b>Daily Summary — {_e(summary.date_range)}</b>\n\n"
            f"🔍 Jobs discovered: <b>{summary.jobs_discovered}</b>\n"
            f"🎯 Jobs matched: <b>{summary.jobs_matched}</b>\n"
            f"📤 Applications submitted: <b>{summary.applications_submitted}</b>\n"
            f"✅ Approved: <b>{summary.applications_approved}</b>\n"
            f"❌ Rejected: <b>{summary.applications_rejected}</b>\n"
            f"⏳ Pending: <b>{summary.applications_pending}</b>\n"
        )
        if summary.errors_count > 0:
            text += f"⚠️ Errors: <b>{summary.errors_count}</b>\n"
        if summary.top_matches:
            text += "\n\n<b>🏆 Top Matches Today:</b>\n"
            for i, job in enumerate(summary.top_matches[:5], 1):
                score = f"{job.match_score:.0f}" if job.match_score is not None else "?"
                text += f"{i}. {_e(job.company)} — {_e(job.title)} ({score}/100)\n"
        return TelegramMessagePayload(text=text)

    def _weekly_summary(self, summary: SummaryPayload | None) -> TelegramMessagePayload:
        if not summary:
            return TelegramMessagePayload(text="📊 Weekly summary — no data available.")
        text = (
            f"📊 <b>Weekly Summary — {_e(summary.date_range)}</b>\n\n"
            f"🔍 Jobs discovered: <b>{summary.jobs_discovered}</b>\n"
            f"🎯 Jobs matched: <b>{summary.jobs_matched}</b>\n"
            f"📤 Applications submitted: <b>{summary.applications_submitted}</b>\n"
            f"✅ Approved: <b>{summary.applications_approved}</b>\n"
            f"❌ Rejected: <b>{summary.applications_rejected}</b>\n"
            f"⏳ Still pending: <b>{summary.applications_pending}</b>\n"
        )
        if summary.errors_count > 0:
            text += f"⚠️ Errors this week: <b>{summary.errors_count}</b>\n"
        return TelegramMessagePayload(text=text)

    def _system_error(self, error: ErrorPayload | None) -> TelegramMessagePayload:
        if not error:
            return TelegramMessagePayload(text="❗ System error occurred.")
        severity_emoji = {"warning": "⚠️", "error": "❗", "critical": "🚨"}.get(
            error.severity, "❗"
        )
        text = (
            f"{severity_emoji} <b>System {error.severity.title()}</b>\n\n"
            f"<code>{_e(error.error_code)}</code>\n\n"
            f"{_e(error.message)}\n"
        )
        if error.node:
            text += f"\n📍 Node: <code>{_e(error.node)}</code>\n"
        if error.run_id:
            text += f"🔑 Run: <code>{_e(error.run_id)}</code>\n"
        text += f"\n🕐 {_e(error.timestamp)}"
        return TelegramMessagePayload(text=text)

    # ─────────────────────────────────────────────────────────────────────────
    # Keyboard builders
    # ─────────────────────────────────────────────────────────────────────────

    @staticmethod
    def _approval_keyboard(job: JobPayload, request_id: str) -> InlineKeyboardMarkup:
        """Full approval keyboard: Approve, Reject, View Resume, View CL, Open Job, Save, Skip."""
        job_id = job.job_id
        rows = [
            [
                InlineKeyboardButton(
                    "✅ Approve",
                    callback_data=TelegramSecurity.build_callback_data("approve", request_id, job_id),
                ),
                InlineKeyboardButton(
                    "❌ Reject",
                    callback_data=TelegramSecurity.build_callback_data("reject", request_id, job_id),
                ),
            ],
            [
                InlineKeyboardButton(
                    "📄 View Resume",
                    callback_data=TelegramSecurity.build_callback_data("view_resume", request_id, job_id),
                ),
                InlineKeyboardButton(
                    "📄 Cover Letter",
                    callback_data=TelegramSecurity.build_callback_data("view_cover_letter", request_id, job_id),
                ),
            ],
        ]
        bottom_row = []
        if job.apply_url:
            bottom_row.append(
                InlineKeyboardButton("🌐 Open Job", url=job.apply_url)
            )
        bottom_row.extend([
            InlineKeyboardButton(
                "⭐ Save",
                callback_data=TelegramSecurity.build_callback_data("save_later", request_id, job_id),
            ),
            InlineKeyboardButton(
                "⏭ Skip",
                callback_data=TelegramSecurity.build_callback_data("skip", request_id, job_id),
            ),
        ])
        rows.append(bottom_row)
        return InlineKeyboardMarkup(rows)

    @staticmethod
    def _job_action_keyboard(
        job: JobPayload,
        request_id: str,
        *,
        show_approval: bool = False,
    ) -> InlineKeyboardMarkup | None:
        """Lightweight keyboard for non-approval job notifications."""
        job_id = job.job_id
        rows = []

        if show_approval:
            rows.append([
                InlineKeyboardButton(
                    "✅ Approve",
                    callback_data=TelegramSecurity.build_callback_data("approve", request_id, job_id),
                ),
                InlineKeyboardButton(
                    "❌ Reject",
                    callback_data=TelegramSecurity.build_callback_data("reject", request_id, job_id),
                ),
            ])

        bottom = []
        if job.apply_url:
            bottom.append(InlineKeyboardButton("🌐 Open Job", url=job.apply_url))
        bottom.append(
            InlineKeyboardButton(
                "⭐ Save",
                callback_data=TelegramSecurity.build_callback_data("save_later", request_id, job_id),
            )
        )
        if bottom:
            rows.append(bottom)

        return InlineKeyboardMarkup(rows) if rows else None


# ─────────────────────────────────────────────────────────────────────────────
# Utility helpers
# ─────────────────────────────────────────────────────────────────────────────

def _e(text: str | None) -> str:
    """Escape HTML special characters for Telegram HTML parse mode."""
    if not text:
        return ""
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _work_mode(mode: str | None) -> str:
    mapping = {
        "remote": "🌍 Remote",
        "hybrid": "🏠 Hybrid",
        "on_site": "🏢 On-site",
        "unknown": "❓ Unknown",
    }
    return mapping.get((mode or "").lower(), f"❓ {mode or 'Unknown'}")


def _score_bar(score: float, *, width: int = 10) -> str:
    """Return a simple ASCII progress bar for a 0–100 score."""
    filled = round((score / 100) * width)
    bar = "█" * filled + "░" * (width - filled)
    return f"[{bar}]"
