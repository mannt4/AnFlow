# AnFlow — System Architecture & Engineering Blueprint

> **AnFlow** *(An / 安心 Anshin + Flow)* — Privacy-First, Multi-Currency AI Personal Finance Agent built for real cross-border life across **Japan (`JPY`) and Vietnam (`VND`)**, engineered as a production-grade AI systems architecture.
>
> **Architecture Decision Records:** [ADR-001 (Universal Ingestion & Semantic Resolution)](adr/ADR-001-universal-ingestion-and-semantic-resolution.md) · [ADR-002 (Copilot v2 / v2.1 Bounded ReAct & Cross-Lingual Entity Layer)](adr/ADR-002-copilot-v2-architecture.md)

---

## 1. Product Vision, Target Users & Explicit Non-Goals

### Target Real-World Users
* **Initial Production Beta (~31 active users):** Vietnamese professionals and students living in **Japan** (~10 users dealing with `JPY` + `VND`, `MUFG`, `PayPay`, `PayPay Card`, `Mobile PASMO/Suica`, `Rakuten Card`, `SMBC`, `Amazon JP`, `Wise`, via Gmail or Proton Mail) and in **Vietnam** (~20 users dealing with `VND`, `Vietcombank`, `Techcombank`, `TPBank`, `Agribank`, `MB`, `MoMo`, `Grab`, `Shopee`).
* **Core Pain Points Solved:**
  1. **Zero-Friction Focused Capture:** Selective email auto-forwarding (`Cloudflare Email Workers` -> HMAC-SHA256 webhook; zero bank credentials, zero Google CASA OAuth barrier), universal statement imports (`CSV/TSV`, `Excel .xlsx/.xls`, `Normal & AES-256 Encrypted PDF`, pasted statements), `1 image = 1 receipt/transfer` vision, `3s` code-switched (`VN`/`JP`/`EN`) voice capture, and natural-language chat logging. *(Multi-row `batch_screenshot` ingestion is intentionally deprecated/rejected with HTTP `422` in favor of verifiable statements and single receipts — see ADR-001.)*
  2. **True Multi-Currency & Cross-Border Support:** Native `JPY`/`VND`/`USD` ledger with 5-tier exact `Decimal` FX resolution, cross-currency internal transfer linking (`Wise JPY -> VND`), and cross-lingual entity resolution (`Matsuya` ↔ `松弁ネット` + `松屋フーズ`, Zengin half-width Katakana, VietQR).
  3. **Guilt-Free Financial Clarity:** Forward-looking **Safe-to-Spend** supporting both **Paycheck-Cycle** and **Liquid-Balance** modes, account isolation via `usage_mode` (`daily` | `occasional_trip` | `savings_investment`), and **Guilt-Free Balance Reconciliation** (adjust cash/wallet drift cleanly without scary red budgets).
  4. **Privacy-by-Design:** Tier 0 Local Privacy Gate (OTP/2FA dropper, non-transaction marketing/summary dropper, Gmail & Proton forwarding verifier, deterministic local PII scrubber across text/HTML/tabular cells/PDF bounding boxes, in-RAM encrypted PDF unlock, Zero Raw-Email/File Retention, and strict PostgreSQL Row-Level Security).

### Explicit Non-Goals (Strict V1 Scope Guard)
* **No** investment/brokerage portfolio management, NISA/iDeCo tax analytics, crypto portfolios, or tax filing *(investment transfers are cleanly classified as `investment_savings` non-expense cashflows so they never inflate daily spending)*.
* **No** multi-user household split-billing, debt ledgers, or full corporate GAAP double-entry UI.
* **Consumer-First 2-Tab AI-First Mobile PWA** (`VI` default + `EN` toggle, zero AI jargon for everyday users):
  * **Full-Screen Conversational AI Onboarding (`AdaptiveOnboardingAgent`):** Guest-first zero-login-wall entry (`POST /api/v1/auth/guest`) with 6-node LangGraph interview, multimodal statement/voice/chip input, deterministic budget plan confirmation, and optional email claim.
  * **Tab 1 (Default) — AI Copilot (`Trợ lí AI` / `AI Copilot`):** Unified multimodal chat (SSE streaming, inline voice mic, 1 receipt photo, 1–3 statements, encrypted PDF RAM unlock, pasted statements), 100% HITL Propose-then-Confirm cards, 9 Declarative Generative UI blocks/cards, persistent thread history, and compact 1-tap HITL review card.
  * **Tab 2 — Flow (`Dòng tiền` / `Flow`):** Pure Hero Safe-to-Spend card, `SpendingDonutCard` (thin-stroke 8-color SVG donut + category accordion), filtered multi-currency activity feed, and optional 1-line proactive alert banner.
  * **Unified `SettingsDrawer`:** Budget & fixed bills, wallets & `ReconcileSheet`, `AutoForwardSetup` (Gmail/Proton), display (`VI`/`EN`, `JPY`/`VND`, Light/Dark), and guest email claim.
  * **1-Click Recruiter Sandbox Mode (`isSandbox`):** Isolated 90-day Tokyo ↔ Saigon demo unlocking all 6 AI Engineering Telemetry surfaces (strictly hidden from regular/guest users).

---

## 2. High-Level System Architecture

```mermaid
flowchart TD
    subgraph Inputs["Ingestion Channels (Japan, Vietnam & Cross-Border)"]
        EM["Email Auto-Forwarding (Cloudflare Email Worker + HMAC)"]
        IMG["1-Image Receipt / Transfer Vision (JPG/PNG/HEIC/WebP)"]
        AUD["3s Code-Switched Voice (VN/JP/EN)"]
        STMT["Universal Statements (CSV/TSV, Excel .xlsx/.xls, PDF Normal/Encrypted, Paste)"]
    end

    subgraph Privacy["Tier 0: Local Privacy & Security Gate"]
        OTP["OTP / 2FA & Non-Tx Promo/Summary Dropper ($0)"]
        FWD["Gmail & Proton Forwarding Verifier"]
        PII["Local PII Scrubber (Text, HTML, Cell-Isolated Tabular & PDF BBox Masking)"]
        GUARD["Indirect Prompt Injection Guard & Untrusted Delimiters"]
    end

    subgraph Pillar1["Pillar 1: Verify-First Adaptive Hybrid Extraction (ADR-001)"]
        T1["Fast-Path ($0): HTML & text/plain Declarative Templates, 3-Tier Excel/CSV & Clean-Text PDF Grid"]
        T2["Visual/LLM Path: pypdfium2 Redacted 2-Page Chunks, 1-Shot Schema & Receipt/Voice Vision"]
        VER["Stage 2 Decimal Accounting Verifier (Running Balance / Same-Day Solver / Period Total) + Auto-Heal"]
        SYNTH["Declarative Template Synthesizer & Shared tabular_schema_specs DB Cache"]
    end

    subgraph Pillar23["Pillars 2 & 3: Unified Staging, Cross-Lingual Entities & Memory"]
        STG["SemanticResolutionPipeline (Tier 0a Rules/Memory -> Tier 0b Hybrid Guardrails -> Tier 1 Batched LLM)"]
        ENT["Hybrid Entity Layer (322-Pattern Brand Lexicon + BRAND_PARENT_MAP + merchant_entity_memory)"]
        HITL["100% Propose-then-Confirm Cards (0% Drift, 0 LLM Calls on Confirm -> Rules & pgvector)"]
    end

    subgraph Onboarding["Conversational AI Onboarding"]
        ONB["OnboardingConversationalGraph (6-Node LangGraph + Deterministic Decimal Profiler + Chip Sanity Guard)"]
    end

    subgraph Storage["PostgreSQL 16 + pgvector + Strict RLS (16 Tables + 1 View)"]
        LEDGER["anflow_app (NOBYPASSRLS): Ledger, Accounts, Templates, Staging, Threads, Proposals, Alerts"]
        VEC["pgvector 768-dim HNSW: category_memory & merchant_entity_memory"]
        RO["readonly_agent (SELECT-Only + NOBYPASSRLS + 3s Timeout)"]
    end

    subgraph Pillar4["Pillar 4: Copilot v2.1 Bounded ReAct Agent (ADR-002)"]
        LG["FinancialAgentV2 (5-Node Bounded Native Tool-Calling ReAct Loop, Flash-First + 1-Step Pro Escalation)"]
        TOOLS["7 Composable Tools: resolve_entities, query_ledger, compute_metrics, get_cashflow_snapshot, analyze_patterns, run_safe_sql, propose_action"]
        NGUARD["numeric_guard (0% LLM Arithmetic + Grounded-Operand Gate + Scoped Recovery)"]
        PRO["PostgresJobQueue & Proactive Worker (Ghost Subscriptions, Weekly Digest, FX Sync, Guest Cleanup)"]
    end

    subgraph Surfaces["UI, Observability & Evals"]
        PWA["Next.js 15 2-Tab AI-First PWA + Recruiter Sandbox (isSandbox Telemetry)"]
        LF["Langfuse Observability (PII-Redacted Traces, Cost, Latency)"]
        CI["4 Eval Suites (run_evals, unseen_bank_eval, copilot_v2_eval, phase0_bakeoff) + GitHub Actions CI"]
    end

    EM --> FWD
    EM --> OTP --> PII --> GUARD
    IMG --> PII
    AUD --> PII
    STMT --> PII

    GUARD --> T1
    T1 -- "Active Template / Schema Hit" --> VER
    T1 -- "Miss / Broken CID / Scan / Drift" --> T2
    T2 --> VER
    VER -- "Suspect Page Auto-Heal (Max 1x)" --> T2
    T2 --> SYNTH --> LEDGER
    VER -- "GREEN / Ack AMBER" --> STG

    STG --> ENT --> HITL
    HITL -- "Confirm (0% Drift, 0 LLM)" --> LEDGER
    HITL -- "Rules / Overrides / Teaching" --> VEC

    PWA <--> ONB
    ONB --> LEDGER
    PWA <--> LG
    LG --> TOOLS
    TOOLS <--> RO
    TOOLS <--> VEC
    TOOLS -- "propose_action (HITL)" --> HITL
    LG --> NGUARD --> PWA
    LEDGER --> PRO --> PWA

    T2 -.-> LF
    LG -.-> LF
    ONB -.-> LF
    CI -.-> Pillar1
    CI -.-> Pillar23
    CI -.-> Pillar4
```

---

## 3. Detailed Specification of Core AI Engineering Pillars

### Pillar 1: Privacy-First & Verify-First Adaptive Hybrid Extraction
1. **Tier 0 Local Privacy & Security Gate (`backend/app/privacy/`):** Every inbound email and payload runs locally before any LLM call or persistence:
   * **Gmail & Proton Forwarding Verification Interceptor (`gmail_verifier.py`):** Detects forwarding confirmation emails from **Gmail** (`forwarding-noreply@google.com`) and **Proton Mail** (`no-reply@notify.proton.me`, `notify@proton.me`, `no-reply@proton.me`), extracts only the short-TTL verification URL/code (`PrivacyAction.GMAIL_VERIFY`), and drops the raw body.
   * **OTP / 2FA / Password Reset Dropper (`otp_dropper.py`):** Detects `VN`/`JP`/`EN` OTP/security messages (with a legitimate-receipt footer guard so receipts warning *"Never share your OTP"* are never false-dropped) and discards them immediately (`PrivacyAction.DROP_OTP`, zero storage, zero LLM calls).
   * **Non-Transaction Email Filter (`gate.py`):** Drops monthly credit-card billing summary emails and promotional newsletters at `$0` (`PrivacyAction.DROP_NON_TX`) before Template/LLM layers while guarding single-transaction alerts.
   * **Deterministic Local PII Scrubber (`pii_scrubber.py`):** Masks payment card numbers with Luhn validation (preserving last-4 as `[CARD_XXXX]`), labeled bank accounts (`[BANK_ACCOUNT]`), government IDs (CCCD/MyNumber/SSN -> `[GOV_ID]`), personal emails (`[EMAIL]`), `VN`/`JP`/`US` addresses (`[ADDRESS]` with public-utility guard), and phone numbers (`[PHONE]`). Provides DOM-preserving `scrub_html_pii()` (stripping `<script>`/`<iframe>`/`<object>`/`<embed>`) and role-aware cell-isolated `scrub_tabular_cell()`.
   * **Indirect Prompt Injection Guard (`injection_guard.py`):** Scans `EN`/`VI`/`JA` instruction-override, SQLi, and delimiter-escape patterns; neutralizes forged markers and wraps untrusted text in `<<<UNTRUSTED_EXTERNAL_DATA_START>>> ... <<<UNTRUSTED_EXTERNAL_DATA_END>>>`.
   * **Zero Raw-Email / Raw-File Retention:** Raw MIME bodies, attachments, and statement files exist strictly in RAM and are discarded immediately after extraction.
2. **Self-Healing Declarative Template Engine (`backend/app/ingestion/dom_fingerprint.py`, `template_engine.py`, `template_synthesizer.py`, `template_lifecycle.py`):**
   * **Zero `eval()` / `exec()` Risk:** Templates are strictly declarative JSON `TemplateSpec` objects supporting **both HTML DOM emails** (`lxml` CSS/XPath selectors + named regexes) **and `text/plain` Japanese/Vietnamese bank emails** (`compute_plain_text_structure_hash()` `TEXT_SKELETON_V1|...` + regex-only extraction + `__EMAIL_DATE__` sentinel backed by the RFC 2822 `Date:` header for alerts like MUFG VISA Debit that omit dates in the body).
   * **Lifecycle (`candidate` -> `shadow` -> `active` -> `degraded` -> `v+1`):** Unseen formats trigger Tier 1/2 LLM extraction plus deterministic-first/LLM-fallback synthesis (mandatory 100% self-verification before persisting `candidate`). Subsequent matching emails run parallel `shadow` validation (`TEMPLATE_SHADOW_REQUIRED_PASSES=2` consecutive 100% field matches) before promoting to `active` (`$0` LLM cost, `<20ms`). Bank layout drift immediately degrades the template, falls back seamlessly to LLM, and synthesizes a healed `v+1` candidate.
3. **Verify-First Adaptive Hybrid Universal Statement & Multimodal Pipeline (`ADR-001`):**
   * Full architectural rationale and Phase 0 empirical bake-off results live in [ADR-001](adr/ADR-001-universal-ingestion-and-semantic-resolution.md).
   * **Single Intake Router (`backend/app/ingestion/intake_router.py`):** Consolidates routing across `CSV/TSV` (auto `Shift-JIS`/`cp932` & `UTF-8-SIG`), 3-tier `Excel (.xlsx/.xls)` (`python-calamine` MIT -> sparse-column `zipfile + lxml` OOXML fallback -> `lxml` HTML-table fallback for VN HTML-disguised `.xls`), normal & AES-256 encrypted `PDF` (in-RAM unlock, password cleared in `finally`, never logged/persisted), pasted statements, `3s` VN/JP/EN voice, and strictly `1 image = 1 receipt/transfer` (`media_utils.py` magic-byte detection + `pillow-heif` HEIC->JPEG conversion + EAN-13 barcode/absurd-amount guards). `batch_screenshot` is explicitly rejected (`HTTP 422`).
   * **Persisted Tabular Schema Cache (`tabular_schema_specs`):** Tier 0a Declarative Profiles (`$0`) -> Tier 0b Multilingual Header/Value Scorer (`$0`) -> In-Memory & shared PostgreSQL `tabular_schema_specs` lookup (keyed by PII-free `header_hash`) -> max 1-shot LLM schema inference on cell-scrubbed header + 3 sample rows.
   * **Adaptive Page-Level PDF Engine (`backend/app/ingestion/pdf_engine.py`, `pypdfium2` Apache-2.0 + `pdfplumber` MIT):**
     * Per-page `$0` `probe_pdf_pages()` classifies pages into `clean_text_tabular`, `clean_text_freeform`, or `visual_multimodal` (CID corruption `> 2%`, empty text, or scanned `visual_coverage > 60%` & `< 80` chars; caps `80` clean / `30` visual pages).
     * **Clean-Text Table-Grid Fast-Path (`$0` / 1-shot cached):** Extracts ruled tables or borderless X-aligned columns, scrubs per cell, and parses all rows in Python `Decimal` (`0%` raw PII text sent to LLM, `< 1s` for 25-page 500-row PDFs).
     * **Visual Multimodal Path + Local BBox Redaction:** Renders broken-CID/scanned pages in RAM (`150 DPI`, `200 DPI` retry), paints solid `#000000` rectangles over decodable PII bboxes, Page-1 customer banners, and browser print margins, and runs parallel 2-page chunks with `finish_reason` (`"length"` / `"max_tokens"`) truncation auto-split to 1 page/call.
   * **Stage 2 Deterministic `Decimal` Accounting Verifier & Closed-Loop Auto-Heal (`backend/app/ingestion/verifier.py`):** Implements Mode A (`running_balance_chain` with reverse-chronological detection & Same-Day Net Solver), Mode B (`period_total`), and Mode C (`structural_sanity`). Escalates up to 4 suspect pages to Visual Multimodal (max 1 retry/page) and enforces 3-tier `GREEN / AMBER / RED` Confirm gating (`mismatch_ratio >= 0.30` -> `RED` block).
   * **Zengin & VietQR Normalizer (`backend/app/ingestion/zengin.py`):** NFKC normalization, broken line-wrap rejoining, spaced Zengin Latin collapse (`O C T O P U S` -> `OCTOPUS`), rail/approval-code stripping, Katakana prolonged-vowel normalization, and VietQR unlabeled account-number masking.
   * **Real-Time SSE Progress Streaming (`POST /api/v1/agent/attachments/propose/stream`):** Streams `reading -> probing_pages -> extracting -> verifying -> resolving -> staging -> final` events for large statements.

### Pillars 2 & 3: Unified Staging Intelligence, Cross-Lingual Entity Layer & Active Memory
1. **Single-Pass Frozen Staging (`backend/app/intelligence/semantic_staging.py`, `0%` Drift):**
   * `SemanticResolutionPipeline` runs **ONCE at Propose** and freezes `ResolvedStagedTransaction` rows into RLS-scoped `ingest_jobs` (`job_type='chat_statement_staging'`, 24h TTL). Confirm writes deterministically with **0 LLM calls and `0.0%` Preview-vs-Confirm drift**, promoting user `role_overrides` (1-tap *Real Expense <-> Transfer/Card Pay*) and `category_overrides` into `user_rules`, `category_memory`, and `merchant_entity_memory`.
   * **3 Cost-Ordered Tiers (`RESOLUTION_MODE=hybrid`, locked by Phase 0 Live A/B Bake-Off):**
     * **Tier 0a (`$0`):** Explicit `user_rules` -> `user_taught` `merchant_entity_memory` -> `pgvector` `category_memory` -> dynamic `user_accounts` cross-reference.
     * **Tier 0b (`$0`):** High-precision 2-axis (`PaymentRail × CounterpartyClass`) JP/VN/Global guardrails & `MultilingualBrandLexicon`.
     * **Tier 1 (Batched LLM, `15–20` unique descriptors/call):** Zero-shot semantic role (`9` roles), `category_slug`, `confidence`, plus zero-extra-cost `canonical_brand` and `multilingual_aliases`.
   * **Symmetric P2P Domain Model:** Outgoing PayPay/MoMo `Money Sent` -> `tx_type='transfer'`, `category_slug='p2p_settlement'`, `metadata.p2p_direction='outflow'` (symmetric with `Money Received`: `refund / p2p_settlement`, `p2p_direction='inflow'`); unruled/large (`> ¥5,000`) P2P outflows surface in `ambiguous_role_merchants` for 1-tap Role-Flip.
   * **O(1) 1-to-1 Already-in-Ledger Dedup Preview:** Flags overlapping previously imported rows (`already_in_ledger_count`) without suppressing legitimate identical-amount same-day purchases.
2. **Hybrid Write-Time + Query-Time Cross-Lingual Entity Layer (`ADR-002`):**
   * **`MultilingualBrandLexicon` (`backend/app/intelligence/brand_lexicon.py`):** `$0` NFKC/Zengin word-boundary-safe lexicon with **322 pattern entries** (`52` Global, `146` JP, `82` VN, `42` Financial) mapping to **211 unique canonical brands**, plus downward-only **`BRAND_PARENT_MAP`** (`Amazon Prime -> Amazon`, `Apple iCloud / Apple Services -> Apple`, `GrabFood -> Grab`, `YouTube Premium -> Google`) keeping financial/card traps (`PayPay Card`, `AEON Card`, `Rakuten Card`, `Matsuya Ginza`) strictly isolated.
   * **`MerchantEntityResolver` (`backend/app/intelligence/entity_resolver.py`):** 4-signal RLS-scoped resolver combining (1) `user_taught` `merchant_entity_memory` & `user_rules`, (2) `$0` `brand_lexicon` + downward `BRAND_PARENT_MAP` expansion, (3) full-ledger SQL `GROUP BY` scan (no 500-row cap) with NFKC/Zengin/accent-folded matching, and (4) `pgvector` 768-dim cosine similarity (`>= 0.72`). Honors `excluded_brands_json` negative aliases and widens across `tx_type`s when initial filter returns 0 hits.
   * **`MerchantEntityBackfiller` (`backend/app/intelligence/backfill_entities.py`):** 2-phase idempotent CLI/service backfill (Phase 1 `$0` lexicon preserving `user_taught`, Phase 2 batched Flash 20/call + batched embeddings 64/call + `backfill_p2p_outflows`).
3. **Cross-Account Entity Resolution & Active-Learning Memory (`resolution.py`, `memory.py`):**
   * `EntityResolutionEngine` links cross-currency transfers (e.g., Wise `JPY -> VND` within `±5%` FX band, `±72h`) via shared `transfer_group_id` and merges receipt + bank/card duplicate alerts (`status = 'merged_duplicate'`, `primary_tx_id`) using deterministic blocking + bounded Tier 1 LLM tie-breaker.
   * `ActiveLearningCategorizer` routes low-confidence (`< 0.80`) items to `status = 'needs_review'`; 1-tap HITL confirmation updates `category_memory` (`pgvector`) and suggests deterministic `user_rules` promotion at `>= 2` consistent confirmations.

### Conversational AI Onboarding (`backend/app/intelligence/onboarding_graph.py`, `onboarding_agent.py`, `onboarding_profiler.py`)
* **Guest-First Zero-Login-Wall Entry:** Clicking *"Bắt đầu ngay"* / *"Get Started"* calls `POST /api/v1/auth/guest` (isolated RLS guest user, IP rate-limited `10/hr`) and boots full-screen `AdaptiveOnboardingAgent`. Users claim a permanent email only at the end (`POST /api/v1/auth/claim-email`, with `409` duplicate-email merge via `POST /api/v1/auth/import-staged-from-guest`).
* **6-Node LangGraph StateGraph (`OnboardingConversationalGraph`):** Stored in RLS-scoped `ingest_jobs` (`job_type='onboarding_agent_session'`, 24h TTL, `MAX_ONBOARDING_TURNS=6`, exact 1-step Back/Undo snapshot):
  1. `ingest_scrub_node` (in-RAM voice STT, `PrivacyGate` scrub, CSV/PDF analysis, server-side `ChipEffect` fast-path skipping LLM Extractor at `0ms` for pure chip/skip/file turns)
  2. `extract_and_route_node` (Tier 1 LLM -> `turn_intent` + flat `SlotPatch` incl. variable/hourly income)
  3. `deterministic_state_node` (100% Python `Decimal` math, `observed_span_days >= 21` short-window bias gate preventing hallucinated monthly income from short statements, 3 savings presets, Safe-to-Spend, `AggregatedStatementSignals`)
  4. `question_planner_node` (grounded follow-up question + 3–5 adaptive quick-select chips)
  5. `summary_brief_node` (2–3 sentence grounded AI coach brief on `ready_to_confirm`)
  6. `guard_and_finalize_node` (`verify_grounded_numbers` + `ChipSanityValidator` with deterministic fallback + rolling `DialogueTurn` memory)

### Multi-Currency Cash-Flow Ledger (`backend/app/ledger/`)
* **`SafeToSpendCalculator` (`safe_to_spend.py`):** Exact `Decimal` calculation supporting two `budget_mode`s:
  * `paycheck_cycle` (when `monthly_income > 0`, anchored to `cycle_start_day` 1–28): `monthly_income_base - total_cycle_fixed_obligations - monthly_savings_target - cycle_variable_spent`, matching already-paid confirmed fixed bills so they are never double-counted, plus calm `cash_buffer_warning` when `0 < liquid_balance_base < safe_to_spend_total`.
  * `liquid_balance` (fallback & Recruiter Sandbox): `liquid_balance_base - upcoming_obligations_base - monthly_savings_target`.
* **Account `usage_mode` Isolation:** Accounts carry `usage_mode IN ('daily', 'occasional_trip', 'savings_investment')` (default `'daily'`). `savings_investment` accounts are excluded from liquid balance; `occasional_trip` accounts are excluded from daily spending breakdown and Copilot spending analytics by default (`include_trip_accounts=False`, overridable on explicit query).
* **`GuiltFreeReconciler` (`reconciliation.py`):** Logs `drift = actual_balance - current_balance` as a clean `tx_type='adjustment'` (`category_slug='balance_adjustment'`, `source_channel='reconciliation'`) without polluting expense analytics.
* **`FxService` (`fx_service.py`):** 5-tier exact `Decimal` (`Numeric(18,8)` rates, `Numeric(18,4)` money): identity -> DB direct -> DB inverse -> DB triangular cross-rate -> optional live `open.er-api.com` (`fx_allow_live_fetch=False` default) -> 13-currency fallback table (`1 USD = 150 JPY = 25,200 VND`) -> explicit `fx_unverified=True` (never fabricates `1.0`).

### Pillar 4: Copilot v2.1 Bounded ReAct Financial Agent & Proactive Worker (`ADR-002`)
* **Strict Invariants:** **0% LLM Arithmetic** (every sum, diff, ratio, FX conversion, and transfer-pair dedup runs in Python `Decimal` or PostgreSQL, verified by `numeric_guard`), **100% Propose-then-Confirm HITL** for every state mutation, and **Read-Only RLS Isolation** for all analytical tools.
* **Engine Switch (`COPILOT_ENGINE`):** Defaults to **`v2`** (`FinancialAgentV2` in `backend/app/agent/graph_v2.py`) across `backend/app/core/config.py`, `.env.example`, and `docker-compose.yml`; legacy v1 (`FinancialAgent` in `backend/app/agent/graph.py`) remains available behind `COPILOT_ENGINE=v1` for backwards compatibility and v1-vs-v2 evaluation comparisons.
* **5-Node Bounded Native Tool-Calling ReAct Graph (`FinancialAgentV2`):**
  * `prepare_node` -> `agent_step_node` <-> `tool_executor_node` (max `COPILOT_V2_MAX_STEPS=5`, parallel tool calls) -> `terminal_synthesis_node` (provider-safe Flash pass with `tools=None` over flattened `OBSERVATIONS_JSON`) -> `guard_and_finalize_node`.
  * **Non-Sticky Tiering:** Tier 1 Flash runs regular steps, SQL attempt 1, and final synthesis; Tier 2 Pro triggers for **1 step only** on SQL error, duplicate-call block, or consecutive failures, then drops back to Flash.
  * **7 Composable Native Tools (`COPILOT_V2_TOOL_SCHEMAS`):**
    1. `resolve_entities` — Cross-lingual brand/account/pgvector entity discovery (`MerchantEntityResolver`).
    2. `query_ledger` (`backend/app/agent/ledger_query.py`) — Full-ledger SQL/Decimal engine across all 5 `tx_types`, 12 `group_by` dimensions (including `day_of_week` and `hour_block` in local timezone), 2-pass transfer-pair deduplication (exempting P2P), `days_in_range` / `daily_average_base` / `avg_per_tx_base`, and `matched_merchants_breakdown`.
    3. `compute_metrics` (`backend/app/agent/metrics_calc.py`) — `$0` / `< 1ms` batched sequential Python `Decimal` calculator (`8` ops: `sum`, `diff`, `ratio_pct`, `pct_change`, `avg_per_day`, `divide`, `multiply`, `apply_pct` with `$step` chaining, mixed-currency rejection, and strict **Grounded-Operand Verification** preventing number laundering).
    4. `get_cashflow_snapshot` — Safe-to-Spend, liquid balances, and upcoming obligations.
    5. `analyze_patterns` — Recurring subscription radar and spending anomaly detection.
    6. `run_safe_sql` (`backend/app/agent/safe_sql.py`) — Direct SQL authored by the ReAct agent (eliminating LLM-inside-tool) protected by **4 defense layers**: (1) `sqlglot` Postgres AST allowlist (`7` analytical tables/views: `transactions`, `accounts`, `categories`, `recurring_obligations`, `fx_rates_daily`, `v_spending_transactions`, `merchant_entity_memory`; blocks DML/DDL/CTE writes/locks/`pg_*`/`set_config`/`current_setting`/`resolve_user_id_*`), (2) `readonly_agent` `NOBYPASSRLS` + `SET TRANSACTION READ ONLY` + `SET LOCAL app.current_user_id`, (3) `statement_timeout = '3000ms'` + `LIMIT <= 100` (`LIMIT + 1` truncation detection), and (4) Guarded Python `Decimal` `column_totals` + display `table_schema` stripping UUID ID columns.
    7. `propose_action` (`backend/app/agent/actions.py`) — Creates RLS-scoped 30-min TTL `AgentActionProposal` cards across **7 `ActionType`s**: `log_transaction`, `update_transaction`, `upsert_fixed_obligation`, `update_budget_profile`, `import_statement` (via `/attachments/propose`), `teach_merchant_rule` (persists `user_taught` entity memory / `excluded_brands_json` / `user_rules` + frozen retroactive bulk update), and `reconcile_account_balance`.
  * **Numeric Guard & Recovery (`backend/app/agent/numeric_guard.py`):** `verify_grounded_numbers` extracts every numeric/monetary/percentage/`man`/`triệu` claim from LLM prose and checks it against grounded tool `Decimal`s. On mismatch, v2 runs max 1 scoped recovery hop exposing **only `compute_metrics`** before falling back to a recency-aware localized deterministic summary.
  * **Multi-Turn Working Memory & UI Evidence:** Deterministically updates `$0` `agent_threads.working_memory_json` (`active_entities`, `last_query_spec`, `recent_tx_ids`), persists turns with monotonic `agent_messages.seq_num`, emits `entity_evidence` (`EntityEvidenceStrip` with 1-tap `exclude_entity` negative-alias flow) and first-class `table_schema`.
* **Proactive Background Worker (`backend/app/workers/`):**
  * Zero-Redis `PostgresJobQueue` on `ingest_jobs` (`FOR UPDATE SKIP LOCKED`, `max_attempts=3`), `ProactiveWorkerService` (`ghost_subscription_hunt` and `weekly_digest` with idempotent `ON CONFLICT DO NOTHING` deduplication), and `BackgroundWorkerRunner` (enabled via `enable_background_worker=True`, default `False`) also running `fx_sync` and hourly `cleanup_stale_guests(max_age_days=7)`.

---

## 4. LLM Gateway & Routing Strategy (`LiteLLM`)

* **Provider Abstraction (`backend/app/llm/`):** `LLMGateway` wraps `LiteLLMProvider` (live) and `MockLLMProvider` (`$0` deterministic offline), supporting:
  * `complete()` with native provider-agnostic **function calling (`tools`, `tool_choice`, `tool_calls: list[ToolCall]`)** and normalized `finish_reason` capture (enabling PDF truncation detection).
  * `complete_structured()` with JSON Schema prompt injection, `response_format={"type": "json_object"}`, markdown-fence stripping, and 1 bounded Pydantic repair retry.
  * `embed()` producing 768-dim multilingual vectors (`gemini/gemini-embedding-001`).
  * Per-call **BYOK (`BYOKConfig`)** and **self-hosted Ollama (`OLLAMA_API_BASE`)** support, plus automatic failover on `429`/`5xx` with exponential backoff (`llm_max_retries=2`, `llm_request_timeout_seconds=45`).
* **Routing Tiers & Defaults (`backend/app/core/config.py`):**
  * **Tier 0 (`$0`):** Local Privacy Gate, HTML & `text/plain` Declarative Templates, 3-Tier Excel/CSV + `tabular_schema_specs`, Clean-Text PDF Grid, `Decimal` Verifier, `user_rules`, `brand_lexicon`, `pgvector` memory, `query_ledger`, `compute_metrics`, `SafeToSpendCalculator`.
  * **Tier 1 (`ModelTier.TIER_1_MULTIMODAL` — default `gemini/gemini-2.5-flash`, fallback `openai/gpt-4o-mini`):** Primary engine for Copilot v2.1 ReAct & synthesis, template misses/synthesis, visual PDF chunks, single receipt vision, `3s` voice STT, batched semantic staging, and conversational onboarding (with optional `LLM_ONBOARDING_EXTRACTOR_MODEL` and `LLM_ONBOARDING_PLANNER_MODEL` overrides).
  * **Tier 2 (`ModelTier.TIER_2_REASONING` — default `gemini/gemini-2.5-pro`, fallback `openai/gpt-4o`):** Non-sticky 1-step escalation for complex SQL recovery / consecutive ReAct failures, v1 Safe-SQL, and optional live LLM-as-a-Judge evals.
  * *Live Deployment Note:* Newer Google AI Studio keys can override `LLM_TIER1_MODEL` / `LLM_TIER2_MODEL` (e.g. `gemini/gemini-3.5-flash-lite`, verified in `evals/reports/live_benchmark.md` and `evals/reports/phase0_bakeoff_report.md`).
* **Observability (`langfuse_hook.py`):** `ObservabilityTracer` emits PII-redacted spans (`model`, `tier`, tokens, latency, USD cost) to **Langfuse** when keys are set, gracefully no-oping into a rolling 200-span in-memory buffer when unset.

---

## 5. Core PostgreSQL Schema (`PostgreSQL 16 + pgvector + RLS`, Migrations `0001`–`0008`)

* **Database Roles (`0001`):**
  * `anflow_app` (`NOBYPASSRLS`): Application role with `SELECT, INSERT, UPDATE, DELETE` on all 16 tables + `SELECT` on `v_spending_transactions`. Every request transaction executes `SET LOCAL app.current_user_id = :uid`.
  * `readonly_agent` (`NOBYPASSRLS`): Agent analytical role with `SELECT` ONLY on all 16 tables + `v_spending_transactions` (further constrained to 7 analytical tables/views by `sqlglot` AST allowlist).
* **Tenant Isolation Policy (Forced RLS on all 13 user-owned tables):**
  `CREATE POLICY tenant_isolation ON <table> USING (user_id = current_setting('app.current_user_id', true)::uuid);`
* **`SECURITY DEFINER` Lookup Helpers (EXECUTE granted strictly to `anflow_app`):**
  * `resolve_user_id_by_alias(TEXT)` (`0001`) — resolves inbound email alias without exposing `users`.
  * `resolve_user_id_by_email(TEXT)` (`0002`) — resolves login email under RLS.

```text
--- 13 RLS-Enforced Tenant Tables ---
users (id = current_user_id)
  id (uuid PK), email (unique), display_name, base_currency ('JPY' | 'VND' | 'USD'),
  timezone, ingest_alias_token (unique), gmail_forward_status, gmail_verify_url (short TTL),
  settings_json (is_guest, onboarding_completed, budget_mode, monthly_income,
                 monthly_savings_target, cycle_start_day, byok_config_encrypted), created_at

accounts (RLS)
  id (uuid PK), user_id (FK -> users), name, institution, currency,
  account_type ('bank' | 'credit_card' | 'e_wallet' | 'cash'),
  usage_mode ('daily' | 'occasional_trip' | 'savings_investment', default 'daily') [0004],
  last4_masked, current_balance (numeric(18,4)), last_reconciled_at, created_at

categories (RLS: SELECT user_id IS NULL OR user_id = uid; write user_id = uid; 25 system defaults [0001, 0003])
  id (uuid PK), user_id (nullable FK -> users), slug, name_en, name_vi, name_ja, icon,
  kind ('expense' | 'income' | 'transfer' | 'adjustment')

transactions (RLS)
  id (uuid PK), user_id (FK -> users), account_id (nullable FK -> accounts),
  tx_type ('expense' | 'income' | 'transfer' | 'refund' | 'adjustment'),
  amount_original (numeric(18,4)), currency_original (char(3)),
  fx_rate_to_base (numeric(18,8)), amount_base (numeric(18,4)),
  occurred_at (timestamptz), merchant_raw_sanitized, merchant_normalized,
  canonical_brand (varchar(120), indexed on (user_id, canonical_brand)) [0008],
  category_id (FK -> categories), transfer_group_id (nullable uuid),
  primary_tx_id (nullable FK -> transactions),
  source_channel ('email' | 'batch_screenshot' | 'receipt_photo' | 'voice' | 'quick_text' | 'csv_pdf' | 'reconciliation'),
  confidence_score (float), status ('auto_confirmed' | 'needs_review' | 'merged_duplicate'),
  idempotency_key (nullable unique per user), metadata_json, created_at

category_memory (RLS, HNSW cosine index ix_category_memory_embedding_hnsw)
  id (uuid PK), user_id (FK -> users), merchant_text, embedding (vector(768)),
  category_id (FK -> categories), confirm_count (int), updated_at

merchant_entity_memory (RLS, HNSW cosine index ix_merchant_entity_memory_embedding_hnsw) [0008]
  id (uuid PK), user_id (FK -> users), merchant_key (unique per user),
  canonical_brand, display_label, aliases_json (jsonb), excluded_brands_json (jsonb),
  semantic_note, category_id (nullable FK -> categories), tx_type_hint,
  embedding (vector(768)), source ('user_taught' | 'brand_lexicon' | 'llm_ingestion' | 'backfill'),
  confidence (float), updated_at

user_rules (RLS)
  id (uuid PK), user_id (FK -> users), match_condition_json (jsonb),
  target_category_id (FK -> categories), target_tx_type, priority (int), created_at

recurring_obligations (RLS)
  id (uuid PK), user_id (FK -> users), name, merchant_pattern, amount (numeric(18,4)),
  currency (char(3)), cadence ('monthly' | 'yearly' | 'weekly'),
  next_due_date (date), is_confirmed (bool), detected_by ('user' | 'agent'), created_at

ingest_jobs (RLS — ingestion telemetry, Postgres job queue & transient staging) [0001, 0002]
  id (uuid PK), user_id (FK -> users), channel, status ('queued' | 'processing' | 'done' | 'failed'),
  attempts (int), extraction_tier ('template' | 'llm' | 'dropped_otp' | 'gmail_verify'),
  job_type (varchar — e.g. 'chat_statement_staging', 'onboarding_agent_session', 'ghost_subscription_hunt'),
  payload_json (jsonb), result_json (jsonb), scheduled_for (timestamptz),
  latency_ms (int), estimated_cost_usd (numeric(10,6)), error_code, created_at, completed_at

proactive_alerts (RLS, partial unique (user_id, dedup_key)) [0002]
  id (uuid PK), user_id (FK -> users),
  alert_type ('ghost_subscription' | 'weekly_digest' | 'spending_anomaly' | 'reconcile_reminder'),
  title, body, dedup_key, payload_json, is_dismissed (bool), created_at

agent_threads (RLS) [0005, 0008]
  id (uuid PK), user_id (FK -> users), title, is_active (bool),
  working_memory_json (jsonb, default '{}') [0008], created_at, updated_at

agent_messages (RLS, indexed on (thread_id, seq_num)) [0005, 0008]
  id (uuid PK), thread_id (FK -> agent_threads), user_id (FK -> users),
  role ('user' | 'assistant'), content, seq_num (int) [0008],
  response_json (jsonb), created_at

agent_action_proposals (RLS, unique (user_id, idempotency_key)) [0005, 0006, 0008]
  id (uuid PK), user_id (FK -> users), thread_id (nullable FK -> agent_threads),
  action_type ('log_transaction' | 'update_transaction' | 'upsert_fixed_obligation' |
               'update_budget_profile' | 'import_statement' | 'teach_merchant_rule' |
               'reconcile_account_balance'),
  status ('pending' | 'confirmed' | 'cancelled' | 'expired'),
  payload_json (jsonb), preview_json (jsonb), result_json (jsonb),
  idempotency_key, expires_at (timestamptz, 30m TTL), created_at, confirmed_at

--- 3 Shared Non-PII Reference/Cache Tables (No RLS) ---
parser_templates
  id (uuid PK), sender_domain, subject_pattern, dom_structure_hash,
  spec_json (jsonb — declarative HTML CSS/XPath or text/plain regex spec),
  status ('candidate' | 'shadow' | 'active' | 'degraded'),
  shadow_passes (int), hit_count (int), fail_count (int), version (int), created_at, updated_at

tabular_schema_specs [0007]
  header_hash (varchar(64) PK — SHA-256 of normalized header row only, ZERO PII),
  profile_source (varchar(32)), schema_spec_json (jsonb), hit_count (int),
  verified_pass_count (int), created_at, updated_at

fx_rates_daily
  rate_date (date), base_currency (char(3)), quote_currency (char(3)),
  rate (numeric(18,8)), PRIMARY KEY (rate_date, base_currency, quote_currency)

--- 1 Security-Invoker Analytical View ---
v_spending_transactions (WITH (security_invoker = true), excludes status = 'merged_duplicate') [0002, 0008]
  Joins transactions + categories + accounts, exposing canonical_brand and account_usage_mode.
```

---

## 6. Frontend PWA, Conversational Onboarding & Recruiter Sandbox

### 2-Tab AI-First Mobile PWA (`frontend/` — Next.js 15.5 App Router + React 19 + TypeScript + Tailwind + `vaul`)
Full visual contract and design tokens are documented in [`DESIGN.md`](../DESIGN.md).
* **Bilingual Consumer-First UX (`VI` default + `EN` toggle via `useI18n()`):** Real and guest users see warm, zero-jargon consumer copy; sessions persist in `localStorage` (`anflow_token_v3`), while Recruiter Sandbox sessions live strictly in tab-scoped `sessionStorage`.
* **Landing (`LandingEntry.tsx`):** Primary **`Bắt đầu ngay` / `Get Started`** (calls `POST /api/v1/auth/guest` directly into onboarding — zero login wall), secondary **`Đăng nhập` / `Sign in`**, and subtle **`Xem Demo Kỹ sư AI` / `View AI Engineer Demo`** (calls `POST /api/v1/sandbox/start`).
* **Full-Screen Conversational Onboarding (`AdaptiveOnboardingAgent.tsx`):** Single-question focus (`OnboardingQuestionView.tsx`) with live tappable `understood_pills`, quick-select chips, inline voice mic, and 1–3 CSV/Excel/PDF upload -> deterministic confirmation (`OnboardingSummaryView.tsx`) with live Safe-to-Spend, 3 savings presets, inline editors, Day-1 rules preview, and optional guest email claim.
* **Tab 1 (Default) — AI Copilot (`AnalystScreen.tsx`):**
  * Top Safe-to-Spend quick pill + New Chat reset + compact 1-tap HITL quick-confirm card (when `pendingHitl.length > 0`).
  * Unified multimodal composer: natural-language SSE chat (`POST /api/v1/agent/chat/stream`), inline `MediaRecorder` voice STT (`POST /api/v1/agent/transcribe`), `+` menu / drag-and-drop / `Cmd+V` paste for 1 receipt photo OR 1–3 CSV/TSV/XLSX/XLS/PDF statements (`POST /api/v1/agent/attachments/propose/stream`), pasted statement auto-detection, and transient in-RAM encrypted PDF password unlock.
  * **9 Declarative Generative UI Blocks / Cards:** `SafeToSpendBlock`, `InlineMiniBarChart`, `SubscriptionRadarCard`, `AnomalySignalCard`, `GroundedTableCard` (typed `TableColumnMeta`, 8-row expandable pagination), `ExecutionTracePill` *(Sandbox-only)*, `ActionProposalCard` (6 chat action types), `StatementImportProposalCard` (Reconciliation Gate, Privacy notice, Role-Flip & Category overrides, Duplicate count, Sandbox-only Engineering Audit Drawer), and `EntityEvidenceStrip` (1-tap negative-alias `Exclude`), plus inline deterministic Period Comparison card.
* **Tab 2 — Flow (`FlowScreen.tsx`):**
  * Optional 1-line proactive alert banner (`ghost_subscription` `<= 3d` or `weekly_digest`).
  * Pure Hero Safe-to-Spend card (`.bg-dot-matrix`, adapts to `paycheck_cycle` & `liquid_balance`).
  * `SpendingDonutCard` (thin-stroke 8-color SVG donut, `This cycle` / `Prev cycle` toggle, interactive slice focus + category transaction accordion).
  * Filtered Multi-Currency Activity Feed (`Expenses` default, `Transfers & Investing`, `JPY`, `VND`) -> `TransactionDetailSheet`.
* **Unified `SettingsDrawer` (top-right gear icon):** Budget & fixed bills, wallets + `ReconcileSheet`, `AutoForwardSetup` (Gmail Free & Proton Paid with honest Vietnam bank push-vs-email reality note), display (`VI`/`EN`, `JPY`/`VND`, Light/Dark), guest `claim-email`, and sign-out.

### 1-Click Recruiter Sandbox Mode (Strict 2-Layer Telemetry Separation)
* Unauthenticated **`Xem Demo Kỹ sư AI` / `View AI Engineer Demo`** provisions an isolated 90-day Tokyo ↔ Saigon tenant (`7` accounts, `4` obligations, `3` pending HITL items, merged duplicate, Wise `JPY -> VND` transfer, `29` seeded `ingest_jobs`, ghost renewal alert).
* Strictly gated on **`isSandbox`** (never shown to everyday users):
  1. Sticky top-header `DEMO` badge & **`AI TELEMETRY`** pill opening `AiTelemetryDrawer` (live metrics + **`Simulate Template Drift`** 8-step lifecycle demo + **`Simulate Prompt Injection`** AST/RLS defense demo).
  2. Live SSE node pipeline strip (`ROUTER -> TYPED_TOOL / ACTION_CARD / SAFE_SQL -> SYNTHESIZER`) & collapsible `ExecutionTracePill` (`trace_id`, `sql_query`, `citations`, `sql_validation_log`).
  3. `SafeToSpendBlock` `"DETERMINISTIC DECIMAL"` badge.
  4. `StatementImportProposalCard` collapsible **`ENGINEERING AUDIT`** drawer (per-page extraction routes, `Decimal` verifier equations, `privacy_mode`, Tier-0 vs LLM split, stage latencies, exact USD cost).
  5. `TransactionDetailSheet` extraction tier/confidence badges & opt-in `ParseErrorReportSheet` (redacted preview).

---

## 7. Evaluation Strategy, Security Suites & Target KPIs (`evals/`)

AnFlow uses a **3-Layer Evaluation Strategy** backed by **4 programmatic eval runners** and **23 backend pytest files (150 collected test cases)**:

### Layer 1: Real-World Format-Preserving Anonymized Dataset (`real_anonymized/` + gitignored `private_holdout/`)
* **Format-Preserving Anonymizer (`evals/tools/anonymize_eml.py`):** Processes real raw `.eml` files in gitignored `evals/datasets/raw_staging/` (decoding `ISO-2022-JP`, `Shift-JIS`, `UTF-8`, `base64`, `quoted-printable`, stripping S/MIME `.p7s`), applying format-preserving pseudonyms, seeded `±17%` amount jitter, `-45 days` uniform timestamp shift, and a hard-abort NFKC-aware **Zero-PII Leak Assertion** (exit code `2` on residual PII).
* **Public CI Fixtures (`evals/datasets/real_anonymized/`):** **39 `.eml` fixtures** (`19` Japan, `4` real anonymized MUFG `text/plain`, `10` Vietnam, `6` security/OTP/forwarding traps) + **6 statement fixtures** (`4` `.csv` incl. Shift-JIS & PayPay EN, `1` `.xlsx`, `1` `.xls`).
* **Private Holdout (`evals/datasets/private_holdout/`, strictly `.gitignore`d):** Unseen real anonymized MUFG VISA Debit email + local real user uploads never used for prompt tuning.

### Layer 2: Targeted Synthetic, Adversarial, Unseen-Bank & Copilot v2 Suites
1. **`evals/run_evals.py`** (19 offline gates in `evals/reports/latest.md`; live + optional Judge in `evals/reports/live_benchmark.md`):
   * `synthetic_adversarial/template_drift.json` (`18` HTML + `text/plain` drift pairs)
   * `synthetic_adversarial/multimodal_edge_cases.json` (`36` cases; active channels `receipt_photo`, `voice`, `quick_text` scored; deprecated `batch_screenshot` skipped)
   * `synthetic_adversarial/entity_resolution.json` (`44` merge/FX-transfer/refund/negative pairs)
   * `synthetic_adversarial/agent_sql_and_security.json` (`52` Q&A, `24` EN/VI/JA indirect prompt injections, `12` SQL/RLS breakouts + cross-tenant read)
   * `synthetic_adversarial/onboarding_conversations.json` (`14` multi-turn conversational onboarding scenarios)
   * Generalization Ingestion `E1–E7` + 400-row batch throughput (`< 5.0s`)
2. **`evals/unseen_bank_eval.py`** (7 ADR-001 hard CI gates in `evals/reports/unseen_bank_eval_latest.md`):
   * `unseen_banks/resolution_bakeoff_v1.json` (`95` cases: `35` seen JP/VN + `60` unseen JP/VN/Global)
   * `adversarial_ingestion/verifier_cases_v1.json` (`8` corrupted/valid accounting verifier cases)
   * 3-Tier Excel/CSV recall, 25-page (500-row) clean-text PDF fast-path, `0%` Preview-vs-Confirm drift, PII & cost gates
3. **`evals/phase0_bakeoff.py`** (Live 3-trial A/B bake-off in `evals/reports/phase0_bakeoff_report.md` locking `RESOLUTION_MODE=hybrid`).
4. **`evals/copilot_v2_eval.py`** (`evals/datasets/copilot_v2/golden_suite.json`, **28 scenarios across 9 buckets** in `evals/reports/copilot_v2_latest.md`): Cross-lingual entity recall, negative false-merge traps, non-expense cashflow & transfer dedup, multi-turn `working_memory_json`, HITL teaching & reconciliation, prompt-injection/SQL security, v2.1 derived `compute_metrics` & time dimensions, symmetric P2P, and `BRAND_PARENT_MAP` sub-brands.

### Layer 3: Online Production Telemetry (`GET /api/v1/metrics/eval-summary`)
* Zero-PII aggregate endpoint (`pii_included: False`) measuring implicit user correction rate (`user_edited`), real Tier 1 vs Tier 2 hit rate and P50/P95 latency, cost per 1K tx, Day-1 (`day_1_to_7`) -> Day-30 (`day_22_plus`) active-learning curve, OTP/forwarding counts, and opt-in redacted parse-error reports.

### CI/CD Regression Gates & Target Benchmarks
* `.github/workflows/ci.yml` runs Backend (`alembic upgrade head`, `ruff`, strict `mypy`, 23-file `pytest`), Frontend (`lint`, `typecheck`, `build`), and Cloudflare Email Worker (`typecheck`, `vitest`).
* `.github/workflows/evals.yml` runs all 3 regression gates on every PR (`--mode offline`, plus manual `workflow_dispatch` for `live`): `evals.run_evals` (19 gates), `evals.unseen_bank_eval` (7 gates), and `evals.copilot_v2_eval --engine v2` (28 scenarios).

| Metric | Target / Release Gate | Eval Runner |
| :--- | :--- | :--- |
| Email Extraction Field F1 (`amount`, `currency`, `date`, `merchant`) | `>= 96.0%` | `evals.run_evals` |
| Multimodal Receipt / Voice / Quick-Text Field F1 | `>= 92.0%` | `evals.run_evals` |
| Self-Healing Template Hit Rate & Tier 1 P95 Latency | `>= 80.0%`; `< 50 ms` P95 | `evals.run_evals` |
| Template Drift Self-Healing Recovery (HTML + `text/plain`) | `>= 95.0%` | `evals.run_evals` |
| Entity Resolution Precision & False-Merge Rate | Precision `>= 98.0%`, False-Merge `< 1.0%` | `evals.run_evals` |
| Active-Learning Categorization Lift (Day 1 -> Day 30) | `Day-30 >= 92.0%` & `Lift > 0%` | `evals.run_evals` |
| Conversational Onboarding Slot F1 / Intent / Chip Relevance / Zero Hallucination | `>= 95%` / `>= 95%` / `>= 90%` / `100%` | `evals.run_evals` |
| Financial Agent Arithmetic Error Rate | `0.0%` | `evals.run_evals` & `copilot_v2_eval` |
| PostgreSQL RLS Tenant Isolation & Indirect Prompt Injection Block Rate | `100.0%` | `evals.run_evals` & `copilot_v2_eval` |
| Tabular (CSV/XLSX/XLS) & 25-Page Clean-Text PDF Recall | `>= 99.5%` tabular; `>= 99.0%` PDF (`< 6s`) | `evals.unseen_bank_eval` |
| Silent Corruption Escape Rate (Adversarial `StatementVerifier`) | `0.0%` | `evals.unseen_bank_eval` |
| Unseen-Bank True-Expense F1 (Zero-Shot / After 1 User Confirm) | `>= 93.0%` zero-shot; `>= 98.0%` after 1 confirm | `evals.unseen_bank_eval` |
| Statement Preview-vs-Confirm Drift & Confirm LLM Calls | `0.0%` drift, `0` LLM calls | `evals.unseen_bank_eval` |
| Copilot v2.1 Golden Suite (Offline CI / Live Release Bar) | `100%` offline (`28/28`); `>= 95%` live, `0` unconfirmed writes | `evals.copilot_v2_eval` |
| Real-World Operating Cost (31 Beta Users) | `< $0.20 / user / month` (`<= $0.02/statement`) | `evals.run_evals` & `unseen_bank_eval` |

---

## 8. Infrastructure, Cost Budget & Monorepo Layout

* **Local Development (`$0`):** `docker compose up --build` starts PostgreSQL 16 (`pgvector/pgvector:pg16` on host port `5433`), FastAPI backend (`8000`, auto-applying Alembic `0001`–`0008`, `COPILOT_ENGINE=v2`, `RESOLUTION_MODE=hybrid`, `LLM_MODE=mock`), and Next.js 15 frontend (`3000`) in `< 2 minutes`.
* **Production Cloud for ~31 Beta Users (~$10–$12/yr domain + ~$6–$9/mo):**
  * **Inbound Email:** Cloudflare Email Workers (Free tier) -> HMAC-SHA256 webhook to FastAPI.
  * **Frontend:** Vercel (Free tier).
  * **Database:** Neon or Supabase PostgreSQL + `pgvector` (Free tier 500MB).
  * **Backend:** Railway Hobby / Fly.io (~$5/mo, 24/7 no cold start).
  * **LLM + Observability:** Gemini API (~$1–$4/mo after template & schema caching) + Langfuse Cloud (Free tier).

```text
personal-finance-agent/
├── .github/workflows/
│   ├── ci.yml                     # Backend (ruff, mypy strict, alembic, pytest), Frontend, Email Worker
│   └── evals.yml                  # Automated PR regression gates (run_evals + unseen_bank_eval + copilot_v2_eval)
├── DESIGN.md                      # Nothing OS x Calm Tokyo Fintech mobile-first design system
├── docs/
│   ├── ARCHITECTURE.md            # This single source of truth
│   ├── ROADMAP_V2.md              # Post-V1 mobile dogfooding & V2 automation tracks
│   ├── adr/
│   │   ├── ADR-001-universal-ingestion-and-semantic-resolution.md
│   │   └── ADR-002-copilot-v2-architecture.md
│   └── GOAL_PROMPT*.md            # Historical phased /goal execution prompts
├── backend/
│   ├── app/
│   │   ├── api/                   # 8 routers: auth, onboarding, ingest, ledger, hitl, agent, sandbox, metrics
│   │   ├── core/                  # config, auth, database (RLS sessions), errors, rate_limit, security
│   │   ├── db/                    # SQLAlchemy 2.0 ORM models (16 tables + pgvector)
│   │   ├── privacy/               # PrivacyGate, OTP dropper, Gmail/Proton verifier, PII scrubber, injection guard
│   │   ├── llm/                   # LiteLLM gateway (native tool calling, finish_reason, BYOK/Ollama, Langfuse)
│   │   ├── ingestion/             # intake_router, tabular (3-tier Excel/CSV), pdf_engine, verifier, multimodal,
│   │   │                          # zengin, media_utils, dom_fingerprint, template_{engine,synthesizer,lifecycle}
│   │   ├── intelligence/          # semantic_staging, entity_resolver, brand_lexicon, backfill_entities,
│   │   │                          # resolution, memory, onboarding_{graph,agent,profiler,schemas}
│   │   ├── ledger/                # safe_to_spend (paycheck_cycle & liquid_balance), fx_service, reconciliation, service
│   │   ├── agent/                 # graph_v2 (v2.1 ReAct), ledger_query, metrics_calc, safe_sql, actions,
│   │   │                          # numeric_guard, graph (legacy v1), tools (legacy v1)
│   │   └── workers/               # PostgresJobQueue, ProactiveWorkerService, BackgroundWorkerRunner
│   ├── alembic/versions/          # Migrations 0001–0008 (tables, pgvector HNSW, RLS policies, roles, views)
│   └── tests/                     # 23 pytest suites (150 test cases: RLS, Pillars 1–4, Onboarding, ADR-001, ADR-002)
├── workers/
│   └── cloudflare-email/          # Cloudflare Email Worker (postal-mime + Web Crypto HMAC-SHA256 + vitest)
├── frontend/                      # Next.js 15.5 + React 19 + Tailwind + vaul 2-tab AI-first PWA
│   └── src/components/
│       ├── AppShell.tsx           # 2-tab bottom nav, minimal header, Sandbox telemetry gating, session persistence
│       ├── screens/               # LandingEntry, AnalystScreen (default tab), FlowScreen
│       ├── onboarding/            # AdaptiveOnboardingAgent, OnboardingQuestionView, OnboardingSummaryView
│       ├── analyst/               # 9 Generative UI blocks/cards + AutoForwardSetup (mounted in SettingsDrawer)
│       ├── flow/                  # SpendingDonutCard (SVG thin-stroke donut + category accordion)
│       └── sheets/                # SettingsDrawer, ReconcileSheet, TransactionDetailSheet, AiTelemetryDrawer,
│                                  # ParseErrorReportSheet
├── evals/
│   ├── tools/anonymize_eml.py     # Format-preserving PII anonymizer + NFKC Zero-PII leak assertion
│   ├── datasets/
│   │   ├── raw_staging/           # STRICTLY .gitignored (raw .eml before redaction)
│   │   ├── private_holdout/       # STRICTLY .gitignored (unseen real holdout)
│   │   ├── real_anonymized/       # 39 real anonymized .eml + 6 CSV/XLSX/XLS statements
│   │   ├── synthetic_adversarial/ # template_drift, multimodal, entity_resolution, agent_sql_security, onboarding
│   │   ├── adversarial_ingestion/ # verifier_cases_v1.json (8 accounting verifier cases)
│   │   ├── unseen_banks/          # resolution_bakeoff_v1.json (95 seen + unseen JP/VN/Global cases)
│   │   └── copilot_v2/            # golden_suite.json (28 Copilot v2.1 scenarios across 9 buckets)
│   ├── metrics/                   # scoring.py, judge.py, rate_limiter.py
│   ├── reports/                   # latest.md, live_benchmark.md, unseen_bank_eval_latest.md,
│   │                              # phase0_bakeoff_report.md, copilot_v2_latest.md
│   └── {run_evals,unseen_bank_eval,copilot_v2_eval,phase0_bakeoff}.py
├── docker-compose.yml             # 2-minute full local stack (Postgres 16 pgvector + Backend v2 + Frontend)
└── README.md                      # Production README (architecture, trade-offs, measured benchmarks, quickstart)
```
