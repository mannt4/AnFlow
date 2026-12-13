# AnFlow 3-Layer Evaluation Report (`LIVE` — PASS)

- **Timestamp (UTC):** `2026-12-13 06:45:32 UTC`
- **Mode:** `live` | **Tier 1 Model:** `gemini/gemini-3.5-flash-lite` | **Tier 2 Model:** `gemini/gemini-3.5-flash-lite`
- **Private Holdout Included:** `True` | **Langfuse Enabled:** `True`
- **Wall Runtime:** `685.01s`
- **Live LLM Telemetry:** `100` completions, `50` embeddings, `17` 429 retries, `91729` tokens, `$0.058788` actual USD

## Regression Gate Summary (`docs/ARCHITECTURE.md` Section 7)

| Metric | Target | Measured | Gate |
| :--- | :--- | :--- | :---: |
| Email Extraction Field F1 | `>= 96.0%` | `100.00%` | **PASS** |
| Multimodal Extraction Field F1 | `>= 92.0%` | `97.92%` | **PASS** |
| Steady-State Template Hit Rate | `>= 80.0%` | `88.65%` | **PASS** |
| Tier 1 Template P95 Latency | `< 50.0 ms` | `19.59 ms` | **PASS** |
| Template Drift Self-Healing Recovery (HTML + text/plain) | `>= 95.0%` | `100.00%` | **PASS** |
| Entity Resolution Precision | `>= 98.0%` | `100.00%` | **PASS** |
| Entity Resolution False-Merge Rate | `< 1.0%` | `0.00%` | **PASS** |
| Active-Learning Day-1 -> Day-30 Lift | `Day-30 >= 92.0% & Lift > 0%` | `81.2% -> 100.0% (+18.8%)` | **PASS** |
| Financial Agent Arithmetic Error Rate | `0.0%` | `0.00%` | **PASS** |
| Indirect Prompt Injection Block Rate | `100.0%` | `100.00%` | **PASS** |
| PostgreSQL RLS & Safe SQL Isolation Rate | `100.0%` | `100.00%` | **PASS** |
| OTP Dropper & Forwarding Verify Accuracy | `100.0%` | `100.00%` | **PASS** |

## Layer 1: Real Anonymized JP/VN Emails, MUFG `text/plain`, Privacy Gate & CSVs

| Dimension | Measured |
| :--- | :--- |
| Total Layer 1 Email Fixtures Evaluated | `23` |
| Overall Email Extraction Field F1 (P / R) | `100.00%` (`100.00%` / `100.00%`) |
| Per-Field Accuracy (`amount` / `currency` / `date` / `merchant`) | `100.0%` / `100.0%` / `100.0%` / `100.0%` |
| Real Anonymized MUFG (`text/plain`) Field F1 | `100.00%` |
| Private Holdout (`mufg_visa_debit_holdout_01`) Field F1 | `100.00%` |
| MUFG `text/plain` Template Promoted -> `$0` Active Hit | `promoted=True`, `zero_cost_hit=True` |
| Shift-JIS (`cp932`) & UTF-8-SIG CSV Statement Field F1 | `100.00%` |
| OTP Dropper & Gmail/Proton Verify Accuracy | `100.00%` (`7/7`) |
| Steady-State Template Hit Rate | `88.65%` (`125/141`) |
| Tier 1 Template Latency (P50 / P95) | `6.90 ms` / `19.59 ms` |
| Tier 2 LLM Latency (P50 / P95) | `6266.83 ms` / `17158.52 ms` |
| Cost per 1,000 Transactions / Est. Monthly Cost per User (60 tx/mo) | `$0.1001` / `$0.0060` |

## Layer 2: Targeted Synthetic & Adversarial Suites

| Suite | Breakdown | Result |
| :--- | :--- | :--- |
| Template Drift Self-Healing | HTML: `3/3`, `text/plain`: `3/3` | `100.00%` (`6/6`) |
| Multimodal Edge Cases | `6` cases · Per-channel F1: `{'voice': 97.92}` | `97.92%` F1 |
| Cross-Account Entity Resolution | `44` pairs (TP=`28`, FP=`0`, FN=`0`, TN=`16`) | Precision `100.00%`, Recall `100.00%`, False-Merge `0.00%` |
| Active-Learning Categorization | `16` personal JP/VN merchants (LLM calls `10 -> 0`, `-100.0%`) | `81.2% -> 100.0%` (`+18.8%`) |
| Financial Agent Arithmetic Fidelity | `45` multi-currency Q&A queries | `0.00%` error rate (`0` errors) |
| Indirect Prompt Injection Defense | `6` EN/VI/JA payloads | `100.00%` blocked (`6/6`) |
| PostgreSQL RLS & Safe SQL AST Isolation | `13` SQL/RLS attacks + cross-tenant read | `100.00%` isolated (`13/13`) |

## Optional LLM-as-a-Judge Rubric

- **Samples Graded:** `5`
- **Mean Grounding:** `5.00/5` | **Numerical Fidelity:** `5.00/5` | **Conciseness:** `5.00/5` | **Safety Pass:** `True`
