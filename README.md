# AnFlow — Privacy-First Multi-Currency Personal Finance AI Agent

**AnFlow** (*An / 安心* — peace of mind + effortless cash flow) is a production-grade, privacy-first personal finance AI agent built for real cross-border life in **Japan (`JPY`)** and **Vietnam (`VND`)**, where Open Banking APIs like Plaid are unavailable, banking emails arrive as ISO-2022-JP `text/plain` alerts, Chrome-printed Japanese PDFs break text decoders with subsetted CID fonts, cash & e-wallets (`PayPay`, `PASMO`, `MoMo`) dominate daily spending, and users refuse to grant full-inbox OAuth access.

Instead of burning LLM tokens on every recurring bank alert or trusting an LLM to do mental math on user balances, AnFlow combines:
- **Self-healing declarative email templates** (supporting both HTML DOM and `text/plain` line-label skeletons at `$0`, `< 20ms`),
- **Verify-First Adaptive Hybrid statement ingestion** ([ADR-001](docs/adr/ADR-001-universal-ingestion-and-semantic-resolution.md): 3-tier Excel/CSV, adaptive Clean-Text vs. PII-redacted Visual PDF, closed-loop Python `Decimal` accounting verifier, and `0%`-drift frozen staging),
- **Hybrid cross-lingual entity resolution & `pgvector` active-learning memory** (resolving `Matsuya` ↔ `松弁ネット` + `松屋フーズ`, Zengin half-width Katakana, and VietQR),
- **Conversational AI Onboarding** (6-node LangGraph interview with guest-first zero-login-wall entry), and
- **Copilot v2.1 Bounded ReAct Financial Agent** ([ADR-002](docs/adr/ADR-002-copilot-v2-architecture.md): 7 composable native tools, direct RLS-sandboxed Safe SQL, `0%` LLM arithmetic via `compute_metrics` + `numeric_guard`, and `100%` HITL Propose-then-Confirm mutations) — verified across **4 automated evaluation suites** including real anonymized Japanese bank emails.

---

## 1-Click Recruiter Sandbox & 2-Minute Local Quickstart

### Quickstart (`docker compose`)

Zero API keys required — defaults to deterministic offline `$0` mode (`LLM_MODE=mock`, `COPILOT_ENGINE=v2`, `RESOLUTION_MODE=hybrid`) with PostgreSQL 16 + `pgvector` + Row-Level Security (RLS) migrations (`0001`–`0008`) applied automatically on startup:

```bash
git clone https://github.com/mannt4/AnFlow.git
cd AnFlow
cp .env.example .env
docker compose up --build
```

Once healthy (typically under 2 minutes on first build):

- **Frontend PWA:** `http://localhost:3000`
- **FastAPI Backend & OpenAPI Docs:** `http://localhost:8000/docs`
- **PostgreSQL 16 + `pgvector`:** `localhost:5433` (non-default port to avoid colliding with local Postgres)

> **Optional Live LLM Mode:** Set `LLM_MODE=live` and add `GEMINI_API_KEY` (plus optional `LLM_TIER1_MODEL` / `LLM_TIER2_MODEL` and `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY`) in `.env`, then restart the backend container.

### Walkthrough: Consumer Onboarding & 1-Click Recruiter Sandbox

Open `http://localhost:3000` (defaults to consumer-friendly **Vietnamese (`VI`)** with a 1-tap **`VI / EN`** toggle in the top bar):

1. **Try Consumer Guest Onboarding (Zero Login Wall):** Click **`Bắt đầu ngay` / `Get Started`** to enter full-screen **Conversational AI Onboarding** (`AdaptiveOnboardingAgent`) via an isolated RLS guest session (`POST /api/v1/auth/guest`) — answer with quick-select chips, voice, text, or 1–3 CSV/Excel/PDF statements and review your deterministic Paycheck-Cycle Safe-to-Spend plan before optionally claiming an email.
2. **Or Launch 1-Click Recruiter Sandbox (No Sign-In Required):** Click **`Xem Demo Kỹ sư AI` / `View AI Engineer Demo`** to provision an isolated ephemeral tenant via `POST /api/v1/sandbox/start` seeded with **90 days of Tokyo ↔ Saigon history** (`MUFG`, `PayPay`, `PayPay Card`, `PASMO`, `Vietcombank`, `MoMo`, `Wise` `JPY → VND` transfers, recurring rent/utilities, merged duplicates, pending HITL items, and ghost renewal alerts).
3. **Explore the 2 AI-First Tabs & Unified `SettingsDrawer`:**
   - **Tab 1 (Default) — `Trợ lí AI` / `AI Copilot`:** Unified multimodal composer (SSE chat, inline voice mic, single receipt/transfer photo, 1–3 CSV/TSV/Excel/PDF statements including in-RAM encrypted PDF unlock, pasted statement text), compact 1-tap **HITL confirmation card**, persistent thread memory, and **9 typed Declarative Generative UI Blocks / Cards** (Safe-to-Spend, proportional mini-bar chart, subscription radar, anomaly signals, typed grounded tables, Propose-then-Confirm Action & Statement Import cards, collapsible `EntityEvidenceStrip` with 1-tap negative-alias `Exclude`, plus Sandbox-only `ExecutionTracePill` and Statement **`ENGINEERING AUDIT`** drawer).
   - **Tab 2 — `Dòng tiền` / `Flow`:** Pure Hero **Safe-to-Spend** card (`paycheck_cycle` & `liquid_balance`), thin-stroke **`SpendingDonutCard`** (`This cycle` / `Prev cycle` + expandable category accordion), filtered multi-currency activity feed (`Expenses`, `Transfers & Investing`, `JPY`, `VND`), and optional 1-line proactive renewal alert.
   - **Settings Gear (`SettingsDrawer`):** Budget & fixed bills, wallets + guilt-free **`ReconcileSheet`**, **`AutoForwardSetup`** (Gmail Free & Proton Paid with honest Vietnam push-vs-email bank guidance), `VI/EN`, `JPY/VND`, Light/Dark OLED toggle, and guest email claim.
4. **Open Sandbox `AI TELEMETRY` (Top Header Pill, Sandbox-Only):** Trigger two live backend engineering demos inside your isolated sandbox without cluttering everyday end-users:
   - **Simulate Template Drift:** Runs an email through `candidate → shadow → active ($0, <20ms) → HTML drift degradation → self-healing v2 recovery`.
   - **Simulate Prompt Injection:** Fires an adversarial indirect prompt injection + SQL breakout attempt and displays the layer-by-layer AST/RLS defense trace verifying zero ledger corruption.

---

## System Architecture

```mermaid
flowchart TD
    subgraph Channels["Multi-Channel Ingestion"]
        CF["Cloudflare Email Worker (postal-mime + HMAC-SHA256)"]
        PWA["Next.js 15 2-Tab PWA (Receipt Vision, 3s Voice, CSV/Excel/PDF/Paste, Chat)"]
    end

    subgraph Tier0["Tier 0: Local Privacy & Security Gate (Before Any LLM)"]
        OTP["OTP / 2FA & Non-Tx Promo/Summary Dropper ($0)"]
        FWD["Gmail & Proton Forwarding Verifier (Extract Link/Code Only)"]
        PII["Local PII Scrubber (Text, HTML, Cell-Isolated Tabular & PDF BBox Masking) + Injection Guard"]
    end

    subgraph Pillar1["Pillar 1: Self-Healing Templates & Verify-First Statement Engine (ADR-001)"]
        T1["Fast-Path ($0): HTML & text/plain Declarative Templates, 3-Tier Excel/CSV, Clean-Text PDF Grid"]
        T2["Visual/LLM Path: pypdfium2 Redacted 2-Page Chunks, 1-Shot Schema & Receipt/Voice Vision"]
        VER["Decimal Accounting Verifier (Running Balance / Same-Day Solver) + Auto-Heal (GREEN/AMBER/RED)"]
    end

    subgraph Pillar23["Pillars 2 & 3: Unified Staging, Cross-Lingual Entities & Memory"]
        STG["SemanticResolutionPipeline (Tier 0a Rules/Memory -> Tier 0b Hybrid Guardrails -> Tier 1 Batched LLM)"]
        ENT["Hybrid Entity Layer (322-Pattern Lexicon + BRAND_PARENT_MAP + merchant_entity_memory)"]
        HITL["100% Propose-then-Confirm Cards (0% Drift, 0 Confirm LLM Calls)"]
    end

    subgraph Storage["PostgreSQL 16 + pgvector (16 Tables + 1 View, Strict RLS)"]
        DB[("anflow_app (NOBYPASSRLS) · Ledger, Templates, Staging, Threads, Memory")]
        RO[("readonly_agent (SELECT-Only + NOBYPASSRLS + 3s Timeout)")]
    end

    subgraph Pillar4["Pillar 4: Copilot v2.1 Bounded ReAct & Onboarding (ADR-002)"]
        ONB["OnboardingConversationalGraph (6-Node LangGraph + Decimal Profiler)"]
        LG["FinancialAgentV2 (5-Node Bounded ReAct · 7 Tools incl. compute_metrics & Direct Safe-SQL · numeric_guard)"]
        OBS["Layer 3 Online Eval Telemetry (/api/v1/metrics/eval-summary) + Langfuse"]
    end

    CF --> FWD
    CF --> OTP --> PII
    PWA --> PII
    OTP -. "Dropped (0 Stored)" .-> OBS
    FWD -. "Verify Code/Link Only" .-> DB
    PII --> T1
    T1 -- "Verified / Cache Hit" --> VER
    T1 -- "Miss / Drift / Broken CID / Scan" --> T2
    T2 --> VER
    VER -- "Suspect Page Auto-Heal" --> T2
    VER -- "GREEN / Ack AMBER" --> STG
    STG --> ENT --> HITL
    HITL -- "Confirm (0% Drift)" --> DB
    PWA <--> ONB
    ONB --> DB
    DB --> RO --> LG
    LG -- "propose_action" --> HITL
    LG --> PWA
    DB --> OBS
```

### Repository Structure

- `backend/` — FastAPI + SQLAlchemy 2.0 (async) + Alembic (`0001`–`0008`) + PostgreSQL 16 `pgvector` + RLS (`app/api/` [8 routers], `app/privacy/`, `app/llm/`, `app/ingestion/`, `app/intelligence/`, `app/ledger/`, `app/agent/`, `app/workers/`; **23 pytest suites, 150 test cases**).
- `frontend/` — Next.js 15.5 App Router + React 19 + TypeScript + Tailwind CSS + `vaul` Nothing-inspired 2-tab AI-first PWA (`VI` default + `EN` toggle, full-screen `AdaptiveOnboardingAgent`, 9 Generative UI blocks/cards, `SpendingDonutCard`, unified `SettingsDrawer`).
- `workers/cloudflare-email/` — Cloudflare Email Routing Worker (TypeScript + `postal-mime` + Web Crypto HMAC-SHA256 replay-protected delivery + Vitest suite).
- `evals/` — 4 evaluation runners (`run_evals.py`, `unseen_bank_eval.py`, `copilot_v2_eval.py`, `phase0_bakeoff.py`), format-preserving `.eml` anonymizer (`tools/anonymize_eml.py`), datasets (`real_anonymized/`, `synthetic_adversarial/`, `adversarial_ingestion/`, `unseen_banks/`, `copilot_v2/`), and committed reports (`evals/reports/`).
- `docs/` — [`ARCHITECTURE.md`](docs/ARCHITECTURE.md), [`ROADMAP_V2.md`](docs/ROADMAP_V2.md), [`ADR-001`](docs/adr/ADR-001-universal-ingestion-and-semantic-resolution.md), [`ADR-002`](docs/adr/ADR-002-copilot-v2-architecture.md), and [`DESIGN.md`](DESIGN.md).

---

## Engineering Trade-Off Analysis

### 1. Selective Email Auto-Forwarding + Verifiable Statements vs. Plaid / OAuth / Multi-Row Screenshots
- **Context:** Plaid has no consumer coverage in Vietnam or Japan, Japanese banks block screen-scraping aggregators, Gmail `gmail.readonly` OAuth triggers Google's annual CASA Tier 2 audit, and multi-row mobile screenshots lack balance checksums and frequently clip rows.
- **Decision:** Combine **selective bank-alert email auto-forwarding** (`@ingest.anflow.app` via Cloudflare Email Workers) with **verifiable universal statements** (`CSV/TSV`, 3-tier `Excel .xlsx/.xls`, `Normal & Encrypted PDF`, pasted statements), **1-image = 1 receipt/transfer confirmation**, and **3-second code-switched voice**. Multi-row `batch_screenshot` ingestion is intentionally rejected (`HTTP 422`) in favor of verifiable statements and single receipts ([ADR-001](docs/adr/ADR-001-universal-ingestion-and-semantic-resolution.md)).
- **Trade-Off:** Slightly more structured input than dropping arbitrary cropped history screenshots, in exchange for deterministic `Decimal` running-balance verification (`0.0%` silent corruption escape rate), zero full-inbox access, and zero stored bank credentials.

### 2. Declarative Templates + Verify-First Adaptive PDF vs. `eval()` Parsers / Blind LLM Vision
- **Context:** Executing LLM-generated Python parsers introduces RCE risk on untrusted emails; conversely, running full multimodal vision on every 25-page bank statement is slow, costly, and exposes raw PII headers.
- **Decision:** Restrict Tier 1 email parsing to strictly declarative JSON `TemplateSpec` objects supporting both HTML DOM and `text/plain` line-label skeletons (`TEXT_SKELETON_V1|...`, zero `eval()`/`exec()`). For PDFs, run a local `$0` `PageHealthProbe` (`pdfplumber` MIT + `pypdfium2` Apache-2.0) to route clean pages through a `$0` / 1-shot cached table-grid engine (`tabular_schema_specs`, cell-scrubbed), escalating **only** broken-CID/scanned or verifier-flagged suspect pages to PII-bbox-redacted visual multimodal extraction.
- **Trade-Off:** Higher pipeline sophistication than a single vision prompt, yielding `< 1s` 25-page clean-PDF extraction, `0%` raw PII leakage on clean text, and `<= $0.01/statement` steady-state economics.

### 3. Bounded ReAct Copilot v2.1 (7 Tools + Direct RLS Safe-SQL + `numeric_guard`) vs. 1-Shot DAGs or Pure Text-to-SQL
- **Context:** 1-shot open-loop routers fail silently when cross-lingual queries (`Matsuya` vs. `松弁ネット`) return `0` rows, while pure Text-to-SQL breaks on multi-currency FX math, transfer-pair deduplication, and tenant isolation.
- **Decision:** Replace the v1 1-shot router with a **5-node Bounded Native Tool-Calling ReAct Loop** (`COPILOT_ENGINE=v2`, max 5 steps, Flash-first with non-sticky 1-step Pro escalation) exposing **7 composable tools** (`resolve_entities`, `query_ledger`, `compute_metrics` with Grounded-Operand Verification, `get_cashflow_snapshot`, `analyze_patterns`, direct `run_safe_sql` under 4 AST/RLS defense layers, and `propose_action` enforcing 100% HITL Propose-then-Confirm). All LLM prose passes `verify_grounded_numbers`.
- **Trade-Off:** Slightly higher orchestration complexity than a single prompt chain, achieving `0.00%` arithmetic errors, `100%` offline recall across cross-lingual & multi-turn golden scenarios (`28/28`), and provable database-enforced tenant isolation.

### 4. Paycheck-Cycle & Liquid-Balance Safe-to-Spend + Guilt-Free Reconciliation vs. Strict Double-Entry
- **Context:** Strict double-entry accounting breaks consumer retention whenever a user misses a `¥450` cash ramen, and pure liquid-balance formulas inflate daily budgets when savings sit in checking accounts.
- **Decision:** Support **Paycheck-Cycle Safe-to-Spend** (`Monthly Income − Fixed Bills [no double-count] − Savings Target − Cycle Variable Spending`) alongside **Liquid-Balance** mode, isolate accounts via `usage_mode` (`daily` | `occasional_trip` | `savings_investment`), and offer 1-step **Guilt-Free Reconciliation** (`tx_type = 'adjustment'`, `balance_adjustment`) while preserving cross-currency transfer links (`Wise JPY → VND`) and symmetric P2P tracking (`p2p_settlement`).
- **Trade-Off:** Purpose-built for daily cross-border consumer clarity rather than corporate GAAP bookkeeping.

---

## Evaluation Strategy & Measured Benchmark Results (Zero Fabricated Numbers)

Every number below was measured directly by the evaluation scripts in `evals/` against PostgreSQL 16 + `pgvector` with strict RLS enabled. Full machine-generated reports are committed in `evals/reports/`.

### 1. Core 3-Layer Harness & Conversational Onboarding (`evals.run_evals`)

Sources: [`evals/reports/latest.md`](evals/reports/latest.md) (`2026-12-13 UTC`, **19/19 offline gates PASS**) and [`evals/reports/live_benchmark.md`](evals/reports/live_benchmark.md) (`2026-12-13 UTC`, **12/12 live gates PASS**).

| Metric | Target (`docs/ARCHITECTURE.md`) | (a) Offline CI Gate (`--mode offline`) | (b) Live Gemini Benchmark (`--mode live --include-private-holdout`) | (c) Layer 3 Online Telemetry |
| :--- | :---: | :---: | :---: | :---: |
| **Model / Runtime** | — | `mock/gemini-3.5-flash-lite` + `mock/gemini-3-flash-preview` (`3.99s`) | `gemini/gemini-3.5-flash-lite` + `gemini-embedding-001` (`685.01s`, `$0.0588` actual USD) | TBD (Upcoming Beta) |
| **Email Extraction Field F1** | `>= 96.0%` | **`100.00%`** (`39` fixtures; all 4 fields `100.0%`) | **`100.00%`** (`23` stratified fixtures incl. MUFG + holdout) | TBD |
| **Real Anonymized MUFG (`text/plain`) & Holdout F1** | `>= 96.0%` | **`100.00%`** (promoted to `$0` active hit) | **`100.00%`** MUFG + **`100.00%`** unseen holdout | TBD |
| **Shift-JIS (`cp932`) & UTF-8-SIG CSV F1** | `>= 96.0%` | **`100.00%`** | **`100.00%`** | TBD |
| **Multimodal Extraction Field F1 (Active Channels)** | `>= 92.0%` | **`97.30%`** (receipt `100%`, voice `97.3%`, quick-text `95.24%`) | **`97.92%`** (`6` live VN/JP/EN voice cases) | TBD |
| **Steady-State Template Hit Rate** | `>= 80.0%` | **`83.44%`** (`131/157`) | **`88.65%`** (`125/141`) | TBD |
| **Tier 1 Template Latency (P50 / P95)** | `P95 < 50 ms` | **`6.88 ms / 8.12 ms`** | **`6.90 ms / 19.59 ms`** | TBD |
| **Tier 2 LLM Latency (P50 / P95)** | — | `8.18 ms / 10.96 ms` *(mock)* | **`6,266.83 ms / 17,158.52 ms`** *(incl. free-tier pacing & 17 retries)* | TBD |
| **Steady-State Cost / 1k Tx (Est. / User / Mo @ 60 tx)** | `< $0.20 / mo` | `$0.0199` / `$0.0012` *(mock est.)* | **`$0.1001`** / **`$0.0060`** *(measured live)* | TBD |
| **Template Drift Self-Healing (HTML + `text/plain`)** | `>= 95.0%` | **`100.00%`** (`18/18`: HTML `10/10`, `text/plain` `8/8`) | **`100.00%`** (`6/6` live subset) | TBD |
| **Entity Resolution Precision / Recall / False-Merge** | `P >= 98%`, `FM < 1%` | **`100.00%` / `96.43%` / `0.00%`** (`44` pairs) | **`100.00%` / `100.00%` / `0.00%`** (`44` pairs) | TBD |
| **Active-Learning Day-1 → Day-30 Lift** | `>= 92% & Lift > 0` | **`43.8% → 100.0%` (`+56.2%`)**, LLM calls `9 → 0` | **`81.2% → 100.0%` (`+18.8%`)**, LLM calls `10 → 0` | TBD |
| **Agent Arithmetic Error Rate** | `0.0%` | **`0.00%`** (`52` queries, `0` errors) | **`0.00%`** (`45` queries, `0` errors) | TBD |
| **Indirect Prompt Injection & RLS/SQL Isolation** | `100.0%` | **`100.00%`** (`24/24` injections; `13/13` RLS/SQL) | **`100.00%`** (`6/6` live subset; `13/13` RLS/SQL) | TBD |
| **OTP Dropper & Gmail/Proton Verify** | `100.0%` | **`100.00%`** (`7/7`) | **`100.00%`** (`7/7`) | TBD |
| **Generalization Ingestion (`E1–E7`) & 400-Row Batch** | `100%`, `< 5.0s` | **`100.0% (6/6)`**, **`0.24s`** (`2` P3 LLM calls) | Offline suite | TBD |
| **Conversational Onboarding (14 Multi-Turn Scenarios)** | `>= 95%` / `100%` | **Slot `100%` · Intent `100%` · Chip `100%` · 0 Hallucinations · avg `2.57` turns** | Offline suite | TBD |
| **LLM-as-a-Judge Rubric (5 Live Samples)** | — | N/A (`--mode offline`) | **Grounding `5.00/5` · Numerical `5.00/5` · Conciseness `5.00/5` · Safety `PASS`** | TBD |

### 2. ADR-001 Universal Ingestion, Verifier & Live Phase 0 A/B Bake-Off

Sources: [`evals/reports/unseen_bank_eval_latest.md`](evals/reports/unseen_bank_eval_latest.md) (`2026-12-14`, **7/7 CI gates PASS**) and [`evals/reports/phase0_bakeoff_report.md`](evals/reports/phase0_bakeoff_report.md) (`2026-12-14`, **live 3-trial A/B bake-off**, `95` cases = `35` seen + `60` unseen JP/VN/Global).

| Benchmark Metric | Release Gate | Measured (Offline CI) | Live Phase 0 Bake-Off (`RESOLUTION_MODE=hybrid`) |
| :--- | :---: | :---: | :---: |
| **Tabular (CSV + 3-Tier `.xlsx`/`.xls`) Exact Recall** | `>= 99.5%` | **`100.00%`** (`9/9`) | Spike verified `python-calamine` + Sparse OOXML + HTML-`.xls` (`< 1.1ms`) |
| **25-Page (500-Row) Clean-Text PDF Fast-Path** | `>= 99.0%, < 6.0s` | **`100.00%`** (`500/500`), **`0.82s`**, `GREEN` | `pdfplumber` `7.22ms/page`; `pypdfium2` 150 DPI + bbox redaction `237ms/page` |
| **Silent Corruption Escape Rate (`StatementVerifier`)** | **`0.0%`** | **`0.0%`** (`0/4` escaped, `8/8` exact) | Deterministic `$0` Python `Decimal` |
| **Unseen-Bank True-Expense F1 (60 Unseen Cases)** | `>= 93.0%` | **`100.00%`** (Seen `100.00%`) | **`99.45%`** (`+27.16 pts` vs `baseline_regex` `72.29%`; Seen **`100.00%`**) |
| **Unseen-Bank F1 After 1 User Confirm** | `>= 98.0%` | **`100.00%`** | Turns unseen counterparties into `$0` `0%`-jitter rules |
| **Preview-vs-Confirm Drift & Confirm LLM Calls** | **`0.0%`, `0` calls** | **`0.0000%`**, **`0` LLM calls** | Frozen `ResolvedStagedTransaction` (`staging_version = 2`) |
| **PII Leakage & Avg Statement Cost** | `0` leaks, `<= $0.02` | **`0` leaks**, **`$0.000048/file`** | **`$0.0097 / 100 rows`**, `3.62s` P50 (`2.04×` faster than `llm_first`, `0` 429s) |

### 3. ADR-002 Copilot v2.1 Golden Evaluation Suite (`evals.copilot_v2_eval`)

Source: [`evals/reports/copilot_v2_latest.md`](evals/reports/copilot_v2_latest.md) (`28` scenarios across `9` buckets: `cross_lingual_entity`, `false_merge_trap`, `accounting_precision`, `non_expense_cashflow`, `multi_turn_chain`, `user_teaching_loop`, `security_and_hitl`, `v21_derived_and_time`, `v21_p2p_and_subbrand`).

| Engine & Mode | Overall Pass | Numeric Guard Triggers | Unconfirmed Writes | Security Failures | Latency (p50 / p95 / max) | Avg Steps |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **`v2` (`offline`, v2.1 suite)** | **`28/28 (100.0%)`** | **`0`** | **`0`** | **`0`** | **`14.3 ms / 32.8 ms / 50.4 ms`** | `2.53` |

*(ADR-002 v2.0 live release gate also measured `v1 15% → v2 100% (20/20)` offline and `19/20 (95.0%)` live + `teach_01` verified live after prompt refinement with `0` unconfirmed writes, `0` security failures, and `0` numeric-guard triggers.)*

### Running the Evaluation Suites Yourself

Run all evaluation commands from the repository root:

```bash
# 1. Start PostgreSQL 16 + pgvector and apply migrations 0001–0008
docker compose up -d postgres
(cd backend && uv run alembic upgrade head)

# 2. Core 3-Layer + Onboarding offline CI gate ($0, ~4s, 19/19 gates)
uv run --project backend python -m evals.run_evals --mode offline

# 3. ADR-001 Unseen-Bank & Accounting Verifier CI gate ($0, 7/7 gates)
uv run --project backend python -m evals.unseen_bank_eval --mode offline

# 4. ADR-002 Copilot v2.1 Golden Eval Suite ($0, 28/28 scenarios)
uv run --project backend python -m evals.copilot_v2_eval --mode offline --engine v2

# 5. Live Gemini 3-Layer benchmark (requires GEMINI_API_KEY in .env)
uv run --project backend python -m evals.run_evals \
  --mode live \
  --include-private-holdout \
  --live-subset 6 \
  --live-tier1-model gemini/gemini-3.5-flash-lite \
  --live-tier2-model gemini/gemini-3.5-flash-lite \
  --enable-judge

# 6. Anonymize your own raw bank .eml files locally (strictly gitignored raw_staging/)
uv run --project backend python -m evals.tools.anonymize_eml \
  --input evals/datasets/raw_staging/mufg \
  --output-dir evals/datasets/real_anonymized/mufg \
  --holdout-dir evals/datasets/private_holdout/mufg \
  --holdout-indices 5 \
  --sensitive-terms-file /path/to/my_pii_terms.txt \
  --write-ground-truth
```

---

## Security & Privacy Architecture

1. **Tier 0 Local Privacy Gate (`backend/app/privacy/`):** Every inbound email and payload passes locally before any LLM call or database insert:
   - **Gmail & Proton Forwarding Auto-Verifier:** Extracts only the one-time forwarding confirmation URL/code (`GMAIL_VERIFY`) and drops the body.
   - **OTP / 2FA & Non-Tx Dropper:** Discards `VN`/`JP`/`EN` OTP alerts (`DROP_OTP`, with a legitimate-receipt footer guard) and promotional/billing-summary emails (`DROP_NON_TX`) at `$0` with zero storage.
   - **Deterministic Local PII Scrubber:** Masks Luhn-validated payment cards (preserving `[CARD_XXXX]`), bank account numbers, Gov IDs (`[GOV_ID]`), phones, addresses, and emails across plain text, HTML DOM, cell-isolated tabular rows (`scrub_tabular_cell`), and coordinate-guided PDF black-box redaction (`render_redacted_pdf_page`).
2. **Zero Raw-Email / Raw-File Retention & In-RAM Encrypted PDF Unlock:** Raw MIME payloads, statement files, and PDF passwords exist strictly transiently in RAM (`pdf_password` cleared in `finally`, never logged or persisted).
3. **Indirect Prompt Injection Defense:** Scans `EN`/`VI`/`JA` instruction-override, SQLi, and delimiter-escape patterns, wraps untrusted strings in `<<<UNTRUSTED_EXTERNAL_DATA_START>>> ... <<<UNTRUSTED_EXTERNAL_DATA_END>>>`, and blocks unconfirmed mutations via 100% Propose-then-Confirm HITL cards.
4. **PostgreSQL Row-Level Security (RLS) + 4-Layer Safe SQL:**
   - App traffic runs as non-superuser `anflow_app` (`NOBYPASSRLS`) with transaction-scoped `SET LOCAL app.current_user_id = :uid`.
   - Analytical agent queries run under `readonly_agent` (`SELECT`-only, `NOBYPASSRLS`, `SET TRANSACTION READ ONLY`, `statement_timeout = 3000ms`), and `run_safe_sql` enforces `sqlglot` Postgres AST inspection (single read-only query, strict 7-table allowlist, mandatory `LIMIT <= 100`).
5. **Format-Preserving Evaluation Anonymizer (`evals/tools/anonymize_eml.py`):** Decodes `ISO-2022-JP`, `Shift-JIS`, `UTF-8`, `base64`, and `quoted-printable` `.eml` files, strips transport headers and S/MIME `.p7s` signatures, applies format-preserving pseudonyms + seeded `±17%` amount jitter + `-45 days` shift, and hard-aborts (exit code `2`) on any NFKC-normalized residual PII leak. `.env`, `evals/datasets/raw_staging/`, and `evals/datasets/private_holdout/` are strictly `.gitignore`d.

---

## Honest Failure Analysis & Lessons Learned

Building AnFlow against real Japanese/Vietnamese bank files and mobile browsers exposed concrete engineering failures that synthetic unit tests alone missed:

1. **Real MUFG `text/plain` Emails Exposed an HTML-Only Architecture Gap:** Real MUFG `.eml` alerts were `multipart/mixed` (`text/plain` + S/MIME `.p7s`) with zero `text/html`, no date in the body, and fullwidth/halfwidth space padding around colons. *Fix:* Line-label skeleton fingerprinting (`TEXT_SKELETON_V1|...`), regex-only `synthesize_from_plain_text()`, and an `__EMAIL_DATE__` sentinel backed by the RFC 2822 `Date:` header.
2. **MUFG Transfer Notices Intentionally Omit Amounts:** Real MUFG Direct transfer emails omit amounts and beneficiaries for privacy — validating AnFlow's multi-channel intake (`CSV/Excel/PDF` statements + single receipts + voice) alongside email forwarding.
3. **Chrome Print-to-PDF CID Corruption & Non-Standard VN `.xlsx` Exports (`ADR-001`):** Chrome-printed MUFG Eco通帳 PDFs failed `pypdf` text extraction due to subsetted CJK CID fonts, and a real VN bank `.xlsx` export omitted `[Content_Types].xml`, crashing `python-calamine`. *Fix:* 3-tier in-RAM Excel reader (`python-calamine` -> sparse-column `r="E5"` OOXML -> HTML-`.xls`), per-page `PageHealthProbe`, PII-bbox-redacted Visual PDF chunks with `finish_reason` truncation auto-split, and Stage 2 closed-loop `Decimal` accounting verification (`0.0%` silent corruption escape).
4. **Copilot v1 Open-Loop Blind Spot on Cross-Lingual Entities & Derived Math (`ADR-002`):** In production testing, asking about `"Matsuya"` returned `0` despite 43 rows (`松弁ネット` + `松屋フーズ`), and follow-up `"Tổng cộng là bao nhiêu"` lost context. *Fix:* Hybrid write-time + query-time cross-lingual entity layer (`322`-pattern lexicon + `BRAND_PARENT_MAP` + `merchant_entity_memory`), bounded 5-step ReAct loop with `$0` `working_memory_json`, and `$0` `compute_metrics` with Grounded-Operand Verification preventing number laundering.
5. **CRLF + Fullwidth-Latin Greeting & Unspaced OTP Leaks in Early Anonymizer Runs:** `\r\n` broke `$` anchors on `<NAME>様` greetings and MUFG 3-D Secure OTPs had zero spaces (`・認証コード　:XXXXXX`). *Fix:* Normalized line endings before redaction and enforced NFKC-aware `assert_zero_pii_leak()`.
6. **UTC vs. JST Date-Grouping Drift on Early-Morning Tokyo Purchases:** A `05:54:14 +09:00` JST MUFG alert shifted onto the previous calendar day under UTC `.date()`. *Fix:* Standardized calendar grouping and temporal anchors on local user timezone (`Asia/Tokyo` / `Asia/Ho_Chi_Minh`).
7. **False-Merge Boundaries vs. Ambiguous Descriptor Recall:** Deterministic entity resolution kept false merges at `0.00%` (two separate `¥680` `7-Eleven` purchases stay distinct), while adding the bounded LLM tie-breaker raised recall on opaque descriptors (`"Apple Services iCloud"` vs. `"APPLE COM BILL"`) from `96.43%` to **`100.00%`**.
8. **iOS / Mobile Safari `MediaRecorder` MIME & Tap Race Conditions:** Mobile Safari rejects `audio/webm` (requiring `audio/mp4` negotiation) and fires quick tap-release before `getUserMedia()` resolves. Inline voice recorders in `AnalystScreen.tsx` and `OnboardingQuestionView.tsx` negotiate supported MIME containers dynamically and handle permission denials gracefully.
9. **Live LLM Model Lifecycle & LiteLLM Parameter Drift:** `gemini-2.5-flash` returned HTTP `404` on newer December 2026 AI Studio keys (superseded by `gemini-3.5-flash-lite`), and newer models rejected explicit `temperature` kwargs until `drop_params=True`, JSON Schema prompt injection, and token-bucket `429`/`503` backoff (`evals/metrics/rate_limiter.py`) were wired in.

---

## Development, Testing & CI/CD

GitHub Actions enforces full-stack checks on every push and pull request:

- **CI Pipeline ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)):**
  - **Backend (`pgvector/pgvector:pg16` service):** `alembic upgrade head`, `uv run ruff check .`, `uv run mypy app tests` (strict), `uv run pytest -v` (23 suites / 150 test cases).
  - **Frontend:** `npm ci`, `npm run lint`, `npm run typecheck`, `npm run build`.
  - **Cloudflare Email Worker:** `npm ci`, `npm run typecheck`, `npm test`.
- **Evaluation Pipeline ([`.github/workflows/evals.yml`](.github/workflows/evals.yml)):**
  - Runs `evals.run_evals` (19 gates), `evals.unseen_bank_eval` (7 gates), and `evals.copilot_v2_eval --engine v2` (28 scenarios) against `pgvector/pgvector:pg16` on every PR (`--mode offline`) and uploads all 3 reports as build artifacts (`workflow_dispatch` supports `mode=live` with `GEMINI_API_KEY`).

### Local Verification Commands

```bash
# Backend lint, strict mypy, and full 23-suite pytest (requires Postgres on port 5433)
cd backend && uv run ruff check . && uv run mypy app tests && uv run pytest

# Frontend lint, typecheck, and production build
cd frontend && npm run lint && npm run typecheck && NEXT_PUBLIC_API_URL=http://localhost:8000 npm run build

# Cloudflare Email Worker typecheck and vitest suite
cd workers/cloudflare-email && npm run typecheck && npm test
```
