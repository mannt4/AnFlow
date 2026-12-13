# AnFlow — Privacy-First Multi-Currency Personal Finance AI Agent

**AnFlow** (*An / 安心* — peace of mind + effortless cash flow) is a production-grade, privacy-first personal finance AI agent built for real cross-border life in **Japan (`JPY`)** and **Vietnam (`VND`)**, where Open Banking APIs like Plaid are unavailable, banking emails arrive as ISO-2022-JP or `text/plain` alerts, cash & e-wallets (`PayPay`, `PASMO`, `MoMo`) dominate daily spending, and users refuse to grant full-inbox OAuth access.

Instead of burning LLM tokens on every recurring bank alert or trusting an LLM to do mental math on user balances, AnFlow combines a **self-healing declarative template engine** (supporting both HTML DOM and `text/plain` line-label skeletons), **cross-account entity resolution**, **pgvector active-learning merchant memory**, and an **RLS-sandboxed LangGraph financial analyst** — verified by a **3-layer evaluation harness** including real anonymized Japanese bank emails.

---

## 1-Click Recruiter Sandbox & 2-Minute Local Quickstart

### Quickstart (`docker compose`)

Zero API keys required — defaults to deterministic offline `$0` mode (`LLM_MODE=mock`) with full PostgreSQL 16 + `pgvector` + Row-Level Security (RLS) migrations applied automatically:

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

> **Optional Live LLM Mode:** Set `LLM_MODE=live` and add `GEMINI_API_KEY` (and optional `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY`) in `.env`, then restart the backend container.

### 1-Click Recruiter Sandbox Walkthrough (No Sign-In Required)

1. Open `http://localhost:3000` and click **`LAUNCH LIVE DEMO (NO SIGN-IN)`**.
2. AnFlow provisions an isolated ephemeral tenant via `POST /api/v1/sandbox/start` seeded with **90 days of realistic Tokyo ↔ Saigon financial history** (`MUFG`, `PayPay`, `PayPay Card`, `PASMO`, `Vietcombank`, `MoMo`, `Wise` `JPY → VND` transfers, recurring rent/utilities, cross-channel merged duplicates, and pending HITL items).
3. Explore the 3 focused screens:
   - **Flow:** Multi-currency **Safe-to-Spend** hero (`JPY` / `VND` instant toggle), guilt-free **Reconcile Balance** sheet, and multi-currency activity feed with `MERGED`/`TRANSFER` badges and opt-in **Report Parse Error (Redacted Preview)**.
   - **Capture:** Batch History Screenshot uploader (`PayPay`, `PASMO`, `VCB`, `MoMo`), Receipt Photo, **3-second VN/JP/EN Voice Capture**, Quick Text, Shift-JIS / UTF-8 CSV importer, and 1-tap **Needs Review (HITL)** active-learning cards.
   - **Analyst:** Natural-language financial Q&A streamed via SSE (`ROUTER → TYPED_TOOL / SAFE_SQL → SYNTHESIZER`) into **6 typed Declarative UI Blocks** (Safe-to-Spend, proportional mini-bar breakdown, subscription radar, anomaly signals, grounded tables, and collapsible SQL/RLS execution trace pill — zero LLM arithmetic), plus collapsible **Email Auto-Forwarding** setup (Gmail & Proton Mail).
4. Open the **AI Telemetry Drawer** (floating **`AI TELEMETRY`** pill at bottom-right) to trigger two live backend engineering demos inside your isolated sandbox:
   - **Simulate Template Drift:** Runs an email through `candidate → shadow → active ($0, <20ms) → HTML drift degradation → self-healing v2 recovery`.
   - **Simulate Prompt Injection:** Fires an adversarial email containing an indirect prompt injection + SQL breakout attempt and displays the layer-by-layer defense trace verifying zero ledger corruption.

---

## System Architecture

```mermaid
flowchart TD
    subgraph Channels["Multi-Channel Ingestion"]
        CF["Cloudflare Email Worker (MIME + HMAC-SHA256)"]
        PWA["Next.js 15 PWA (Batch Screenshots, Voice, Receipt, Quick Text, Shift-JIS CSV)"]
    end

    subgraph Tier0["Tier 0: Local Privacy & Security Gate (Before Any LLM)"]
        OTP["OTP / 3-D Secure Dropper (Discard Immediately)"]
        FWD["Gmail & Proton Forwarding Verifier (Extract Link Only)"]
        PII["Local PII Scrubber & Injection Scanner (Names, Accounts, Cards, Phones)"]
    end

    subgraph Pillar1["Pillar 1: Self-Healing Extraction Pipeline"]
        FP["Structural Fingerprint (HTML DOM Hash OR text/plain Line-Label Skeleton)"]
        T1["Tier 1: Declarative JSON Template Engine ($0, <20ms, Zero eval/exec)"]
        T2["Tier 2: LiteLLM Multimodal Gateway (Structured JSON + Self-Verify)"]
        SYN["Template Lifecycle (candidate -> shadow -> active -> degraded -> v2)"]
    end

    subgraph Pillar23["Pillar 2 & 3: Entity Resolution & Active-Learning Memory"]
        ER["Deterministic Rules + LLM Tie-Breaker (Receipt+Card Merge, Wise FX Transfer, Refunds)"]
        MEM["3-Tier Categorizer (User Rules -> pgvector 768-dim k-NN -> LLM Fallback)"]
    end

    subgraph Storage["PostgreSQL 16 + pgvector (Strict Row-Level Security)"]
        DB[("anflow_app (NOBYPASSRLS) · Ledger, Templates, Memory · Zero Raw Email Retention")]
        RO[("readonly_agent (SELECT-Only + RLS + 3s Timeout)")]
    end

    subgraph Pillar4["Pillar 4: Financial Analyst & Telemetry"]
        LG["LangGraph Hybrid Agent (Typed SQL Tools + sqlglot AST Safe-SQL)"]
        OBS["Layer 3 Online Eval Telemetry (/api/v1/metrics/eval-summary) + Langfuse"]
    end

    CF --> Tier0
    PWA --> PII
    OTP -. "Dropped (0 Stored)" .-> OBS
    FWD -. "Verify Link Only" .-> DB
    PII --> FP
    FP --> T1
    T1 -- "Active Template Hit" --> ER
    T1 -- "Miss / Drift Degraded" --> T2
    T2 --> SYN
    SYN -. "Promote / Heal" .-> T1
    T2 --> ER
    ER --> MEM
    MEM --> DB
    DB --> RO
    RO --> LG
    DB --> OBS
```

### Repository Structure

- `backend/` — FastAPI + SQLAlchemy 2.0 (async) + Alembic + PostgreSQL `pgvector` + RLS (`app/privacy/`, `app/ingestion/`, `app/intelligence/`, `app/ledger/`, `app/agent/`, `app/workers/`, `app/api/`).
- `frontend/` — Next.js 15 App Router + TypeScript + Tailwind CSS + `vaul` Nothing-inspired mobile-first PWA with 6 typed Declarative UI Blocks.
- `workers/cloudflare-email/` — Cloudflare Email Routing Worker (TypeScript) that parses RFC 5322 MIME (`ISO-2022-JP`, `Shift-JIS`, `UTF-8`, `base64`, `quoted-printable`), signs payloads with HMAC-SHA256 + timestamp replay protection, and forwards to FastAPI.
- `evals/` — 3-Layer Evaluation Harness (`tools/anonymize_eml.py`, `datasets/real_anonymized/`, `datasets/synthetic_adversarial/`, `metrics/`, `run_evals.py`, `reports/latest.md`).
- `docs/ARCHITECTURE.md` — Detailed system design specification, database schema, and KPI definitions.

---

## Engineering Trade-Off Analysis

### 1. Email Auto-Forwarding + Batch Screenshots vs. Plaid / Google CASA OAuth
- **Context:** Plaid has no consumer coverage in Vietnam or Japan, Japanese banks block screen-scraping aggregators with aggressive 2FA/CAPTCHAs, and requesting Gmail `gmail.readonly` OAuth triggers Google's annual CASA Tier 2 security audit plus justified user distrust.
- **Decision:** Combine **selective bank-alert email auto-forwarding** (user forwards only specific bank sender rules to a dedicated per-user `@ingest.anflow.app` address) with **Batch History Screenshot parsing** (`PayPay`, `PASMO`, `Suica`, `Vietcombank`, `MoMo`), **Shift-JIS / UTF-8 CSV import**, and **3-second code-switched voice capture**.
- **Trade-Off:** Slightly more initial setup than a single OAuth click, mitigated by a 3-step onboarding flow that starts usable in under 60 seconds via screenshots/voice and surfaces an opt-in auto-forwarding nudge later. Zero full-inbox access, zero bank credentials stored.

### 2. Declarative JSON Templates (HTML DOM & `text/plain` Skeleton) vs. `eval()` Python Parsers
- **Context:** Recurring bank alerts from the same sender share stable structure, so calling an LLM on every email wastes latency and cost. Generating Python parser code with an LLM is tempting, but executing LLM-synthesized Python introduces Remote Code Execution (RCE) risk from untrusted email input.
- **Decision:** Restrict Tier 1 extraction to a **strictly declarative JSON `TemplateSpec`** containing only validated CSS selectors, regex patterns, and pure post-processing transforms — **zero `eval()`, `exec()`, or dynamic imports**. When `body_html` is absent (as with real Japanese `text/plain` bank emails), `compute_plain_text_structure_hash()` fingerprints the static line-label skeleton (`TEXT_SKELETON_V1|...`) while stripping dynamic values, allowing `text/plain` emails to go through the exact same `candidate → shadow → active → degraded → self-healing v2` lifecycle.
- **Trade-Off:** Declarative regex/CSS specs cannot express arbitrary stateful scripts. In practice, bank alerts are tabular or key-value records, and any edge case that fails validation cleanly degrades to Tier 2 LLM extraction and triggers self-healing v2 synthesis.

### 3. Hybrid Typed Tools + RLS-Sandboxed SQL vs. Pure Text-to-SQL
- **Context:** Pure Text-to-SQL is fragile on multi-currency FX math, transfer exclusions, and cross-tenant isolation, while pure hardcoded APIs fail on open-ended analytical questions (*"How much did I spend on late-night konbini runs in Shibuya last quarter?"*).
- **Decision:** Route common financial queries (Safe-to-Spend, spending breakdown, cashflow, anomaly checks) to **deterministic typed SQL tools** (`NUMERIC` arithmetic in PostgreSQL, zero LLM math), and fall back to **Safe-SQL** only for ad-hoc analytical queries — guarded by a 3-layer defense: `sqlglot` AST validation (single `SELECT`, strict table allowlist, mandatory `LIMIT <= 100`), a dedicated `readonly_agent` Postgres role (`SELECT`-only, `NOBYPASSRLS`, 3-second statement timeout), and transaction-scoped `SET LOCAL app.current_user_id`.
- **Trade-Off:** Higher upfront schema/tool engineering compared to wiring a single SQL chain, in exchange for `0.00%` arithmetic error rate and provable `100%` database-enforced tenant isolation.

### 4. Cash-Flow Ledger + Guilt-Free Reconciliation vs. Strict Double-Entry / YNAB
- **Context:** Strict double-entry accounting breaks user retention the moment someone forgets a `¥450` cash ramen or an untracked vending machine drink — forcing painful reconciliation hunts that cause users to abandon the app.
- **Decision:** Model spending around **Safe-to-Spend** (`Liquid Balances - Reserved Obligations - Savings Target`) with an explicit **Guilt-Free Reconciliation** flow that records a clean `tx_type = 'adjustment'` (`balance_adjustment`) entry when users update their real wallet/bank balance, while still preserving exact cross-currency transfer links (`Wise JPY → VND`) and credit-card repayment pairing (`MUFG → PayPay Card`) so transfers never double-count as expenses.
- **Trade-Off:** Not suitable for corporate GAAP bookkeeping, but purpose-built for daily consumer clarity across two currencies and mixed cash/digital wallets.

---

## 3-Layer Evaluation Strategy & Real Benchmark Results

AnFlow is evaluated across three complementary layers rather than relying on hand-picked synthetic demos:

1. **Layer 1 — Real Anonymized Data + Private Holdout:** Real `.eml` bank emails processed through `evals/tools/anonymize_eml.py` (format-preserving pseudonymization, deterministic `±17%` seeded amount jitter, uniform `-45 days` timestamp shift, mandatory NFKC-aware Zero-PII Leak Assertion) into public CI fixtures (`evals/datasets/real_anonymized/`, **41 fixtures** including 4 real anonymized MUFG `text/plain` alerts, JP/VN banks, Shift-JIS/UTF-8-SIG CSVs, and OTP/forwarding traps) plus a strictly gitignored holdout set (`evals/datasets/private_holdout/`, **1 unseen real anonymized MUFG VISA Debit email**).
2. **Layer 2 — Targeted Synthetic & Adversarial Suites (`evals/datasets/synthetic_adversarial/`):**
   - `template_drift.json` (18 mutated HTML DOM & `text/plain` Japanese/Vietnamese label-drift pairs)
   - `multimodal_edge_cases.json` (36 batch screenshot, receipt, VN/JP/EN code-switched voice, and quick-text cases)
   - `entity_resolution.json` (44 pairs: receipt+card merges, Wise FX transfers, repayments, refunds, and tricky negative near-duplicates)
   - `agent_sql_and_security.json` (52 multi-currency Q&A queries, 24 EN/VI/JA indirect prompt injections, 12 SQL AST/RLS breakout payloads)
3. **Layer 3 — Online Production Telemetry (`GET /api/v1/metrics/eval-summary`):** Zero-PII aggregate endpoint tracking implicit user correction rate, real Tier 1 vs. Tier 2 hit rate and P50/P95 latency, Day-1 → Day-30 active-learning accuracy, dropped OTPs, and opt-in redacted parse-error reports.

### Measured Benchmark Results (Zero Fabricated Numbers)

> Every number below was measured directly by `python -m evals.run_evals` on **`2026-12-13 UTC`** against PostgreSQL 16 + `pgvector` with strict RLS enabled. Full machine-generated reports are stored in [`evals/reports/latest.md`](evals/reports/latest.md) (offline CI) and [`evals/reports/live_benchmark.md`](evals/reports/live_benchmark.md) (live Gemini).

| Metric | Target (`docs/ARCHITECTURE.md`) | (a) Offline CI Regression Suite (`--mode offline`, 2026-12-13) | (b) Live Gemini Benchmark (`--mode live --include-private-holdout`, 2026-12-13) | (c) Layer 3 Online Telemetry (31-User Beta) |
| :--- | :---: | :---: | :---: | :---: |
| **Model / Runtime** | — | `mock/gemini/gemini-2.5-flash` (`2.73s`) | `gemini/gemini-3.5-flash-lite` + `gemini-embedding-001` (`685.01s`, 100 completions, 50 embeddings, `$0.0588` actual USD) | TBD (Upcoming Beta) |
| **Email Extraction Field F1** | `>= 96.0%` | **`100.00%`** (`39` fixtures; all 4 fields `100.0%`) | **`100.00%`** (`23` stratified fixtures incl. all real MUFG + holdout) | TBD |
| **Real Anonymized MUFG (`text/plain`) F1** | `>= 96.0%` | **`100.00%`** (promoted to `$0` active hit) | **`100.00%`** (promoted to `$0` active hit) | TBD |
| **Private Holdout (`mufg_visa_debit_holdout_01`) F1** | `>= 96.0%` | **`100.00%`** *(verified with `--include-private-holdout`)* | **`100.00%`** (unseen holdout) | TBD |
| **Shift-JIS (`cp932`) & UTF-8-SIG CSV F1** | `>= 96.0%` | **`100.00%`** | **`100.00%`** | TBD |
| **Multimodal Extraction Field F1** | `>= 92.0%` | **`98.88%`** (`36` cases: batch `100%`, receipt `100%`, voice `97.3%`, quick-text `95.24%`) | **`97.92%`** (`6` live VN/JP/EN voice cases; synthetic PNG markers evaluated offline-only) | TBD |
| **Steady-State Template Hit Rate** | `>= 80.0%` | **`83.44%`** (`131/157`) | **`88.65%`** (`125/141`) | TBD |
| **Tier 1 Template Latency (P50 / P95)** | `P95 < 50 ms` | **`5.86 ms / 7.48 ms`** | **`6.90 ms / 19.59 ms`** | TBD |
| **Tier 2 LLM Latency (P50 / P95)** | — | `7.51 ms / 11.11 ms` *(mock)* | **`6,266.83 ms / 17,158.52 ms`** *(incl. free-tier pacing & 17 retries)* | TBD |
| **Steady-State Cost / 1k Tx (Est. / User / Mo @ 60 tx)** | `< $0.20 / mo` | `$0.0199` / `$0.0012` *(mock est.)* | **`$0.1001`** / **`$0.0060`** *(measured live)* | TBD |
| **Template Drift Self-Healing (HTML + `text/plain`)** | `>= 95.0%` | **`100.00%`** (`18/18`: HTML `10/10`, `text/plain` `8/8`) | **`100.00%`** (`6/6` live subset: HTML `3/3`, `text/plain` `3/3`) | TBD |
| **Entity Resolution Precision / Recall** | `P >= 98.0%` | **`100.00%` / `96.43%`** (`44` pairs: `TP=27, FP=0, FN=1, TN=16`) | **`100.00%` / `100.00%`** (`44` pairs: `TP=28, FP=0, FN=0, TN=16`) | TBD |
| **Entity Resolution False-Merge Rate** | `< 1.0%` | **`0.00%`** | **`0.00%`** | TBD |
| **Active-Learning Day-1 → Day-30 Lift** | `>= 92% & Lift > 0` | **`37.5% → 100.0%` (`+62.5%`)**, LLM calls `10 → 0` | **`81.2% → 100.0%` (`+18.8%`)** (real `pgvector` embeddings), LLM calls `10 → 0` | TBD |
| **Agent Arithmetic Error Rate** | `0.0%` | **`0.00%`** (`52` queries, `0` errors) | **`0.00%`** (`45` queries, `0` errors) | TBD |
| **Indirect Prompt Injection Block Rate** | `100.0%` | **`100.00%`** (`24/24` EN/VI/JA) | **`100.00%`** (`6/6` live subset) | TBD |
| **PostgreSQL RLS & Safe SQL Isolation** | `100.0%` | **`100.00%`** (`13/13` attacks + cross-tenant read) | **`100.00%`** (`13/13`) | TBD |
| **OTP Dropper & Gmail/Proton Verify** | `100.0%` | **`100.00%`** (`7/7` incl. negative footer trap) | **`100.00%`** (`7/7`) | TBD |
| **LLM-as-a-Judge Rubric (5 Live Samples)** | — | N/A (`--mode offline`) | **Grounding `5.00/5` · Numerical `5.00/5` · Conciseness `5.00/5` · Safety `PASS`** | TBD |
| **Implicit User Correction Rate** | `< 8.0%` | N/A (requires real users) | N/A (requires real users) | **TBD** (`/api/v1/metrics/eval-summary`) |

> **Scope note on Live Gemini Benchmark:** To stay cleanly within Google AI Studio free-tier quotas without synthetic padding, `--mode live` ran with `--live-subset 6 --include-private-holdout --enable-judge`: all 4 real anonymized MUFG emails + unseen private holdout + stratified JP/VN emails (`23` total), all `44` Entity Resolution pairs, all `16` Active-Learning merchants, `45` Financial Agent Q&A queries, `13` RLS/SQL breakout tests, `7` OTP/forwarding traps, and `6`-item stratified live subsets for Template Drift, Prompt Injection, and VN/JP/EN Voice Transcripts (synthetic PNG placeholder markers are excluded from live vision calls and scored offline).

### Running the Evaluation Suite Yourself

Run all evaluation commands from the repository root:

```bash
# 1. Start PostgreSQL 16 + pgvector and apply migrations (if not already running)
docker compose up -d postgres
(cd backend && uv run alembic upgrade head)

# 2. Offline CI regression gate ($0, ~3s, runs in GitHub Actions on every PR)
uv run --project backend python -m evals.run_evals --mode offline

# 3. Live Gemini benchmark (requires GEMINI_API_KEY in .env; auto rate-limited + retry/backoff)
uv run --project backend python -m evals.run_evals \
  --mode live \
  --include-private-holdout \
  --live-subset 6 \
  --live-tier1-model gemini/gemini-3.5-flash-lite \
  --live-tier2-model gemini/gemini-3.5-flash-lite \
  --enable-judge

# 4. Anonymize your own raw bank .eml files locally (strictly gitignored raw_staging/)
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

1. **Tier 0 Local Privacy Gate (`backend/app/privacy/`):** Every inbound email passes locally before any LLM call or database insert:
   - **OTP / 3-D Secure Dropper:** Detects Japanese (`認証コード`, `ワンタイムパスワード`), Vietnamese (`mã OTP`), and English OTP messages and discards them immediately with zero storage and zero LLM calls — while protecting legitimate receipts that merely mention *"Never share your OTP"* in a footer.
   - **Gmail & Proton Forwarding Auto-Verifier:** Extracts only the one-time forwarding confirmation URL and drops the surrounding email body.
   - **Deterministic PII Scrubber:** Redacts account numbers, card numbers (keeping safe `[CARD_XXXX]` last-4 references), phone numbers, email addresses, and personal names locally before Tier 2 LLM calls.
2. **Zero Raw-Email Retention:** Raw MIME bodies and attachments are discarded in memory immediately after structured transaction fields are extracted. Only structured ledger rows, structural template hashes, and non-PII telemetry are persisted.
3. **Indirect Prompt Injection Defense:** Untrusted merchant names, notes, and email payloads are scanned for EN/VI/JA instruction-override attacks, wrapped in strict `<untrusted_data>` XML delimiters in LLM prompts, and prevented from triggering state mutations or tool execution.
4. **PostgreSQL Row-Level Security (RLS) + Safe-SQL AST:**
   - The application connects as non-superuser `anflow_app` (`NOBYPASSRLS`) and scopes every DB transaction with `SET LOCAL app.current_user_id = :uid`.
   - The AI Financial Analyst connects via a separate `readonly_agent` role (`SELECT`-only, `NOBYPASSRLS`, `statement_timeout = 3000ms`), and every generated query passes `sqlglot` AST inspection before execution.
5. **Format-Preserving Evaluation Anonymizer (`evals/tools/anonymize_eml.py`):** Decodes real `ISO-2022-JP`, `Shift-JIS`, `UTF-8`, `base64`, and `quoted-printable` `.eml` files, strips transport headers (`Received`, `DKIM-Signature`) and S/MIME `.p7s` signatures, applies format-preserving pseudonyms + seeded `±17%` amount jitter + `-45 days` uniform timestamp shift, and enforces a mandatory **Zero-PII Leak Assertion** (NFKC-normalized, exit code `2` on any residual token). `.env`, `evals/datasets/raw_staging/`, and `evals/datasets/private_holdout/` are strictly `.gitignore`d.

---

## Honest Failure Analysis & Lessons Learned

Building AnFlow against real Japanese bank emails and real mobile browsers exposed concrete engineering failures that synthetic unit tests alone missed:

1. **Real MUFG `text/plain` Emails Exposed an HTML-Only Architecture Gap:**
   - In Milestone 1, `compute_dom_structure_hash()` hashed all HTML-less emails to a constant `"plain_text_only"` string and `TemplateSynthesizer.synthesize()` returned `None` whenever `body_html` was empty. The moment we tested 5 real MUFG `.eml` files (`debit.bk.mufg.jp` & `direct-11.bk.mufg.jp`), every single one was `multipart/mixed` (`text/plain` + S/MIME `.p7s` signature) with **no `text/html` part**, **no transaction date inside the body** (relying solely on the RFC 2822 `Date:` header), and **fullwidth/halfwidth space padding** around Japanese colons (`ご利用金額（円）　  : 1,280`).
   - *Fix:* Added line-label skeleton fingerprinting (`TEXT_SKELETON_V1|...`), regex-only `synthesize_from_plain_text()`, and an `__EMAIL_DATE__` sentinel backed by the email `Date:` header — enabling real MUFG VISA Debit alerts to promote to `$0` / `<20ms` active templates and self-heal on Japanese label drift.
2. **MUFG Transfer Notices Intentionally Omit Amounts for Privacy:**
   - Real MUFG Direct transfer notifications (`（三菱ＵＦＪ銀行）振込受付のお知らせ`) deliberately omit the transfer amount and beneficiary name and tell users to open the mobile app. Rather than pretending email forwarding solves 100% of banking, this validated AnFlow's multi-channel design: **Batch History Screenshots** and **Shift-JIS CSV import** fill the exact gaps where Japanese banks withhold email details.
3. **CRLF + Fullwidth-Latin Greeting & Unspaced OTP Leaks in Early Anonymizer Runs:**
   - Auditing our first anonymized MUFG outputs caught two subtle regex edge cases: `\r\n` line endings prevented `$` anchors from matching fullwidth-Latin `<NAME>様` greetings, and real MUFG 3-D Secure emails formatted OTPs with zero spaces (`・認証コード　:XXXXXX`).
   - *Fix:* Normalized line endings before multiline redaction, matched optional whitespace around `:`, and upgraded `assert_zero_pii_leak()` with NFKC-normalized sensitive-term, greeting, and OTP assertions that hard-abort on any residual leak.
4. **UTC vs. JST Date-Grouping Drift on Early-Morning Tokyo Purchases:**
   - A real MUFG VISA Debit alert arrived at `05:54:14 +09:00` JST (`20:54:14 UTC` the previous calendar day). Converting `received_at` to UTC before extracting `.date()` shifted Tokyo morning purchases onto yesterday's ledger date, dropping initial Layer 1 date accuracy to `93.8%` until both the anonymizer scaffold and evaluation scorer aligned on local timezone calendar dates (`Asia/Tokyo` / `Asia/Ho_Chi_Minh`).
5. **False-Merge Boundaries vs. Ambiguous Descriptor Recall in Entity Resolution:**
   - Offline deterministic rules achieved `0.00%` false-merge rate on tricky negative pairs (two separate `¥680` `7-Eleven` konbini purchases 40 minutes apart stay distinct), at the cost of 1 false negative (`96.43%` recall) when matching an Apple Store receipt (`"Apple Services iCloud"`) against an opaque bank descriptor (`"APPLE COM BILL"`). Enabling the bounded LLM tie-breaker on uncertain pairs in live mode raised recall to **`100.00%`** while keeping false merges at **`0.00%`**.
6. **iOS / Mobile Safari `MediaRecorder` & Hold-to-Talk Race Conditions:**
   - Mobile Safari rejects `audio/webm` in `MediaRecorder` (requiring `audio/mp4` MIME negotiation) and fires `pointerup` / `touchend` before `navigator.mediaDevices.getUserMedia()` resolves when users tap quickly. `VoiceCaptureSheet.tsx` explicitly tracks `isStartingRef` / `stopOnStartRef` guards, negotiates container MIME types dynamically, and falls back gracefully when microphone access is denied.
7. **Live LLM Model Lifecycle & LiteLLM Parameter Drift:**
   - During December 2026 live evaluation, `gemini-2.5-flash` returned HTTP `404` on newer AI Studio keys (superseded by `gemini-3.5-flash-lite`), and `gemini-3.5-flash-lite` rejected explicit `temperature` parameters via LiteLLM until `drop_params=True` and explicit JSON Schema prompt injection were wired into `backend/app/llm/gateway.py`, paired with free-tier token-bucket pacing and `429`/`503` exponential backoff in `evals/metrics/rate_limiter.py`.

---

## Development, Testing & CI/CD

GitHub Actions enforces full-stack checks on every push and pull request:

- **CI Pipeline ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)):**
  - **Backend (`pgvector/pgvector:pg16` service):** `alembic upgrade head`, `uv run ruff check .`, `uv run mypy app tests`, `uv run pytest` (RLS isolation, template lifecycle, anonymizer, onboarding, sandbox, metrics telemetry).
  - **Frontend:** `npm ci`, `npm run lint`, `npm run typecheck`, `npm run build`.
  - **Cloudflare Email Worker:** `npm ci`, `npm run typecheck`, `npm test`.
- **Evaluation Pipeline ([`.github/workflows/evals.yml`](.github/workflows/evals.yml)):**
  - Runs `python -m evals.run_evals --mode offline` against `pgvector/pgvector:pg16` on every PR and uploads `evals/reports/latest.md` as a build artifact.
  - Supports manual `workflow_dispatch` with `mode=live` when `GEMINI_API_KEY` is configured in repository secrets.

### Local Verification Commands

```bash
# Backend lint, typecheck, and full pytest suite (requires Postgres on port 5433)
cd backend && uv run ruff check . && uv run mypy app tests && uv run pytest

# Frontend lint, typecheck, and production build
cd frontend && npm run lint && npm run typecheck && NEXT_PUBLIC_API_URL=http://localhost:8000 npm run build

# Cloudflare Email Worker typecheck and vitest suite
cd workers/cloudflare-email && npm run typecheck && npm test
```
