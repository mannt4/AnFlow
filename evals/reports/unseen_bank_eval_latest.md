# ADR-001 Unseen-Bank & Verifier CI Eval Report (`mode=offline`)

- **Overall Release Gate:** **PASS** (7/7 passed)
- **Generated (UTC):** `2026-12-15T02:28:35.339342+00:00`

| Benchmark Metric | Measured Value | Release Gate | Status |
| :--- | :--- | :--- | :---: |
| Tabular (CSV/XLSX/XLS) Exact Amount & Row Recall | `100.00% (9/9)` | `>= 99.5%` | PASS |
| PDF Clean-Text 25-Page Fast-Path Recall & Speed | `100.00% (500/500), 0.98s` | `>= 99.0%, < 6.0s, GREEN` | PASS |
| Silent Corruption Escape Rate (Adversarial Verifier) | `0.0% (0/4 escaped, 8/8 exact)` | `0.0%` | PASS |
| Unseen-Bank True-Expense F1 (Zero-Shot, 60 unseen) | `100.00% (Seen: 100.00%)` | `>= 93.0%` | PASS |
| Unseen-Bank True-Expense F1 After 1 User Confirm | `100.00%` | `>= 98.0%` | PASS |
| Preview-vs-Confirm Drift & Confirm LLM Calls | `drift=0.0000%, confirm_llm_calls=0` | `0.0% drift, 0 calls` | PASS |
| PII Leakage Rate & Avg Statement Cost | `leaks=0, avg_cost=$0.000048/file` | `0 leaks, <= $0.02/file` | PASS |
