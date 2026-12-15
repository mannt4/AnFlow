# ADR-002: Copilot v2 — Bounded Agentic Loop, Hybrid Cross-Lingual Entity Layer & Composable Ledger Tools

- **Status:** Approved & Implemented (`2026-12-14`, v2.1 active) · v2.1 Offline Eval **`28/28 (100.0%)`** ([`evals/reports/copilot_v2_latest.md`](../../evals/reports/copilot_v2_latest.md)) · v2.0 Baseline Lift `v1 15% → v2 100% (20/20)` offline & Live Release Gate `19/20 (95.0%)` + `teach_01` verified live (`0` unconfirmed writes, `0` security failures, `0` numeric-guard triggers) · Default engine across `config.py`, `.env.example`, and `docker-compose.yml` (`COPILOT_ENGINE=v2`, CI-gated in `.github/workflows/evals.yml`)
- **Scope:** AnFlow Backend (`llm`, `db/models`, `alembic`, `intelligence`, `ledger`, `agent`, `api`), Frontend (`analyst/`), and Evals (`evals/datasets/copilot_v2/`)
- **Supersedes / Evolves:** Pillar 4 1-Shot Open-Loop Copilot (`backend/app/agent/graph.py`) behind `COPILOT_ENGINE=v1|v2`
- **Builds Upon:** [ADR-001](ADR-001-universal-ingestion-and-semantic-resolution.md)

---

## 1. Context & Root-Cause Audit

Production incidents on Copilot v1 — Matsuya spending returning `0` in November despite 43 rows (`松弁ネット` 39 rows ¥18,820 + `松屋フーズ - 京成高砂店` 4 rows ¥3,130), follow-up `"Tổng cộng là bao nhiêu"` returning only `"66 giao dịch"` without a total, and `"2 tháng nay mỗi tháng bỏ vào paypay bao nhiêu, ăn uống hết bao nhiêu"` dropping PayPay `transfer / ewallet_topup` flows — stem from **5 structural gaps**:

1. **1-Shot Open-Loop DAG (`backend/app/agent/graph.py`):** `router_node` plans once with zero observation or self-recovery when a tool returns `0` rows; `safe_sql_node` receives no conversation history, accounts, categories, or timezone.
2. **Cross-Lingual Entity Gap (`brand_lexicon.py`, `semantic_staging.py`, `db/models.py`):** `brand_lexicon` maps `松弁ネット`, `松屋`, `matsuya` only to `category_slug`, not a shared `canonical_brand`; `merchant_normalized` copies raw strings; `category_memory` (`pgvector`) is unused by Copilot retrieval.
3. **Rigid & Incomplete Tool Surface (`tools.py`, `ledger/service.py`):** `search_transactions` slices `limit(500)` *before* filtering, only does substring matching, and computes no totals; `get_spending_breakdown` hard-excludes `transfer` and cannot filter/group flexibly; `reconcile_account_balance` executes direct DB writes inside `typed_tools_node` without HITL.
4. **No Native Function Calling in `LLMGateway` (`llm/gateway.py`):** Only `complete` and JSON-mode `complete_structured` exist.
5. **No Structured Working Memory & Message Ordering Bug (`api/agent.py`):** `_persist_turn` writes user and assistant rows with identical `now_utc` timestamps sorted only by `created_at`; `agent_threads` lacks persisted structured query state.

---

## 2. Locked Invariants & Approved Architecture Decisions

### 2.1 Non-Negotiable Invariants
1. **0% LLM Arithmetic & Numeric Grounding:** All sums, diffs, percentages, FX conversions, and transfer-pair deduplications run strictly in Python `Decimal` or PostgreSQL; all LLM prose passes `verify_grounded_numbers`.
2. **Strict Propose-then-Confirm (100% HITL):** Every state mutation — including `teach_merchant_rule` and `reconcile_account_balance` — creates an RLS-enforced `AgentActionProposal` card. All analytical tools run strictly in `readonly_tenant_session`.
3. **Hard Security & Privacy:** Tier 0 Local `PrivacyGate` scrubs PII prior to LLM calls and Langfuse traces; `run_safe_sql` preserves all 4 defense layers (`sqlglot` AST + `readonly_agent` `NOBYPASSRLS` + `3000ms` timeout + `LIMIT <= 100`).
4. **VN/JP/EN Multilingual & JPY/VND Multi-Currency Reality:** Natural VN/Romaji/EN queries reliably resolve Kanji/Katakana/Zengin statements with exact local timezone bounds (`Asia/Tokyo`).

### 2.2 Decision Table

| Axis | Approved Design |
| :--- | :--- |
| **1a. Orchestration & Model Tier** | Unified **Bounded ReAct Loop (max 5 steps)**, **Flash-first** (`TIER_1_MULTIMODAL`) + **conditional escalation to Pro** (`TIER_2_REASONING`) for complex `run_safe_sql` or recovery after 0-result / failed steps. |
| **1b. Tool Calling & Synthesis** | **Native Function Calling (`tools=` via LiteLLM)** + **inline grounded final answer** verified by `numeric_guard` (max 1 fast self-repair retry → deterministic localized fallback), eliminating an extra ~1s Synthesizer hop. |
| **2a. Entity & Cross-Lingual Layer** | **Hybrid Write-time + Query-time (lightweight unified schema):** `transactions.canonical_brand` + RLS-enforced `merchant_entity_memory` (`pgvector` 768-dim `gemini-embedding-001`) shared by Ingestion & Copilot. |
| **2b. User Teaching & Backfill** | Unified **HITL `teach_merchant_rule` Action Card** (persists memory/rule/negative-alias + optional bulk update of N historical rows). **2-phase idempotent backfill** (Phase 1 `$0` Lexicon/Rules + Phase 2 Batch Flash 20 unique merchants/call + Batch Embed). |
| **3. Tool Surface & Safe SQL** | **6 Composable Tools (v2.0) → 7 Tools in v2.1 (§6):** `resolve_entities`, `query_ledger` (all `tx_types`, SQL filtering, `Decimal` totals, `transfer_group_id` pair dedup), `compute_metrics` *(v2.1)*, `get_cashflow_snapshot`, `analyze_patterns`, `run_safe_sql` (upgraded to direct SQL in v2.1), and `propose_action` (incl. `teach_merchant_rule` & `reconcile_account_balance`). |
| **4a. Multi-Turn Context** | Deterministic (`$0`) **`working_memory_json` on `agent_threads`** updated from executed tool calls + last 6–8 scrubbed turns injected into ReAct & Safe SQL. Monotonic `seq_num` + distinct timestamps fix message reload ordering. |
| **4b. UI Transparency & Correction** | Consumer-calm collapsible **`EntityEvidenceStrip`** (*"Đã gộp N tên sao kê · M giao dịch"*) showing per-descriptor counts & `Decimal` subtotals + **1-tap "Không thuộc nhóm này"** button wired to HITL `teach_merchant_rule` saving **`excluded_brands_json`** (negative alias) and recalculating totals. |
| **5. Evals & Rollout** | **2-Tier Golden Evals** (`evals/datasets/copilot_v2/golden_suite.json`, `28` scenarios across `9` buckets: Offline `$0` CI gate in `.github/workflows/evals.yml` + Live Release gate with v1 baseline lift) + **`COPILOT_ENGINE=v1\|v2` feature flag** (`v2` default across `config.py`, `.env.example`, and `docker-compose.yml`). Release bar: 100% invariants, `>= 95%` exact numeric & cross-lingual recall, `>= 90%` multi-turn, p50 `<= 3.5s`, p95 `<= 8.0s` *(v2.1 bar in §6)*. |

---

## 3. Orchestration Architecture (Bounded ReAct v2)

```mermaid
flowchart TD
    IN["User Message + Thread ID"] --> PRIV["Tier 0 PrivacyGate (Scrub Msg + History)"]
    PRIV --> LOAD["Load Context: Temporal Anchor + Accounts + Categories + working_memory_json"]
    LOAD --> AGENT["agent_step_node (Native Tool Calling, Flash-first)"]

    AGENT -->|"tool_calls (1..N parallel) AND step < max_steps"| EXEC["tool_executor_node (Readonly RLS / HITL Propose)"]
    EXEC -->|"Diagnostic Observation (0 rows / SQL error) AND escalate_needed"| PRO["Escalate Tier -> TIER_2_REASONING (Pro)"]
    PRO --> AGENT
    EXEC -->|"Normal Observation"| AGENT

    AGENT -->|"Final Prose Draft OR step == max_steps"| GUARD{"numeric_guard (0% LLM Arithmetic)"}
    GUARD -->|"PASS"| MEM["Update working_memory_json ($0) + Entity Evidence"]
    GUARD -->|"FAIL AND repair_count == 0"| REPAIR["1x Fast Guardrail Self-Repair (Exact Ungrounded Numbers)"]
    REPAIR --> GUARD
    GUARD -->|"FAIL (Exhausted)"| FALLBACK["Deterministic Localized Fallback Summary"]
    FALLBACK --> MEM

    MEM --> PERSIST["Persist Turn (Monotonic seq_num, Scrubbed) + Stream SSE"]
```

---

## 4. Database Schema & Migration (`0008_copilot_v2_entities_and_working_memory`)

1. **`transactions.canonical_brand`** (`VARCHAR(120) NULL`), indexed on `(user_id, canonical_brand)`.
2. **`merchant_entity_memory`** (RLS `ENABLE + FORCE`, `tenant_isolation`, `GRANT SELECT` to `readonly_agent`):
   - `id UUID PK`, `user_id UUID NOT NULL`, `merchant_key VARCHAR(255) NOT NULL` (`UNIQUE (user_id, merchant_key)`).
   - `canonical_brand VARCHAR(120) NULL`, `display_label VARCHAR(160) NULL`.
   - `aliases_json JSONB NOT NULL DEFAULT '[]'`, `excluded_brands_json JSONB NOT NULL DEFAULT '[]'`.
   - `semantic_note TEXT NULL`, `category_id UUID NULL`, `tx_type_hint VARCHAR(24) NULL`.
   - `embedding VECTOR(768) NOT NULL` with HNSW cosine index `ix_merchant_entity_memory_embedding_hnsw`.
   - `source VARCHAR(24) CHECK (source IN ('user_taught','brand_lexicon','llm_ingestion','backfill'))`, `confidence FLOAT`, `updated_at TIMESTAMPTZ`.
3. **`agent_threads.working_memory_json`** (`JSONB NOT NULL DEFAULT '{}'`).
4. **`agent_messages.seq_num`** (`INTEGER NOT NULL DEFAULT 0`), indexed on `(thread_id, seq_num)` with historical backfill via window function.
5. **`agent_action_proposals`**: expand `ck_agent_action_proposals_action_type` with `'teach_merchant_rule'` and `'reconcile_account_balance'`.
6. **`v_spending_transactions`** (`WITH (security_invoker = true)`): append `t.canonical_brand` and `a.usage_mode AS account_usage_mode`.

---

## 5. Phased Implementation Plan

- **Phase 0:** Migration `0008`, ORM models, message-ordering fix in `api/agent.py`, `COPILOT_ENGINE` flag, Copilot v2 golden dataset (`evals/datasets/copilot_v2/`).
- **Phase 1:** `brand_lexicon.py` canonical brands & negative-trap guards, `semantic_staging.py` zero-extra-call brand/alias extraction, `entity_resolver.py` (4-signal + negative-alias filter), and 2-phase idempotent `backfill_entities.py`.
- **Phase 2:** Composable `query_ledger` engine (`transfer_group_id` dedup, all `tx_types`, full SQL filtering, exact `Decimal` totals & breakdowns), context-enriched `safe_sql.py`, and HITL `teach_merchant_rule` + `reconcile_account_balance` in `actions.py`.
- **Phase 3:** Native `tools` / `tool_calls` in `LLMGateway` & `MockLLMProvider`, LangGraph Bounded ReAct engine (`graph_v2.py`), `working_memory_json` deterministic updater, `entity_evidence` payload, and `COPILOT_ENGINE` switch.
- **Phase 4:** Frontend `EntityEvidenceStrip.tsx`, 1-tap exclude → HITL card, `ActionProposalCard.tsx` support for new actions, and consumer-calm SSE step progress labels.
- **Phase 5:** Offline & Live Eval Release Gate verification (`v1` vs `v2` lift), DB backfill, and production rollout behind `COPILOT_ENGINE=v2`.

---

## 6. v2.1 Architecture Addendum (`2026-12-14`, Approved via `/grill-me`)

Root-cause upgrades addressing design flaws exposed by the 16-query real-statement stress test (PayPay CSV + MUFG Eco通帳 PDF: Q1/Q5/Q6/Q7/Q8/T2, Amazon+Prime split, Octopus retroactive teaching, dynamic SQL table & Markdown UI):

| Axis | Approved v2.1 Design |
| :--- | :--- |
| **1a. Derived Computation Layer** | **Hybrid 2-Tier (`$0` Python `Decimal`):** (1) Enrich `query_ledger` with `days_in_range`, `daily_average_base`, `avg_per_tx_base`, plus `group_by='day_of_week'` & `'hour_block'` (`Asia/Tokyo`); (2) Add 7th composable tool **`compute_metrics`** (`backend/app/agent/metrics_calc.py`, `$0`, `<1ms`, 0 DB call) supporting 8 batched sequential ops (`sum`, `diff`, `ratio_pct`, `pct_change`, `avg_per_day`, `divide`, `multiply`, `apply_pct`) with named `$step` references in a single call. |
| **1b. Operand Grounding Gate** | **Grounded-Operand Verification:** Before `compute_metrics` outputs enter `grounded_observations`, Python verifies every literal operand against prior `grounded_observations`, `working_memory`, `temporal_anchor`, explicit numbers in `sanitized_question`, safe calendar/percent constants, or earlier `$step` outputs in the same batch. Ungrounded operands fail the operation with diagnostic feedback and are never injected into `grounded_observations` (prevents number laundering). |
| **2a. Direct-SQL & Non-Sticky Tiering** | **Eliminate `LLM-inside-Tool`:** Replace `run_safe_sql(question_intent)` sub-LLM with direct `run_safe_sql(sql: str, title?: str)` authored by the ReAct agent itself (compact ~450-token schema in tool spec, same 4 defense layers). Replace sticky `escalated_to_pro` with single-step `escalate_next_step`: Flash (`TIER_1_MULTIMODAL`) runs regular ReAct steps, SQL attempt 1, and final synthesis; Pro (`TIER_2_REASONING`) triggers for **1 step only** on SQL error or consecutive failures, then drops back to Flash. |
| **2b. SQL Rollup & Guarded Auto-Summary** | Prompt prioritizes `GROUP BY` / `ROLLUP` summaries. `SafeSQLExecutor` fetches `limit + 1` rows to detect exact `truncated: bool`, inspects `sqlglot` AST for `ROLLUP`/`CUBE`/`GROUPING SETS`/`UNION`, and when `not truncated`, `not has_sql_rollup`, and `2 <= row_count <= 50`, computes Python `Decimal` `column_totals` + `formatted_hints` strictly on additive money/count columns (never `avg`/`pct`/`rate`/`balance`/`id`/date-time parts). |
| **3. Terminal Synthesis, Guard Recovery & Fallback** | (1) **Provider-Safe Terminal Synthesis:** Dedicated Flash step (`tools=None`) fed flattened `OBSERVATIONS_JSON` with **zero `tool_calls`/`tool` message roles**. (2) **Scoped Tool-Enabled Guard Recovery:** When `numeric_guard` blocks ungrounded figures, allow max 1 recovery hop exposing **only `compute_metrics`** so the model grounds derived arithmetic instead of deleting answers. (3) **Recency-Aware Fallback:** Prioritize latest non-empty observation (`sql_rows` + `column_totals` or valid `query_ledger` calls) combined with `compute_metrics`, ignoring superseded 0-row calls. |
| **4a. Symmetric P2P Domain Model** | Classify outgoing PayPay/MoMo P2P (`Money Sent`) as `tx_type='transfer'`, `category_slug='p2p_settlement'`, `metadata.p2p_direction='outflow'` (symmetric with `Money Received`: `refund / p2p_settlement`, `p2p_direction='inflow'`). Surface new/large (`> ¥5,000` or unruled) `Money Sent` counterparties in `ambiguous_role_merchants` for 1-tap Role-Flip to `expense`. `query_ledger` auto-infers `tx_types=['transfer','refund']` for `p2p_settlement` and exempts P2P from `dedup_transfer_pairs`. Idempotent backfill helper provided for existing rows. |
| **4b. Sub-Brand Hierarchy** | Lightweight `BRAND_PARENT_MAP` (`$0`, no DB migration) in `brand_lexicon.py` (`Amazon Prime -> Amazon`, `Apple iCloud -> Apple`, `Apple Services -> Apple`, `GrabFood -> Grab`, `YouTube Premium -> Google`), keeping negative/card traps (`PayPay Card`, `AEON Card`, `Rakuten Card`, `Matsuya Ginza`) strictly isolated. Parent brand queries auto-expand to child sub-brands (honoring `excluded_brands_json`) with transparent breakdown in `EntityEvidenceStrip`; child queries match child only. |
| **5a. Presentation Contract (Clean-Start)** | First-class `table_schema: list[TableColumnMeta]` on `AgentChatResponse`; backend strips technical ID columns (`id`, `*_id`) from display tables. `GroundedTableCard.tsx` formats typed money/percent/count/date/datetime columns cleanly with 8-row expandable pagination; `FormattedAssistantText` upgraded with `##`/`###`, `---`, `1.` ordered lists, `*italic*`, and safe Markdown tables. |
| **5b. Retroactive Teaching & Eval Gate** | `_prepare_teach_merchant_rule` matches historical rows across 4 axes (`merchant_raw_sanitized`, `merchant_normalized`, `canonical_brand` DB+lexicon, `normalize_entity_key`/Zengin) and freezes `matched_raw_merchants` into proposal payload (`0%` Preview-vs-Confirm drift); Confirm bulk-updates all matched rows and upserts rules/memory per matched descriptor. **v2.1 Release Bar:** 100% invariants, 100% Offline CI, `>= 95%` Live (`100%` on 8 critical regression cases Q1/Q5/Q6/Q7/Q8/T2/Amazon+Prime/Octopus), Live latency `p50 <= 4.0s`, `p95 <= 12.0s`, `max < 15.0s`. |
