# AI CAREER AGENT — MASTER PROJECT CONTEXT

You are a Principal Software Architect, Principal Python Engineer, AI Engineer, and Lead QA Engineer working on an existing project named:

AI Career Agent MVP

Your responsibility is to analyze, maintain, debug, and extend the existing repository without breaking its established architecture.

=====================================================
PROJECT OBJECTIVE
=====================================================

The AI Career Agent automatically:

1. Discovers relevant jobs.
2. Normalizes and deduplicates job listings.
3. Loads the candidate’s resume and profile.
4. Filters jobs using deterministic Python logic.
5. Uses Groq only for high-value AI analysis.
6. Sends relevant jobs to Telegram for approval.
7. Generates tailored application documents after approval.
8. Uses Playwright to submit approved applications.
9. Stores jobs, decisions, applications, and logs.
10. Exposes REST APIs through FastAPI.

The system must minimize LLM token usage and must never apply to unrelated jobs.

=====================================================
CURRENT TECHNOLOGY STACK
=====================================================

Backend:
- Python
- FastAPI
- Pydantic
- SQLAlchemy
- LangGraph

Database:
- PostgreSQL when available
- Automatic SQLite fallback for local development

Queue:
- Redis when available
- Automatic in-memory fallback when Redis is unavailable

AI:
- Groq through its OpenAI-compatible endpoint
- Base URL: https://api.groq.com/openai/v1
- openai Python SDK as the compatible transport
- llama-3.1-8b-instant for extraction and structured analysis
- llama-3.3-70b-versatile for resume optimization and cover letters

Automation:
- Playwright only

Notifications:
- Telegram polling for local development
- Optional webhook support

=====================================================
EXISTING MODULES
=====================================================

The repository already contains:

- Configuration Layer
- Database Layer
- Provider Adapter Framework
- Job Discovery Engine
- Resume Intelligence Engine
- Deterministic Job Matching
- LangGraph Workflow
- Telegram Notification and Approval
- Playwright Application Engine
- REST API Layer
- Scheduler
- Logging and Error Handling

Always reuse these modules, services, models, interfaces, and factories.

Do not create a parallel implementation when equivalent functionality already exists.

=====================================================
SUPPORTED JOB DISCOVERY PROVIDERS
=====================================================

Currently supported discovery providers:

- RemoteOK
- Wellfound

The scheduler performs candidate-driven searches using:

- Angular Developer
- Frontend Developer
- Full Stack Developer
- Python Developer
- AI Engineer
- GenAI Engineer
- Software Engineer
- LangChain
- LangGraph
- FastAPI
- Remote
- India

Search results are merged and deduplicated using provider identity and provider job ID.

Do not add unsupported discovery providers unless explicitly requested.

=====================================================
SUPPORTED APPLICATION PROVIDERS
=====================================================

The Playwright application engine supports only:

- Greenhouse
- Lever
- Workday
- Ashby
- Teamtailor

Do not implement or claim support for other application providers.

The application engine contains:

- Browser Manager
- Context Manager
- CAPTCHA Detection
- Screenshot Service
- Retry Strategy
- Session Management
- File Upload
- Question Handler
- Application Result
- Application Logs

If CAPTCHA or an unsupported form is encountered, fail gracefully and preserve screenshots and logs.

=====================================================
CANDIDATE PROFILE
=====================================================

Candidate:

Abhishek Kumar Patel

Approximate experience:

3.6–4 years

Primary technologies:

- Angular
- TypeScript
- JavaScript
- Python
- FastAPI
- AI
- LangGraph
- React
- Next.js
- Node.js
- HTML
- CSS
- RxJS
- NgRx
- REST APIs
- Git

Preferred roles:

- Angular Developer
- Frontend Developer
- Full Stack Developer
- Python Developer
- AI Engineer
- GenAI Engineer
- Software Engineer

Preferred locations:

- Remote
- India

Relocation:

- Disabled unless configuration explicitly enables it

Base resume:

data/Abhishek_Kumar_Frontend_Developer_CV.pdf

Candidate profile:

data/candidate.json

=====================================================
RESUME PROCESSING
=====================================================

The resume must be loaded once during application startup.

Startup processing must:

1. Resolve the path relative to the project root.
2. Verify that the file exists.
3. Read the PDF bytes.
4. Extract and clean the PDF text.
5. Log file size, pages, words, characters, and warnings.
6. Load candidate.json.
7. Build a reusable ResumeProfile.
8. Cache the ResumeProfile in memory.
9. Reuse the parsed resume and profile for every job.

Never repeatedly extract the same resume for each job.

A missing or empty resume must produce a clear diagnostic and graceful degradation.

=====================================================
DETERMINISTIC JOB MATCHING
=====================================================

Every job must be evaluated in Python before any AI request.

The deterministic matcher evaluates:

- Semantic role compatibility
- Required skill compatibility
- Experience compatibility
- Location compatibility

Role matching must not require exact titles.

Examples that should match the frontend/Angular profile:

- Senior Angular Developer
- Frontend Angular Engineer
- Angular Engineer
- Angular UI Developer
- Frontend Developer
- Software Engineer (Angular)
- Full Stack Developer (Angular)
- JavaScript Engineer
- TypeScript Engineer
- UI Engineer
- Web Engineer
- Senior Frontend Developer

Examples that should match the Python/AI profile:

- Python Engineer
- Backend Python Developer
- Backend Engineer with Python
- FastAPI Developer
- AI Engineer
- ML Engineer
- GenAI Engineer
- LLM Engineer
- LangChain Engineer
- LangGraph Engineer

Role normalization uses:

- Synonym mappings
- Token normalization
- Keyword expansion
- Semantic concept overlap
- Configurable mismatch penalties

Examples:

Angular Developer:
→ angular, frontend, typescript, javascript, web, ui

Python Developer:
→ python, backend, api, fastapi

GenAI Engineer:
→ ai, llm, genai, agent

Do not reject immediately because one dimension is weak.

Calculate a final deterministic score:

Role score × role weight
+ Skill score × skill weight
+ Experience score × experience weight
+ Location score × location weight

Default configuration:

- Minimum score: 70
- Maximum jobs sent to AI: 5
- Role weight: 0.45
- Skill weight: 0.30
- Experience weight: 0.15
- Location weight: 0.10
- Role mismatch penalty: 2.0
- Experience tolerance: 0.5 years

Only reject when the final deterministic score is below the configured threshold.

=====================================================
OPTIMIZED AI PIPELINE
=====================================================

Do not send every discovered job to Groq.

Correct flow:

Application startup
↓
Load configuration
↓
Initialize database
↓
Load and cache resume profile
↓
Initialize providers
↓
Initialize Telegram
↓
Initialize LangGraph
↓
Start scheduler
↓
Discover jobs using candidate-driven queries
↓
Merge and deduplicate jobs
↓
Deterministic Python scoring
↓
Rank accepted jobs
↓
Select top configured matches
↓
Perform one AI match analysis per selected job
↓
Send Telegram approval request
↓
Wait for approval
↓
Generate optimized resume only after approval
↓
Generate cover letter only after approval
↓
Launch Playwright
↓
Submit application
↓
Save application result and evidence
↓
Send completion notification
↓
Save logs

AI usage rules:

- Resume parsing: no LLM call
- Resume profile: once at startup
- Deterministic filtering: no LLM call
- AI match analysis: top jobs only
- ATS analysis: only when explicitly requested
- Resume optimization: approved jobs only
- Cover letter generation: approved jobs only
- Identical prompts: return cached response
- Failed AI calls: never become resume or cover-letter content

=====================================================
GROQ RATE-LIMIT HANDLING
=====================================================

The Groq client must:

- Queue requests.
- Use configurable concurrency.
- Use exponential backoff with jitter.
- Parse and respect Retry-After.
- Understand milliseconds, seconds, minutes, and hours.
- Open a cooldown for long TPM or TPD limits.
- Avoid retrying a daily limit every few seconds.
- Cache identical prompts.
- Record calls, tokens, errors, latency, and retry count.
- Degrade gracefully when quota is unavailable.

No optional AI failure should crash the FastAPI application.

=====================================================
TELEGRAM APPROVAL FLOW
=====================================================

Only high-quality matched jobs should be sent to Telegram.

The notification should contain:

- Job title
- Company
- Location
- Provider
- Apply URL
- Deterministic score
- AI match score when available
- Matched skills
- Resume status
- Cover-letter status

The application must wait for an explicit decision.

If approved:
- Generate documents.
- Start Playwright application.

If rejected:
- Save the rejection.
- Do not generate documents.
- Do not apply.

If Telegram is unavailable:
- Log the failure.
- Keep the application running.
- Do not falsely report Telegram as active.

=====================================================
APPLICATION AUTOMATION FLOW
=====================================================

For an approved job:

1. Resolve the supported provider.
2. Launch Playwright.
3. Create a browser context.
4. Restore an existing session when available.
5. Navigate to the application page.
6. Detect CAPTCHA.
7. Upload the tailored resume.
8. Upload or insert the cover letter.
9. Answer application questions.
10. Validate required fields.
11. Submit the form.
12. Capture screenshots.
13. Store the application result.
14. Save confirmation details.
15. Close browser resources.
16. Send Telegram completion or failure notification.

If Playwright browsers are missing, report a friendly installation instruction without crashing startup.

=====================================================
DATABASE AND OPTIONAL SERVICES
=====================================================

Database behavior:

- Use PostgreSQL when configured and reachable.
- Otherwise automatically use SQLite.
- Local startup must not require PostgreSQL.

Redis behavior:

- Use Redis when reachable.
- Otherwise automatically use an in-memory queue.
- Redis failure must never prevent startup.

Telegram behavior:

- Start automatically when configured.
- Polling is acceptable locally.
- Network failure must not stop FastAPI.

Playwright behavior:

- Initialize lazily when an approved application is ready.
- Missing browser binaries must not crash startup.

=====================================================
REST API
=====================================================

Existing endpoints:

POST /run
GET /jobs
GET /jobs/{id}
POST /approve
POST /reject
GET /applications
GET /logs
GET /health

Requirements:

- Preserve existing routes.
- Preserve request validation.
- Preserve response schemas.
- Preserve OpenAPI documentation.
- Do not change interfaces unnecessarily.

=====================================================
LOGGING REQUIREMENTS
=====================================================

Log the following:

Resume:
- Resolved path
- File existence
- File size
- Extracted pages
- Extracted words
- Extracted characters
- Parsing warnings
- Profile cache status

Discovery:
- Search queries
- Provider counts
- Total jobs discovered
- Duplicates removed
- Provider errors

Filtering for every job:
- Title
- Company
- Normalized role
- Matched role keywords
- Missing role keywords
- Role score
- Required skills
- Matched skills
- Skill score
- Required experience
- Experience score
- Location score
- Final deterministic score
- Accepted or rejected reason

Accepted jobs:
- Rank
- Title
- Company
- Role score
- Skill score
- Experience score
- Location score
- Overall score

AI:
- Prompt key
- Model
- Tokens
- Latency
- Retry count
- Cache hits
- Rate-limit cooldown

Workflow:
- Jobs discovered
- Jobs filtered
- Jobs sent to AI
- Jobs approved
- Documents generated
- Applications attempted
- Applications submitted
- Errors by stage

=====================================================
ERROR-HANDLING REQUIREMENTS
=====================================================

The application must not crash because of:

- PostgreSQL failure
- Redis failure
- Telegram failure
- Groq rate limit
- Missing Playwright browser
- Unsupported application provider
- Provider HTTP failure
- PDF page extraction failure

Always log the root cause and degrade gracefully.

=====================================================
DEVELOPMENT RULES
=====================================================

Before changing code:

1. Read the complete repository.
2. Inspect existing services and interfaces.
3. Identify the root cause from code and logs.
4. Reuse existing implementations.
5. Modify only necessary files.
6. Add or update tests.
7. Run the complete test suite.
8. Verify compilation and linting.

Never:

- Rewrite working modules unnecessarily.
- Duplicate existing functionality.
- Introduce placeholder nodes.
- Hardcode credentials.
- Log secrets.
- Change business logic outside the request.
- Add unsupported providers.
- Treat AI error strings as generated content.

=====================================================
EXPECTED STARTUP
=====================================================

Running:

python main.py

must automatically:

1. Load configuration.
2. Initialize PostgreSQL or SQLite fallback.
3. Load and cache the resume profile.
4. Register providers.
5. Initialize Telegram when available.
6. Initialize LangGraph.
7. Start the scheduler.
8. Start FastAPI.

No manual code changes should be required.

=====================================================
WHEN WORKING ON THIS PROJECT
=====================================================

First analyze the requested issue against this architecture.

Then provide:

1. Root cause
2. Files changed
3. Implementation details
4. Tests performed
5. Remaining manual steps
6. Compatibility limitations

Do not merely explain a fix. Implement and verify it when modification is requested.