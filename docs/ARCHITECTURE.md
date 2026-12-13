# AnFlow — System Architecture & Engineering Blueprint

> **AnFlow** *(An / 安心 Anshin + Flow)* — Privacy-First, Zero-Touch Multi-Currency AI Personal Finance Agent built for real cross-border users across **Japan (`JPY`) and Vietnam (`VND`)**, engineered as a production-grade AI systems architecture.

---

## 1. Product Vision, Target Users & Explicit Non-Goals

### Target Real-World Users
* **Initial Production Beta (~31 active users):** Vietnamese professionals/students living in **Japan** (~10 users dealing with `JPY` + `VND`, MUFG, PayPay, PayPay Card, Mobile PASMO/Suica, Rakuten Card, SMBC, Amazon JP, Wise, via Gmail or Proton Mail) and in **Vietnam** (~20 users dealing with `VND`, Vietcombank, Techcombank, MB, MoMo, Grab, Shopee).
* **Core Pain Points Solved:**
  1. **Zero-Friction Capture ("Homework" elimination):** 100% automatic email ingestion via unique forwarding aliases (cross-platform iOS/Android, zero bank credentials, zero Google CASA OAuth audit barrier) paired with **Batch Screenshot History Parsing** (1 screenshot of 8–15 transactions from PayPay/Suica/VCB/MoMo), receipt vision, and 3-second code-switched (`VN`/`JP`/`EN`) voice capture.
  2. **True Multi-Currency & Cross-Border Support:** Native `JPY`/`VND`/`USD` handling with historical FX snapshots and cross-currency internal transfer matching (e.g., Wise `JPY -> VND`).
  3. **Guilt-Free Financial Clarity:** Forward-looking **Safe-to-Spend** calculation + **Guilt-Free Balance Reconciliation** (reconcile unlogged cash drift in one step without red broken budgets).
  4. **Privacy-by-Design:** Local PII scrubbing before any LLM call, automatic dropping of OTP/security emails, and Zero Raw-Email Retention.

### Explicit Non-Goals (Strict V1 Scope Guard)
* **No** investment/brokerage tracking, NISA/iDeCo, crypto portfolios, or tax filing.
* **No** complex multi-user household split-billing, debt ledgers, or full corporate double-entry accounting UI.
* **Minimalist 3-Screen Mobile-First PWA:**
  1. **Safe-to-Spend & Transaction Feed**
  2. **Quick Capture (Batch Screenshot / Receipt / Voice / Text / CSV-PDF) & 1-Tap HITL Review Inbox**
  3. **AI Financial Analyst & Auto-Forwarding Settings**
* Plus a **1-Click Recruiter Sandbox Mode** (no sign-in required) for 30-second live architectural evaluation.

---

## 2. High-Level System Architecture

```mermaid
flowchart TD
    subgraph Inputs["Ingestion Channels (Japan & Vietnam)"]
        EM["Email Auto-Forwarding (Cloudflare Email Workers)"]
        IMG["Batch History Screenshots (PayPay/Suica/VCB/MoMo) & Paper Receipts"]
        AUD["3s Code-Switched Voice (VN/JP/EN)"]
        TXT["Quick-Text & CSV/PDF Statements"]
    end

    subgraph Privacy["Tier 0: Local Privacy & Security Gate"]
        OTP["OTP & Auth Email Dropper"]
        PII["Local PII Scrubber (Accounts, Cards, Phones, Addresses)"]
        GUARD["Prompt Injection Sanitizer & Untrusted Delimiters"]
    end

    subgraph Pillar1["Pillar 1: Self-Healing Hybrid Extraction"]
        T1["Tier 1: Declarative Template Engine (JSON CSS/Regex - $0, <20ms)"]
        T2["Tier 2: LiteLLM Gateway -> Gemini Flash Multimodal (Pydantic v2)"]
        SYNTH["Declarative Template Synthesizer & Shadow Validator"]
    end

    subgraph Pillar23["Pillars 2 & 3: Resolution & Active Memory"]
        DEDUP["Cross-Account Entity Resolution (Receipt+Card Merge, FX Transfer Link)"]
        MEM["3-Tier Categorizer (User Rules -> pgvector Memory -> Tier 1 Fallback)"]
        HITL["Human-in-the-Loop Queue (1-Tap Confirmation in PWA)"]
    end

    subgraph Storage["PostgreSQL 16 + pgvector + Row-Level Security"]
        LEDGER["Multi-Currency Cash-Flow Ledger & FX Daily Rates"]
        VEC["User Semantic Memory (pgvector Embeddings)"]
        TPL["Versioned Bank Parser Templates (JSON)"]
        JOB["Postgres Job Queue & Proactive Scheduler"]
    end

    subgraph Pillar4["Pillar 4: LangGraph Deterministic Financial Agent"]
        LG["LangGraph State Machine (Checkpoints & Guardrails)"]
        TOOLS["Typed Deterministic Tools (80% Standard Queries - 0% LLM Math)"]
        SQL["Sandboxed Read-Only Text-to-SQL (20% Ad-Hoc - sqlglot AST + RLS)"]
        PRO["Proactive Worker (Ghost Subscriptions & Weekly Digest)"]
    end

    subgraph Surfaces["UI, Observability & Evals"]
        PWA["Next.js Mobile-First PWA + 1-Click Recruiter Sandbox"]
        LF["Langfuse Observability (PII-Redacted Traces, Cost, Latency)"]
        CI["GitHub Actions CI/CD Eval Harness (Golden + Injection Suites)"]
    end

    EM --> OTP --> PII --> GUARD
    IMG --> PII
    AUD --> PII
    TXT --> PII

    GUARD --> T1
    T1 -- "Template Hit & Valid" --> DEDUP
    T1 -- "Unseen Format / Drift" --> T2
    T2 --> SYNTH --> TPL
    T2 --> DEDUP

    DEDUP --> MEM
    MEM -- "Confidence >= 0.80" --> LEDGER
    MEM -- "Confidence < 0.80" --> HITL
    HITL -- "Feedback Updates Memory" --> VEC
    HITL --> LEDGER

    LEDGER <--> TOOLS
    LEDGER <--> SQL
    VEC <--> MEM
    TPL --> T1
    JOB --> PRO --> PWA

    PWA <--> LG
    LG --> TOOLS
    LG --> SQL

    T2 -.-> LF
    LG -.-> LF
    CI -.-> Pillar1
    CI -.-> Pillar23
    CI -.-> Pillar4
```

---

## 3. Detailed Specification of the 4 AI Engineering Pillars

### Pillar 1: Privacy-First & Self-Healing Hybrid Extraction
1. **Local Privacy & Security Gate (`backend/app/privacy/`):**
   * **OTP & Security Alert Dropper:** Detects OTP codes, 2FA login alerts, and password reset emails (`VN`/`JP`/`EN` patterns) and drops them immediately—never persisted, never sent to an LLM.
   * **Email Forwarding Verification Interceptor:** Detects official forwarding confirmation emails from **Gmail** (`forwarding-noreply@google.com`), **Proton Mail**, and **Outlook/iCloud**, extracts the verification code/URL, attaches it to the user's onboarding status inside the PWA, and drops the raw email.
   * **Deterministic Local PII Scrubber:** Runs locally before any external LLM call or trace log. Masks full bank account numbers, credit card numbers (retaining only last-4 token `[CARD_9012]` for account disambiguation), phone numbers, postal/delivery addresses, and personal emails across VN/JP/US formats.
   * **Zero Raw-Email Retention:** Raw email payloads exist only transiently during ingestion processing and are discarded once structured extraction completes.
   * **Untrusted Input Isolation:** Wraps external email/merchant text in explicit untrusted delimiters and enforces strict Pydantic schema-only extraction to resist **Indirect Prompt Injection**.
2. **Self-Healing Declarative Template Engine (`backend/app/ingestion/`):**
   * **Zero `eval()` / `exec()` Risk:** Templates are strictly declarative JSON specs (`sender_domain`, `subject_regex`, `dom_structure_hash`, `css_selectors`, `field_regexes`, `currency_hint`, `date_format`).
   * **Lifecycle (`candidate` -> `shadow` -> `active` -> `degraded`):**
     * *Unseen format:* Tier 2 LLM (Gemini Flash via LiteLLM) extracts the structured transaction batch AND synthesizes a `candidate` declarative template JSON.
     * *Shadow Validation:* On the next 2–3 matching emails, the engine executes both the `candidate`/`shadow` template and Tier 2 LLM in parallel. Once field-level agreement hits 100% across the validation window, the template promotes to `active` (`$0` LLM cost, `<20ms` latency).
     * *Self-Healing Drift Recovery:* If a bank updates its HTML layout and an `active` template fails parsing or Pydantic validation, it immediately degrades (`status = degraded`), falls back seamlessly to Tier 2 LLM (zero user-facing failure), and synthesizes a new `v+1` candidate template.
3. **Unified Native Multimodal Extractor:**
   * All non-email inputs share one Pydantic v2 output contract (`ExtractedTransactionBatch`):
     * **Batch Screenshot History Parser:** Extracts 8–15 transactions in one pass from a single scrolling/standard screenshot of PayPay, Mobile PASMO/Suica (Apple Wallet / Mobile PASMO), VCB, Techcombank, MB, or MoMo history.
     * **Paper Receipts & Transfer Screenshots:** Handles Japanese convenience store/supermarket receipts, Vietnamese transfer confirmations, and mixed-language receipts.
     * **3-Second Code-Switched Voice & Quick-Text:** Directly sent to Gemini Flash native audio/text (no separate Whisper server required), splitting multi-currency sentences (e.g., *"trưa ăn ramen 1100 yên, chuyển mẹ 5 triệu"*) into distinct `JPY` and `VND` transaction items.
     * **CSV/PDF Bank Statement Import:** Batch upload parser with **automatic Japanese/Vietnamese encoding detection (`Shift-JIS` / `cp932`, `UTF-8-SIG`, `UTF-8`)** for MUFG, PayPay, PayPay Card, and VN bank exports, with chunking and idempotent deduplication.

### Pillar 2: Cross-Account Entity Resolution & Multi-Currency Deduplication
* **Real-World Scenarios Handled:**
  1. **Receipt + Bank/Card Charge Merge:** Grab/Amazon/Shopee receipt email (rich merchant & item metadata) + credit card/bank debit email for the same amount within a time window -> merged into a single rich transaction (`status = merged_duplicate`, linking `primary_tx_id`).
  2. **Batch Screenshot vs. Email Dedup:** Uploading a PayPay/VCB screenshot containing transactions already ingested via email -> idempotently deduplicated without creating double entries.
  3. **Cross-Currency Internal Transfer & Card Repayment Linking:** Debit `50,000 JPY` (Wise/SMBC) + Credit `8,450,000 VND` (VCB) within 24–72h (within FX market band +/-5% fee tolerance), or bank-to-credit-card repayment -> linked via shared `transfer_group_id` with `tx_type = 'transfer'` so spending/income totals remain exact.
* **2-Stage Architecture:**
  * *Stage 1 (Deterministic Candidate Blocking):* Fast SQL query matching amount/FX-converted band + time window per `user_id`.
  * *Stage 2 (Semantic / LLM Tie-Breaker):* Invokes Tier 1 LLM only for ambiguous candidate pairs; medium-confidence matches route to the 1-tap HITL queue.

### Pillar 3: Personalized Active-Learning Categorization & Memory
* **Cost-Ordered 3-Tier Classifier:**
  1. **Tier 0a — Explicit User Rules (`$0`):** Deterministic matcher on user-confirmed conditions (e.g., `merchant == "NGUYEN VAN A" AND amount ~ 8,000,000 VND -> Rent`).
  2. **Tier 0b — Semantic Vector Memory (`pgvector`, `$0` LLM):** Retrieves top-k past user-confirmed transactions using multilingual embeddings (`VN`/`JP`/`EN`). High cosine similarity + label consensus -> auto-confirmed.
  3. **Tier 1 — LLM Classifier + Confidence Calibration:** Invoked only for unfamiliar merchants/contexts. If `confidence < 0.80`, routed to the 1-tap **HITL Inbox**.
* **Active-Learning Feedback Loop:** Every 1-tap user correction in the PWA immediately writes/updates the user's `category_memory` vector and suggests promoting a deterministic `user_rule` after >=2 consistent corrections.

### Pillar 4: Deterministic Financial Agent & Safe-to-Spend (LangGraph)
* **Strict Rule:** **The LLM NEVER performs arithmetic, percentages, or FX conversions.** All numerical outputs must come from deterministic Python/SQL tools using `Decimal` arithmetic.
* **LangGraph State Machine (`backend/app/agent/`):**
  * `router_node`: Classifies intent (`safe_to_spend`, `standard_analytics`, `ad_hoc_sql`, `reconcile_balance`, `general_guidance`).
  * `typed_tools_node` (80% of queries): Strictly typed Pydantic tools backed by parameterized SQL & deterministic Python calculators:
    * `calculate_safe_to_spend(user_id, as_of_date)` = `Current Liquid Balances - Upcoming Confirmed Obligations (rest of cycle) - Savings Target` (broken down per remaining day & week in user's `base_currency`).
    * `get_spending_breakdown(user_id, start_date, end_date, group_by, currency_mode)`
    * `detect_recurring_subscriptions(user_id, lookback_days)`
    * `detect_spending_anomalies(user_id, period)`
    * `reconcile_account_balance(user_id, account_id, actual_balance)` -> creates a guilt-free `tx_type = 'adjustment'` (`Unlogged Cash / Drift`) record.
  * `safe_sql_node` (20% ad-hoc analytical queries): Protected by **4 defense layers**:
    1. **AST Validation (`sqlglot`):** Permits strictly a single `SELECT` statement over whitelisted analytical tables/views; blocks DDL, DML, CTE writes, and system catalog tables (`pg_catalog`, `information_schema`).
    2. **PostgreSQL Row-Level Security (RLS) + Read-Only Role:** Executed under DB role `readonly_agent` inside a read-only transaction with `SET LOCAL app.current_user_id = :uid`. Enforces hard tenant isolation at the database engine level even under prompt injection.
    3. **Resource Caps:** Enforces `SET LOCAL statement_timeout = '3000ms'` and mandatory `LIMIT <= 100`.
    4. **Bounded Repair Loop:** Up to 2 automatic SQL error-repair retries before graceful fallback.
  * `synthesizer_node`: Translates exact tool output tables into concise, grounded natural-language answers (with inline numeric citations).
* **Proactive Background Worker (`backend/app/workers/`):**
  * Backed by PostgreSQL job queue (`ingest_jobs`) + lightweight async scheduler inside FastAPI (no Redis required for 31-user scale).
  * Runs **Ghost Subscription Hunter** (alerts 3 days before detected recurring renewals) and **Weekly Guilt-Free Digest** (weekly summary + Safe-to-Spend reset + gentle cash reconciliation prompt).

---

## 4. LLM Gateway & Routing Strategy (`LiteLLM`)

* **Provider Abstraction:** All LLM and embedding calls pass through `backend/app/llm/gateway.py` using `LiteLLM`, supporting **BYOK** (user-supplied API key) and **self-hosted Ollama** via environment configuration.
* **Routing Tiers:**
  * **Tier 0 (`$0`):** Local PII Scrubber, Declarative Email Templates, Explicit Rules, `pgvector` Memory, Deterministic Math/SQL Tools.
  * **Tier 1 (Primary Multimodal — Gemini 2.5 Flash):** Email extraction (template misses/drift), template synthesis, Batch Screenshot History vision, receipt vision, 3s mixed VN/JP/EN audio, quick-text parsing, dedup tie-breaker, fallback categorization.
  * **Tier 2 (Deep Reasoning — Gemini 2.5 Pro / Claude Sonnet):** Complex LangGraph planning, Safe Text-to-SQL generation/repair, deep anomaly analysis, LLM-as-a-Judge in Evals.
  * **Automatic Failover:** Configured fallback to OpenAI (`gpt-4o-mini` / `gpt-4o`) on 429/5xx with exponential backoff.
  * **Multilingual Embeddings:** `gemini-embedding-001` (768-dim, strong VN/JP/EN cross-lingual semantics) stored in `pgvector`.
* **Observability:** Full span instrumentation into **Langfuse** (PII-redacted inputs/outputs, model tier, token usage, latency P50/P95, USD cost per call).

---

## 5. Core PostgreSQL Schema (`PostgreSQL 16 + pgvector + RLS`)

All user-owned tables enforce PostgreSQL Row-Level Security:
`CREATE POLICY tenant_isolation ON <table> USING (user_id = current_setting('app.current_user_id', true)::uuid);`

```text
users
  id (uuid PK), email (unique), display_name, base_currency (default 'JPY' or 'VND'),
  timezone, ingest_alias_token (unique), gmail_forward_status, gmail_verify_url (nullable, short TTL),
  settings_json (monthly_savings_target, cycle_start_day, byok_config_encrypted), created_at

accounts
  id (uuid PK), user_id (FK -> users), name, institution, currency, account_type
  ('bank' | 'credit_card' | 'e_wallet' | 'cash'), last4_masked, current_balance (numeric(18,4)),
  last_reconciled_at, created_at

categories
  id (uuid PK), user_id (nullable FK -> users for custom, NULL for system defaults),
  slug, name_en, name_vi, name_ja, icon, kind ('expense' | 'income' | 'transfer' | 'adjustment')

transactions
  id (uuid PK), user_id (FK -> users), account_id (nullable FK -> accounts),
  tx_type ('expense' | 'income' | 'transfer' | 'refund' | 'adjustment'),
  amount_original (numeric(18,4)), currency_original (char(3)),
  fx_rate_to_base (numeric(18,8)), amount_base (numeric(18,4)),
  occurred_at (timestamptz), merchant_raw_sanitized, merchant_normalized,
  category_id (FK -> categories), transfer_group_id (nullable uuid),
  primary_tx_id (nullable FK -> transactions), source_channel
  ('email' | 'batch_screenshot' | 'receipt_photo' | 'voice' | 'quick_text' | 'csv_pdf' | 'reconciliation'),
  confidence_score (float), status ('auto_confirmed' | 'needs_review' | 'merged_duplicate'),
  idempotency_key (nullable unique per user), metadata_json, created_at

parser_templates
  id (uuid PK), sender_domain, subject_pattern, dom_structure_hash,
  spec_json (jsonb — declarative CSS/XPath + regex spec),
  status ('candidate' | 'shadow' | 'active' | 'degraded'),
  shadow_passes (int), hit_count (int), fail_count (int), version (int),
  created_at, updated_at

category_memory
  id (uuid PK), user_id (FK -> users), merchant_text, embedding (vector(768)),
  category_id (FK -> categories), confirm_count (int), updated_at

user_rules
  id (uuid PK), user_id (FK -> users), match_condition_json (jsonb),
  target_category_id (FK -> categories), target_tx_type, priority (int), created_at

recurring_obligations
  id (uuid PK), user_id (FK -> users), name, merchant_pattern, amount (numeric(18,4)),
  currency (char(3)), cadence ('monthly' | 'yearly' | 'weekly'),
  next_due_date (date), is_confirmed (bool), detected_by ('user' | 'agent'), created_at

fx_rates_daily
  rate_date (date), base_currency (char(3)), quote_currency (char(3)),
  rate (numeric(18,8)), PRIMARY KEY (rate_date, base_currency, quote_currency)

ingest_jobs
  id (uuid PK), user_id (FK -> users), channel, status ('queued' | 'processing' | 'done' | 'failed'),
  attempts (int), extraction_tier ('template' | 'llm' | 'dropped_otp' | 'gmail_verify'),
  latency_ms (int), estimated_cost_usd (numeric(10,6)), error_code, created_at, completed_at
```

---

## 6. Frontend PWA, Progressive Onboarding & Recruiter Sandbox

### 3-Screen Mobile-First PWA (`frontend/` — Next.js App Router + TypeScript + Tailwind)
1. **Screen 1 — Safe-to-Spend & Feed:** Hero Safe-to-Spend number (daily & remaining cycle in base currency + original currency breakdown), 1-tap **"Reconcile Cash Balance"** button (guilt-free adjustment), clean transaction timeline with currency badges, merged-duplicate indicators, and an opt-in **"Report Parse Error (Redacted Preview)"** action that shows the PII-scrubbed payload before user confirmation.
2. **Screen 2 — Quick Capture & HITL Inbox:**
   * Top action bar: **Upload History Screenshot (Batch)**, **Snap Receipt**, **Hold-to-Talk 3s Voice**, **Quick-Text Box**, **Import CSV/PDF**.
   * Below: **Needs Review (HITL)** cards with 1-tap category/transfer confirmation buttons (immediately updates `category_memory`).
3. **Screen 3 — AI Financial Analyst & Auto-Forward Setup:**
   * Conversational LangGraph Analyst UI showing grounded numeric tables, tool execution badges (Typed Tool vs. Sandboxed SQL), and proactive alerts (Ghost Subscriptions / Anomalies).
   * **Progressive Onboarding / Auto-Forward Setup:**
     * *Mobile-first Day 1:* Users immediately experience value in 10 seconds via Batch Screenshot / Voice / Receipt—never blocked by Gmail filter setup (since Gmail mobile apps cannot create forwarding filters).
     * *Desktop Upgrade (30s Guided Wizard):* Provider-aware setup guide supporting **Gmail (Free auto-forward)** and **Proton Mail (Paid auto-forward, with clear note + Gmail tip for Proton Free users)**, copy-paste region filter presets (`Japan`: MUFG/PayPay Card/Rakuten/SMBC/Amazon JP/Wise, `Vietnam`: VCB/TCB/Grab/Shopee, `Both`) + unique alias (`u_xxx@ingest.anflow.app`) + auto-surfaced **"Confirm Email Forwarding"** button captured by backend when the provider sends its verification email.

### 1-Click Recruiter Sandbox Mode
* Unauthenticated **"Launch Live Demo"** button spins up an isolated ephemeral demo user pre-seeded with 90 days of realistic Tokyo + Saigon multi-currency transactions.
* Includes an **"AI Engineering Showcase"** drawer allowing recruiters to trigger live:
  1. **Simulate Unseen Bank Email & Template Drift:** Watch *PII Scrubber -> Template Miss -> LLM Synthesis -> Shadow Validation -> `$0` Template Hit* live with latency & token cost telemetry.
  2. **Simulate Indirect Prompt Injection Email:** Watch malicious instructions inside a spam/receipt email get neutralized while legitimate extraction/guardrails hold.
  3. **Inspect Live Trace:** View structured execution steps, SQL AST validation log, and Langfuse trace metadata.

---

## 7. 3-Layer Evaluation Strategy, Security Suite & Target KPIs (`evals/`)

To avoid the common "overly clean synthetic data" trap while maintaining strict financial privacy, AnFlow uses a **3-Layer Evaluation Strategy**:

### Layer 1: Real-World Format-Preserving Anonymized Dataset (`real_anonymized/` + gitignored `private_holdout/`)
* **Why:** Real bank emails (Rakuten Card, SMBC, Vietcombank, Techcombank) and mobile history screenshots (PayPay, Suica, VCB, MoMo) contain messy nested HTML tables, legacy encodings, truncated merchant strings, and clipped layouts that LLM-generated synthetic emails fail to capture.
* **Format-Preserving Anonymizer (`evals/tools/anonymize_eml.py`):** Reads raw `.eml` files placed in gitignored `evals/datasets/raw_staging/`, preserves 100% of real bank DOM/HTML structure, and deterministically replaces PII while preserving format:
  * Real names -> `NGUYEN VAN TEST` / `TARO YAMADA`
  * Account / Card numbers -> synthetic format-matched tokens (`0000123456`, `****9999`)
  * Amounts -> random jitter (+/-17%) preserving exact punctuation & currency formatting (`¥3,480`, `1,250,000 VND`)
  * Timestamps -> uniform date shift (e.g., `-45 days`) preserving exact inter-transaction deltas for Entity Resolution testing
  * Includes an automated **Zero-PII Leak Assertion** failing if any user-supplied sensitive token survives redaction.
* **Split:** Public CI set (`evals/datasets/real_anonymized/`) vs. strictly gitignored **Private Holdout Set** (`evals/datasets/private_holdout/`) never used for prompt tuning.

### Layer 2: Targeted Synthetic & Adversarial Dataset (`synthetic_adversarial/`)
Used specifically for critical edge cases and security attacks rarely present in normal personal inboxes:
* `evals/datasets/synthetic_adversarial/template_drift.json` (15+ DOM-mutated pairs built from real anonymized HTML to test Self-Healing recovery)
* `evals/datasets/synthetic_adversarial/entity_resolution.json` (40+ dedup, cross-currency FX transfer with fee variance, refund, and tricky negative near-duplicate pairs)
* `evals/datasets/synthetic_adversarial/agent_sql_and_security.json` (50+ multi-currency analytical Q&A + **20+ Indirect Prompt Injection** payloads hidden in emails/merchants + cross-tenant RLS break-out attempts)
* `evals/datasets/synthetic_adversarial/multimodal_edge_cases.json` (30+ batch screenshot, receipt OCR, and 3-language VN/JP/EN code-switched voice/text cases)

### Layer 3: Online Production Telemetry & Opt-In Eval Flywheel (31 Beta Users, Zero Raw-Email Storage)
* **Implicit Correction Rate:** Tracks percentage of auto-ingested transactions edited by users (amount, category, or unmerge) vs. accepted without edits (stores error category, template ID, and confidence score only—never PII).
* **Real Template Hit Rate & Latency:** Live Tier 1 (`$0`, `<20ms`) vs. Tier 2 LLM distribution across real VN & JP bank traffic.
* **Day-1 -> Day-30 Active Learning Curve:** Measures real auto-confirm precision lift across Week 1 vs. Week 4 per user cohort.
* **Opt-In Eval Flywheel:** Users encountering a misparsed email/screenshot can click **"Report Parse Error (Redacted Preview)"**, inspect the PII-scrubbed payload, and opt-in to convert real production failures into permanent regression tests.

### Target Portfolio Benchmarks (CI/CD Gated in `.github/workflows/evals.yml`)
| Metric | Target |
| :--- | :--- |
| Email Extraction Field F1 (`amount`, `currency`, `date`, `merchant`) | `>= 96%` |
| Multimodal Batch Screenshot / Receipt / Voice Field F1 | `>= 92%` |
| Self-Healing Template Hit Rate (steady-state) & Tier 1 P95 Latency | `>= 80%` hit rate; `< 50ms` P95 (vs. `~1.8s` LLM baseline) |
| Entity Resolution Precision & False-Merge Rate | Precision `>= 98%`, False-Merge `< 1%` |
| Active-Learning Categorization Lift (Day 1 -> Day 30 simulation) | Measurable lift (e.g., `~72% -> >= 92%`) + LLM call drop |
| Financial Agent Arithmetic Error Rate | `0%` |
| PostgreSQL RLS Tenant Isolation & Indirect Prompt Injection Block Rate | `100%` |
| Real-World Operating Cost (31 Beta Users) | `< $0.20 / user / month` |

---

## 8. Infrastructure, Cost Budget & Monorepo Layout

* **Local Development (`$0`):** `docker-compose.yml` starts PostgreSQL 16 (`pgvector`), FastAPI backend, Next.js frontend, and Mock Ingest API in `< 2 minutes`.
* **Production Cloud for ~31 Beta Users (~$10–$12/yr domain + ~$6–$9/mo):**
  * **Inbound Email:** Cloudflare Email Workers (Free tier) -> HMAC-signed webhook to FastAPI.
  * **Frontend:** Vercel (Free tier).
  * **Database:** Neon or Supabase PostgreSQL + `pgvector` (Free tier 500MB).
  * **Backend:** Railway Hobby / Fly.io (~$5/mo, 24/7 no cold start).
  * **LLM + Observability:** Gemini API (~$1–$4/mo after template caching) + Langfuse Cloud (Free tier).

```text
personal-finance-agent/
├── .github/workflows/
│   ├── ci.yml                     # Ruff, mypy, pytest, frontend lint/build
│   └── evals.yml                  # Automated AI evaluation regression gate
├── docs/
│   ├── ARCHITECTURE.md            # This single source of truth
│   └── GOAL_PROMPTS.md            # 4 phased /goal execution prompts
├── backend/
│   ├── app/
│   │   ├── api/                   # FastAPI routers (auth, ingest, ledger, hitl, agent, sandbox)
│   │   ├── core/                  # Settings, auth, Postgres RLS session, decimal/FX utils
│   │   ├── privacy/               # OTP dropper, Gmail verify interceptor, Local PII Scrubber, injection guard
│   │   ├── llm/                   # LiteLLM gateway (routing, fallback, BYOK/Ollama, Langfuse)
│   │   ├── ingestion/             # Declarative template engine, synthesizer, shadow validator, multimodal extractor
│   │   ├── intelligence/          # Entity resolution, dedup/transfer matching, pgvector active-learning memory
│   │   ├── ledger/                # Cash-flow ledger service, FX service, Safe-to-Spend, guilt-free reconciliation
│   │   ├── agent/                 # LangGraph state machine, typed tools, sqlglot+RLS safe SQL
│   │   └── workers/               # Async Postgres job queue & proactive cron worker
│   ├── alembic/                   # Migrations (tables, pgvector indexes, RLS policies, readonly_agent role)
│   └── tests/                     # Unit, integration, and RLS security isolation tests
├── workers/
│   └── cloudflare-email/          # Cloudflare Email Worker (inbound MIME -> signed webhook)
├── frontend/                      # Next.js (App Router, TypeScript, Tailwind, 3-screen PWA + Sandbox)
├── evals/
│   ├── tools/
│   │   └── anonymize_eml.py       # Format-preserving PII anonymizer for real .eml files + leak check
│   ├── datasets/
│   │   ├── raw_staging/           # STRICTLY .gitignored (local raw .eml & screenshots before redaction)
│   │   ├── private_holdout/       # STRICTLY .gitignored (real-anonymized holdout for unbiased scoring)
│   │   ├── real_anonymized/       # Public CI-safe real bank HTML structures (format-preserving redacted)
│   │   └── synthetic_adversarial/ # Template drift, Indirect Prompt Injection, RLS attacks, rare edge cases
│   ├── metrics/                   # Programmatic assertions & LLM-as-a-Judge rubrics
│   └── run_evals.py               # CLI runner outputting markdown benchmark comparison tables
├── docker-compose.yml             # 2-minute full local stack
└── README.md                      # Production README (diagram, trade-offs, eval numbers, failure analysis, demo)
```
