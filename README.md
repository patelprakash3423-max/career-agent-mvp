# AI Career Agent MVP

> An autonomous AI-powered career agent that discovers, evaluates, tailors applications for, and applies to jobs on your behalf — with full human-in-the-loop approval flows.

---

## Table of Contents

- [Overview](#overview)
- [Architecture](#architecture)
- [Tech Stack](#tech-stack)
- [Project Structure](#project-structure)
- [Quick Start](#quick-start)
- [Configuration](#configuration)
- [Running Locally](#running-locally)
- [Docker Deployment](#docker-deployment)
- [API Documentation](#api-documentation)
- [Environment Variables](#environment-variables)
- [Testing](#testing)
- [Contributing](#contributing)

---

## Overview

The AI Career Agent MVP automates the most tedious parts of job hunting:

| Feature | Description |
|---|---|
| **Job Discovery** | Scrapes LinkedIn, Indeed, Glassdoor, and ATS portals |
| **AI Matching** | Scores job-to-profile fit using semantic embeddings + LLM analysis |
| **Resume Tailoring** | Generates role-specific resume versions via Groq / Claude |
| **Cover Letters** | Writes personalised cover letters per application |
| **Auto-Apply** | Fills and submits applications autonomously (with user approval) |
| **Approval Flows** | Human-in-the-loop control before any irreversible action |
| **Notifications** | Real-time updates via email and Slack |
| **Analytics** | Tracks application status, success rates, and funnel metrics |

---

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                         Client Layer                        │
│              REST API  ·  WebSockets  ·  Webhooks           │
└─────────────────────┬───────────────────────────────────────┘
                      │
┌─────────────────────▼───────────────────────────────────────┐
│                    FastAPI Application                      │
│   Routers  ·  Middleware  ·  Auth  ·  Rate Limiting         │
└──────┬──────────────┬──────────────────┬────────────────────┘
       │              │                  │
┌──────▼──────┐ ┌─────▼──────┐ ┌────────▼────────┐
│   Services  │ │  AI Agents │ │  Task Queue     │
│  (Business  │ │  (LLM +    │ │  (Celery +      │
│   Logic)    │ │  Scraping) │ │   Redis)        │
└──────┬──────┘ └─────┬──────┘ └────────┬────────┘
       │              │                  │
┌──────▼──────────────▼──────────────────▼────────┐
│                  Data Layer                      │
│      PostgreSQL  ·  Redis Cache  ·  S3/Local     │
└──────────────────────────────────────────────────┘
```

---

## Tech Stack

| Layer | Technology |
|---|---|
| **Language** | Python 3.12 |
| **Web Framework** | FastAPI 0.115 |
| **ASGI Server** | Uvicorn + uvloop |
| **ORM** | SQLAlchemy 2.0 (async) |
| **Migrations** | Alembic |
| **Validation** | Pydantic v2 |
| **Database** | PostgreSQL 16 |
| **Cache / Broker** | Redis 7.4 |
| **Task Queue** | Celery 5.4 |
| **LLM Providers** | Groq Llama 3.3 70B · Anthropic Claude 3.5 · Gemini 1.5 Pro |
| **Embeddings** | Local sentence-transformers |
| **Web Scraping** | Playwright + BeautifulSoup4 |
| **Logging** | Structlog (JSON / console) |
| **Auth** | JWT (python-jose) + bcrypt |
| **Monitoring** | Prometheus + OpenTelemetry + Sentry |
| **Containerisation** | Docker + Docker Compose |

---

## Project Structure

```
career-agent-mvp/
├── app/
│   ├── agents/             # LLM agent orchestration (job analysis, resume tailoring)
│   ├── application/        # Job application models, services, state machine
│   ├── approval/           # Human-in-the-loop approval flows
│   ├── config/             # Application configuration (settings, logging, constants)
│   ├── database/           # SQLAlchemy models, session management, migrations
│   ├── matching/           # Job-to-profile matching engine (embeddings + scoring)
│   ├── prompts/            # LLM prompt templates
│   ├── providers/          # Job provider integrations (LinkedIn, Indeed, etc.)
│   ├── resume/             # Resume parsing, tailoring, and storage
│   ├── routers/            # FastAPI route handlers
│   ├── services/           # Business logic services
│   ├── utils/              # Shared utilities (logger, exceptions, helpers)
│   └── __init__.py
├── config/                 # Top-level configuration modules
│   ├── settings.py         # Pydantic settings (env var binding)
│   ├── logging.py          # Structlog configuration
│   ├── constants.py        # Application-wide constants
│   └── environment.py      # Environment detection helpers
├── tests/                  # Test suite (pytest)
├── logs/                   # Application log files
├── storage/                # Local file storage
├── main.py                 # FastAPI application entry point
├── requirements.txt
├── pyproject.toml
├── Dockerfile
├── docker-compose.yml
├── .env.example
└── README.md
```

---

## Quick Start

### Prerequisites

- Python 3.12+
- Docker & Docker Compose
- Git

### 1. Clone the repository

```bash
git clone https://github.com/your-org/career-agent-mvp.git
cd career-agent-mvp
```

### 2. Set up environment

```bash
cp .env.example .env
# Edit .env with your API keys and credentials
```

### 3. Start with Docker Compose (recommended)

```bash
# Start core services (API, PostgreSQL, Redis)
docker compose up -d postgres redis api

# View logs
docker compose logs -f api
```

### 4. Or run locally

```bash
# Create virtual environment
python3.12 -m venv .venv
source .venv/bin/activate

# Install dependencies
pip install -r requirements.txt
playwright install chromium

# Start PostgreSQL and Redis (Docker)
docker compose up -d postgres redis

# Run database migrations
alembic upgrade head

# Start the API server
uvicorn main:app --reload --port 8000
```

---

## Configuration

All configuration is driven by environment variables, loaded via Pydantic Settings from `.env`.

See [.env.example](.env.example) for the full list of available variables.

### Minimum Required Variables

```bash
# Must be set before running
SECRET_KEY=<min-32-char-random-string>
DATABASE_URL=postgresql+asyncpg://user:pass@localhost:5432/career_agent
REDIS_URL=redis://:password@localhost:6379/0
GROQ_API_KEY=gsk-...
```

---

## Running Locally

```bash
# Development server with auto-reload
uvicorn main:app --reload --log-level debug

# With Gunicorn (production-like)
gunicorn main:app -k uvicorn.workers.UvicornWorker -w 4 --bind 0.0.0.0:8000

# Run Celery worker
celery -A app.tasks.celery_app worker --loglevel=info

# Run Celery beat (scheduler)
celery -A app.tasks.celery_app beat --loglevel=info
```

---

## Docker Deployment

```bash
# Build the image
docker build -t career-agent-mvp:latest .

# Start all services
docker compose up -d

# Start with dev tools (Adminer + Redis Commander)
docker compose --profile dev-tools up -d

# Start with monitoring (Flower)
docker compose --profile monitoring up -d

# Scale the API
docker compose up -d --scale api=3

# View status
docker compose ps

# Stop everything
docker compose down

# Destroy all data
docker compose down -v
```

---

## API Documentation

Once the server is running, documentation is available at:

| URL | Description |
|---|---|
| `http://localhost:8000/docs` | Swagger UI (interactive) |
| `http://localhost:8000/redoc` | ReDoc (read-only) |
| `http://localhost:8000/openapi.json` | Raw OpenAPI spec |
| `http://localhost:8000/health` | Health check endpoint |
| `http://localhost:8000/metrics` | Prometheus metrics |

---

## Testing

```bash
# Run all tests
pytest

# Run with coverage
pytest --cov=app --cov-report=html

# Run specific test categories
pytest -m unit
pytest -m integration
pytest -m "not slow"

# Run a specific test file
pytest tests/test_matching.py -v
```

---

## Contributing

1. Fork the repository
2. Create a feature branch: `git checkout -b feat/your-feature`
3. Make your changes following the code style (ruff + mypy)
4. Write tests for your changes
5. Run the test suite: `pytest`
6. Commit: `git commit -m "feat: your feature description"`
7. Push and open a Pull Request

### Code Style

```bash
# Lint and auto-fix
ruff check . --fix

# Type checking
mypy .

# Format
ruff format .
```

---

## License

MIT License — see [LICENSE](LICENSE) for details.
