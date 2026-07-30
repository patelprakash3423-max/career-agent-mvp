"""
utils/helpers.py
================
General-purpose helper functions for the AI Career Agent MVP.

All helpers are stateless pure functions or lightweight async utilities.
They are grouped into logical sections:

  - String utilities
  - Date / time utilities
  - ID generation
  - Pagination
  - File / MIME utilities
  - Data transformation
  - Async utilities
  - HTTP / URL utilities
  - Security / hashing utilities
  - Retry logic
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable, Generator
from datetime import UTC, datetime, timedelta
from functools import wraps
import hashlib
import hmac
import math
import mimetypes
from pathlib import Path
import re
from typing import Any, TypeVar
import unicodedata
from urllib.parse import urljoin, urlparse
import uuid

import shortuuid

from utils.logger import get_logger

_logger = get_logger(__name__)

T = TypeVar("T")


# ── String Utilities ──────────────────────────────────────────────────────────

def slugify(text: str, *, separator: str = "-", max_length: int = 100) -> str:
    """
    Convert ``text`` to a URL-safe slug.

    Steps:
      1. Normalise unicode to NFKD form.
      2. Strip non-ASCII bytes.
      3. Lowercase.
      4. Replace whitespace and non-alphanumeric chars with ``separator``.
      5. Collapse consecutive separators.
      6. Strip leading/trailing separators.
      7. Truncate to ``max_length``.

    Parameters
    ----------
    text:
        Input string to slugify.
    separator:
        Character to use between words. Defaults to ``"-"``.
    max_length:
        Maximum length of the resulting slug.

    Returns
    -------
    str
        URL-safe slug string.
    """
    _logger.debug("slugify_called", input_length=len(text))
    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    text = text.lower()
    text = re.sub(r"[^\w\s-]", "", text)
    text = re.sub(r"[\s_-]+", separator, text)
    text = text.strip(separator)
    slug = text[:max_length].rstrip(separator)
    _logger.debug("slugify_result", slug=slug)
    return slug


def truncate(text: str, max_length: int, *, suffix: str = "…") -> str:
    """
    Truncate ``text`` to at most ``max_length`` characters.

    If truncation occurs, appends ``suffix`` to the result.

    Parameters
    ----------
    text:
        The string to truncate.
    max_length:
        Maximum number of characters in the output (including the suffix).
    suffix:
        String to append when truncation occurs. Defaults to ``"…"``.

    Returns
    -------
    str
        Truncated string.
    """
    if len(text) <= max_length:
        return text
    effective_max = max_length - len(suffix)
    truncated = text[:effective_max].rstrip() + suffix
    _logger.debug("text_truncated", original_length=len(text), truncated_length=len(truncated))
    return truncated


def strip_html(html: str) -> str:
    """
    Remove all HTML tags from a string using a regex approach.

    For production use with untrusted HTML, prefer a library like
    ``bleach``; this function is suitable for known-clean HTML.

    Parameters
    ----------
    html:
        HTML string to strip.

    Returns
    -------
    str
        Plain-text content with tags removed and excess whitespace collapsed.
    """
    no_tags = re.sub(r"<[^>]+>", " ", html)
    return re.sub(r"\s+", " ", no_tags).strip()


def normalize_whitespace(text: str) -> str:
    """
    Collapse all runs of whitespace (including newlines) into a single space.

    Parameters
    ----------
    text:
        Input text.

    Returns
    -------
    str
        Text with normalised whitespace.
    """
    return re.sub(r"\s+", " ", text).strip()


def camel_to_snake(name: str) -> str:
    """
    Convert ``camelCase`` or ``PascalCase`` to ``snake_case``.

    Parameters
    ----------
    name:
        CamelCase identifier.

    Returns
    -------
    str
        snake_case equivalent.
    """
    s1 = re.sub(r"(.)([A-Z][a-z]+)", r"\1_\2", name)
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", s1).lower()


def snake_to_camel(name: str) -> str:
    """
    Convert ``snake_case`` to ``camelCase``.

    Parameters
    ----------
    name:
        snake_case identifier.

    Returns
    -------
    str
        camelCase equivalent.
    """
    components = name.split("_")
    return components[0] + "".join(x.capitalize() for x in components[1:])


def mask_secret(value: str, *, visible_chars: int = 4) -> str:
    """
    Mask a secret string, revealing only the last ``visible_chars`` characters.

    Parameters
    ----------
    value:
        The secret to mask (e.g. an API key).
    visible_chars:
        Number of trailing characters to keep visible. Defaults to 4.

    Returns
    -------
    str
        Masked string like ``"****-****-****-abcd"``.
    """
    if len(value) <= visible_chars:
        return "*" * len(value)
    return "*" * (len(value) - visible_chars) + value[-visible_chars:]


# ── Date / Time Utilities ─────────────────────────────────────────────────────

def utc_now() -> datetime:
    """
    Return the current UTC datetime as a timezone-aware object.

    Returns
    -------
    datetime
        Current UTC time with tzinfo set to ``UTC``.
    """
    return datetime.now(tz=UTC)


def utc_from_timestamp(ts: float) -> datetime:
    """
    Convert a UNIX timestamp (seconds since epoch) to a UTC datetime.

    Parameters
    ----------
    ts:
        UNIX timestamp.

    Returns
    -------
    datetime
        Timezone-aware UTC datetime.
    """
    return datetime.fromtimestamp(ts, tz=UTC)


def format_duration(seconds: float) -> str:
    """
    Format a duration in seconds into a human-readable string.

    Parameters
    ----------
    seconds:
        Duration in seconds.

    Returns
    -------
    str
        E.g. ``"2h 35m 10s"`` or ``"45s"``.
    """
    seconds = int(seconds)
    parts: list[str] = []
    if seconds >= 3600:
        parts.append(f"{seconds // 3600}h")
        seconds %= 3600
    if seconds >= 60:
        parts.append(f"{seconds // 60}m")
        seconds %= 60
    parts.append(f"{seconds}s")
    return " ".join(parts)


def humanize_timedelta(delta: timedelta) -> str:
    """
    Return a short human-readable description of a time delta.

    Parameters
    ----------
    delta:
        A ``timedelta`` object.

    Returns
    -------
    str
        E.g. ``"3 days ago"`` or ``"in 2 hours"``.
    """
    total_seconds = int(delta.total_seconds())
    abs_seconds = abs(total_seconds)

    if abs_seconds < 60:
        unit, count = "second", abs_seconds
    elif abs_seconds < 3600:
        unit, count = "minute", abs_seconds // 60
    elif abs_seconds < 86400:
        unit, count = "hour", abs_seconds // 3600
    elif abs_seconds < 2_592_000:
        unit, count = "day", abs_seconds // 86400
    elif abs_seconds < 31_536_000:
        unit, count = "month", abs_seconds // 2_592_000
    else:
        unit, count = "year", abs_seconds // 31_536_000

    plural = "s" if count != 1 else ""
    return f"{count} {unit}{plural} ago" if total_seconds < 0 else f"in {count} {unit}{plural}"


# ── ID Generation ─────────────────────────────────────────────────────────────

def generate_uuid() -> str:
    """
    Generate a new random UUID v4 as a lowercase hyphenated string.

    Returns
    -------
    str
        UUID string, e.g. ``"550e8400-e29b-41d4-a716-446655440000"``.
    """
    return str(uuid.uuid4())


def generate_short_id(prefix: str = "") -> str:
    """
    Generate a URL-friendly short unique identifier.

    Uses ``shortuuid`` which produces 22-character base57 strings.

    Parameters
    ----------
    prefix:
        Optional prefix to prepend (e.g. ``"job_"``).

    Returns
    -------
    str
        Short unique ID, e.g. ``"job_YK2hF7qJtE3LgMnPwBxR4d"``.
    """
    uid = shortuuid.uuid()
    return f"{prefix}{uid}" if prefix else uid


def generate_token(length: int = 32) -> str:
    """
    Generate a cryptographically-secure URL-safe random token.

    Parameters
    ----------
    length:
        Number of random bytes to generate (output will be longer due to
        base64 encoding).

    Returns
    -------
    str
        URL-safe base64-encoded token string.
    """
    import secrets as _secrets
    return _secrets.token_urlsafe(length)


# ── Pagination ────────────────────────────────────────────────────────────────

def calculate_pagination(
    *,
    page: int,
    page_size: int,
    total_items: int,
) -> dict[str, int]:
    """
    Calculate pagination metadata for a list response.

    Parameters
    ----------
    page:
        Current page number (1-indexed).
    page_size:
        Number of items per page.
    total_items:
        Total number of items in the full result set.

    Returns
    -------
    dict[str, int]
        A mapping with keys: ``page``, ``page_size``, ``total_items``,
        ``total_pages``, ``offset``, ``has_next``, ``has_previous``.
    """
    _logger.debug(
        "pagination_calculated",
        page=page,
        page_size=page_size,
        total_items=total_items,
    )
    total_pages = max(1, math.ceil(total_items / page_size)) if total_items > 0 else 1
    offset = (page - 1) * page_size
    return {
        "page": page,
        "page_size": page_size,
        "total_items": total_items,
        "total_pages": total_pages,
        "offset": offset,
        "has_next": int(page < total_pages),
        "has_previous": int(page > 1),
    }


def paginate_list(items: list[T], *, page: int, page_size: int) -> list[T]:
    """
    Slice a list to return only the items for the requested page.

    Parameters
    ----------
    items:
        The full list to paginate.
    page:
        Current page number (1-indexed).
    page_size:
        Number of items per page.

    Returns
    -------
    list[T]
        Sliced list for the requested page.
    """
    offset = (page - 1) * page_size
    return items[offset : offset + page_size]


# ── File / MIME Utilities ─────────────────────────────────────────────────────

def get_mime_type(filename: str) -> str:
    """
    Infer the MIME type for a given filename.

    Falls back to ``"application/octet-stream"`` for unknown extensions.

    Parameters
    ----------
    filename:
        File name or path string.

    Returns
    -------
    str
        MIME type string.
    """
    mime, _ = mimetypes.guess_type(filename)
    return mime or "application/octet-stream"


def get_file_extension(filename: str) -> str:
    """
    Extract the lowercase file extension from a filename.

    Parameters
    ----------
    filename:
        File name or path string.

    Returns
    -------
    str
        Lowercase extension including the dot, e.g. ``".pdf"``.
        Returns an empty string if no extension is found.
    """
    return Path(filename).suffix.lower()


def sanitize_filename(filename: str) -> str:
    """
    Sanitise a filename to remove dangerous characters.

    Strips directory separators, null bytes, and limits the name to
    255 characters.

    Parameters
    ----------
    filename:
        Raw filename from user input or an uploaded file.

    Returns
    -------
    str
        Safe filename string.
    """
    # Strip path components
    name = Path(filename).name
    # Remove null bytes and control characters
    name = re.sub(r"[\x00-\x1f\x7f]", "", name)
    # Replace problematic characters
    name = re.sub(r'[<>:"/\\|?*]', "_", name)
    # Collapse multiple underscores / spaces
    name = re.sub(r"[_\s]+", "_", name)
    name = name.strip("._")
    # Enforce max length
    if len(name) > 255:
        stem = Path(name).stem[:240]
        ext = Path(name).suffix
        name = stem + ext
    return name or "unnamed"


def human_file_size(size_bytes: int) -> str:
    """
    Format a file size in bytes as a human-readable string.

    Parameters
    ----------
    size_bytes:
        File size in bytes.

    Returns
    -------
    str
        E.g. ``"4.2 MB"`` or ``"512 KB"``.
    """
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size_bytes < 1024:
            return f"{size_bytes:.1f} {unit}"
        size_bytes = int(size_bytes / 1024)
    return f"{size_bytes:.1f} PB"


# ── Data Transformation ───────────────────────────────────────────────────────

def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """
    Recursively merge ``override`` into ``base``.

    Nested dicts are merged rather than replaced. Lists and other values
    in ``override`` replace those in ``base``.

    Parameters
    ----------
    base:
        Base dictionary.
    override:
        Dictionary with values to merge into ``base``.

    Returns
    -------
    dict[str, Any]
        New merged dictionary (``base`` is not mutated).
    """
    result = dict(base)
    for key, value in override.items():
        if key in result and isinstance(result[key], dict) and isinstance(value, dict):
            result[key] = deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def flatten_dict(
    d: dict[str, Any],
    *,
    parent_key: str = "",
    separator: str = ".",
) -> dict[str, Any]:
    """
    Flatten a nested dictionary into a single-level dict.

    Parameters
    ----------
    d:
        Nested dictionary to flatten.
    parent_key:
        Key prefix for nested keys. Used internally during recursion.
    separator:
        String to join nested key segments. Defaults to ``"."``.

    Returns
    -------
    dict[str, Any]
        Flattened dictionary.

    Example
    -------
        flatten_dict({"a": {"b": 1, "c": {"d": 2}}})
        # → {"a.b": 1, "a.c.d": 2}
    """
    items: list[tuple[str, Any]] = []
    for k, v in d.items():
        new_key = f"{parent_key}{separator}{k}" if parent_key else k
        if isinstance(v, dict):
            items.extend(flatten_dict(v, parent_key=new_key, separator=separator).items())
        else:
            items.append((new_key, v))
    return dict(items)


def chunk_list(lst: list[T], chunk_size: int) -> Generator[list[T], None, None]:
    """
    Yield successive fixed-size chunks from a list.

    Parameters
    ----------
    lst:
        The list to chunk.
    chunk_size:
        Maximum size of each chunk.

    Yields
    ------
    list[T]
        Successive chunks of the list.
    """
    _logger.debug("chunk_list_called", total_items=len(lst), chunk_size=chunk_size)
    for i in range(0, len(lst), chunk_size):
        yield lst[i : i + chunk_size]


# ── URL / HTTP Utilities ──────────────────────────────────────────────────────

def build_url(base: str, *path_parts: str, **query_params: str | int | float) -> str:
    """
    Construct a URL from a base, path segments, and query parameters.

    Parameters
    ----------
    base:
        Base URL string.
    *path_parts:
        Additional path segments to append (joined with ``/``).
    **query_params:
        Query string key-value pairs.

    Returns
    -------
    str
        Fully constructed URL string.
    """
    from urllib.parse import urlencode

    url = base
    for part in path_parts:
        url = urljoin(url.rstrip("/") + "/", part.lstrip("/"))

    if query_params:
        qs = urlencode({k: str(v) for k, v in query_params.items()})
        url = f"{url}?{qs}"

    _logger.debug("url_built", url=url)
    return url


def extract_domain(url: str) -> str:
    """
    Extract the domain (netloc) from a URL string.

    Parameters
    ----------
    url:
        Full URL string.

    Returns
    -------
    str
        Domain part of the URL (e.g. ``"www.linkedin.com"``).
    """
    parsed = urlparse(url)
    return parsed.netloc


def is_valid_url(url: str) -> bool:
    """
    Validate whether a string is a well-formed HTTP/HTTPS URL.

    Parameters
    ----------
    url:
        String to validate.

    Returns
    -------
    bool
        ``True`` when the URL has a valid scheme and netloc.
    """
    try:
        parsed = urlparse(url)
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    except Exception:
        return False


# ── Security / Hashing ────────────────────────────────────────────────────────

def sha256_hex(data: str | bytes) -> str:
    """
    Compute the SHA-256 hex digest of ``data``.

    Parameters
    ----------
    data:
        Input bytes or string (encoded as UTF-8).

    Returns
    -------
    str
        Lowercase hex-encoded SHA-256 digest.
    """
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def hmac_sha256(key: str | bytes, message: str | bytes) -> str:
    """
    Compute an HMAC-SHA256 digest.

    Parameters
    ----------
    key:
        Secret key (str or bytes).
    message:
        Message to authenticate.

    Returns
    -------
    str
        Lowercase hex-encoded HMAC digest.
    """
    if isinstance(key, str):
        key = key.encode("utf-8")
    if isinstance(message, str):
        message = message.encode("utf-8")
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def constant_time_compare(val1: str, val2: str) -> bool:
    """
    Compare two strings in constant time to prevent timing attacks.

    Parameters
    ----------
    val1, val2:
        Strings to compare.

    Returns
    -------
    bool
        ``True`` when the strings are equal.
    """
    return hmac.compare_digest(
        val1.encode("utf-8"),
        val2.encode("utf-8"),
    )


# ── Async Utilities ───────────────────────────────────────────────────────────

async def run_in_threadpool(
    func: Callable[..., T],
    *args: Any,  # noqa: ANN401
    **kwargs: Any,  # noqa: ANN401
) -> T:
    """
    Execute a synchronous callable in the default thread-pool executor.

    Use this to offload CPU-bound or blocking I/O work from the async
    event loop without blocking other coroutines.

    Parameters
    ----------
    func:
        Synchronous callable to run.
    *args:
        Positional arguments for ``func``.
    **kwargs:
        Keyword arguments for ``func``.

    Returns
    -------
    T
        Return value of ``func``.
    """
    _logger.debug("run_in_threadpool_called", func=getattr(func, "__name__", repr(func)))
    loop = asyncio.get_event_loop()
    if kwargs:
        from functools import partial
        func = partial(func, **kwargs)
    return await loop.run_in_executor(None, func, *args)


async def gather_with_limit(
    *coros: Any,  # noqa: ANN401
    limit: int = 10,
) -> list[Any]:
    """
    Run coroutines concurrently with a maximum concurrency limit.

    Parameters
    ----------
    *coros:
        Coroutines to run.
    limit:
        Maximum number of coroutines to run simultaneously.

    Returns
    -------
    list[Any]
        Results in the same order as the input coroutines.
    """
    semaphore = asyncio.Semaphore(limit)

    async def _limited(coro: Any) -> Any:  # noqa: ANN401
        async with semaphore:
            return await coro

    _logger.debug("gather_with_limit_called", total=len(coros), limit=limit)
    return list(await asyncio.gather(*(_limited(c) for c in coros)))


async def retry_async(
    func: Callable[..., Any],
    *args: Any,  # noqa: ANN401
    max_retries: int = 3,
    delay_seconds: float = 1.0,
    backoff_factor: float = 2.0,
    exceptions: tuple[type[Exception], ...] = (Exception,),
    **kwargs: Any,  # noqa: ANN401
) -> Any:  # noqa: ANN401
    """
    Retry an async callable with exponential back-off.

    Parameters
    ----------
    func:
        Async callable to retry.
    *args:
        Positional arguments for ``func``.
    max_retries:
        Maximum number of retry attempts (not counting the first attempt).
    delay_seconds:
        Initial delay between retries.
    backoff_factor:
        Multiplier applied to the delay after each failure.
    exceptions:
        Tuple of exception types to catch and retry. Others propagate.
    **kwargs:
        Keyword arguments for ``func``.

    Returns
    -------
    Any
        Return value of ``func`` on success.

    Raises
    ------
    Exception
        The last exception raised after all retries are exhausted.
    """
    func_name = getattr(func, "__name__", repr(func))
    last_exc: Exception | None = None

    for attempt in range(max_retries + 1):
        try:
            return await func(*args, **kwargs)
        except exceptions as exc:
            last_exc = exc
            if attempt == max_retries:
                _logger.error(
                    "retry_exhausted",
                    func=func_name,
                    attempts=attempt + 1,
                    error=str(exc),
                )
                raise
            wait = delay_seconds * (backoff_factor**attempt)
            _logger.warning(
                "retry_attempt",
                func=func_name,
                attempt=attempt + 1,
                max_retries=max_retries,
                wait_seconds=wait,
                error=str(exc),
            )
            await asyncio.sleep(wait)

    raise last_exc  # type: ignore[misc]  # unreachable but satisfies mypy


async def async_chunks(
    items: list[T],
    chunk_size: int,
) -> AsyncGenerator[list[T], None]:
    """
    Yield successive chunks from a list as an async generator.

    Allows ``async for`` iteration over chunked data, yielding control
    back to the event loop between chunks.

    Parameters
    ----------
    items:
        The list to chunk.
    chunk_size:
        Maximum size of each chunk.

    Yields
    ------
    list[T]
        Successive chunks.
    """
    for i in range(0, len(items), chunk_size):
        yield items[i : i + chunk_size]
        await asyncio.sleep(0)  # yield control


# ── Decorator Utilities ────────────────────────────────────────────────────────

def log_execution_time(func: Callable[..., Any]) -> Callable[..., Any]:
    """
    Decorator that logs the execution time of a function.

    Works for both synchronous and asynchronous functions.

    Parameters
    ----------
    func:
        The function to wrap.

    Returns
    -------
    Callable
        Wrapped function.
    """
    import time

    func_name = f"{func.__module__}.{func.__qualname__}"

    if asyncio.iscoroutinefunction(func):
        @wraps(func)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            start = time.perf_counter()
            try:
                result = await func(*args, **kwargs)
                elapsed = time.perf_counter() - start
                _logger.debug("function_executed", func=func_name, elapsed_ms=round(elapsed * 1000, 2))
                return result
            except Exception as exc:
                elapsed = time.perf_counter() - start
                _logger.error("function_failed", func=func_name, elapsed_ms=round(elapsed * 1000, 2), error=str(exc))
                raise
        return async_wrapper
    else:
        @wraps(func)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
            import time as _time
            start = _time.perf_counter()
            try:
                result = func(*args, **kwargs)
                elapsed = _time.perf_counter() - start
                _logger.debug("function_executed", func=func_name, elapsed_ms=round(elapsed * 1000, 2))
                return result
            except Exception as exc:
                elapsed = _time.perf_counter() - start
                _logger.error("function_failed", func=func_name, elapsed_ms=round(elapsed * 1000, 2), error=str(exc))
                raise
        return sync_wrapper
