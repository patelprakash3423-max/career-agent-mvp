"""
config/constants.py
===================
Application-wide constants for the AI Career Agent MVP.

These values are intentionally **not** driven by environment variables —
they represent fixed, version-controlled business rules, size limits,
timeout budgets, queue names, and other invariants that should never
vary between environments unless accompanied by a code review.

Grouping convention
-------------------
  - API_*          API versioning and metadata
  - DB_*           Database / ORM tunables
  - CACHE_*        Redis key prefixes and TTLs
  - CELERY_*       Queue names and task timeouts
  - LLM_*          LLM model parameters and limits
  - JOB_*          Job scraping, matching, and application constants
  - RESUME_*       Resume processing limits
  - AUTH_*         Authentication / security limits
  - PAGINATION_*   Default and maximum page sizes
  - FILE_*         Upload size and MIME-type restrictions
  - HTTP_*         External HTTP client defaults
  - RATE_*         Rate limiting buckets
  - APPROVAL_*     Human-in-the-loop workflow constants
  - NOTIFICATION_* Notification channel constants
"""

from __future__ import annotations

# ── Service Identity ───────────────────────────────────────────────────────────

SERVICE_NAME: str = "career-agent-mvp"
SERVICE_VERSION: str = "0.1.0"

# ── API ───────────────────────────────────────────────────────────────────────

API_V1_PREFIX: str = "/api/v1"
API_TITLE: str = "AI Career Agent MVP"
API_DESCRIPTION: str = (
    "Autonomous AI-powered career agent — discovers, evaluates, tailors, "
    "and applies to jobs on your behalf with full human-in-the-loop control."
)
API_CONTACT: dict[str, str] = {
    "name": "AI Career Agent Team",
    "url": "https://careeragent.ai",
    "email": "support@careeragent.ai",
}
API_LICENSE: dict[str, str] = {
    "name": "MIT",
    "url": "https://opensource.org/licenses/MIT",
}
API_DOCS_URL: str = "/docs"
API_REDOC_URL: str = "/redoc"
API_OPENAPI_URL: str = "/openapi.json"

# ── Database ──────────────────────────────────────────────────────────────────

DB_STATEMENT_TIMEOUT_MS: int = 30_000       # 30 s max for any single query
DB_LOCK_TIMEOUT_MS: int = 5_000             # 5 s max waiting for a row lock
DB_IDLE_IN_TRANSACTION_TIMEOUT_MS: int = 60_000  # 60 s before aborting idle TX

# ── Cache / Redis Keys ────────────────────────────────────────────────────────

CACHE_KEY_PREFIX: str = "ca"                # "ca" = Career Agent
CACHE_KEY_USER: str = f"{CACHE_KEY_PREFIX}:user"
CACHE_KEY_JOB: str = f"{CACHE_KEY_PREFIX}:job"
CACHE_KEY_MATCH: str = f"{CACHE_KEY_PREFIX}:match"
CACHE_KEY_RESUME: str = f"{CACHE_KEY_PREFIX}:resume"
CACHE_KEY_EMBEDDING: str = f"{CACHE_KEY_PREFIX}:embedding"
CACHE_KEY_RATE_LIMIT: str = f"{CACHE_KEY_PREFIX}:rl"
CACHE_KEY_SESSION: str = f"{CACHE_KEY_PREFIX}:session"

CACHE_TTL_SHORT: int = 300         # 5 minutes  — volatile data
CACHE_TTL_MEDIUM: int = 3_600      # 1 hour     — semi-stable data
CACHE_TTL_LONG: int = 86_400       # 24 hours   — stable data (embeddings)
CACHE_TTL_WEEK: int = 604_800      # 7 days     — very stable data

# ── Celery Queues ─────────────────────────────────────────────────────────────

CELERY_QUEUE_DEFAULT: str = "default"
CELERY_QUEUE_JOB_SCRAPING: str = "job_scraping"
CELERY_QUEUE_APPLICATIONS: str = "applications"
CELERY_QUEUE_NOTIFICATIONS: str = "notifications"
CELERY_QUEUE_AI: str = "ai"

CELERY_TASK_MAX_RETRIES: int = 3
CELERY_TASK_RETRY_BACKOFF: int = 60          # seconds; doubles each retry
CELERY_TASK_SOFT_TIMEOUT: int = 300          # 5 min soft limit (SoftTimeLimitExceeded)
CELERY_TASK_HARD_TIMEOUT: int = 600          # 10 min hard kill

# ── LLM / AI ──────────────────────────────────────────────────────────────────

LLM_MAX_CONTEXT_TOKENS: int = 128_000       # max input token budget
LLM_MAX_OUTPUT_TOKENS: int = 8_192          # max generation tokens
LLM_EMBEDDING_DIMENSIONS: int = 384         # local sentence-transformers default
LLM_SIMILARITY_THRESHOLD: float = 0.72     # minimum cosine similarity for a match
LLM_REQUEST_TIMEOUT_SECONDS: int = 120     # per-request timeout for LLM calls
LLM_MAX_RETRIES: int = 3
LLM_RETRY_MIN_WAIT: int = 1               # seconds
LLM_RETRY_MAX_WAIT: int = 30              # seconds

# ── Job Matching ──────────────────────────────────────────────────────────────

JOB_MATCH_SCORE_MIN: float = 0.0
JOB_MATCH_SCORE_MAX: float = 1.0
JOB_MATCH_HIGH_THRESHOLD: float = 0.85    # auto-shortlist above this
JOB_MATCH_MEDIUM_THRESHOLD: float = 0.65  # recommend review above this
JOB_MATCH_LOW_THRESHOLD: float = 0.45    # discard below this

JOB_MAX_DESCRIPTION_LENGTH: int = 50_000  # chars — truncate before sending to LLM
JOB_MAX_RESULTS_PER_SCRAPE: int = 100
JOB_SCRAPE_CONCURRENCY: int = 3
JOB_SCRAPE_PAGE_TIMEOUT_MS: int = 30_000
JOB_SCRAPE_NAVIGATION_TIMEOUT_MS: int = 60_000

JOB_PROVIDERS: list[str] = [
    "linkedin",
    "indeed",
    "glassdoor",
    "greenhouse",
    "lever",
    "workday",
    "remoteok",
    "wellfound",
]

JOB_SENIORITY_LEVELS: list[str] = [
    "intern",
    "junior",
    "mid",
    "senior",
    "staff",
    "principal",
    "director",
    "vp",
    "c-level",
]

JOB_EMPLOYMENT_TYPES: list[str] = [
    "full-time",
    "part-time",
    "contract",
    "freelance",
    "internship",
]

JOB_WORK_MODES: list[str] = [
    "remote",
    "hybrid",
    "onsite",
]

# ── Resume ────────────────────────────────────────────────────────────────────

RESUME_MAX_FILE_SIZE_BYTES: int = 10 * 1024 * 1024   # 10 MB
RESUME_ALLOWED_MIME_TYPES: list[str] = [
    "application/pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/msword",
]
RESUME_ALLOWED_EXTENSIONS: list[str] = [".pdf", ".docx", ".doc"]
RESUME_MAX_VERSIONS: int = 20          # max tailored resume versions per user
RESUME_MAX_PAGES: int = 10            # reject resumes longer than this
RESUME_SECTION_NAMES: list[str] = [
    "summary",
    "experience",
    "education",
    "skills",
    "certifications",
    "projects",
    "publications",
    "awards",
    "languages",
    "volunteer",
]

# ── Authentication ─────────────────────────────────────────────────────────────

AUTH_PASSWORD_MIN_LENGTH: int = 12
AUTH_PASSWORD_MAX_LENGTH: int = 128
AUTH_MAX_LOGIN_ATTEMPTS: int = 5
AUTH_LOCKOUT_DURATION_SECONDS: int = 900   # 15 minutes
AUTH_TOKEN_LENGTH: int = 32
AUTH_VERIFICATION_TOKEN_EXPIRE_HOURS: int = 24
AUTH_PASSWORD_RESET_TOKEN_EXPIRE_HOURS: int = 2

# ── Pagination ────────────────────────────────────────────────────────────────

PAGINATION_DEFAULT_PAGE: int = 1
PAGINATION_DEFAULT_PAGE_SIZE: int = 20
PAGINATION_MAX_PAGE_SIZE: int = 100

# ── File Upload ───────────────────────────────────────────────────────────────

FILE_MAX_UPLOAD_SIZE_BYTES: int = 25 * 1024 * 1024   # 25 MB global cap
FILE_ALLOWED_IMAGE_TYPES: list[str] = [
    "image/jpeg",
    "image/png",
    "image/webp",
    "image/gif",
]

# ── HTTP Client (External Requests) ──────────────────────────────────────────

HTTP_CONNECT_TIMEOUT: float = 10.0     # seconds
HTTP_READ_TIMEOUT: float = 30.0
HTTP_WRITE_TIMEOUT: float = 30.0
HTTP_POOL_TIMEOUT: float = 5.0
HTTP_MAX_KEEPALIVE_CONNECTIONS: int = 20
HTTP_MAX_CONNECTIONS: int = 100
HTTP_DEFAULT_HEADERS: dict[str, str] = {
    "Accept": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
}

# ── Rate Limiting ─────────────────────────────────────────────────────────────

RATE_LIMIT_WINDOW_SECONDS: int = 60
RATE_LIMIT_KEY_PREFIX: str = "rl"

# Endpoint-specific overrides (requests per minute)
RATE_LIMIT_AUTH_RPM: int = 10
RATE_LIMIT_SCRAPE_RPM: int = 5
RATE_LIMIT_APPLY_RPM: int = 3
RATE_LIMIT_GENERAL_RPM: int = 60

# ── Approval Workflow ─────────────────────────────────────────────────────────

APPROVAL_EXPIRY_HOURS: int = 48           # how long an approval request stays open
APPROVAL_REMINDER_HOURS: int = 24         # send reminder after this many hours
APPROVAL_MAX_ITEMS_PER_BATCH: int = 10    # max items in a single approval batch

# ── Notifications ─────────────────────────────────────────────────────────────

NOTIFICATION_CHANNELS: list[str] = ["email", "slack", "webhook"]
NOTIFICATION_MAX_RETRIES: int = 3
NOTIFICATION_RETRY_DELAY_SECONDS: int = 30
NOTIFICATION_BATCH_SIZE: int = 50

# ── Application Status Machine ─────────────────────────────────────────────────

APPLICATION_STATUSES: list[str] = [
    "discovered",
    "matched",
    "shortlisted",
    "pending_approval",
    "approved",
    "applying",
    "applied",
    "interviewing",
    "offer_received",
    "accepted",
    "rejected",
    "withdrawn",
    "error",
]

APPLICATION_TERMINAL_STATUSES: set[str] = {
    "accepted",
    "rejected",
    "withdrawn",
}

# ── Health Check ──────────────────────────────────────────────────────────────

HEALTH_CHECK_TIMEOUT_SECONDS: int = 5
HEALTH_CHECK_REDIS_KEY: str = "health:ping"
