# ADR-001: Verify-First Adaptive Hybrid Architecture for Universal Ingestion & Semantic Resolution

- **Status:** Implemented (`2026-12-14`) · **Phases 0–4 Completed** (`RESOLUTION_MODE = hybrid` locked by live Phase 0 bake-off; `7/7` CI release gates PASS in [`evals/reports/unseen_bank_eval_latest.md`](../../evals/reports/unseen_bank_eval_latest.md))
- **Scope:** AnFlow Backend (`ingestion`, `privacy`, `intelligence`, `agent`, `evals`) & Frontend (`AnalystScreen`, `StatementImportProposalCard`)
- **Chosen Architecture:** **Option A — Verify-First Adaptive Hybrid** (2-Step Delivery Strategy)

---

## 1. Context & Core Problem

### 1.1 Triggering Incident
When uploading a Chrome Print-to-PDF MUFG Eco通帳 (`入出金明細`) statement, Stage 1 (`pypdf`) in `backend/app/ingestion/multimodal.py` failed to decode subsetted Japanese CID fonts and had to fall back to sending raw 4-page PDF chunks directly to a Multimodal LLM to extract 24/24 transactions. This exposed **4 structural architectural gaps**:

1. **Silent Corruption Trap in PDF Extraction:** Stage 1 only falls back to Stage 2 Multimodal when `all_items` is completely empty (`if all_items: return`). If `pypdf` extracts partial text with shifted Debit/Credit columns, dropped rows, or broken CJK characters, the pipeline returns corrupted data without self-detecting or escalating.
2. **Tier 0 Privacy Gap & Missing Truncation Guard on Stage 2 PDF:** Stage 2 sends raw `pdf_chunk_bytes` (containing customer name, account number, branch code, browser print URLs) sequentially in 4-page chunks without local visual PII minimization, without checking `finish_reason == "length"`, and without extracting `running_balance` (`差引残高`) for deterministic `Decimal` verification.
3. **Deterministic Ceiling & Preview-vs-Confirm Drift in Pillar 2:** Single-leg `PaymentRail × CounterpartyClass` classification in `backend/app/intelligence/resolution.py` is 100% hardcoded regex/keywords, causing unseen banks/cards/wallets (`アプラス`, `Olive`, `Sony Bank`, `Timo`, `Cake`, `Revolut`, etc.) to leak into `expense`. Meanwhile, `backend/app/agent/actions.py` runs a deterministic-only preview while `confirm_proposal` invokes `IngestionService._persist_batch` with full Pillar 2/3 LLM — risking preview-vs-ledger drift.
4. **Fragmented Input Surface & Volatile Schema Cache:** `.xlsx/.xls` and encrypted PDFs are hard-rejected; `_CSV_SCHEMA_CACHE` in `backend/app/ingestion/tabular.py` is process-local in-memory (lost on restart); duplicated routing logic and dead code (`_try_parse_standard_csv`) exist across `backend/app/api/agent.py` and `backend/app/ingestion/multimodal.py`.

### 1.2 Locked Invariants & Product Decisions

| Decision Branch | Locked Constraint |
| :--- | :--- |
| **Hard Invariants** | `0% LLM Arithmetic` (all totals, FX, Safe-to-Spend, and balance checks in Python `Decimal`), `100% Propose-then-Confirm`, `Zero Raw-File Retention & Strict PostgreSQL RLS`, `Measured by Evals`. |
| **Branch 1 — Privacy** | **Tiered Privacy:** Text/CSV/TSV/XLSX and clean-text PDFs MUST undergo 100% local PII scrubbing before any LLM call. Broken-CID PDFs, scanned PDFs, and single receipt images undergo in-RAM local PII minimization (coordinate bbox & header/footer masking) + Zero-Data-Retention API contract + transparent UI disclosure + post-extraction PII scrubbing before DB/Langfuse persistence. |
| **Branch 2 — Scale / Latency / Cost** | Fast `< 10s` UX for typical 1–3 month statements (`20–300` rows, `1–10` pages); graceful scale to 6–12 month statements (`500–2,000` rows) via bounded parallel chunking + SSE progress; average cost `<= $0.01–$0.03/file` via page-level escalation. |
| **Branch 3 — Input Scope** | **Focused, Verifiable Universal Intake:** `CSV/TSV`, **`Excel (.xlsx/.xls)`**, **`Normal PDF + Encrypted PDF (in-RAM unlock)`**, `Copy-Paste`, and strictly **`1 image = 1 receipt/transfer confirmation`** (intentionally keeping `batch_screenshot` out of this scope). |
| **Branch 4 — Pillar 2 & Propose/Confirm** | **One-Way Door:** Unified Staging Intelligence (classify ONCE at `Propose`, freeze for `Confirm` → `0%` drift). **Two-Way Door:** `RESOLUTION_MODE=hybrid` vs `llm_first` decided empirically by **Phase 0 A/B Bake-off Eval**. |
| **Branch 5 — Self-Verification Gating** | **3-Tier Gating (`GREEN / AMBER / RED`):** 100% verified → 1-tap Confirm; minor unexplained discrepancy (`< 15%` suspect rows) → Amber warning detailing exact discrepancy & suspect page + acknowledgement checkbox; severe corruption (`>= 30%` broken or unrecoverable truncation) → Red block with actionable guidance. |
| **Branch 6 — Market & Evals Bar** | **Dual-Track:** Deep optimization for `JP ↔ VN` corridor + cross-border cards/wallets (`Wise/Revolut/Visa/JCB/Amex`) with zero-shot generalization on **Unseen Banks**; consumer-calm Production UX (zero AI jargon) + verifiable Engineering Audit Telemetry in Sandbox & CI Unseen-Bank Evals. |

---

## 2. Architectural Decision: Verify-First Adaptive Hybrid

### 2.1 End-to-End 5-Stage Pipeline

```mermaid
flowchart TD
    IN["Universal Intake in-RAM (Zero Raw-File Retention)"] --> ROUTE{"IntakeRouter"}

    ROUTE -->|"CSV / TSV / XLSX / XLS / Delimited Paste"| TAB["Unified Tabular Grid IR"]
    ROUTE -->|"Single Receipt / Transfer Image"| IMG["1-Tx Vision Extractor (Existing)"]
    ROUTE -->|"Free-form Copy-Paste"| TXT["Scrubbed Statement Text Chunks"]
    ROUTE -->|"PDF (Normal / In-RAM Unlock)"| PROBE["Page Health Probe ($0, <50ms/page)"]

    TAB --> T_SCHEMA["TabularLayoutDetector + Persisted CsvSchemaSpec (DB Cache)"]
    T_SCHEMA --> T_ENGINE["$0 Python Decimal Row Engine"]

    PROBE -->|"Clean Text & Stable Columns"| PDF_FAST["Fast-Path: pdfplumber Table/X-Cluster -> 100% Local PII Scrub -> 1-Shot Schema + $0 Decimal Engine"]
    PROBE -->|"Broken CID / Scan / Low Text Coverage"| PDF_VIS["Visual Path: pypdfium2 150 DPI + Local BBox/Header Redaction -> Parallel 2-Page Multimodal Flash"]

    T_ENGINE --> VERIFY["Stage 2: Deterministic Python Decimal Accounting Verifier ($0)"]
    TXT --> VERIFY
    PDF_FAST --> VERIFY
    PDF_VIS --> VERIFY

    VERIFY -->|"Clean-Text Page Failed Balance/Total"| HEAL1["Auto-Heal (Max 1x): Escalate ONLY Failed Page -> Visual Path"]
    HEAL1 --> VERIFY
    VERIFY -->|"Visual Page Truncated / Mismatched"| HEAL2["Auto-Heal (Max 1x): Retry ONLY Failed Page @ 200 DPI, 1 Page/Call"]
    HEAL2 --> VERIFY

    VERIFY -->|"RED (Failed Integrity)"| BLOCK["Block Import + Actionable Guidance"]
    VERIFY -->|"GREEN / AMBER"| STAGE3["Stage 3: Unified Staging Intelligence (Run Once @ Propose)"]

    STAGE3 --> T0["Tier 0 ($0): user_rules -> pgvector Memory -> user_accounts -> Pluggable Guardrails"]
    T0 -->|"Unresolved Unique Descriptors"| T1["Tier 1: Batched LLM Semantic Classifier (15-20 items/call)"]
    T1 --> DEDUP["Cross-Account Dedup Preview + Hard Safety Post-Guardrails"]
    T0 -->|"Resolved"| DEDUP

    DEDUP --> STAGE4["Stage 4: Frozen Staging in RLS ingest_jobs + StatementImportProposalCard"]
    IMG --> PROPOSE1["Single-Tx ActionProposalCard"]
    STAGE4 -->|"User Confirm + Role/Category Overrides"| COMMIT["Deterministic Ledger Write (0% Drift) + Learn user_rules & pgvector + Purge Staging"]
```

---

### 2.2 Stage-by-Stage Technical Specification

#### Stage 0 — Universal Intake & In-RAM Normalization
- **Single `IntakeRouter` (`backend/app/ingestion/intake_router.py`):** Consolidates duplicated MIME/extension routing across `agent.py` and `multimodal.py`; removes dead code `_try_parse_standard_csv`.
- **Excel (`.xlsx / .xls`) via 3-Tier In-RAM Reader (`python-calamine` MIT + Sparse OOXML + HTML-`.xls`):**
  - Primary: `python-calamine` (Rust-backed, zero macro execution, `< 1ms` on spec-compliant `.xlsx/.xls/.xlsb/.ods`), normalizing integer floats and Excel serial dates cleanly.
  - Fallback 1 (discovered in Phase 0 Spike): sparse-column-aware `zipfile + lxml` OOXML reader (`r="E5"` column indexing) for non-standard `.xlsx` files missing `[Content_Types].xml`.
  - Fallback 2: `lxml` HTML-table parser for Vietnamese bank HTML-disguised `.xls` exports.
  - `select_primary_statement_sheet(workbook)` scores sheets by valid `(date_cell × amount_cell)` row density to skip cover/instruction sheets → outputs canonical `list[list[str]]` straight into `TabularLayoutDetector`.
- **Persisted Schema Cache (`tabular_schema_specs` table):**
  - Replaces in-memory `_CSV_SCHEMA_CACHE`. Stores only `header_hash`, normalized column-index `CsvSchemaSpec`, `hit_count`, and `verified_pass_count` (zero user PII). Any unseen bank's tabular export costs at most 1 LLM call across the entire system lifetime.
- **Encrypted PDF — Zero Server-Side Retention Flow:**
  - If `needs_pass == True` and no password provided: immediately discard `raw_bytes` in `finally`, return `intent="clarify"` with `data={"requires_pdf_password": true, "filename": clean_fname}`.
  - Frontend retains the `File` object transiently in browser RAM, displays a masked password input, and re-submits over HTTPS with `pdf_password`.
  - Backend decrypts strictly in RAM, clears `pdf_password = None` in `finally`, and never logs `pdf_password` to server logs, DB, or Langfuse.
- **Permissive Library Stack (Avoiding AGPL-3.0 `PyMuPDF`):**
  - **`pypdfium2` (Apache-2.0 / BSD):** Fast C++ rendering (`150–200 DPI → PIL.Image`), in-RAM password decryption, and text/bbox extraction.
  - **`pdfplumber` (MIT):** Table-grid / X-cluster coordinate extraction and font/CID integrity inspection.
  - **`python-calamine` (MIT):** Fast, safe `.xlsx/.xls` decoding.

#### Stage 1 — Page-Level Adaptive PDF Engine (2-Step Delivery)
1. **Page Health Probe (`$0`, `< 50ms/page`):** Evaluates each page independently into `CLEAN_TEXT_TABULAR`, `CLEAN_TEXT_FREEFORM`, or `NEEDS_VISUAL`:
   - `cid_corruption_ratio`: ratio of `\ufffd`, Private Use Area (`U+E000–U+F8FF`), `(cid:NNN)` markers, or undecodable glyph runs (`> 2%` immediately routes to `NEEDS_VISUAL`).
   - `visual_to_text_coverage`: embedded image coverage `> 60%` with `< 80` meaningful body characters routes scanned pages to `NEEDS_VISUAL`.
   - `column_geometry_score`: X-coordinate alignment clustering of date & monetary columns.
2. **Clean-Text Fast-Path (Step 2 — Phase 3):** `pdfplumber` table/X-cluster → 100% local `PrivacyGate.scrub_cell()` → 1-shot `PdfTableSchemaSpec` (persisted by `header_hash`) → `$0` Python `Decimal` Row Engine.
3. **Visual Multimodal Path + Local PII Minimization (Step 1 — Phase 1):**
   - Render via `pypdfium2` at `150 DPI` (`200 DPI` on retry) to `PIL.Image` in RAM.
   - Mask top/bottom 4% browser print header/footer strips when URL/timestamp/page-number text is detected.
   - Run `scrub_text_pii` on decodable `pypdfium2` text bounding boxes and paint solid `#000000` redaction rectangles over matched PII bboxes + Page-1 customer header block above the table header before encoding.
   - Parallel bounded chunking: **2 pages/chunk** (`asyncio.Semaphore(3)`), strict `finish_reason != "length"` guard (auto-splits to 1 page/call on truncation), extracting `running_balance`, `page_opening_balance`, `page_ending_balance`, `statement_total_due`, `page_number`, and `row_index_on_page`.
   - SSE progress streaming (`POST /api/v1/agent/attachments/propose/stream`) for large files (`PDF > 4` pages or `> 500` rows).

#### Stage 2 — Deterministic `Decimal` Accounting Verifier & Closed-Loop Auto-Heal (`$0`)
Module `backend/app/ingestion/verifier.py` implements 3 verification modes (0% LLM Arithmetic):
- **Mode A (`running_balance_chain`):** Auto-detects chronological vs reverse-chronological order; checks `prev_bal + inflow - outflow == cur_bal` with a **Same-Day Net Solver** (`bal_before_D + Σinflows_D - Σoutflows_D == bal_end_D`) to avoid false warnings when banks scramble intra-day row order.
- **Mode B (`period_total`):** For credit cards without per-row running balances, verifies `Σexpenses - Σrefunds == statement_total_due`.
- **Mode C (`structural_sanity`):** Verifies `finish_reason not in ("length", "max_tokens")`, valid positive `Decimal` amounts, monotonic date bounds, and row-density sanity.
- **Closed-Loop Auto-Heal (max 1 retry/page):** Failed Clean-Text page → escalates ONLY that page to Visual Multimodal (`150 DPI`); failed/truncated Visual page → retries ONLY that page at `1 page/call`, `200 DPI`.
- **3-Tier Gating (`GREEN / AMBER / RED`):** `GREEN` (verified / auto-healed) → 1-tap Confirm; `AMBER` (`< 15%` suspect rows or unexplained minor delta) → explicit `ReconciliationReport` + user acknowledgement checkbox; `RED` (`>= 30%` broken or unrecoverable truncation) → block Confirm with actionable advice.

#### Stage 3 — Unified Staging Intelligence (`0%` Preview-vs-Confirm Drift)
Single pipeline invoked ONCE at `Propose` and frozen into `ingest_jobs.payload_json`:
1. **Tier 0a — User-Owned Truth (`$0`):** `user_rules` → `pgvector` `category_memory` → dynamic `user_accounts` cross-reference.
2. **Tier 0b — Pluggable Guardrail Policy (`RESOLUTION_MODE=hybrid` — Locked by Phase 0 Bake-Off):** Live 3-trial evaluation (`evals/reports/phase0_bakeoff_report.md`) confirmed `hybrid` achieves `100.00%` Seen F1, `99.45%` Unseen F1 (`+27.16 pts` over baseline regex), `1.05%` True-Expense Jitter (half of `llm_first`'s `2.11%`), `2.04×` lower latency (`3.62s` vs `7.39s`), `2.13×` lower cost (`$0.0097` vs `$0.0207`/100 rows), and `0` HTTP 429 retries. Keep `RESOLUTION_MODE` configurable for future model re-evaluation.
3. **Tier 1 — Batched Semantic Role & Category Classifier (`15–20` unique descriptors/call):** Returns both `semantic_role` (`true_expense | card_repayment | ewallet_topup | investment_savings | internal_transfer | remittance | p2p_settlement | income | refund`) and `category_slug`, `confidence`, `short_reason`. Context includes PII-free tracked account types (`["bank:MUFG", "e_wallet:PayPay", "credit_card:Rakuten Card"]`).
4. **Tier 2 — Hard Safety Post-Guardrails & Cross-Account Dedup Preview (`$0`):** Prevents overriding `user_rules` or flipping `salary` to `p2p_settlement`; surfaces `already_in_ledger_count` on preview; routes medium-confidence (`< 0.80`) transfer-vs-expense rows to `needs_role_review`.
5. **Confirm = Pure Deterministic Commit:** Writes frozen `ResolvedStagedTransaction` + user `role_overrides` / `category_overrides` / `excluded_row_refs` directly with zero extra LLM calls and promotes user overrides into `user_rules` + `pgvector` memory.

#### Stage 4 — Consumer-Calm Production UX & Sandbox Telemetry
- **Production (`!isSandbox`):** Zero AI jargon — clear Vietnamese/Japanese/English Reconciliation Pill, subtle Visual Privacy notice when applicable, already-in-ledger duplicate count, and quick-review chips for both *Role Flips* (`Chi tiêu ↔ Trả thẻ / Chuyển nội bộ`) and *Categories*.
- **Sandbox (`isSandbox`):** Expandable **Engineering Audit Drawer** exposing per-page extraction route, `ReconciliationReport` equations, `privacy_mode`, `resolution_mode`, stage latencies, and exact USD cost.

---

## 3. Data Contracts & Minimal Schema Evolution

- **Canonical Pydantic IRs:** `PageHealthReport`, `ReconciliationReport`, `DocumentExtractionResult`, `ResolvedStagedTransaction`.
- **Alembic Migration:** `tabular_schema_specs` (`header_hash PK`, `schema_spec_json JSONB`, `profile_source`, `hit_count`, `verified_pass_count`, timestamps — zero PII).
- **API Extensions:**
  - `ActionConfirmRequest`: add `role_overrides`, `excluded_row_refs`, `acknowledged_reconciliation_warning`.
  - `LLMCompletionResult`: add `finish_reason: str | None`.

---

## 4. Unseen-Bank Evals & Phase 0 A/B Bake-Off

### 4.1 Hard CI Release Gates
| Benchmark Metric | Release Gate |
| :--- | :--- |
| Tabular (CSV/XLSX) Exact Amount & Row Recall | `>= 99.5%` |
| PDF Clean-Text Exact Amount & Row Recall | `>= 99.0%` |
| PDF Broken-CID / Scan Exact Amount & Row Recall | `>= 97.5%` |
| Silent Corruption Escape Rate (GREEN on corrupted balance file) | **`0.0%`** |
| Unseen-Bank True-Expense vs Non-Expense F1 (Zero-Shot) | `>= 93.0%` |
| Unseen-Bank True-Expense F1 after 1 User Confirm (Memory) | `>= 98.0%` |
| Preview-vs-Confirm Total Drift | **`0.0%`** |
| PII Leakage Rate (DB / Logs / Clean-Text LLM Input) | **`0.0%`** |
| Average Cost per 1–3 Month Statement (`<= 300` rows) | `<= $0.02/file` |

### 4.2 Phase 0 A/B Bake-Off (`hybrid` vs `llm_first`)
Run 3 repeated trials (`temperature=0`) over `seen_corridor + unseen_banks` (`~150–200` representative transactions) measuring:
1. `True-Expense F1` on Seen vs Unseen banks
2. `Jitter Rate` (% of items flipping labels across 3 runs)
3. `P95 Latency`
4. `Cost per 100 rows` and extrapolated `Cost per 1,000 rows`
5. Guardrail maintenance surface

**Decision Rule:** Adopt `llm_first` if `Jitter < 0.5%`, `F1 >= hybrid` on both Seen & Unseen, and `Cost <= $0.005/100 rows`; otherwise adopt `hybrid` with a lean curated Core Guardrail set (~25 zero-FP rules).

---

## 5. Phased Implementation Roadmap

| Phase | Scope & Deliverables | Target Duration | Status | Exit Gate |
| :--- | :--- | :---: | :---: | :--- |
| **Phase 0: Spike & Bake-Off** | Unseen-Bank + Adversarial datasets; `pypdfium2` + `pdfplumber` + `python-calamine` spike on MUFG CID PDF & VN `.xlsx/.xls`; live **A/B Bake-off (`hybrid` vs `llm_first`)** report in `evals/reports/`. | 2–3 days | **Completed** | Empirical report locking `RESOLUTION_MODE=hybrid` & validating PDF/Excel libraries. |
| **Phase 1: Core Intake, Verifier & Visual PDF (Step 1)** | `IntakeRouter`, `python-calamine` (`.xlsx/.xls`), `tabular_schema_specs` DB cache, In-RAM Encrypted PDF unlock, `pypdfium2` Visual PDF (parallel 2-page chunks + local bbox/header PII masking + `finish_reason` guard), `StatementVerifier` (Mode A/B/C + Same-Day Solver + 3-Tier Gating). | 5–7 days | **Completed** | `0%` Silent Corruption Escape; 100% on MUFG CID PDF + VN `.xlsx` + encrypted PDF; `test_phase1_*` green. |
| **Phase 2: Unified Staging Intelligence & 0% Drift** | Unified `SemanticResolutionPipeline` (Phase 0 winner) frozen at Propose; remove duplicate preview logic in `actions.py`; upgrade `StatementImportProposalCard` (Reconciliation Pill, Privacy Notice, Role Toggle, Dedup Preview, Amber Checkbox). | 5–6 days | **Completed** | `0%` Preview-vs-Confirm Drift; Unseen-Bank F1 `>= 93%` zero-shot / `>= 98%` after 1 confirm; `test_phase2_*` green. |
| **Phase 3: Adaptive Clean-Text PDF Fast-Path & SSE (Step 2)** | Enable `PageHealthProbe` + `pdfplumber` table-grid fast-path (`1-shot PdfTableSchemaSpec` + `$0` Decimal Engine) guarded by Page-Level Auto-Heal; add `POST /api/v1/agent/attachments/propose/stream` SSE for 500–2,000 row statements. | 4–5 days | **Completed** | 25-page (500-row) clean PDF in `0.82s` (`< 6s`), `0%` raw PII text sent; `test_phase3_*` green. |
| **Phase 4: Hardening, Sandbox Telemetry & CI Gates** | Wire Unseen-Bank Eval Suite into `.github/workflows/evals.yml`; Sandbox Engineering Audit Drawer; remove dead code (`_try_parse_standard_csv`); update `docs/ARCHITECTURE.md`. | 3–4 days | **Completed** | `7/7` CI Eval Gates pass; `test_phase4_*`, `ruff`, `mypy --strict`, `pytest`, and frontend build green. |
