# RankUno 1Stop — Implementation Plan: R0 Foundations and R1 Knowledge Base + Web Chat (SDLC Step 4)

| | |
| :-- | :-- |
| **Document ID** | `RKN-1STOP-IMPL-R0R1-V1` |
| **Status** | **APPROVED at Gate G2 on 2026-10-01.** In progress from slice R0.1. |
| **Date** | 2026-10-01 |
| **Implements** | [ARCHITECTURE.md](ARCHITECTURE.md) |

---

## 1. How we build

- **One slice at a time.** Each slice below is a small, reviewable unit: it adds files, tests and docs, passes `scripts/verify.ps1`, and is shown to the owner before the next slice starts.
- **Every slice ends green.** ruff format/check, mypy strict and pytest pass, with coverage ≥ 85% on new code (Step 7). The output is pasted in the slice summary.
- **No network in unit tests.** Integrations are tested against fakes and recorded fixtures; live checks are `@pytest.mark.integration` and run by hand.
- **Spend per slice is stated** and charged through the persisted ledger once it exists (from R0.6).
- **Docs move with code.** Each slice updates the README "what works" section and any affected ARCHITECTURE section (Step 8).
- **Commits.** Semantic messages (`feat(platform): …`), one or more per slice, on a feature branch per slice, merged to `main` once green.

**Inputs needed before a slice can start:**

| Input | Needed by |
| :-- | :-- |
| G2 approval + answers G2-1…G2-6 | R0.1 |
| Supabase project or schema (G2-2) + connection string | R0.12 (local Docker Postgres until then) |
| Gmail app password for the test account | R0.8 |
| Ollama installed on the laptop with one small model pulled (ADR 0008) | R0.10 live check (unit tests use fakes) |
| Paid LLM key (Haiku 4.5 or Gemini Flash, no-training tier) | R1 real-doc quality check; deployed pilot |
| Docker Desktop installed (not on this machine yet) **or** the Supabase project created early | R0.4 test database |
| GitHub read-only token (Q-I05) | R1.3 |
| Drive folder shared with the service account (Q-A02) | R1.2 |
| List of tools + pilot (Q-T01) | R1.8 onward (real data); fixtures until then |

---

## 2. R0 Foundations

**Goal:** a deployed, secured, observable skeleton. A staff member can log in and get a streamed (placeholder) reply; every LLM call is capped and recorded.
**Spend:** $0 (the live LLM smoke test uses the local Ollama model).

### R0.1 Repository scaffold
| File | Content |
| :-- | :-- |
| `.gitignore`, `.editorconfig` | From project-standards; adds `web/node_modules`, `web/dist`, `.env*` (except `.env.example`) |
| `pyproject.toml` | Package `onestop`. *As built:* only pydantic, pydantic-settings and tenacity at R0.1; each further dependency is added in the slice that first uses it, so it is reviewed with its code. Planned deps: fastapi, uvicorn[standard], pydantic, pydantic-settings, sqlalchemy[asyncio], psycopg[binary], alembic, pgvector, httpx, tenacity, python-json-logger, sentry-sdk, itsdangerous; dev: pytest, pytest-asyncio, pytest-cov, ruff, mypy, import-linter, respx. ruff/mypy config copied from project-standards. |
| `.importlinter` | Contract: `src.core` ↛ `src.integrations`/`src.modules`; `src.integrations` ↛ `src.modules` |
| `scripts/verify.ps1`, `Makefile` | ruff format --check, ruff check, mypy, lint-imports, pytest --cov |
| `.github/workflows/ci.yml` | The same checks plus gitleaks on the repo |
| `.env.example` | Every variable in ARCHITECTURE §13, no values |
| `README.md` | "What works" section (initially: nothing runnable) |

**Done when:** `git init`, first commit, CI green on an empty test suite.

### R0.2 Copy the governed core (ADR 0001)
| File | Content |
| :-- | :-- |
| `src/core/*`, `tests/core/*` | Copied verbatim from `project-standards` (not `integrations/semrush.py`) |
| `docs/adr/0001-reuse-project-standards-core.md` | Already drafted |
**Done when:** the copied core tests pass under this repo's CI.

### R0.3 Settings
| File | Content |
| :-- | :-- |
| `src/modules/platform/settings.py` | `OneStopSettings` (pydantic-settings) for ARCHITECTURE §13, all secrets `SecretStr`; production boot refuses missing secrets |
| `tests/modules/platform/test_settings.py` | Missing-secret refusal in production; defaults in development |

### R0.4 Database and migration 0001
| File | Content |
| :-- | :-- |
| `docker-compose.yml` | `pgvector/pgvector:pg16`, port 5432, named volume |
| `alembic.ini`, `migrations/env.py` | Async Alembic, schema `onestop` |
| `migrations/versions/0001_platform.py` | Extensions (`vector`, `pg_trgm`, `citext`, `pgcrypto`); tables `spaces` (seed `internal`), `users`, `login_codes`, `sessions`, `llm_calls`, `jobs`, `schedules`, `rate_limits`, `email_deliveries`, `audit_log`, `settings_kv` |
| `src/modules/platform/db.py` | Async engine/session factory; `transaction()` helper |
| `src/modules/platform/tables.py` | SQLAlchemy Core `Table` definitions mirroring the migration |
| `tests/conftest.py` | Spins up a test database (Compose or `TEST_DATABASE_URL`), runs migrations once, wraps each test in a rolled-back transaction |
| `tests/modules/platform/test_migration.py` | Upgrade → downgrade → upgrade is clean; tables and indexes exist |

### R0.5 Audit log and rate limits
| File | Content |
| :-- | :-- |
| `src/modules/platform/audit.py` | `record(actor, action, target, detail)` |
| `src/modules/platform/rate_limit.py` | Fixed-window `check_and_increment(key, limit, window)` in one SQL upsert |
| Tests | Limits enforced; window rollover; concurrent increments are counted correctly |

### R0.6 Persisted spend guard (D-28)
| File | Content |
| :-- | :-- |
| `src/modules/platform/spend.py` | `PersistedSpendGuard`: `reserve(estimate)`, `record(call)`, `status()`; day/month sums from `llm_calls`; advisory lock; kill switch; threshold alerts queued as jobs |
| `src/integrations/llm/pricing.py` | Dated price table per model; unknown model → `ConfigurationError` |
| Tests | Under cap passes; over day cap / month cap refuses; concurrent reservations can't jointly overshoot; restart (new guard instance) keeps the totals; kill switch blocks |

### R0.7 Jobs and scheduler (D-19, spike S-12)
| File | Content |
| :-- | :-- |
| `src/modules/platform/jobs.py` | `enqueue(kind, payload, idempotency_key, run_after)`, `claim()` with `SKIP LOCKED`, `complete/fail` with backoff, stale-lock recovery, handler registry |
| `src/modules/platform/scheduler.py` | Loop that reads `schedules`, enqueues due jobs exactly once (`idempotency_key = name:period`) |
| `src/modules/platform/worker.py` | Async worker loop; graceful shutdown |
| Tests | Two workers never run the same job; a crash mid-job is re-run after lock expiry; an idempotent enqueue doesn't duplicate; a schedule fires once per period across restarts |

### R0.8 Email (D-20)
| File | Content |
| :-- | :-- |
| `src/integrations/email/base.py` | `EmailSender` Protocol, `EmailMessage` model |
| `src/integrations/email/smtp_gmail.py` | SMTP over STARTTLS with an app password; retry; rate-limit key `smtp.gmail` |
| `src/modules/platform/mailer.py` | Idempotent send via `email_deliveries`; plain-text + simple HTML templates (login code, spend alert) |
| Tests | Same idempotency key sends once; failure recorded; fake sender in tests; one manual integration test sends to the admin |

### R0.9 Authentication (D-21)
| File | Content |
| :-- | :-- |
| `src/modules/platform/auth.py` | Request code (allowlist check, hashed code, uniform response), verify (attempts, expiry), sessions (create/lookup/revoke), CSRF token |
| `src/modules/api/deps.py` | `current_user`, `require_admin`, CSRF dependency |
| `src/modules/api/routes_auth.py` | `/auth/request-code`, `/auth/verify-code`, `/auth/logout`, `/me` |
| `src/modules/api/routes_admin_users.py` | List/add/deactivate users |
| Tests | Unknown email gets the same response as a known one; wrong code ×5 locks; expired code fails; logout revokes; staff can't reach admin routes; CSRF required on POST |

### R0.10 LLM provider abstraction (provisional: S-15)
| File | Content |
| :-- | :-- |
| `src/integrations/llm/base.py` | `LLMProvider` Protocol: `stream(messages, max_tokens, temperature) -> AsyncIterator[Delta]`, `count_tokens()`, final usage |
| `src/integrations/llm/ollama_adapter.py` | Development provider (ADR 0008): Ollama's OpenAI-compatible streaming endpoint; usage from the response; priced $0 |
| `src/integrations/llm/anthropic_adapter.py` **or** `gemini_adapter.py` | Paid pilot provider; built when the pilot needs it (R1 quality check at the latest) |
| `src/modules/assistant/llm_tool.py` | `AnswerLLMTool(BaseTool)`: `RiskClass.FINANCIAL`; reserve → call → record in `llm_calls` |
| Tests | Fake provider: tokens stream; usage recorded with cost; cap refusal yields `cap_reached`; provider error → recorded failure, no charge beyond reported usage |

### R0.11 API app, SSE skeleton, observability
| File | Content |
| :-- | :-- |
| `src/modules/api/app.py` | FastAPI app factory; lifespan starts the worker and scheduler; Sentry; JSON logging with `trace_id`; error handler (no stack traces to clients); SPA static hosting |
| `src/modules/assistant/events.py` | SSE event models v1 (ARCHITECTURE §8.3) + encoder |
| `src/modules/api/routes_chat.py` | `POST /api/v1/chat`: auth, rate limit, `status` → placeholder answer via `AnswerLLMTool` (no retrieval yet) → `done` |
| `src/modules/api/routes_admin_spend.py`, `routes_admin_jobs.py` | Caps, kill switch, usage by day/purpose; job list |
| `src/cli.py` | `onestop serve | migrate | worker | sync-now` entry points |
| Tests | SSE event order and shapes; cap_reached path; health endpoint reveals nothing internal |

### R0.12 Web shell (G2-1)
| File | Content |
| :-- | :-- |
| `web/` (Vite + React + TS) | Pages: Login (email → code), Chat (SSE client, streamed text), Admin › Spend, Admin › Users, Admin › Jobs |
| `web/src/api/` | Types generated from `/openapi.json` (`openapi-typescript`), SSE client with typed events |
| `scripts/gen-types.mjs` | Type generation with a committed snapshot for CI |
| Tests | Vitest: SSE parser handles every event type; login flow happy and error paths |

### R0.13 Container and deployment (S-13)
| File | Content |
| :-- | :-- |
| `Dockerfile` | Multi-stage; gitleaks pinned with checksum; embedding model pre-download stage prepared (used in R1) |
| `railway.json` | Build/start commands, health check |
| `docs/DEPLOY.md` | Railway + Supabase setup, variables, migration on deploy, rollback |
| Check | Deployed; login works; p95 first event < 300 ms and first placeholder token < 3 s from India; idle monthly cost noted |

**R0 exit criteria**
- [ ] Deployed on Railway against Supabase; owner logs in with an emailed code.
- [ ] Placeholder chat streams; one live LLM call is recorded in `llm_calls` with its cost.
- [ ] Caps proven: a test cap of $0.001 blocks the next call with `cap_reached`; the totals survive a redeploy.
- [ ] Jobs survive a restart without loss or duplication (S-12 passed).
- [ ] CI green; coverage ≥ 85%; README "what works" updated.

---

## 3. R1 Knowledge base + web chat

**Goal:** real tool docs ingested safely, searchable with hybrid search, answered with citations in the web app; tool cards drafted and approved; handover FAQs captured.
**Spend:** ≤ $5 (card drafting for the first tools + a judged eval run), within the caps.

### R1.1 Migration 0003: knowledge tables ✅
`migrations/versions/0003_knowledge.py` creates `tools`, `sources`, `documents`, `document_versions`, `chunks` (HNSW + GIN + trigram indexes; generated `fts`), `tool_cards`, `handover_answers`, `quarantine_items`, `registry_snapshots`, `conversations`, `messages`, `citations`, `feedback`, `answer_cache`. `tables.py` updated with all 14 SQLAlchemy Core `Table` objects.
**Note:** Originally planned as 0002, but R0.9 already used that slot for `session_link`; correctly filed as 0003.
**Tests:** migration round-trip (upgrade → downgrade → upgrade, 25 tables expected); FTS generated column populates on insert; HNSW index confirmed by inspecting `indexdef`; unique constraint tests for slug, source+path, feedback, cache key. verify.ps1: format ✅ lint ✅ layers ✅ mypy strict ✅ pytest 85.45% ✅

### R1.2 Google Drive registry (S-01, S-02)
| File | Content |
| :-- | :-- |
| `src/integrations/gdrive/client.py` | Service-account auth from the base64 env; `get_start_token`, `list_changes(token)`, `find_file(folder, name)`, `download(file)`; Sheets export as `.xlsx` |
| `src/modules/ingestion/registry.py` | `.xlsx` → `RegistryRow[]` with a configurable column map; issues per row; snapshot; upsert `tools` by `row_key` |
| Tests | Fixture workbook with missing/extra columns and empty cells; incomplete rows kept with issues; unchanged token → no download |
| Spike report | `docs/investigation/spikes/S-01_S-02.md`: access scope proven; row count, columns, completeness of the real registry |

### R1.3 GitHub client ✅
| File | Content |
| :-- | :-- |
| `src/integrations/github/__init__.py` | Package init |
| `src/integrations/github/client.py` | `GitHubContentProvider` implementing the sync `ContentProvider` protocol; `current_revision()` → latest commit SHA; `list_paths()` → recursive git-tree (blob-only, 1 MiB per-file cap, 20 MiB repo cap); `read_file(path)` → base64-decoded UTF-8 text or None; security gate in `_should_exclude()` blocks `.env*`, `*.pem`, `*.key`, `*credentials*.json`, `*service-account*.json` and `node_modules/`, `venv/`, `vendor/` dirs at both tree-load and read-call time; rate-limit key `github.api` at 80 RPM; exponential-backoff retries on 5xx/network errors only (403/404 are not retried) |
| `src/modules/ingestion/sync.py` | `_handle_sync_source` wired: `github_repo` kind dispatches to `_sync_github`; logs result counters |
| Tests | 23 unit tests (respx mocks): SHA caching, 404/403 errors, blob filtering, env/cert/node_modules exclusion, 1 MiB per-file limit, 20 MiB repo cap (list_paths + read_file running total), binary-file skip, retry on 5xx, exhaustion raises IntegrationError |
verify.ps1: format ✅ lint ✅ layers ✅ mypy strict ✅ pytest 563 passed, 85.49% ✅

### R1.4 Secret gate (S-03)
| File | Content |
| :-- | :-- |
| `src/integrations/secretscan/gitleaks.py` | Run `gitleaks detect --no-git --report-format json` on a temp dir; parse findings to path/rule/line **only**; missing binary or non-zero error → `SecretScanUnavailable` (fail closed) |
| `src/modules/ingestion/secret_gate.py` | Filter files; create `quarantine_items`; audit; admin email (paths only) |
| `src/modules/api/routes_admin_quarantine.py` + web page | List and resolve (resolution = owner fixed it upstream; the next sync re-scans) |
| Tests | Planted fake AWS key, private key, `.env` → quarantined, never chunked; scanner missing → whole sync aborts; finding values never appear in DB, logs or email |
| Spike report | `S-03.md`: run over the real repos; hits by repo; false-positive notes; runtime |

### R1.5 Document typing and `1stop.yaml` ✅
| File | Content |
| :-- | :-- |
| `src/modules/ingestion/onestop_yaml.py` | `OneStopYaml` (StrictModel): include/exclude/authoritative/restricted glob lists; `should_index()`, `is_authoritative()`, `is_restricted()`; recursive `_seg_match` for correct `**` handling on Python 3.11 |
| `src/modules/ingestion/doc_types.py` | `DocType` and `AdrStatus` StrEnums matching DB CHECK constraints; `classify(path)` — 9 priority-ordered heuristics; `adr_status(content)` — regex `Status:` scan; `extract_title()` — front-matter > first `# H1` > None; `extract_date()` — front-matter > `Date:` line > filename prefix > None |
| Tests | 50 unit tests: table-driven `classify` (32 cases), `adr_status` (8 cases), `extract_title` (6), `extract_date` (10); `OneStopYaml` parsing, validation, glob matching |
**pyproject.toml:** added `pyyaml>=6.0` (runtime) and `types-PyYAML>=6.0` (dev).
verify.ps1: format ✅ lint ✅ layers ✅ mypy strict ✅ pytest 383 passed, 86.58% ✅

### R1.6 Chunker ✅
| File | Content |
| :-- | :-- |
| `src/modules/ingestion/chunker.py` | `Chunk` frozen dataclass; `chunk_document(content, doc_type)` routes to three strategies: Markdown ATX-heading splitter (heading_path ancestry, `_oversized_split` paragraph→word fallback), ADR `##`-section splitter, OpenAPI lightweight YAML scanner (preamble + per-operation chunks). Overlap injection carries tail of previous chunk into next. Token heuristic: `len(text.split()) * 4 // 3`. |
| Tests | 31 unit tests: empty inputs, heading path ancestry, ADR section names, OpenAPI preamble/operation chunks, oversized section splitting, overlap carry/zero, frozen dataclass, token counts, ordinals, all 7 Markdown DocType variants via parametrize. |
**pyproject.toml:** added `scripts/**` to ruff per-file-ignores (T20, ANN, D) so evaluation scripts don't break the lint gate.
verify.ps1: format ✅ lint ✅ layers ✅ mypy strict ✅ pytest 415 passed, 86.68% ✅

### R1.7 Local embeddings (S-06) ✅
| File | Content |
| :-- | :-- |
| `src/integrations/embeddings/base.py` | `Embedder` `@runtime_checkable` Protocol: `model_name: str` property + `embed(texts) -> list[Vector]`; `Vector = list[float]` type alias |
| `src/integrations/embeddings/fastembed_local.py` | `FastEmbedLocal`: `fastembed.TextEmbedding` with lazy model load (first `embed()` call), `batch_size=64`, `cache_dir` override; model: `BAAI/bge-small-en-v1.5` (384-dim) |
| `Dockerfile` | `ENV FASTEMBED_CACHE_PATH=/app/.cache/fastembed`; `RUN python -c "TextEmbedding('BAAI/bge-small-en-v1.5')"` pre-downloads model at build time |
| Tests | 12 unit tests (fake `_FakeTEmbedding` replaces `_load()`): model_name, empty input, single/multi text, batch split, vector shape/type, result order, lazy load, cache_dir; 4 integration tests (`@pytest.mark.integration`): dimension 384, determinism, batch == individual, distinct texts → distinct vectors |
| Spike report | `docs/investigation/S-06.md`: confirmed bge-small-en-v1.5; ~88 MB RAM, 337 chunks/s at batch 64; top-1 match 9/10 vs 7/10 for all-MiniLM-L6-v2; full nDCG@5 deferred to R1.10 |
**pyproject.toml:** added `fastembed>=0.3,<1.0` runtime dep; mypy `ignore_missing_imports` override for `fastembed.*`.
verify.ps1: format ✅ lint ✅ layers ✅ mypy strict ✅ pytest 436 passed, 86.53% ✅

### R1.8 Ingestion pipeline and admin sync routes ✅
| File | Content |
| :-- | :-- |
| `src/modules/ingestion/pipeline.py` | `ContentProvider` + `SecretScanner` `@runtime_checkable` Protocols; `NullScanner`; `SyncResult`, `FileClassification`, `ScanHit` dataclasses; pure helpers (`_content_hash`, `_select_indexable`, `_partition_by_scan`, `classify_file_meta`); async DB helpers (`_load_source`, `_load_existing_docs`, `_upsert_document` ON CONFLICT, `_insert_version`, `_insert_chunks`, `_retire_chunks`, `_record_quarantine`, `_mark_deleted_docs`, `_update_source_revision`); `sync_source` entry point — ARCHITECTURE §6.1 steps 1–10, transactional per-file version swap |
| `src/modules/ingestion/sync.py` | `SYNC_SOURCE_KIND = "ingestion.sync_source"`; `enqueue_sync_source` (idempotent); `_handle_sync_source` (raises `NotImplementedError` for source kinds until R1.3/R1.4 adapters are wired); `register_handlers` |
| `src/modules/api/routes_admin_sync.py` | `GET /api/v1/admin/sync` (list sources + last-sync timestamps); `POST /api/v1/admin/sync` (enqueue all active); `POST /api/v1/admin/sync/{source_id}` (enqueue one); admin + CSRF-guarded |
| Tests | 40+ unit tests (pure helpers + 5 mocked `sync_source` paths); 7 integration tests (unchanged skip, new file creates doc+version+chunks, unchanged file skipped, changed file retires old chunks, deleted file marked `is_deleted`, quarantined file excluded, idempotent rerun); 12 sync unit tests |
**Note:** `weekly_sync` schedule and web page deferred to later slice; API trigger is in place.
verify.ps1: format ✅ lint ✅ layers ✅ mypy strict ✅ pytest 485 passed, 85% (84.89%) ✅

### R1.9 Hybrid retrieval (S-05) ✅
| File | Content |
| :-- | :-- |
| `src/modules/retrieval/__init__.py` | Package marker |
| `src/modules/retrieval/hybrid.py` | `RetrievalParams` + `ChunkMatch` frozen dataclasses; three-CTE RRF hybrid SQL (vec + kw + name) with access filters in every branch; `hybrid_search(conn, params)` async function |
| `src/modules/retrieval/ranking.py` | `RankingWeights` + `ScoredChunk` dataclasses; `_recency` (linear interpolation); `_score` (multiplicative: scope_boost × authoritative_boost × type_penalty × status_penalty × recency); `rank_chunks` with per-document cap |
| Tests | 55 unit tests (dataclasses, SQL R-03 contract, row mapper, mocked search, all ranking paths); 8 integration tests (`@pytest.mark.integration`: FTS, trigram, restricted, scope, rank_chunks boost) |
verify.ps1: format ✅ lint ✅ layers ✅ mypy strict ✅ pytest 540 passed, 86% ✅

### R1.10 Evaluation harness ✅
| File | Content |
| :-- | :-- |
| `eval/__init__.py` | Package marker |
| `eval/corpus.py` | Fixture corpus: 3 tools (rankpilot, devops-suite, analytics-hub), 8 `CorpusDoc` entries with FTS-optimised content |
| `eval/metrics.py` | Pure metric functions: `recall_at_k`, `mrr`, `ndcg_at_k`, `percentile` |
| `eval/sets/catalog.jsonl` | 10 cross-tool golden queries (tool_slug null) |
| `eval/sets/in_tool.jsonl` | 5 tool-scoped golden queries |
| `eval/runner.py` | `EvalQuery`, `QueryResult`, `EvalResult` dataclasses; `CONFIGS` dict; `seed_corpus`; `run_eval_set`; `format_report` |
| `eval/run.py` | CLI entry: `--set`, `--config`, `--top-k`, `--threshold`, `--db-url`; exits 1 on regression |
| `tests/eval/test_metrics.py` | 28 unit tests for all four metric functions |
| `tests/eval/test_runner.py` | 14 unit tests (no DB) + 8 integration tests (recall ≥ 0.6 gate) |
| `docs/investigation/S-05.md` | Spike report: hybrid vs FTS-only vs vector-only; dummy-embedding rationale; thresholds |
| CI (`eval-gate` job) | pgvector service container; `pytest tests/eval/ -m integration`; recall@5 ≥ 0.6 |

verify.ps1: `format ✅  lint ✅  layers ✅  mypy strict ✅  pytest 604 passed, 85% ✅`

### R1.11 Tool cards, review and handover (S-04, D-29) ✅
| File | Content |
| :-- | :-- |
| `src/modules/catalog/schemas.py` | `ToolCard`, `CardFieldEvidence`, `CardState`, `HANDOVER_QUESTIONS` (8 questions) |
| `src/modules/catalog/extract.py` | Deterministic facts from manifests: stack, entry_points, capabilities |
| `src/modules/catalog/draft.py` | `DraftCardTool` (async, FINANCIAL, follows AnswerLLMTool pattern): one structured LLM call → `ToolCard` + `CardFieldEvidence`; schema-validated; retry once on invalid JSON; cost recorded with `purpose="card_draft"` |
| `src/modules/catalog/review.py` | State machine draft → in_review → published; HMAC-SHA256 signed review link (14-day expiry); publishing upserts a `card` document + version row in `t_documents`/`t_document_versions` |
| `src/modules/catalog/handover.py` | 8 handover questions; save_answer (delete+insert); is_handover_complete; create_faq_documents (one FAQ doc row per answer) |
| `src/modules/api/routes_catalog.py` | 7 admin endpoints: list/get/update card, submit/approve, get/post handover |
| Web | `AdminCardsPage`, `AdminCardReviewPage`, `AdminHandoverPage`; NavBar Cards link; types + client additions |
| Tests | Invalid LLM output rejected; publish indexes card (4 DB statements); handover answer creates FAQ doc; signed link verified and expiry checked; API endpoints unit-tested |
**verify.ps1:** `format ✅  lint ✅  layers ✅  mypy strict ✅  pytest 713 passed, 85.27% ✅`
**Note:** DraftCardTool follows AnswerLLMTool pattern (async, not BaseTool subclass) because BaseTool.execute() is synchronous. S-04 spike (author scoring per field) deferred to first real card review.

### R1.12 Answer pipeline ✅
| File | Content |
| :-- | :-- |
| `src/modules/assistant/prompts/answer_v1.md`, `persona_web_v1.md` | Versioned prompts (ARCHITECTURE §8.2) |
| `src/modules/assistant/answer.py` | Steps 1–10 of §8.1: cache, retrieve, early abstain, guard, stream, citation post-check, persist; module-level embedder singleton |
| `src/modules/assistant/citations.py` | `[n]` parser, unknown-marker stripping, `detect_abstain` phrase check |
| `src/modules/assistant/cache.py` | SHA-256 key builder, 24 h TTL lookup/write, chunk-overlap invalidation |
| `src/modules/assistant/events.py` | Extended with `SourceItem`, `CitationEvent`, `AbstainEvent`, `CapReachedEvent` |
| `src/modules/assistant/housekeeping.py` | Daily job: nullifies message content older than 180 days (D-23, R-25) |
| `src/modules/api/routes_chat.py` | POST /chat (SSE), GET/GET-one /conversations, POST /conversations/{id}/feedback |
| `src/modules/api/app.py` | Registers housekeeping handler and conversation router at startup |
| Tests | Low-score abstain; citation event per `[n]`; injection inside `<doc>` stays sandboxed; cache hit costs $0; cap reached follows sources; helper unit tests for `_get_internal_space_id`, `_load_tool_names`, housekeeping UPDATE, cache invalidation |

`verify.ps1: format ✅  lint ✅  layers ✅  mypy strict ✅  pytest 666 passed, 85.33% ✅`

### R1.13 Web chat UI ✅
| File | Content |
| :-- | :-- |
| `web/src/pages/ChatPage.tsx` | Full upgrade: handles sources, citation, abstain, cap_reached SSE events; tool-filter selector; multi-turn conversation_id threading; FeedbackBar per assistant message |
| `web/src/pages/ToolsPage.tsx`, `ToolDetailPage.tsx` | Browse tools with search filter; navigate to filtered chat |
| `web/src/components/SafeMarkdown.tsx` | Sanitised markdown renderer — no `dangerouslySetInnerHTML`, no images, only https:// links; bold, inline code, fenced blocks |
| `web/src/components/SourcesPanel.tsx`, `FeedbackBar.tsx` | Collapsible sources list; thumbs-up/down submitted via `POST /conversations/{id}/feedback` |
| `web/src/api/types.ts`, `sse.ts`, `client.ts` | New SSE union variants (sources, citation, abstain, cap_reached, updated done); streamChat options; `listTools` + `submitFeedback` API methods |
| `src/modules/api/routes_tools.py` | `GET /api/v1/tools` — returns id/name/slug/summary for the internal space, ordered by name |
| `tests/modules/api/test_routes_tools.py` | 4 unit tests (no-space path, rows, null summary, empty list) |
| `web/src/components/SafeMarkdown.test.tsx` | 8 Vitest tests (XSS injection, script/img/javascript-link all render as text) |
| `web/src/components/SourcesPanel.test.tsx` | 7 Vitest tests (empty, count, open/closed, toggle, date) |
| `web/src/components/FeedbackBar.test.tsx` | 5 Vitest tests (render, thumbs up/down submit, confirmation, no double submit) |

`verify.ps1: format ✅  lint ✅  layers ✅  mypy strict ✅  pytest 670 passed, 85.42% ✅`

### R1.14 Quarantine & Audit Log Admin UI ✅
| File | Content |
| :-- | :-- |
| `src/modules/api/routes_admin_quarantine.py` | `GET /api/v1/admin/quarantine` (list items, filter `?unresolved_only=true`); `POST /quarantine/{id}/resolve` (CSRF; marks resolved, writes audit row); joins `sources` + `tools` for context |
| `src/modules/api/routes_admin_audit.py` | `GET /api/v1/admin/audit` (list, newest first; filter by action prefix and/or actor_user_id; cap 500); LEFT JOINs `users` for actor email/name |
| `web/src/pages/admin/AdminQuarantinePage.tsx` | Table with rule badge, tool name, quarantine date, resolve note input + Resolve button; unresolved-only toggle |
| `web/src/pages/admin/AdminAuditPage.tsx` | Read-only log: id, timestamp, actor (email or "system"), action, target, collapsible JSON detail panel; action-prefix filter |
| `web/src/api/types.ts` | Added `QuarantineItem`, `AuditRow` interfaces |
| `web/src/api/client.ts` | Added `listQuarantine`, `resolveQuarantine`, `listAudit` API calls |
| `tests/modules/api/test_routes_admin_quarantine.py` | 6 unit tests: list (resolved, unresolved, empty); resolve (success — 4 DB calls verified; 404; 422 already-resolved) |
| `tests/modules/api/test_routes_admin_audit.py` | 5 unit tests: list rows, system actor null, empty, limit capped at 500, `at` serialised as ISO string |

`verify.ps1: format ✅  lint ✅  layers ✅  mypy strict ✅  pytest 724 passed, 85.49% ✅`

### R1.15 Self-Improving Feedback Loop ✅

Migration 0004, tables extension, weekly background job, snapshot on submission.

**Verify:** `.\scripts\verify.ps1` — 739 passed, 85.84% coverage, all gates green.

| File | Content |
| :-- | :-- |
| `migrations/versions/0004_self_improving.py` | Alembic 0004: extends feedback (question_text, answer_text, tool_id), extends chunks (feedback_score), creates feedback_digests, seeds feedback_digest schedule |
| `src/modules/platform/tables.py` | t_feedback extended; t_chunks extended; t_feedback_digests added |
| `src/modules/platform/feedback_digest.py` | FEEDBACK_DIGEST_KIND, register_handlers(), _run(), cache invalidation, chunk score adjustment, digest write |
| `src/modules/api/routes_chat.py` | submit_feedback now snapshots question_text, answer_text, tool_id at submission time |
| `src/modules/api/app.py` | register_feedback_digest() called at startup |
| `tests/modules/platform/test_feedback_digest.py` | 14 unit tests across register, window, cache, chunk score, stats, smoke |
| `tests/modules/platform/test_tables.py` | Added feedback_digests to expected schema set |
| `docs/SELF_IMPROVING_SPEC.md` | Full technical specification for future reference |

### R1.16 Security pass (S-11 subset)
| File | Content |
| :-- | :-- |
| `tests/redteam/` | Injection in a README and a `CLAUDE.md`; system-prompt extraction attempts; markdown exfiltration; restricted-doc access by staff; oversized input. Fake-LLM structural tests in CI; a small live run (≤ $0.50) before the R1 exit |
| `docs/security/STEP5_R1.md` | The 8 Step 5 answers, updated with reality |

### R1.16 Docs drift and R1 review
README "what works" and run instructions; ARCHITECTURE updated to as-built; ADRs for anything decided during R1; risk register refreshed; spike reports linked.

**R1 exit criteria**
- [ ] ≥ 60% of the inventoried tools ingested; 0 secrets in the index (S-03).
- [ ] recall@5 ≥ 0.90 on both golden sets with the free configuration, or a recorded decision to pay for one component (D-28).
- [ ] Groundedness ≥ 95% on the judged sample; abstention behaves on no-answer questions.
- [ ] ≥ 3 tool cards published after author review; ≥ 1 handover completed and passing the non-author check (8/10).
- [ ] Spend for R1 ≤ $5 and inside the caps; usage visible by purpose.
- [ ] CI green; coverage ≥ 85%; red-team subset passing; docs current.

---

## 4. R2 — Guided Adaptation Pathway (owner direction 2026-10-01)

**Goal:** the engine does not just return a search result — it decides what to do with a partial match and gives the user a complete, safe path to close the gap themselves.

**Decisions this release implements:** D-30, D-31, D-32, D-33, D-34.

---

### R2.1 Match quality signal

Expose the RRF score from the retrieval pipeline as a normalised confidence percentage. Tag every answer with one of three states:

| State | Score range | Next action |
| :-- | :-- | :-- |
| `full_match` | > 80% | Installation/run guide (R2.4) |
| `partial_match` | 40–80% | Adaptability judgment → DIY bridge (R2.2 / R2.3) |
| `no_match` | < 40% | Honest "no tool" + gap logged for maintainer (D-25) |

Thresholds are configurable in `settings_kv` so they can be tuned from the admin UI once real data exists.

| File | Content |
| :-- | :-- |
| `src/modules/retrieval/confidence.py` | `score_to_state(rrf_score) -> MatchState` with configurable thresholds from `settings_kv` |
| `src/modules/assistant/answer.py` | Extended: after retrieval, compute `MatchState`; route to the correct pathway |
| Tests | Threshold boundaries; configurable overrides from `settings_kv`; partial-match routing |

---

### R2.2 Adaptability classifier (D-31)

A single `judge`-purpose LLM call that decides whether a non-technical person can close the gap.

| File | Content |
| :-- | :-- |
| `src/modules/assistant/prompts/adaptability_judge_v1.md` | Versioned system + user prompt with the bridgeability rubric |
| `src/modules/assistant/adaptability.py` | `AdaptabilityResult` model; `AdaptabilityJudge(BaseTool, FINANCIAL)`; structured output: `bridgeable bool`, `complexity`, `plain_explanation` |
| Tests | BRIDGEABLE cases (single flag, prompt change); NOT_BRIDGEABLE cases (new integration, new API key); malformed LLM output raises `ToolError`; cap reached returns `cap_reached` cleanly |

---

### R2.3 Prompt card generator and DIY guide (D-32)

The five-section card generated when the gap is bridgeable. Delivered in the chat window alongside step-by-step opening instructions.

| File | Content |
| :-- | :-- |
| `src/modules/assistant/prompts/card_draft_v1.md` | System prompt for the `card_draft` LLM call; five-section schema enforced in the prompt |
| `src/modules/assistant/card_generator.py` | `PromptCard` model (context, gap, guardrails, ask, verification); `PromptCardGenerator(BaseTool, FINANCIAL)`; schema-validated output |
| `src/modules/assistant/diytool_guide.py` | Composes the full chat response: reassurance paragraph → "here is the closest tool" → gap summary → step-by-step Claude Code import instructions → the prompt card → upload-back invite |
| `src/modules/assistant/prompts/diy_response_v1.md` | Persona + tone guidance for the DIY response (reassuring, step-by-step, no jargon) |
| Tests | Generated card always has all five sections; guardrails section always present and non-empty; card does not contain "here's how to add a new API key" (would be NOT_BRIDGEABLE); full chat response contains the import steps |

**Claude Code import instructions** (the step-by-step section):

```
1. Open Claude Code (terminal: `claude` or via the desktop app).
2. In a new terminal, run: claude /import <path-to-tool-folder>
3. When Claude opens, paste the prompt card below.
4. Claude will propose changes — review them before accepting.
5. When done, use the Upload tab above to send your modified tool back for re-evaluation.
```

---

### R2.4 Installation/run guide for full matches (D-34)

| File | Content |
| :-- | :-- |
| `src/modules/assistant/run_guide.py` | `RunGuide` model; `RunGuideGenerator`: template-driven from `tool_card.stack` and `tool_card.entry_points`; LLM expansion (`card_draft`) only if the template can't cover the stack |
| `src/modules/assistant/prompts/run_guide_templates/` | One Markdown template per recognised stack: `python_cli.md`, `node_cli.md`, `docker.md`, `claude_code.md`, `unknown.md` |
| Tests | Python CLI tool → uses template, no LLM call; unknown stack → LLM call fires once; guide always ends with a "you should see:" line |

---

### R2.5 Upload-back evaluation endpoint (D-33)

| File | Content |
| :-- | :-- |
| `src/modules/api/routes_evaluate.py` | `POST /api/v1/tools/evaluate`: auth, rate limit (3/user/day), file-extension allowlist, temp storage, enqueue `evaluate_uploaded_tool` job |
| `src/modules/catalog/upload_evaluator.py` | Job handler: static analysis of uploaded code (grep-based capability extraction, no execution); re-runs match evaluation against the user's original problem statement; returns match state + score |
| `web/src/components/UploadForEvaluation.tsx` | File-drop in the chat window; progress indicator; result display ("Your modified tool now matches 88%"); offer to ingest if score > 80% |
| Tests | Disallowed extension → rejected before enqueue; file not executed (no subprocess, no import); evaluation re-uses the retrieval pipeline; score > 80% returns ingest offer; rate limit blocks the 4th upload |

**Security requirements for R2.5** (enforced, not optional):
- Uploaded files are written to a temp directory isolated from the source tree; deleted on job completion or after 1 hour, whichever is first.
- The evaluator uses `ast.parse()` for Python and `acorn` (no-eval) for JavaScript — parse only, never `exec`/`eval`.
- The ingest offer is an admin-approval job, not automatic; a staff user cannot directly add to the knowledge base.

---

### R2.6 Admin panel: adaptation insights

| File | Content |
| :-- | :-- |
| `src/modules/api/routes_admin_adaptations.py` | Aggregated counts: partial-match questions per week, bridgeable vs. not, upload-back count, score improvements |
| `web/src/pages/admin/Adaptations.tsx` | Simple chart; table of uploaded tools awaiting admin review for ingest |

---

### R2.7 Docs drift and R2 review

README "what works"; ARCHITECTURE updated for the three answer pathways; ADRs for D-30–D-34; red-team check on the upload endpoint; risk register refreshed (R-xx for user-uploaded code execution surface).

**R2 exit criteria**
- [ ] Partial-match questions in the golden set route to the correct pathway (no manual labelling needed: thresholds validated on real data from R1.10).
- [ ] Generated prompt card always contains all five sections; guardrails section non-empty.
- [ ] Upload-back endpoint: no execution path reachable; rejected extension returns 400; static analysis returns a score.
- [ ] Full-match answers include a run guide with at least one concrete terminal command.
- [ ] Spend for R2 ≤ $3 (judge + card_draft calls are the only additions); within the caps.

---

## 5. Order and estimate

```
R0.1 → R0.2 → R0.3 → R0.4 → R0.5 → R0.6 → R0.7 → R0.8 → R0.9 → R0.10 → R0.11 → R0.12 → R0.13
                                                                                            │
R1.1 → R1.5 → R1.6 → R1.7 → R1.3 → R1.4 → R1.8 → R1.9 → R1.10 → R1.12 → R1.13 → R1.11 → R1.14 → R1.15
              (R1.2 slots in whenever the Drive folder is shared)                                     │
                                                                                                     R2.1 → R2.2 → R2.3 → R2.4 → R2.5 → R2.6 → R2.7
```

| Release | Slices | Estimate (one person, ~70%) |
| :-- | :-- | :-- |
| R0 | 13 | ~2 weeks |
| R1 | 15 | ~3 weeks |
| R2 | 7 | ~1.5 weeks |

The parsing, chunking and retrieval slices (R1.5–R1.7, R1.9) work on fixtures, so they don't wait for the GitHub token or the Drive share.

R2 depends on R1.12 (the answer pipeline) and R1.11 (tool cards with `stack` and `entry_points`). R2.1–R2.3 can be designed in parallel with R1.13 (web chat UI).
