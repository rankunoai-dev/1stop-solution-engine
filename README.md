# RankUno 1Stop

One knowledge base about every RankUno in-house tool, built from all of each tool's documentation and searched with hybrid (keyword + semantic) RAG. Staff reach it in two places:

- **The 1Stop web app:** "Which tool already solves my problem?" Tool discovery, with honest per-requirement comparison.
- **An assistant embedded inside each in-house tool** (RAE, prompt-engine and the tools in development): "How do I use this tool?" Answers come from that tool's docs, with citations.

Internal first, minimum spend. Full framing: [PROBLEM_STATEMENT.md](PROBLEM_STATEMENT.md).

---

## Status

| | |
| :-- | :-- |
| **SDLC step** | Gate G2 **approved 2026-10-01** ([ADR 0000](docs/adr/0000-architecture-approval.md)); Step 6 implementation of R1 in progress |
| **Phase** | Architecture and R0/R1 plan drafted (2026-10-01). Investigation compressed by owner decision: remaining spikes run as early build slices. |
| **Code** | R0 and most of R1 are implemented. The fixes and additions of December 2026 are in [docs/FIXES_BY_BRANCH.md](docs/FIXES_BY_BRANCH.md), and the open items in [docs/REMAINING_WORK.md](docs/REMAINING_WORK.md). |
| **Approved architecture** | [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) |
| **Approver** | AI Lead (all gates during testing) |
| **Last updated** | 2026-12-28 |

## What works today

| Capability | Since |
| :-- | :-- |
| Development environment and the full quality gate (format, lint, dependency layers, strict types, tests with an 85% coverage floor) | R0.1 |
| CI on GitHub Actions: the same gate plus a gitleaks secret scan of the full history. Since December 2026 also type check, tests and build of the web app, and the database tests on a real Postgres | R0.1 |
| Governed core from project-standards (`BaseTool` pipeline, deny-by-default guardrails, rate limiter, in-memory cost ledger, JSON logging, retries), 66 tests passing; deviations listed in [ADR 0001](docs/adr/0001-reuse-project-standards-core.md) | R0.2 |
| Typed 1Stop settings (`OneStopSettings`): every variable in `.env.example`, comma-separated email lists, spend-cap sanity check, and production refuses to boot with any required value missing (all problems reported at once) | R0.3 |
| Platform settings (`OneStopSettings` extending core Settings; typed env variables, secret masking with `SecretStr`, production boot refusal for missing secrets, spending cap bounds validation), 72 tests passing | R0.3 |
| Database layer: Alembic migration 0001 creates the `onestop` schema with 11 platform tables (spaces, users, login_codes, sessions, llm_calls, jobs, schedules, rate_limits, email_deliveries, audit_log, settings_kv); SQLAlchemy async engine (`psycopg3`) with `transaction()` helper; Docker Compose dev environment; 111 unit tests passing, 95% coverage | R0.4 |
| Audit logging (`audit.record`) and fixed-window rate limiting (`rate_limit.check_and_increment`): append-only `audit_log` insert with optional actor and JSONB detail; atomic `INSERT ... ON CONFLICT DO UPDATE` counter with epoch-aligned windows; 123 tests, 95% coverage | R0.5 |
| LLM pricing table (`src/integrations/llm/pricing.py`) and persisted spend guard (`PersistedSpendGuard`): USD-per-MTok price table for Anthropic/Gemini/Ollama; `reserve()` acquires a Postgres advisory lock then checks day/month caps and a runtime kill switch (`settings_kv`); `record()` inserts into `llm_calls`; `CapExceededError` carries the reason; 155 tests, 95% coverage | R0.6 |
| Async job queue (`jobs.py`), scheduler (`scheduler.py`), and worker loop (`worker.py`): `enqueue` with idempotency, `claim` using `FOR UPDATE SKIP LOCKED` with stale-lock recovery, `complete`/`fail` with exponential backoff and `dead` terminal state; `scheduler.tick` enqueues due schedules once per period; `WorkerLoop` dispatches to registered handlers; 177 tests, 94% coverage | R0.7 |
| Email integration (`EmailMessage`, `GmailSMTPSender`) and idempotent mailer (`mailer.send`): STARTTLS on port 587 with app password; 3-attempt retry on `SMTPException`; Gmail hourly rate-limit check via `check_and_increment`; delivery tracked in `email_deliveries` with idempotency key (ON CONFLICT); `login_code` and `spend_alert` templates; `DeliveryError` persists failures to the DB; 205 tests, 95% coverage | R0.8 |
| Authentication & user management (`src/modules/platform/auth.py`, `src/modules/api/`): 6-digit OTP login codes with SHA-256 hashing, atomic attempt-counter guard (max 5), server-side sessions (raw token in cookie, hash in DB), CSRF tokens (HMAC-SHA256 bound to session), `bootstrap_admin` idempotent seeding; FastAPI app factory with lifespan; `current_user`/`require_admin`/`verify_csrf` deps; auth routes (`/api/v1/auth/request-code`, `/verify-code`, `/logout`, `/me`) with per-email/per-IP rate limiting; admin user routes (`/api/v1/admin/users` GET/POST/PATCH) with last-admin and self-deactivation guards; migration 0002 adds nullable `session_id` FK to `llm_calls`; 229 unit tests, 87% coverage | R0.9 |
| LLM provider abstraction (`LLMProvider` Protocol, `OllamaAdapter` streaming via NDJSON, `AnswerLLMTool` wired to the spend guard): providers swappable behind one interface; Ollama $0; Anthropic, Gemini and Groq added in December 2026; 273 unit tests, 87% coverage | R0.10 |
| SSE chat endpoint (`POST /api/v1/chat`) streams token events via `AnswerLLMTool`; admin spend routes (daily breakdown `GET /api/v1/admin/spend` + kill switch `POST /api/v1/admin/spend/kill-switch`); admin job queue routes (`GET /api/v1/admin/jobs`, `POST /api/v1/admin/jobs/{id}/retry`); `GET /health`; CORS middleware; global exception handler; CLI (`onestop serve|migrate|worker|sync-now`); pre-existing OllamaAdapter `validate_model` bug fixed (closed client); settings cache isolated in test fixture; 306 unit tests, 85.49% coverage | R0.11 |
| React + Vite + TypeScript SPA (`web/`): Login (OTP two-step flow), Chat (SSE streaming token-by-token), Admin (Users table with create/deactivate/role-change, Spend with SVG bar chart and kill-switch toggle, Jobs with polling and retry); Vitest tests for SSE parser, auth flow and SSE hook; `npm run build` produces `dist/` | R0.12 |
| `Dockerfile` (multi-stage Node→Python build), `railway.json` (deploy to Railway with migration-on-start), `docs/DEPLOY.md` (setup guide); FastAPI serves the SPA from `web/dist/` | R0.13 |
| Transactional ingestion pipeline (`sync_source`): `ContentProvider` and `SecretScanner` Protocols; SHA-256 content hashing for idempotency; per-file version swap (new chunks active before old ones are retired); quarantine on secret hits; admin sync-trigger API (`GET/POST /api/v1/admin/sync`, `POST /api/v1/admin/sync/{source_id}`); job handler registered as `ingestion.sync_source`; 485 tests, 85% coverage | R1.8 |
| Hybrid retrieval engine: three-branch RRF SQL (pgvector cosine `<=>` + `websearch_to_tsquery` FTS + `pg_trgm` tool-name similarity); access filter in every CTE (space_id, restricted, tool_id); multiplicative post-retrieval ranker (scope boost × authoritative boost × type/status penalties × recency decay); per-document cap; `hybrid_search` + `rank_chunks`; 540 tests, 86% coverage | R1.9 |
| GitHub REST API content provider (`GitHubContentProvider`): implements the sync `ContentProvider` protocol; `current_revision()` → commit SHA; `list_paths()` → recursive git-tree with 1 MiB per-file cap and 20 MiB repo cap; `read_file()` → decoded UTF-8 or None; security gate blocks `.env*`, `*.pem`, `*.key`, credentials JSON, and excluded directories at both tree-load and read-call time; 80 RPM rate limiting; exponential-backoff retries on transient failures only; `ingestion.sync_source` handler wired for `github_repo` sources; 563 tests, 85% coverage | R1.3 |
| Retrieval evaluation harness: fixture corpus (3 tools, 8 documents); JSONL golden sets (10 catalog + 5 in-tool queries); `recall_at_k`, `mrr`, `ndcg_at_k`, `percentile` metric functions; `seed_corpus` + `run_eval_set` runner with dummy embeddings (`[0.001]×384`) for cost-free CI; `eval-gate` CI job (pgvector service container, recall@5 ≥ 0.6 regression gate); `python -m eval.run` CLI; 604 tests, 85% coverage | R1.10 |
| Answer generation pipeline: 10-step SSE stream (cache → retrieve → abstain → spend guard → Ollama stream → `[n]` citation events → post-check → persist → cache write → done); versioned prompts `answer_v1.md` + `persona_web_v1.md`; SHA-256 answer cache with 24 h TTL and chunk-overlap invalidation; multi-turn history (last 6 messages); `POST /api/v1/chat`, `GET /conversations`, `GET /conversations/{id}`; daily housekeeping job nullifies message content after 180 days; 666 tests, 85.33% coverage | R1.12 |
| Web chat UI upgrade: ChatPage handles all SSE event types (sources, citation, abstain, cap_reached); SafeMarkdown renderer (no `dangerouslySetInnerHTML`, https-only links); SourcesPanel (collapsible per-message); tool-filter selector; multi-turn conversation threading; ToolsPage + ToolDetailPage; `GET /api/v1/tools`; 20 new Vitest tests; 670 Python tests, 85.42% coverage | R1.13 |
| Login: the worker starts with the API and sends the codes; limits on wrong tries hold; people in `ALLOWED_EMAILS` get an account at first login; logins and admin changes are in the audit log | Dec 2026 |
| Sync: when the latest commit or the Drive folder has changed, only the new and changed files are downloaded, eight at a time; removed files leave the search; public repositories work without a token, private ones with `GITHUB_TOKEN` | Dec 2026 |
| Secret scan of every document with gitleaks before it is stored; files with secrets go to quarantine; no scan, no sync | Dec 2026 |
| Tool list import from a CSV upload, or from an Excel file or Google Sheet in Google Drive (the import from Drive is tested only with a stand-in) | Dec 2026 |
| Sources page: two lists show what is directly inside the shared Drive folders, and every GitHub repository that 1Stop can open; several can be ticked and added in one step, and a folder comes with its subfolders | Dec 2026 |
| File types: Markdown, text, Word, PowerPoint, Excel, PDF with real text, and Google Docs, Sheets and Slides; up to 15 MB for Word, PowerPoint, Excel and PDF files and 1 MB for text and Markdown; scanned PDFs are not read | Dec 2026 |
| Every stored section starts with a line that names its tool, document, type and heading | Dec 2026 |
| Index document: the owner of a tool writes `1stop.md`, and the AI gets it with every question about that tool ([template](docs/INDEX_DOCUMENT_TEMPLATE.md)) | Dec 2026 |
| Chat: strict tool filter, wrong source numbers removed while the answer is typed, answers finished and saved after the page is closed, a clear message when the AI provider is busy | Dec 2026 |
| Chat history: the question is saved before the AI starts, a question without an answer has a Try again button, and opened chats stay in the browser until logout or until the page is closed | Dec 2026 |
| Clickable citations: the numbers in an answer and the titles in its source list open the document on GitHub or in Google Drive; tool cards have no link; readers need their own access there | Dec 2026 |
| Spending caps can be changed while the app runs (API only), with alerts by email | Dec 2026 |
| Tool cards: all nine fields can be edited, published cards can be edited again and are searchable | Dec 2026 |
| Docker image with the web app, the prompts and gitleaks; tested on a laptop, not yet on Railway | Dec 2026 |
| Prompt cards (page **Solve a problem**, `POST /api/v1/prompt-card`): works out what the user needs, checks every need against the tools, then gives a run guide, a checked card for a small change, or an honest no; tested with dummy tools and a fake AI, and tried with Google Gemini ([how it works](docs/ARCHITECTURE.md#85-prompt-card-pipeline-r21-to-r24)) | Dec 2026 |

Test counts in the older rows are from the time of each slice. On 2026-12-28, 965 Python tests without a database, 173 database tests and 69 web tests pass.

This section lists only what works (SDLC Step 8). The app runs in Docker on a laptop and is not deployed yet. What is missing or untested is in [docs/REMAINING_WORK.md](docs/REMAINING_WORK.md).

## Emails

1Stop sends email through Gmail (`smtp.gmail.com`, port 587) with a Google app password. The settings are `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` and `SMTP_FROM`.

| Email | Sent to | When | Status |
| :-- | :-- | :-- | :-- |
| Login code | The person logging in | At every login request in production; in development the code is only printed in the app's log | Works |
| Spending alert | All active admins | At 50, 80 and 95 percent of the daily or monthly limit | Works |
| Weekly sync summary | Everyone in the organisation | After every weekly sync | **Planned, not built yet** |

## Development setup (Windows)

Requires Python 3.11+.

```powershell
.\scripts\bootstrap.ps1   # creates .venv, installs dev tools, installs pre-commit hooks
.\scripts\verify.ps1      # Step 7 gate; must pass before any slice is reported complete
```

Configuration: copy `.env.example` to `.env` and fill in the values marked REQUIRED. After switching to a newer version, install the packages again, because some were added, and run `alembic upgrade head`, because the database has a new column.

---

## Documents

| Document | Read it for |
| :-- | :-- |
| [PROBLEM_STATEMENT.md](PROBLEM_STATEMENT.md) | The two problems, personas, goals, non-goals, constraints, success measures, assumptions to validate, glossary. |
| [INVESTIGATION_REPORT.md](INVESTIGATION_REPORT.md) | Findings F-01…F-23, an element-by-element review of v1, the candidate architecture, the in-tool assistant, and the minimum-cost design (§9.7). |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | **The Step 2 blueprint:** components, data model, contracts, ingestion, hybrid search SQL, answer pipeline, SSE protocol, spend caps, auth, API, deployment. §16 lists the six choices needed at Gate G2. |
| [docs/IMPLEMENTATION_PLAN_R0_R1.md](docs/IMPLEMENTATION_PLAN_R0_R1.md) | **The Step 4 plan:** 13 R0 slices and 15 R1 slices, file by file, with tests and exit criteria. |
| [docs/FIXES_BY_BRANCH.md](docs/FIXES_BY_BRANCH.md) | Every fix of December 2026: the problem, the fix and what it affects. |
| [docs/REMAINING_WORK.md](docs/REMAINING_WORK.md) | What is not built, not connected or not tested yet. |
| [docs/INDEX_DOCUMENT_TEMPLATE.md](docs/INDEX_DOCUMENT_TEMPLATE.md) | How a tool owner writes the index document, with a template. |
| [docs/DEPLOY.md](docs/DEPLOY.md) | Setup on Railway and Supabase, with every setting. |
| [docs/adr/](docs/adr/) | Decision records 0001–0008 and the Gate G2 approval record (0000). |
| [docs/investigation/INVESTIGATION_PLAN.md](docs/investigation/INVESTIGATION_PLAN.md) | Phases 0–11 with workstreams, spikes (≤ $15 total), deliverables and exit gates, then the delivery roadmap (R0–R5). |
| [docs/investigation/DECISION_LOG.md](docs/investigation/DECISION_LOG.md) | 29 design decisions (7 already decided by the owner), each with a recommendation and the evidence it needs. |
| [docs/investigation/RISK_REGISTER.md](docs/investigation/RISK_REGISTER.md) | 28 risks with likelihood, impact and mitigations. |
| [docs/investigation/OPEN_QUESTIONS.md](docs/investigation/OPEN_QUESTIONS.md) | Questions per stakeholder group with interview guides; §2 records the answers so far and what's still blocking. |
| [docs/archive/v1/](docs/archive/v1/) | The original v1 documents, `docker-compose.yml` and `.env.example`, kept for traceability. v1 was superseded because it described an unvalidated design as if built (see INVESTIGATION_REPORT §4). |

---

## Standards this project follows

- RankUno 8-step SDLC and the binding standards in `C:\Users\RankUno\Documents\project-standards\docs\standards\`.
- The governed core from `project-standards/src/core` (`StrictModel`, `BaseTool`, `GuardrailEngine`, `CostLedger`), following prompt-engine ADR 0001 (decision D-26).
- Existing RankUno infrastructure (Railway, Supabase free tier, Sentry, Cloudflare), with free and local components first (decisions D-18, D-28).

---

Internal proprietary software, RankUno Technologies. All rights reserved.
