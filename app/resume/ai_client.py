"""
app/resume/ai_client.py
========================
ResumeAIClient — a production-ready Groq client wrapper for the
Resume Intelligence system.

Features
--------
- Async-first using Groq's OpenAI-compatible API
- Structured JSON output with automatic parse + validation
- Exponential back-off retry for transient errors (rate limit, 5xx, timeout)
- Token usage read from the OpenAI-compatible response
- Comprehensive error mapping into typed exceptions
- Per-call metrics (latency, token usage, retry count)
- Injected via constructor — fully mockable in tests
- API key resolved from settings or explicit constructor argument

Usage
-----
    from app.resume.ai_client import ResumeAIClient

    client = ResumeAIClient()                  # reads GROQ_API_KEY from env
    result = await client.complete_json(prompt)  # returns parsed dict

    # With explicit key (testing / multi-tenant):
    client = ResumeAIClient(api_key="gsk-...")
"""

from __future__ import annotations

import asyncio
import copy
from dataclasses import dataclass, field
import hashlib
import json
import re
import time
from typing import Any

from utils.logger import get_logger

_logger = get_logger(__name__)


# ─────────────────────────────────────────────────────────────────────────────
# Exceptions
# ─────────────────────────────────────────────────────────────────────────────

class AIClientError(Exception):
    """Base error for the ResumeAIClient."""
    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


class AIAuthError(AIClientError):
    """Invalid or missing API key."""
    def __init__(self, message: str = "Invalid or missing Groq API key.") -> None:
        super().__init__(message, retryable=False)


class AIRateLimitError(AIClientError):
    """Groq rate limit exceeded."""
    def __init__(
        self,
        message: str = "Groq rate limit exceeded.",
        retry_after: int | None = None,
    ) -> None:
        super().__init__(message, retryable=True)
        self.retry_after = retry_after


class AITimeoutError(AIClientError):
    """Request to Groq timed out."""
    def __init__(self, message: str = "Groq request timed out.") -> None:
        super().__init__(message, retryable=True)


class AIJSONParseError(AIClientError):
    """Model returned a response that could not be parsed as JSON."""
    def __init__(self, message: str, raw: str = "") -> None:
        super().__init__(message, retryable=False)
        self.raw = raw


class AIContextLengthError(AIClientError):
    """Input exceeds the model's context window."""
    def __init__(self, message: str = "Input exceeds model context window.") -> None:
        super().__init__(message, retryable=False)


# ─────────────────────────────────────────────────────────────────────────────
# Usage tracking
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class TokenUsage:
    """Token usage statistics for a single API call."""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    @classmethod
    def from_api_usage(cls, usage: Any) -> TokenUsage:
        if usage is None:
            return cls()
        return cls(
            prompt_tokens=getattr(usage, "prompt_tokens", 0) or 0,
            completion_tokens=getattr(usage, "completion_tokens", 0) or 0,
            total_tokens=getattr(usage, "total_tokens", 0) or 0,
        )


@dataclass
class CallMetrics:
    """Per-call performance and usage metrics."""
    model: str = ""
    prompt_key: str = ""
    latency_ms: float = 0.0
    retry_count: int = 0
    usage: TokenUsage = field(default_factory=TokenUsage)
    success: bool = False
    error: str | None = None


# ─────────────────────────────────────────────────────────────────────────────
# Retry configuration
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class RetryConfig:
    """Exponential back-off parameters."""
    max_attempts: int = 3
    initial_delay_seconds: float = 1.0
    backoff_multiplier: float = 2.0
    max_delay_seconds: float = 60.0
    jitter_seconds: float = 0.5
    max_concurrency: int = 1


# ─────────────────────────────────────────────────────────────────────────────
# Client
# ─────────────────────────────────────────────────────────────────────────────

class ResumeAIClient:
    """
    Production-ready async Groq client for Resume Intelligence.

    Parameters
    ----------
    api_key:
        Groq API key. If ``None``, reads from ``GROQ_API_KEY`` via settings.
        via the settings singleton.
    default_model:
        Fallback model when the prompt template doesn't specify one.
    retry_config:
        Retry / back-off parameters.
    timeout:
        HTTP request timeout in seconds.
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        default_model: str = "llama-3.3-70b-versatile",
        base_url: str | None = None,
        retry_config: RetryConfig | None = None,
        timeout: float = 60.0,
    ) -> None:
        self._api_key = api_key or self._resolve_api_key()
        self._default_model = default_model
        self._base_url = base_url or self._resolve_base_url()
        self._retry_config = retry_config or RetryConfig()
        self._timeout = timeout
        self._client: Any | None = None  # AsyncOpenAI configured for Groq
        self._request_semaphore = asyncio.Semaphore(self._retry_config.max_concurrency)
        self._rate_limit_until: float = 0.0
        self._rate_limit_reason: str | None = None
        self._response_cache: dict[str, dict[str, Any]] = {}

        # Cumulative metrics
        self._total_calls: int = 0
        self._total_tokens: int = 0
        self._total_errors: int = 0

    # ── Initialisation ────────────────────────────────────────────────────────

    def _build_client(self) -> Any:
        """Lazily build an AsyncOpenAI client targeting Groq."""
        try:
            from openai import AsyncOpenAI
        except ImportError as exc:
            raise ImportError(
                "openai package is not installed. Run: pip install openai"
            ) from exc

        return AsyncOpenAI(
            api_key=self._api_key,
            base_url=self._base_url,
            timeout=self._timeout,
            max_retries=0,  # We handle retries ourselves
        )

    @property
    def client(self) -> Any:
        """Lazily initialised AsyncOpenAI client."""
        if self._client is None:
            self._client = self._build_client()
        return self._client

    def inject_client(self, client: Any) -> None:
        """
        Inject a mock/stub client for testing.

        Call this in tests before making any requests:
            ai_client.inject_client(mock_groq_client)
        """
        self._client = client

    # ── Public API ────────────────────────────────────────────────────────────

    async def complete_json(
        self,
        prompt: Any,  # RenderedPrompt from prompt_registry
        *,
        extra_messages: list[dict[str, str]] | None = None,
    ) -> tuple[dict[str, Any], CallMetrics]:
        """
        Execute a chat completion expecting a JSON response.

        Parameters
        ----------
        prompt:
            A :class:`~app.resume.prompt_registry.RenderedPrompt` object.
        extra_messages:
            Additional messages to append (e.g., few-shot examples).

        Returns
        -------
        tuple[dict, CallMetrics]
            The parsed JSON dict and call performance metrics.

        Raises
        ------
        AIAuthError, AIRateLimitError, AITimeoutError,
        AIJSONParseError, AIContextLengthError, AIClientError
        """
        metrics = CallMetrics(model=prompt.model, prompt_key=prompt.key)
        start = time.monotonic()
        last_exc: Exception | None = None
        cache_key = self._cache_key(prompt, extra_messages)
        cached = self._response_cache.get(cache_key)
        if cached is not None:
            metrics.success = True
            _logger.info("ai_response_cache_hit", key=prompt.key, model=prompt.model)
            return copy.deepcopy(cached), metrics

        for attempt in range(1, self._retry_config.max_attempts + 1):
            try:
                raw_text, usage = await self._call_api(
                    model=prompt.model,
                    messages=prompt.messages,
                    max_tokens=prompt.max_tokens,
                    temperature=prompt.temperature,
                    response_format=prompt.response_format,
                    extra_messages=extra_messages,
                )

                metrics.usage = usage
                metrics.retry_count = attempt - 1

                parsed = self._parse_json_response(raw_text, prompt.key)

                metrics.latency_ms = (time.monotonic() - start) * 1000
                metrics.success = True
                self._total_calls += 1
                self._total_tokens += usage.total_tokens
                self._response_cache[cache_key] = copy.deepcopy(parsed)

                _logger.info(
                    "ai_call_success",
                    key=prompt.key,
                    model=prompt.model,
                    latency_ms=round(metrics.latency_ms, 1),
                    tokens=usage.total_tokens,
                    attempt=attempt,
                )
                return parsed, metrics

            except (AIRateLimitError, AITimeoutError, AIClientError) as exc:
                if not exc.retryable or attempt >= self._retry_config.max_attempts:
                    last_exc = exc
                    break
                last_exc = exc
                delay = self._compute_delay(attempt)
                if isinstance(exc, AIRateLimitError) and exc.retry_after:
                    self._rate_limit_until = max(
                        self._rate_limit_until,
                        time.monotonic() + exc.retry_after,
                    )
                    self._rate_limit_reason = str(exc)
                    if exc.retry_after > self._retry_config.max_delay_seconds:
                        break
                    delay = max(delay, float(exc.retry_after))
                _logger.warning(
                    "ai_call_retry",
                    key=prompt.key,
                    attempt=attempt,
                    delay_s=round(delay, 2),
                    error=str(exc),
                )
                metrics.retry_count = attempt
                await asyncio.sleep(delay)
                continue

            except (AIAuthError, AIJSONParseError, AIContextLengthError) as exc:
                last_exc = exc
                break

        # All attempts exhausted
        metrics.latency_ms = (time.monotonic() - start) * 1000
        metrics.error = str(last_exc)
        self._total_errors += 1

        _logger.error(
            "ai_call_failed",
            key=prompt.key,
            model=prompt.model,
            attempts=self._retry_config.max_attempts,
            error=str(last_exc),
        )
        raise last_exc or AIClientError("Unknown error in AI client")

    @staticmethod
    def _cache_key(
        prompt: Any,
        extra_messages: list[dict[str, str]] | None,
    ) -> str:
        payload = {
            "model": prompt.model,
            "messages": prompt.messages,
            "extra_messages": extra_messages or [],
            "max_tokens": prompt.max_tokens,
            "temperature": prompt.temperature,
            "response_format": prompt.response_format,
        }
        encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    async def complete_text(
        self,
        prompt: Any,
    ) -> tuple[str, CallMetrics]:
        """
        Execute a completion expecting plain text output.

        Returns the raw string response and call metrics.
        """
        metrics = CallMetrics(model=prompt.model, prompt_key=prompt.key)
        start = time.monotonic()

        try:
            raw_text, usage = await self._call_api(
                model=prompt.model,
                messages=prompt.messages,
                max_tokens=prompt.max_tokens,
                temperature=prompt.temperature,
                response_format="text",
            )
            metrics.usage = usage
            metrics.latency_ms = (time.monotonic() - start) * 1000
            metrics.success = True
            self._total_calls += 1
            self._total_tokens += usage.total_tokens
            return raw_text, metrics
        except Exception as exc:
            metrics.latency_ms = (time.monotonic() - start) * 1000
            metrics.error = str(exc)
            self._total_errors += 1
            raise

    # ── Low-level API call ────────────────────────────────────────────────────

    async def _call_api(
        self,
        model: str,
        messages: list[dict[str, str]],
        max_tokens: int,
        temperature: float,
        response_format: str = "json",
        extra_messages: list[dict[str, str]] | None = None,
    ) -> tuple[str, TokenUsage]:
        """Issue the Groq API call and return text plus token usage."""
        all_messages = list(messages)
        if extra_messages:
            all_messages.extend(extra_messages)

        kwargs: dict[str, Any] = {
            "model": model,
            "messages": all_messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }

        if response_format == "json":
            kwargs["response_format"] = {"type": "json_object"}

        try:
            async with self._request_semaphore:
                remaining = self._rate_limit_until - time.monotonic()
                if remaining > 0:
                    raise AIRateLimitError(
                        self._rate_limit_reason or "Groq rate-limit cooldown is active.",
                        retry_after=max(1, int(remaining)),
                    )
                response = await self.client.chat.completions.create(**kwargs)
        except Exception as exc:
            if isinstance(exc, AIClientError):
                raise
            raise self._map_exception(exc) from exc

        content = response.choices[0].message.content or ""
        usage = TokenUsage.from_api_usage(response.usage)
        return content, usage

    # ── Exception mapping ─────────────────────────────────────────────────────

    @staticmethod
    def _map_exception(exc: Exception) -> AIClientError:
        """Map OpenAI-compatible SDK exceptions to our typed hierarchy."""
        try:
            import openai  # type: ignore[import]
        except ImportError:
            return AIClientError(str(exc))

        if isinstance(exc, openai.AuthenticationError):
            return AIAuthError(str(exc))
        if isinstance(exc, openai.RateLimitError):
            return AIRateLimitError(
                str(exc),
                retry_after=ResumeAIClient._extract_retry_after(exc),
            )
        if isinstance(exc, openai.APITimeoutError):
            return AITimeoutError(str(exc))
        if isinstance(exc, openai.BadRequestError):
            msg = str(exc)
            if "context_length_exceeded" in msg or "maximum context length" in msg:
                return AIContextLengthError(msg)
            return AIClientError(msg, retryable=False)
        if isinstance(exc, openai.APIConnectionError):
            return AIClientError(str(exc), retryable=True)
        if isinstance(exc, (openai.APIStatusError,)):
            status = getattr(exc, "status_code", 0)
            retryable = status in (429, 500, 502, 503, 504)
            return AIClientError(str(exc), retryable=retryable)
        return AIClientError(str(exc), retryable=False)

    @staticmethod
    def _extract_retry_after(exc: Exception) -> int | None:
        """Read Groq's retry delay from response headers or its error message."""
        response = getattr(exc, "response", None)
        headers = getattr(response, "headers", None)
        if headers:
            value = headers.get("retry-after")
            if value is not None:
                try:
                    return max(1, int(float(value)))
                except (TypeError, ValueError):
                    pass

        message = str(exc)
        match = re.search(
            r"try again in\s+"
            r"(?:(?P<hours>\d+(?:\.\d+)?)h)?"
            r"(?:(?P<minutes>\d+(?:\.\d+)?)m(?!s))?"
            r"(?:(?P<seconds>\d+(?:\.\d+)?)s)?",
            message,
            flags=re.IGNORECASE,
        )
        if match and any(match.groupdict().values()):
            seconds = (
                float(match.group("hours") or 0) * 3600
                + float(match.group("minutes") or 0) * 60
                + float(match.group("seconds") or 0)
            )
            return max(1, int(seconds + 0.999))

        milliseconds = re.search(
            r"try again in\s+(\d+(?:\.\d+)?)ms",
            message,
            flags=re.IGNORECASE,
        )
        if milliseconds:
            return max(1, int(float(milliseconds.group(1)) / 1000 + 0.999))
        return None

    # ── JSON parsing ──────────────────────────────────────────────────────────

    @staticmethod
    def _parse_json_response(raw: str, key: str) -> dict[str, Any]:
        """
        Parse the raw completion string as JSON.

        Handles:
        - Clean JSON: ``{"key": "value"}``
        - Markdown-fenced JSON: ```json ... ```
        - Leading/trailing whitespace
        """
        if not raw or not raw.strip():
            raise AIJSONParseError(f"Empty response from model for key '{key}'", raw=raw)

        text = raw.strip()

        # Strip markdown fences
        if text.startswith("```"):
            lines = text.splitlines()
            # Remove opening fence (```json or ```)
            lines = lines[1:] if lines[0].startswith("```") else lines
            # Remove closing fence
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            text = "\n".join(lines).strip()

        try:
            parsed = json.loads(text)
            if not isinstance(parsed, dict):
                raise AIJSONParseError(
                    f"Expected a JSON object for key '{key}', got {type(parsed).__name__}",
                    raw=raw,
                )
            return parsed
        except json.JSONDecodeError as exc:
            raise AIJSONParseError(
                f"Failed to parse JSON for key '{key}': {exc}",
                raw=raw,
            ) from exc

    # ── Retry delay ───────────────────────────────────────────────────────────

    def _compute_delay(self, attempt: int) -> float:
        """Exponential back-off with jitter."""
        import random
        delay = self._retry_config.initial_delay_seconds * (
            self._retry_config.backoff_multiplier ** (attempt - 1)
        )
        delay = min(delay, self._retry_config.max_delay_seconds)
        delay += random.uniform(0, self._retry_config.jitter_seconds)
        return delay

    # ── Settings resolution ───────────────────────────────────────────────────

    @staticmethod
    def _resolve_api_key() -> str | None:
        """Read the Groq API key from the application settings."""
        try:
            from config.settings import get_settings
            settings = get_settings()
            key = settings.groq_api_key
            if key is not None:
                return key.get_secret_value()
        except Exception:
            pass
        import os
        return os.getenv("GROQ_API_KEY")

    @staticmethod
    def _resolve_base_url() -> str:
        """Read the Groq OpenAI-compatible endpoint from settings."""
        try:
            from config.settings import get_settings
            return get_settings().groq_base_url
        except Exception:
            return "https://api.groq.com/openai/v1"

    # ── Metrics ───────────────────────────────────────────────────────────────

    @property
    def total_calls(self) -> int:
        return self._total_calls

    @property
    def total_tokens(self) -> int:
        return self._total_tokens

    @property
    def total_errors(self) -> int:
        return self._total_errors

    def metrics_snapshot(self) -> dict[str, Any]:
        return {
            "total_calls": self._total_calls,
            "total_tokens": self._total_tokens,
            "total_errors": self._total_errors,
            "error_rate": (
                round(self._total_errors / self._total_calls, 4)
                if self._total_calls > 0 else 0.0
            ),
        }

    def __repr__(self) -> str:
        return (
            f"ResumeAIClient("
            f"model={self._default_model!r}, "
            f"calls={self._total_calls}, "
            f"tokens={self._total_tokens})"
        )
