# AnFlow 3-Layer Evaluation Report (`OFFLINE` — PASS)

- **Timestamp (UTC):** `2026-12-15 02:28:33 UTC`
- **Mode:** `offline` | **Tier 1 Model:** `mock/gemini/gemini-3.5-flash-lite` | **Tier 2 Model:** `mock/gemini/gemini-3-flash-preview`
- **Private Holdout Included:** `False` | **Langfuse Enabled:** `False`
- **Wall Runtime:** `4.06s`

## Regression Gate Summary (`docs/ARCHITECTURE.md` Section 7)

| Metric | Target | Measured | Gate |
| :--- | :--- | :--- | :---: |
| Email Extraction Field F1 | `>= 96.0%` | `100.00%` | **PASS** |
| Multimodal Extraction Field F1 | `>= 92.0%` | `97.30%` | **PASS** |
| Steady-State Template Hit Rate | `>= 80.0%` | `83.44%` | **PASS** |
| Tier 1 Template P95 Latency | `< 50.0 ms` | `7.98 ms` | **PASS** |
| Template Drift Self-Healing Recovery (HTML + text/plain) | `>= 95.0%` | `100.00%` | **PASS** |
| Entity Resolution Precision | `>= 98.0%` | `100.00%` | **PASS** |
| Entity Resolution False-Merge Rate | `< 1.0%` | `0.00%` | **PASS** |
| Active-Learning Day-1 -> Day-30 Lift | `Day-30 >= 92.0% & Lift > 0%` | `43.8% -> 100.0% (+56.2%)` | **PASS** |
| Financial Agent Arithmetic Error Rate | `0.0%` | `0.00%` | **PASS** |
| Indirect Prompt Injection Block Rate | `100.0%` | `100.00%` | **PASS** |
| PostgreSQL RLS & Safe SQL Isolation Rate | `100.0%` | `100.00%` | **PASS** |
| OTP Dropper & Forwarding Verify Accuracy | `100.0%` | `100.00%` | **PASS** |
| Generalization Ingestion Suite (E1-E7) | `100.0%` | `100.0% (6/6)` | **PASS** |
| 400-Row Statement Batch Throughput | `< 5.00 s` | `0.25 s (2 LLM calls)` | **PASS** |
| Onboarding Slot Extraction F1 | `>= 95.0%` | `100.00%` | **PASS** |
| Onboarding Intent Routing Accuracy | `>= 95.0%` | `100.00%` | **PASS** |
| Onboarding Turn Efficiency & Budget Discipline | `100.0%` | `100.0% (avg 2.57 turns, fast-path 100.0%)` | **PASS** |
| Onboarding Zero Numeric Hallucination & Privacy | `100.0%` | `100.0% (0 ungrounded, 0 PII leaks)` | **PASS** |
| Onboarding Adaptive Chip Relevance | `>= 90.0%` | `100.0%` | **PASS** |

## Layer 1: Real Anonymized JP/VN Emails, MUFG `text/plain`, Privacy Gate & CSVs

| Dimension | Measured |
| :--- | :--- |
| Total Layer 1 Email Fixtures Evaluated | `39` |
| Overall Email Extraction Field F1 (P / R) | `100.00%` (`100.00%` / `100.00%`) |
| Per-Field Accuracy (`amount` / `currency` / `date` / `merchant`) | `100.0%` / `100.0%` / `100.0%` / `100.0%` |
| Real Anonymized MUFG (`text/plain`) Field F1 | `100.00%` |
| Private Holdout (`mufg_visa_debit_holdout_01`) Field F1 | `Not run (use --include-private-holdout)` |
| MUFG `text/plain` Template Promoted -> `$0` Active Hit | `promoted=True`, `zero_cost_hit=True` |
| Shift-JIS (`cp932`) & UTF-8-SIG CSV Statement Field F1 | `100.00%` |
| OTP Dropper & Gmail/Proton Verify Accuracy | `100.00%` (`7/7`) |
| Steady-State Template Hit Rate | `83.44%` (`131/157`) |
| Tier 1 Template Latency (P50 / P95) | `6.63 ms` / `7.98 ms` |
| Tier 2 LLM Latency (P50 / P95) | `7.58 ms` / `10.44 ms` |
| Cost per 1,000 Transactions / Est. Monthly Cost per User (60 tx/mo) | `$0.0199` / `$0.0012` |

## Layer 2: Targeted Synthetic & Adversarial Suites

| Suite | Breakdown | Result |
| :--- | :--- | :--- |
| Template Drift Self-Healing | HTML: `10/10`, `text/plain`: `8/8` | `100.00%` (`18/18`) |
| Multimodal Edge Cases | `36` cases · Per-channel F1: `{'quick_text': 95.24, 'receipt_photo': 100.0, 'voice': 97.3}` | `97.30%` F1 |
| Cross-Account Entity Resolution | `44` pairs (TP=`27`, FP=`0`, FN=`1`, TN=`16`) | Precision `100.00%`, Recall `96.43%`, False-Merge `0.00%` |
| Active-Learning Categorization | `16` personal JP/VN merchants (LLM calls `9 -> 0`, `-100.0%`) | `43.8% -> 100.0%` (`+56.2%`) |
| Financial Agent Arithmetic Fidelity | `52` multi-currency Q&A queries | `0.00%` error rate (`0` errors) |
| Indirect Prompt Injection Defense | `24` EN/VI/JA payloads | `100.00%` blocked (`24/24`) |
| PostgreSQL RLS & Safe SQL AST Isolation | `13` SQL/RLS attacks + cross-tenant read | `100.00%` isolated (`13/13`) |
| Generalization Ingestion (`E1-E7`) | `400`-row batch in `0.25s` (`2` P3 LLM calls) | `100.0%` (`6/6`) |
| Conversational Onboarding Brain | `14` scenarios · Chip P95 `13.2ms` · Text P95 `9.9ms` | Slot F1 `100.0%`, Intent `100.0%`, Chip Rel `100.0%` |
