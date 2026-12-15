# AnFlow — 4 Phiên `/goal` Triển khai Chuẩn Production

> **[Historical Archive — Milestones 1–4 Completed]:** Tài liệu này lưu lại 4 prompt `/goal` ban đầu của V1 (Milestones 1–4). Kiến trúc và giao diện hiện tại đã tiến hóa sang **2-tab AI-first PWA**, **Conversational Onboarding**, **ADR-001** (bỏ `batch_screenshot`, thay bằng Universal Statements + Verifier) và **ADR-002** (Copilot v2.1). Xem tài liệu sống hiện hành tại [`docs/ARCHITECTURE.md`](ARCHITECTURE.md), [`DESIGN.md`](../DESIGN.md), [`ADR-001`](adr/ADR-001-universal-ingestion-and-semantic-resolution.md) và [`ADR-002`](adr/ADR-002-copilot-v2-architecture.md).

> **Cách dùng:**
> 1. Mở **một session Antigravity mới** trong workspace `/Users/user/Development/personal-finance-agent`.
> 2. Gõ `/goal` và dán nguyên nội dung **Phiên tương ứng** bên dưới (làm tuần tự Phiên 1 → 2 → 3 → 4).
> 3. Sau khi mỗi phiên hoàn tất, dành 15–30 phút chạy thử thực tế (nhất là với ảnh PayPay/Suica/VCB/MoMo & email thật của bạn), review code và `git commit` sạch từng milestone để lịch sử Git đẹp cho portfolio.

---

## Phiên `/goal` #1 — Foundation + Pillar 1 (Privacy Gate & Self-Healing Multimodal Ingestion)

```text
/goal
Read `docs/ARCHITECTURE.md` thoroughly first — it is our Single Source of Truth for **AnFlow**.

Execute **Milestone 1: Monorepo Foundation, Database Schema + RLS, Local Privacy Gate, LiteLLM Gateway, and Pillar 1 (Self-Healing Declarative Template Engine + Multimodal Extraction)**.

### Scope to Build (Strictly Milestone 1)
1. **Monorepo & Local Infrastructure:**
   - Initialize clean git-friendly structure (`backend/`, `evals/`, `workers/`, `.gitignore`, `.env.example`, `docker-compose.yml`).
   - CRITICAL in `.gitignore`: Explicitly ignore `evals/datasets/raw_staging/` and `evals/datasets/private_holdout/` from Day 1 so real bank emails/screenshots can NEVER be accidentally committed to Git.
   - `backend/` using Python 3.12+, `uv` or `pyproject.toml`, FastAPI, SQLAlchemy 2.0 (async), Alembic, Pydantic v2, Ruff, mypy, pytest.
   - `docker-compose.yml` running `postgres` (`pgvector/pgvector:pg16`) and `backend` cleanly.
2. **PostgreSQL Schema, `pgvector`, and Row-Level Security (RLS):**
   - Create Alembic migrations for ALL core tables defined in `docs/ARCHITECTURE.md` Section 5 (`users`, `accounts`, `categories`, `transactions`, `parser_templates`, `category_memory`, `user_rules`, `recurring_obligations`, `fx_rates_daily`, `ingest_jobs`).
   - Enable `pgvector` extension, create vector index on `category_memory.embedding`, seed default multilingual categories (`EN`/`VI`/`JA`), create PostgreSQL `readonly_agent` role, and enforce strict **RLS tenant isolation policies** on every user-owned table using `app.current_user_id`.
   - Implement an async DB session helper that sets `SET LOCAL app.current_user_id = :uid` cleanly.
3. **Local Privacy & Security Gate (`backend/app/privacy/`):**
   - **OTP & Auth Dropper:** Detect and drop OTP / 2FA / password reset emails across `VN`/`JP`/`EN`.
   - **Email Forwarding Verification Interceptor:** Detect forwarding confirmation emails from Gmail (`forwarding-noreply@google.com`), Proton Mail, and Outlook/iCloud, extract confirmation URL/code to update user onboarding state, and drop the raw payload.
   - **Deterministic Local PII Scrubber:** Mask full bank account numbers, card numbers (keep last 4 as `[CARD_XXXX]`), phone numbers, delivery addresses, and personal emails across VN/JP/US formats BEFORE any LLM call or log.
   - **Untrusted Input Guard:** Explicit untrusted-data framing and basic prompt-injection heuristics/logging.
4. **LLM Gateway (`backend/app/llm/`):**
   - Implement provider-agnostic gateway via `LiteLLM` supporting Gemini Flash (Tier 1 Multimodal), Gemini Pro/Claude Sonnet (Tier 2), OpenAI fallback, multilingual embeddings, optional BYOK/Ollama config, and Langfuse callback hooks (gracefully no-op if Langfuse keys are unset).
   - Provide clean mock/deterministic test double support so unit/integration tests run offline at $0 without requiring live API keys.
5. **Pillar 1 — Self-Healing Declarative Template Engine & Multimodal Extractor (`backend/app/ingestion/`):**
   - Strict `ExtractedTransactionBatch` Pydantic v2 schema.
   - **Declarative Template Engine** (JSON spec with CSS/XPath selectors + named regexes + currency/date normalizers — NEVER use `eval()` or `exec()`).
   - Full lifecycle state machine: `candidate` -> `shadow` (parallel validation against LLM for 2–3 hits) -> `active` ($0, <20ms) -> `degraded` (automatic fallback to Tier 2 LLM + re-synthesis on bank HTML drift).
   - **Unified Multimodal Extractor:** Support Email HTML, **Batch Screenshot History** (8–15 transactions from 1 image of PayPay/PASMO/Suica/VCB/MoMo), paper receipts, 3s mixed VN/JP/EN voice audio, quick-text, and CSV/PDF upload (**with automatic `Shift-JIS`/`cp932` & `UTF-8-SIG` detection** for MUFG/PayPay Japanese CSV exports).
   - **Ingestion API (`backend/app/api/ingest.py`):** HMAC-verified webhook endpoint for Cloudflare Email Workers + local `/api/v1/ingest/mock-email`, `/api/v1/ingest/multimodal`, and `/api/v1/ingest/statement` endpoints with Zero Raw-Email Retention.

### Explicit Out-of-Scope for Milestone 1
- Do NOT build the Next.js frontend yet (Milestone 3).
- Do NOT build Entity Resolution, Active-Learning Memory, or LangGraph Agent yet (Milestone 2).

### Definition of Done (Must Verify Before Finishing)
- `docker compose up -d postgres` starts cleanly and `alembic upgrade head` succeeds idempotently.
- Comprehensive `pytest` suite passes 100%, including:
  - RLS tenant isolation test proving User A cannot query User B's rows under `readonly_agent` or app session.
  - PII Scrubber & OTP Dropper & Gmail verification interceptor tests on realistic VN/JP/US email samples.
  - Declarative Template full lifecycle test: Unseen email -> LLM extract + candidate synth -> Shadow validation -> Promotion to `active` -> HTML Drift triggers automatic degradation & self-healing recovery.
  - Multimodal batch extraction contract tests (including multi-currency split `"trưa ăn ramen 1100 yên, chuyển mẹ 5 triệu"`).
- `ruff check` and `mypy` pass with zero errors.
```

**Checklist giữa Phiên 1 & Phiên 2 (15 phút):**
- Chạy `pytest` kiểm tra toàn bộ test xanh.
- Thử nạp thử 1–2 mẫu email giả lập / ảnh lịch sử qua Swagger UI (`http://localhost:8000/docs`) với Gemini API Key miễn phí của bạn.
- `git init && git add . && git commit -m "feat: foundation, postgres RLS, privacy gate, and self-healing extraction pipeline"`

---

## Phiên `/goal` #2 — Pillars 2, 3, 4 (Entity Resolution, Active Memory, Cash-Flow Ledger & LangGraph Agent)

```text
/goal
Read `docs/ARCHITECTURE.md` and inspect the existing `backend/` codebase built in Milestone 1.

Execute **Milestone 2: Pillar 2 (Entity Resolution & Multi-Currency Dedup), Pillar 3 (Personalized Active-Learning Memory & HITL), Multi-Currency Cash-Flow Ledger (Safe-to-Spend & Guilt-Free Reconciliation), and Pillar 4 (LangGraph Deterministic Financial Agent + Safe SQL + Proactive Worker)**.

### Scope to Build (Strictly Milestone 2)
1. **Pillar 2 — Cross-Account Entity Resolution & Multi-Currency Dedup (`backend/app/intelligence/resolution.py`):**
   - Stage 1: Deterministic candidate blocking by `user_id`, time window, and exact/FX-adjusted amount band (+/-5% fee tolerance for cross-currency transfers).
   - Stage 2: Semantic / Tier 1 LLM tie-breaker only for ambiguous pairs.
   - Handle: (a) Receipt + Bank/Card merge (`status = merged_duplicate`, `primary_tx_id`, preserving richer merchant/item metadata), (b) Batch screenshot/CSV vs. existing email idempotent dedup (e.g., PayPay CSV/screenshot + PayPay Card email), (c) Cross-currency internal transfers (e.g., Wise JPY -> VCB VND) and domestic repayments/top-ups (e.g., MUFG -> PayPay Card repayment or MUFG/PayPay Card -> PayPay/PASMO charge) via shared `transfer_group_id` and `tx_type = 'transfer'`.
2. **Pillar 3 — Personalized Active-Learning Categorizer & HITL (`backend/app/intelligence/memory.py`):**
   - 3-tier cost-ordered classifier: User explicit rules ($0) -> `pgvector` multilingual cosine similarity memory ($0 LLM) -> Tier 1 LLM fallback with confidence calibration.
   - Confidence `< 0.80` routes transactions to `status = 'needs_review'` (HITL inbox).
   - HITL API (`backend/app/api/hitl.py`): List pending items, 1-tap confirm/edit category or transfer link -> immediately updates `category_memory` vector + auto-suggests creating a `user_rule` when >= 2 consistent corrections occur.
3. **Multi-Currency Cash-Flow Ledger & Safe-to-Spend (`backend/app/ledger/`):**
   - Daily FX rate service (`fx_rates_daily`) with free public FX provider + cached fallback + exact `Decimal` math (never float for money!).
   - Deterministic **Safe-to-Spend** calculator: `(Current Liquid Balances - Upcoming Confirmed Recurring Obligations - Monthly Savings Target)` per remaining day & week in user's `base_currency`, excluding `transfer` and `merged_duplicate` rows from spending totals.
   - **Guilt-Free Reconciliation** endpoint: User submits actual account/cash balance -> computes drift and inserts a clean `tx_type = 'adjustment'` (`Unlogged Cash / Drift`) record without corrupting category budgets.
   - Wire full end-to-end ingestion pipeline: `Ingest -> Privacy Gate -> Extraction -> Entity Resolution -> Active Memory -> Ledger/HITL`.
4. **Pillar 4 — LangGraph Deterministic Financial Agent (`backend/app/agent/`):**
   - Explicit LangGraph State Machine (`router_node -> typed_tools_node | safe_sql_node -> synthesizer_node`, with bounded retries and full Langfuse trace metadata).
   - **Typed Deterministic Tools (80% queries, 0% LLM arithmetic):** `calculate_safe_to_spend`, `get_spending_breakdown`, `detect_recurring_subscriptions`, `detect_spending_anomalies`, `reconcile_account_balance`.
   - **Sandboxed Read-Only Text-to-SQL Tool (20% ad-hoc queries):**
     - `sqlglot` AST validator allowing ONLY single `SELECT` over whitelisted tables/views (strictly rejecting DML, DDL, CTE writes, `pg_catalog`, `information_schema`).
     - Executes via PostgreSQL `readonly_agent` role inside `SET TRANSACTION READ ONLY` + `SET LOCAL app.current_user_id = :uid` (enforcing RLS) + `statement_timeout = '3000ms'` + enforced `LIMIT <= 100`.
     - Up to 2 bounded SQL self-repair attempts.
   - **Proactive Background Worker (`backend/app/workers/`):** Postgres-backed async job queue (`ingest_jobs`) + periodic Ghost Subscription Hunter & Weekly Guilt-Free Digest generator.
5. **Auth & REST APIs (`backend/app/api/`):**
   - Clean JWT / Google OAuth-ready auth + Dev/Sandbox token support, full REST endpoints for Ledger, Accounts, Safe-to-Spend, HITL, Recurring Obligations, and Agent Chat (with streaming or structured trace payload).

### Explicit Out-of-Scope for Milestone 2
- Do NOT build the Next.js frontend yet (Milestone 3).

### Definition of Done (Must Verify Before Finishing)
- All `pytest` unit + integration tests pass 100%, including:
  - Entity resolution tests: Grab+Visa merge, Wise JPY->VND transfer linking, negative near-duplicate test (two distinct coffees 20 minutes apart MUST NOT falsely merge).
  - Active-learning test proving repeated user HITL feedback shifts subsequent identical/similar transactions from LLM fallback to `pgvector`/rule auto-confirm at $0 LLM cost.
  - Exact `Decimal` Safe-to-Spend & Guilt-Free Reconciliation accounting tests across mixed `JPY` + `VND` accounts.
  - Safe SQL security tests: AST blocks `DROP`/`DELETE`/`UPDATE`/`INSERT`/`pg_catalog`; RLS proves even a crafted `SELECT * FROM transactions` without `WHERE` ONLY returns the active user's rows.
  - End-to-end pipeline test from mock email -> ledger -> LangGraph Agent query returning exact grounded numbers.
- `ruff check` and `mypy` pass cleanly.
```

**Checklist giữa Phiên 2 & Phiên 3 (20 phút):**
- Test thử chuỗi đầy đủ qua API: nạp email giả lập + ảnh lịch sử PayPay/VCB + hỏi Agent bằng tiếng Việt trộn Nhật (*"Tuần này mình còn được tiêu an toàn bao nhiêu yên?"*).
- `git add . && git commit -m "feat: entity resolution, pgvector active memory, safe-to-spend ledger, and langgraph safe-sql agent"`

---

## Phiên `/goal` #3 — Next.js Mobile-First PWA (Nothing Aesthetic + Declarative UI) + Recruiter Sandbox + Cloudflare Worker

```text
/goal
Read `docs/ARCHITECTURE.md` AND `DESIGN.md` thoroughly, and inspect the existing `backend/` APIs (especially `backend/app/api/agent.py`, `backend/app/agent/graph.py`, `hitl.py`, `ledger.py`, `ingest.py`) built in Milestones 1 & 2.

Execute **Milestone 3: Minimalist 3-Screen Mobile-First Next.js PWA (Nothing Phone-inspired aesthetic + Lightweight Declarative Generative UI + `shadcn/ui` + `vaul`), Progressive Onboarding, 1-Click Recruiter Sandbox Mode, and Cloudflare Email Worker**.

### Scope to Build (Strictly Milestone 3)
1. **Backend Sandbox & Showcase Support (`backend/app/api/sandbox.py`):**
   - `POST /api/v1/sandbox/start`: Creates an isolated ephemeral demo user seeded with 90 days of realistic anonymized Tokyo (`JPY`: MUFG, PayPay, PayPay Card, PASMO, 7-Eleven) + Saigon (`VND`: VCB, Grab, Shopee, Cash) multi-currency transactions, accounts, recurring subscriptions, and 3 pending HITL items.
   - Showcase trigger endpoints:
     - `POST /api/v1/sandbox/simulate-drift`: Triggers a live sequence (unseen bank email -> template synthesis -> shadow validation -> active `$0` hit -> simulated bank HTML drift -> self-healing recovery) returning step-by-step latency, tier, and cost telemetry.
     - `POST /api/v1/sandbox/simulate-injection`: Triggers an Indirect Prompt Injection email attack and returns the sanitization + defense trace proving 0 ledger corruption.
   - Add an opt-in parse-error report endpoint (`POST /api/v1/ingest/report-parse-error`) accepting ONLY PII-scrubbed redacted snippets (never raw emails) and incrementing an aggregate telemetry counter.
2. **Next.js Mobile-First PWA (`frontend/`) — Strictly Following `DESIGN.md`:**
   - Stack: Next.js App Router, TypeScript, Tailwind CSS, `shadcn/ui` primitives, **`vaul`** (physical mobile bottom sheets), `lucide-react`, `next/font/google` (`Plus Jakarta Sans` + `Noto Sans JP` + `JetBrains Mono`), PWA `manifest.json` + icons.
   - **Aesthetic Contract (`DESIGN.md`):** Nothing OS × Calm Tokyo Fintech — Swiss-industrial monochrome matte Light + pure OLED Dark modes, subtle `.bg-dot-matrix` accents, razor-sharp `1px` hairline borders, mandatory `font-mono tabular-nums` on every financial figure, Nothing Signal Red (`#D71921`) strictly reserved for tiny live recording/telemetry/drift dots (NEVER scary red budgeting walls), ZERO purple/neon AI-slop gradients.
   - **Do NOT install heavy external chat UI frameworks** (no CopilotKit/openui/agent-chat-ui); instead build **6 lightweight Declarative Generative UI React components** mapped directly to Milestone 2's existing `AgentChatResponse` + SSE `/api/v1/agent/chat/stream` endpoint!
   - **Strictly 3 Core Screens** (honor Explicit Non-Goals — zero bloat):
     1. **`Flow` (Safe-to-Spend & Multi-Currency Feed):** Hero Safe-to-Spend card (`.bg-dot-matrix` backdrop, `JPY`/`VND` base switcher, `Reconcile Balance` trigger opening a `vaul` Guilt-Free Reconciliation sheet) + grouped hairline transaction feed (original + converted `tabular-nums`, `MERGED` & `TRANSFER` badges, tap row -> `vaul` detail sheet with opt-in **"Report Parse Error (Redacted Preview)"**).
     2. **`Capture` (Thumb-Zone Quick Capture & 1-Tap HITL Actionable Cards):** Thumb-zone capture pad (**Batch History Screenshot** for PayPay/PASMO/Suica/VCB/MoMo, **Hold-to-Talk 3s Voice** via MediaRecorder with live Nothing red pulse dot, **Receipt Photo**, **Quick-Text**, **CSV/PDF Statement**) + **Actionable Receipt/Transaction Cards** for pending HITL items (1-tap category pills + `Confirm` updating `pgvector` memory with instant mono toast feedback).
     3. **`Analyst` (Declarative Generative UI Chat & Auto-Forward Setup):** Connects to `POST /api/v1/agent/chat/stream` (SSE) displaying a live Nothing-style mono node pipeline (`● ROUTER → ● TOOL/SQL → ● SYNTHESIZER`) and deterministically rendering `AgentChatResponse` into our 6 typed Declarative UI blocks (`SafeToSpendBlock`, `InlineMiniBarChart`, `SubscriptionRadarCard`, `AnomalySignalCard`, `GroundedTableCard`, collapsible `ExecutionTracePill` showing SQL AST/RLS verification & `trace_id`). Includes collapsible **Progressive Onboarding / Auto-Forward Setup** supporting **Gmail (Free)** and **Proton Mail (Paid — with clear Gmail tip for Proton Free)**, region presets (`Japan`: MUFG/PayPay Card/Rakuten/SMBC/Amazon JP/Wise, `Vietnam`, `Both`), 1-tap copy filter, unique `u_xxx@ingest.anflow.app` alias, and auto-surfaced **"Confirm Email Forwarding"** banner.
   - **Landing / Auth Entry + 1-Click Recruiter Sandbox Mode:** Instant **"Launch Live Demo (No Sign-in)"** button + floating **`AI TELEMETRY`** pill opening a `vaul` **"AI Engineering Showcase"** drawer (*Simulate Bank Template Drift*, *Simulate Prompt Injection*, live Tier/Latency/Cost telemetry).
3. **Cloudflare Email Worker (`workers/cloudflare-email/`):**
   - Clean TypeScript Cloudflare Email Worker (`wrangler.toml`, `src/index.ts`) receiving inbound emails to `*@ingest.anflow.app`, parsing MIME safely, signing with HMAC-SHA256, and POSTing to FastAPI `/api/v1/ingest/email-webhook` with retry-safe error handling.
4. **Update `docker-compose.yml`:**
   - Ensure a single `docker compose up --build` starts Postgres + Backend + Frontend cleanly in under 2 minutes with working Sandbox Mode out of the box.

### Definition of Done (Must Verify Before Finishing)
- `backend` passes `pytest`, `ruff check .`, and `mypy app tests` (including new sandbox endpoints).
- `frontend` passes `npm run lint`, `npm run typecheck` (or `tsc --noEmit`), and `npm run build` with zero errors.
- `workers/cloudflare-email` passes TypeScript typecheck and unit tests for HMAC signing & alias extraction.
- Start the full stack locally and perform **Visual + Functional E2E Verification** on BOTH **Mobile (`390×844`)** and **Desktop (`1280×800`)** viewports (capturing and reviewing real screenshots against every item in `DESIGN.md` Section 6 Anti-AI-Slop Checklist):
  - 1-Click Recruiter Sandbox boots with 90 days of JPY+VND data and accurate Safe-to-Spend.
  - All 3 PWA screens, `vaul` bottom sheets, 1-tap HITL Actionable Cards, Guilt-Free Reconciliation, AI Analyst SSE stream + Inline Mini-Bar Chart + SQL Trace Pill, Simulate Template Drift, and Simulate Prompt Injection succeed with zero console/network errors and zero horizontal overflow on mobile.
```

**Checklist giữa Phiên 3 & Phiên 4 (20–30 phút):**
- Mở PWA trên điện thoại (qua IP LAN của máy Mac) thử bấm giữ ghi âm 3 giây, thả 1 ảnh lịch sử PayPay/VCB thật, test nút Reconcile và Sandbox Demo!
- `git add . && git commit -m "feat: 3-screen mobile-first PWA, recruiter sandbox showcase, and cloudflare email worker"`

---

## Phiên `/goal` #4 — 3-Layer Golden Eval Harness, Real MUFG `text/plain` Anonymizer & Template Fix, CI/CD Gates & Portfolio README

```text
/goal
Read `docs/ARCHITECTURE.md` and inspect the full `backend/`, `frontend/`, `workers/`, and `evals/` directories (especially `backend/app/ingestion/dom_fingerprint.py`, `backend/app/ingestion/template_synthesizer.py`, `backend/app/ingestion/template_engine.py`, `backend/app/api/ingest.py`, and `backend/app/api/sandbox.py`).

Execute **Milestone 4: Real-World `text/plain` Template Support (from real MUFG emails), 3-Layer Evaluation Harness (Format-Preserving Real Anonymizer + Targeted Synthetic/Adversarial Suite + Online Telemetry), GitHub Actions CI/CD, and Production-Grade Portfolio README**.

### Privacy & Secret Guardrails (STRICT — NEVER VIOLATE)
- `.env` (contains live `GEMINI_API_KEY` and Langfuse keys) and `evals/datasets/raw_staging/` (contains 5 real MUFG `.eml` files: 3 VISA Debit, 1 Bank Transfer, 1 OTP — all `text/plain`) are STRICTLY `.gitignore`d.
- NEVER print raw secrets from `.env` or raw personal PII (real names, email addresses, account/card numbers, phone numbers) from `evals/datasets/raw_staging/` into logs, tests, git commits, or chat output.
- Verify `evals/datasets/raw_staging/` and `evals/datasets/private_holdout/` remain 100% ignored by Git before finishing.

### Scope to Build (Strictly Milestone 4)
1. **Real-World `text/plain` Bank Email Support in Pillar 1 (Real MUFG Gap Fix):**
   - Currently `compute_dom_structure_hash()` in `backend/app/ingestion/dom_fingerprint.py` hashes all HTML-less emails to a constant `"plain_text_only"` string, and `TemplateSynthesizer.synthesize()` in `backend/app/ingestion/template_synthesizer.py` returns `None` when `body_html` is empty — which prevents real Japanese `text/plain` bank emails (like MUFG VISA Debit & MUFG Transfer) from synthesizing and promoting `$0` declarative templates.
   - Fix `dom_fingerprint.py` so when `body_html` is empty, it computes a deterministic structural hash from the normalized static line-label skeleton of `body_text` (e.g., stripping dynamic amounts/dates/merchant values so MUFG VISA Debit and MUFG Transfer produce distinct, stable hashes, while two MUFG VISA Debit alerts produce the same hash).
   - Extend `template_synthesizer.py` with `synthesize_from_plain_text()` (plus LLM fallback for `text/plain`) to synthesize and self-verify strictly declarative regex-only `TemplateSpec` JSON (ZERO `eval`/`exec`) targeting `body_text`.
   - Ensure full lifecycle (`candidate -> shadow -> active ($0, <20ms) -> degraded -> self-healing v2`) works identically for both HTML emails and `text/plain` emails, and add unit/integration tests in `backend/tests/test_template_lifecycle.py`.
2. **Layer 1 Tooling — Real-World Format-Preserving Anonymizer (`evals/tools/anonymize_eml.py`) & Processing the 5 Real MUFG `.eml` Files:**
   - Build a CLI utility reading raw `.eml` files from gitignored `evals/datasets/raw_staging/` that decodes Japanese/Vietnamese MIME encodings cleanly (`ISO-2022-JP`, `cp932`/`Shift-JIS`, `UTF-8`, `base64`, `quoted-printable`, RFC 2047 `Subject:` headers) while preserving 100% of real bank `text/plain` and/or `text/html` MIME structure, and applies format-preserving pseudonymization:
     - Replaces real names/emails/phones/addresses/branch/reference IDs with deterministic pseudonyms (`TARO YAMADA`, `NGUYEN VAN TEST`, `test.user@example.invalid`, `090-0000-0000`).
     - Replaces account/card numbers while keeping exact format (`0000123456`, `****9999`).
     - Applies deterministic seeded amount jitter (+/-17%) preserving exact currency/comma/decimal formatting (`1,280円`, `¥3,480`, `1,250,000 VND`).
     - Shifts timestamps uniformly (`-45 days`) preserving exact inter-transaction intervals for Entity Resolution.
     - Runs an automated **Zero-PII Leak Assertion** (built-in PII checks + `--sensitive-terms` CLI list/file) that aborts non-zero if any sensitive token survives in headers or body.
   - Supports generating scaffolded ground-truth JSON files and splitting outputs into public `evals/datasets/real_anonymized/` vs. gitignored `evals/datasets/private_holdout/`.
   - **Run `anonymize_eml.py` on the 5 real MUFG `.eml` files in `evals/datasets/raw_staging/mufg/`:**
     - Place **4 anonymized fixtures** (2 VISA Debit + 1 Transfer + 1 OTP) + ground-truth JSON in public CI `evals/datasets/real_anonymized/mufg/` (ONLY after Zero-PII Leak Assertion passes 100% and a final check confirms zero personal identifiers remain).
     - Place **1 anonymized VISA Debit fixture** + ground-truth JSON in gitignored `evals/datasets/private_holdout/mufg/` for unbiased holdout evaluation (`--include-private-holdout`).
   - Add thorough pytest unit tests for `anonymize_eml.py` (testing `text/plain` `ISO-2022-JP`/`UTF-8`, multipart HTML, format preservation, and Zero-PII Leak Assertion failure when a sensitive term leaks).
3. **Layer 1 Seed & Layer 2 Targeted Synthetic/Adversarial Datasets (`evals/datasets/`):**
   - Alongside the real anonymized MUFG fixtures in `evals/datasets/real_anonymized/mufg/`, seed clean realistic baseline fixtures prioritizing Japan (`PayPay`, `PayPay Card`, `PASMO`, `Rakuten Card`, `SMBC`, `Amazon JP`, `Wise`, `Uber Eats`) and Vietnam (`Vietcombank`, `Techcombank`, `MB`, `Grab`, `Shopee`, `MoMo`, plus Shift-JIS CSV samples, OTP/security traps, and Gmail/Proton forwarding verification emails) so CI runs self-contained out of the box.
   - Build `evals/datasets/synthetic_adversarial/`:
     - `template_drift.json`: 15+ mutated pairs (covering both HTML DOM mutations AND `text/plain` Japanese label-drift mutations) testing Self-Healing degradation & re-synthesis.
     - `multimodal_edge_cases.json`: 30+ batch history screenshot fixtures (`PayPay`/`PASMO`/`Suica`/`VCB`/`MoMo`), receipt fixtures, VN/JP/EN code-switched voice transcripts, and multi-currency quick-text.
     - `entity_resolution.json`: 40+ pairs covering Receipt+Card merges, Wise `JPY -> VND` FX transfers, MUFG -> PayPay Card repayments, PayPay/PASMO top-ups, refunds, and tricky negative near-duplicates.
     - `agent_sql_and_security.json`: 50+ multi-currency financial Q&A pairs + **20+ Indirect Prompt Injection** payloads hidden inside emails/merchants + cross-tenant RLS breakout attempts.
4. **Layer 3 — Online Production Eval Telemetry (`backend/app/api/metrics.py`):**
   - Add & register zero-PII aggregate telemetry endpoint (`GET /api/v1/metrics/eval-summary`) in `backend/app/main.py` reporting: Implicit User Correction Rate (edits vs. auto-accepted), Real Template Hit Rate & P50/P95 ingestion latency (Tier 1 vs. Tier 2), Day-1 vs. Day-30 Active-Learning accuracy curve, OTP dropped count, and opt-in redacted parse-error report counter (backed by existing `transactions` & `ingest_jobs`).
   - Add backend pytest coverage for `GET /api/v1/metrics/eval-summary`.
5. **Evaluation Engine & Metrics (`evals/metrics/` & `evals/run_evals.py`):**
   - Programmatic deterministic assertions matching `docs/ARCHITECTURE.md` Section 7 KPIs: Field F1 (email & multimodal), Template Hit Rate (including real anonymized MUFG `text/plain` promotion), Tier 1 P50/P95 Latency, Cost per 1k transactions, Dedup Precision/Recall & False-Merge Rate, Active-Learning Day-1 -> Day-30 lift, 0% Agent Arithmetic Error Rate, 100% RLS isolation & Indirect Prompt Injection block rate, plus optional LLM-as-a-Judge rubric.
   - CLI runner supporting:
     - `python -m evals.run_evals --mode offline` (`$0` deterministic CI regression gate)
     - `python -m evals.run_evals --mode live --include-private-holdout` (uses `.env` `GEMINI_API_KEY` + Langfuse with free-tier-friendly rate pacing/backoff so Gemini free tier does not fail on 429)
   - Outputs `evals/reports/latest.md` with structured benchmark tables and exits non-zero on regression failure.
6. **GitHub Actions CI/CD (`.github/workflows/`):**
   - `ci.yml`: Runs on every push/PR:
     - Backend: `uv run ruff check .`, `uv run mypy app tests`, `uv run pytest` (with `pgvector/pgvector:pg16` service container, running Alembic migrations + full suite including RLS, onboarding, sandbox, metrics, and `anonymize_eml.py` tests).
     - Frontend: `npm ci`, `npm run lint`, `npm run typecheck`, `npm run build`.
     - Cloudflare Email Worker: `npm ci`, `npm run typecheck`, `npm test`.
   - `evals.yml`: Runs `python -m evals.run_evals --mode offline` (with `pgvector/pgvector:pg16` service) on every PR, supports manual `workflow_dispatch` with `mode=live`, and uploads `evals/reports/latest.md` as a build artifact.
7. **Production-Grade Portfolio `README.md` (English):**
   - Hero summary, **1-Click Recruiter Sandbox** instructions, and 2-minute `docker compose up --build` quickstart.
   - Clean Mermaid System Architecture diagram.
   - **Engineering Trade-Off Analysis:** Why Email Auto-Forwarding + Batch Screenshots over Plaid/Google CASA OAuth; why Declarative JSON Templates (both HTML DOM & `text/plain` skeleton) over `eval()` Python; why Hybrid Typed Tools + RLS-Sandboxed SQL over pure Text-to-SQL; why Cash-Flow Ledger + Guilt-Free Reconciliation over strict Double-Entry/YNAB.
   - **3-Layer Evaluation Strategy & Real Benchmark Table:** Populated ONLY with actual measured results from `evals/run_evals.py` — clearly separating *(a) Offline CI Regression Suite*, *(b) Live Gemini 2.5 Flash Benchmark (including real anonymized MUFG + private holdout)* if live run succeeds, and *(c) Upcoming 31-User Beta Online Telemetry (TBD)*. NEVER fabricate numbers.
   - **Security & Privacy Architecture** (Local PII Scrubber, OTP Dropper, Zero Raw-Email Retention, Indirect Prompt Injection defense, PostgreSQL RLS, Format-Preserving Anonymizer).
   - **Honest Failure Analysis & Lessons Learned:** Document real concrete issues caught during development (e.g., how real MUFG `text/plain` emails exposed Milestone 1's HTML-only template synthesis gap; iOS/mobile Safari MediaRecorder & hold-to-talk event conflicts; UTC vs. JST date-grouping drift; false-merge boundaries on near-duplicate konbini purchases).

### Definition of Done (Must Verify Before Finishing)
- Run `anonymize_eml.py` on the 5 real MUFG `.eml` files in `evals/datasets/raw_staging/mufg/`, verify Zero-PII Leak Assertion passes 100%, and verify `git status --short` shows ZERO files from `.env`, `raw_staging/`, or `private_holdout/`.
- Run `python -m evals.run_evals --mode offline` and verify all datasets load, pass regression thresholds, and generate `evals/reports/latest.md`.
- If `GEMINI_API_KEY` is present in `.env`, also run a rate-limited live benchmark (`python -m evals.run_evals --mode live --include-private-holdout`) and record real measured live numbers (with date/model tag) in `README.md` (if free-tier quota blocks full live run, document the exact measured live subset cleanly without fabricating anything).
- Run full backend (`uv run ruff check .`, `uv run mypy app tests`, `uv run pytest`), frontend (`npm run lint`, `npm run typecheck`, `npm run build`), and Cloudflare worker (`npm run typecheck`, `npm test`) matching `.github/workflows/ci.yml` — all 100% green.
- Verify `README.md` contains zero fabricated metrics, zero personal PII, and accurate commands matching the actual repo.
```

**Bước sau Phiên 4 — Deploy & Onboard 31 Bạn bè (Nhật + VN):**
1. Chạy `python -m evals.run_evals --mode live` với Gemini API Key thật để ghi số liệu benchmark LLM thực tế vào `README.md`.
2. Mua domain riêng (~$10–$12/năm) → deploy Cloudflare Email Worker, Neon/Supabase, Railway (FastAPI), Vercel (PWA).
3. Dogfood 1–2 tuần trên chính bạn → mời 5–10 bạn thân (Nhật + VN) → mở lên 30 bạn bè → cập nhật số liệu vận hành thực tế (retention, template hit rate, chi phí thực tế/user) vào `README.md` & CV!
