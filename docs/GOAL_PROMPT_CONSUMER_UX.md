# Phiên `/goal` #4.5 — Consumer-First UX, Full Vietnamese i18n (`VI` / `EN`) & Separation of Technical Telemetry

> **[Historical Archive — Milestone 4.5 Completed & Superseded in Part]:** Prompt này đã được triển khai (VI/EN i18n, tách biệt telemetry `isSandbox`, định dạng tiền tệ tự nhiên, sửa layout mobile `390×844`). Các phiên sau đó tiếp tục hợp nhất 3 tab (`Flow`/`Capture`/`Analyst`) thành **2 tab AI-first (`Trợ lí AI` + `Dòng tiền`)** và chuyển cài đặt vào `SettingsDrawer`. Xem đặc tả UI hiện hành tại [`DESIGN.md`](../DESIGN.md).

> **Context:** Visual browser audit on `http://localhost:3000` (`390×844` mobile viewport) from the perspective of a **first-time Vietnamese end-user who has never used a personal finance app before** confirmed that while the **Nothing OS × Calm Tokyo Fintech** visual aesthetic is strong, the current frontend feels built for an AI systems engineer rather than a real consumer (almost 100% English, heavy backend/AI jargon on every screen, English 4-decimal AI replies to Vietnamese questions, and several mobile layout overlaps).
>
> **How to use:** Open a **new Antigravity session** in `/Users/user/Development/personal-finance-agent`, type `/goal`, and paste the prompt block below.

---

## Prompt `/goal` Sẵn Sàng Chạy Trên Session Mới

```text
/goal
Read `DESIGN.md`, `docs/ARCHITECTURE.md`, and `docs/ROADMAP_V2.md`, then inspect `frontend/src/` and `backend/app/agent/graph.py`.

Execute **Milestone 4.5: Consumer-First End-User UX Polish, Full Vietnamese/English i18n (`VI` default + `EN` toggle), Strict Separation of End-User UI vs. Recruiter AI Telemetry, Natural Vietnamese AI Analyst Replies, and Mobile `390×844` Layout Fixes**.

### Core Product Mandate (Non-Negotiable)
- **Preserve the Nothing OS × Calm Tokyo Fintech design language (`DESIGN.md`):** Monochrome matte Light (`#F5F5F2`) & OLED Dark (`#080808`), hairline `1px` borders, subtle `.bg-dot-matrix`, `font-mono tabular-nums` on every money figure, Nothing Signal Red (`#D71921`) ONLY on tiny live dots, `vaul` bottom sheets, `>= 44px` touch targets, ZERO purple/neon AI-slop gradients.
- **Stand strictly in the shoes of a first-time Vietnamese end-user** (someone in Japan or Vietnam who has NEVER used a budgeting app before):
  - Zero technical/engineering jargon in regular user mode! NEVER expose `PGVECTOR`, `HITL`, `LANGGRAPH`, `0% LLM MATH`, `ROUTER → TYPED_TOOL → SYNTHESIZER`, `DECLARATIVE GENERATIVE UI`, `DETERMINISTIC DECIMAL`, `SQLGLOT AST`, `POSTGRES RLS`, `TIER 0 PRIVACY GATE`, `TIER 1 · $0`, `MULTIMODAL`, `62% CONF`, `DEV JWT SESSION`, `OPT-IN EVAL FLYWHEEL`, `TRACE ID`, `CYCLE HEADROOM`, `LIQUID`, or `Unlogged cash drift` to everyday end-users.
  - **Keep Recruiter / AI Engineering Showcase 100% intact, cleanly gated:** Technical telemetry (`AI TELEMETRY` drawer, `ExecutionTracePill` with SQL/AST/RLS/trace_id, SSE node pipeline strip) MUST ONLY appear when `isSandbox === true` (Recruiter Demo Mode) OR when a user explicitly toggles a subtle `"Chế độ Kỹ sư AI"` / `"Engineer Mode"` switch — NEVER cluttering a real end-user's daily experience.

---

### Scope to Build (Strictly Milestone 4.5)

#### 1. Full Lightweight i18n System (`VI` Default + `EN` Toggle, Category Localization)
- Create `frontend/src/lib/i18n.ts` + React provider/hook (`I18nProvider`, `useI18n`) supporting `"vi"` (default) and `"en"` persisted in `localStorage` (`anflow_lang_v1`), with a compact `VI / EN` toggle pill in the top header (both on Landing and inside `AppShell`).
- Translate 100% of visible UI strings across ALL screens, sheets, onboarding steps, empty states, toasts, error messages, and date headers (`HÔM NAY` / `HÔM QUA` / Vietnamese dates when `lang === "vi"`).
- **Use existing backend localized categories:** Render `category.name_vi` when `lang === "vi"` (and `category.name_en` when `lang === "en"`) across `FlowScreen`, `CaptureScreen`, `TransactionDetailSheet`, `InlineMiniBarChart`, and `GroundedTableCard` — eliminating hardcoded English category names and mismatches (like `Health` vs. `Health & Medical`).
- Plain-language consumer glossary (Vietnamese default / plain English):
  - Tabs: **`Dòng tiền`** (`Flow`) · **`Ghi nhanh`** (`Capture`) · **`Trợ lý AI`** (`Analyst`)
  - Safe-to-Spend Hero: **`HÔM NAY CÓ THỂ TIÊU`** (`SAFE TO SPEND TODAY`) + 1-line beginner caption (`Tiền đang có − Hóa đơn sắp tới − Tiết kiệm`) + `Còn 19 ngày` + `Còn lại tháng này` (replacing `CYCLE HEADROOM`)
  - Breakdown labels: **`Đang có`** (`Available`) · **`Hóa đơn tới`** (`Upcoming bills`) · **`Tiết kiệm`** (`Savings goal`)
  - Action button: **`Cập nhật số dư`** (`Update balance` — replacing `RECONCILE BALANCE`)
  - Review Queue: **`Cần bạn xác nhận`** (`Needs confirmation` — replacing `NEEDS REVIEW · HITL`) + helper `"Chọn đúng mục chi — lần sau AnFlow tự nhớ giúp bạn"` + button **`Xác nhận`** (replacing `Confirm & Teach`, toast: `"Đã lưu · AnFlow sẽ tự nhớ lần sau"`).
  - Transaction Detail: Remove `TIER 1 · $0`, `MULTIMODAL`, `CONFIDENCE 62%` in end-user mode; replace `"Report Parse Error (Redacted Preview)"` with **`Báo lỗi đọc nhầm`** (keeping the full local PII scrubbing preview intact inside the sheet, explained simply: *"Thông tin cá nhân như số tài khoản, số điện thoại sẽ tự động bị che trước khi gửi"*).

#### 2. Beginner-Friendly Landing, Sign-In & Onboarding Flow
- **Landing (`LandingEntry.tsx`):**
  - Lead with clear human value in Vietnamese: *"Quản lý chi tiêu Nhật – Việt nhẹ nhàng, không áp lực."*
  - Two clean CTAs:
    1. Primary for real users: **`Bắt đầu ngay`** (opens clean Sign-In form — remove `SIGN IN (DEV JWT SESSION)` jargon and **REMOVE the redundant `BASE: JPY / VND` selector from Sign-In** so Step 1 of Onboarding is the single place users choose their primary currency!).
    2. Prominent secondary button: **`Dùng thử bản Demo (Không cần đăng nhập)`** (`LAUNCH LIVE DEMO` in `en`) for instant 90-day Recruiter/Visitor Sandbox exploration.
  - Replace the bottom developer-jargon strip (`TIER 0 PRIVACY GATE`, `SELF-HEALING ENGINE`, `SQLGLOT AST + POSTGRES RLS`) with **3 plain human trust statements** (e.g., *"Không cần mật khẩu ngân hàng"*, *"Tự động gom tiền Yên (¥) & VND (₫)"*, *"Quên ghi tiền mặt? Cập nhật số dư trong 5 giây"*). Keep a subtle link/tag *"Dành cho Nhà tuyển dụng: mở bản Demo để xem AI Telemetry & Security Trace"*.
- **Onboarding (`QuickOnboardingCard.tsx`) & Empty Flow (`FlowScreen.tsx`):**
  - Rewrite Steps 1–3 into warm, zero-jargon Vietnamese guiding someone who has never budgeted before (explain *why* we ask for wallet balances and fixed bills in 1 friendly sentence).
  - On the **Empty Flow screen**, add a prominent **`+ Ghi 1 khoản chi`** (opens quick manual/text entry) alongside **`Chụp ảnh lịch sử`** and **`Nói 3 giây`** so beginners immediately see how to log a simple expense without needing a screenshot first.

#### 3. Clean Up AI Analyst UI & Backend Natural-Language / Currency Formatting
- **Backend (`backend/app/agent/graph.py` & `backend/app/api/agent.py`):**
  - Add optional `locale: Literal["vi", "en", "ja"] | None = None` to `AgentChatRequest` (auto-detecting Vietnamese from diacritics/keywords in `question` when omitted).
  - Fix `_synthesizer_node()` in `backend/app/agent/graph.py` so:
    1. Human-readable prose matches the user's language (`vi` when asked in Vietnamese, `en` when asked in English) — warm, concise, zero developer words like *"Computed deterministically"* or *"merged duplicates excluded"*.
    2. **Format currency naturally in prose:** Zero decimal places with thousands commas for `JPY` (`¥302,900` / `302,900 JPY`) and `VND` (`₫50,887,000` / `50,887,000 VND`) instead of ugly 4-decimal strings like `302899.9810 JPY` or `15942.1043 JPY/day`!
    3. **CRITICAL:** Keep `data`, `table_rows`, and `citations` exact `Decimal` strings so `0.00%` arithmetic fidelity, all 81 backend pytest tests, and all 12/12 `evals/run_evals.py --mode offline` gates remain 100% green!
- **Frontend (`AnalystScreen.tsx` & 6 Declarative UI Blocks):**
  - **Hide technical internals for regular users (`!isSandbox && !engineerMode`):**
    - Hide `LANGGRAPH · 0% LLM MATH`, `DECLARATIVE GENERATIVE UI`, `ROUTER → TYPED_TOOL → SYNTHESIZER`, `DETERMINISTIC DECIMAL`, and `ExecutionTracePill` (`TYPED TOOL · 0% LLM MATH · 10MS`, `TRACE ID`).
    - Replace the live SSE strip for regular users with a subtle calm status line ONLY while streaming (`● Đang kiểm tra sổ chi tiêu...` → `● Đang tổng hợp kết quả...`).
    - In Sandbox mode (or when Engineer Mode is toggled on), keep the full SSE pipeline strip + `ExecutionTracePill` cleanly visible for recruiters!
  - **Eliminate duplicate info cards in chat replies:**
    - When `SafeToSpendBlock`, `InlineMiniBarChart`, `SubscriptionRadarCard`, or `AnomalySignalCard` is already rendered for a typed tool response, **do NOT render `GroundedTableCard` redundantly right beneath it** (hide raw table behind a subtle optional `"Xem bảng chi tiết"` toggle or only render `GroundedTableCard` automatically for `sandboxed_sql` / ad-hoc tabular queries that don't already have a specialized visual block!).
  - **Fix `GroundedTableCard` mobile `390px` clipping:**
    - Humanize all column headers (localized `vi`/`en`, never raw `balance_original`, `share_pct`, `transaction_count`, `e_wallet`, `credit_card`).
    - Omit redundant `currency` column when currency symbols (`¥`, `₫`) are already formatted inside the amount cell, and format compact values cleanly so no numbers like `₫18,500,000` clip mid-number on `390px` width!

#### 4. Honest & Beginner-Friendly Auto-Forward Setup (`AutoForwardSetup.tsx`)
- Rewrite copy into calm Vietnamese/English without `Tier 0 Privacy Gate`, `ingest alias`, or `confirmation token` jargon (e.g., *"Tự động ghi giao dịch từ Email"* / *"Địa chỉ email nhận biên lai riêng của bạn"*).
- **Align Vietnam preset with real-world VN bank reality (`docs/ROADMAP_V2.md`):** Clearly note that in **Vietnam**, `VCB / TPBank / Agribank / MB / MoMo` push alerts inside their bank apps (not real-time emails), so the Vietnam email filter is specifically for **`Grab · Shopee · Wise · Sao kê định kỳ`**, while daily VN bank/QR spending is best captured with **1 ảnh chụp lịch sử giao dịch (Batch Screenshot)**.

#### 5. Fix Every Mobile `390×844` Layout & Interaction Defect Found in Browser Audit
1. **Relocate `AI TELEMETRY` trigger:** Remove the floating bottom-right `AI TELEMETRY` pill (which overlapped amounts on Flow, `Confirm` buttons on Capture, and cards on Analyst) and place a compact **`AI`** / **`Telemetry`** pill neatly inside the **top header** (visible ONLY in Sandbox mode or Engineer Mode) — zero overlap anywhere!
2. **Fix Toast position (`toast.tsx`):** Position toasts safely (e.g. `top-[4.25rem]` or floating cleanly above the bottom nav without overlapping the Safe-to-Spend card top border).
3. **Fix `ReconcileSheet.tsx` above-the-fold layout on `390×844`:** Change the 6 tall stacked account cards into a **compact 1-row horizontally scrollable account chip strip** so `Số dư thực tế`, `Chênh lệch dự kiến`, and **`Xác nhận số dư`** are IMMEDIATELY visible above the fold without scrolling!
4. **Fix `TransactionDetailSheet.tsx`:**
   - Add a clear visible **`X` close button** (`>= 44×44px`) in `DrawerHeader` across all sheets.
   - Allow editing **merchant name** (in addition to category) and a direct **1-tap `Xác nhận` button** when `transaction.status === "needs_review"` so users don't get stuck seeing a read-only `REVIEW` badge.
5. **Fix bottom scroll clearance & text wrapping on `390px`:**
   - Ensure the bottom of `Capture` and `Analyst` has generous scroll padding (`pb-[calc(env(safe-area-inset-bottom)+6.5rem)]`) so no button or card is ever occluded by the frosted bottom nav bar.
   - Fix awkward 2-line wrapping on section headers (`Capture` HITL header, `Flow` renewal alert banner, and starter chips with a subtle fade/scroll cue).
   - Align `ACTIVITY` count cleanly (so it doesn't confuse users vs. the toast total when `merged_duplicate` rows are hidden).

---

### Definition of Done (Must Verify Before Finishing)
1. **Backend & Evals 100% Green:**
   - `cd backend && uv run ruff check . && uv run mypy app tests && uv run pytest` — all tests pass (add unit tests covering Vietnamese vs. English `AgentChatRequest` synthesis & zero-decimal `JPY`/`VND` prose formatting).
   - `PYTHONPATH=.:backend backend/.venv/bin/python -m evals.run_evals --mode offline` — **12/12 regression gates PASS** (confirming `0.00%` arithmetic error rate is untouched).
2. **Frontend & Worker 100% Green:**
   - `cd frontend && npm run lint && npm run typecheck && npm run build` — zero errors/warnings.
   - `cd workers/cloudflare-email && npm run typecheck && npm test` — all tests pass.
3. **Rebuild Docker & Perform Real Browser Visual E2E Verification on Mobile (`390×844`) and Desktop (`1280×800`):**
   - Run `docker compose up -d --build backend frontend` so live `http://localhost:3000` serves the new build.
   - Open `http://localhost:3000` in the browser and capture screenshots verifying:
     - **Default Vietnamese End-User Mode:** Landing, 3-Step Onboarding (fresh email, no duplicate currency picker), Empty Flow (with `+ Ghi 1 khoản chi`), Reconcile Sheet (input + confirm button visible above the fold on `390×844`), Capture & HITL cards, Transaction Detail (with close button + edit/confirm), and Analyst (asking a Vietnamese question returns natural Vietnamese prose with clean `¥302,900`, single crisp chart without redundant table clutter, ZERO developer jargon!).
     - **Toggle `VI ↔ EN`:** Entire UI switches cleanly between Vietnamese and plain consumer English.
     - **Recruiter Sandbox Mode:** Header `AI TELEMETRY` pill opens the Telemetry Drawer cleanly with ZERO overlap over any screen content, and SSE trace/SQL details remain inspectable for recruiters.
     - **Zero overlapping elements, zero clipped numbers (`₫18,500,000` fits cleanly), and zero horizontal overflow on `390×844` across Light & OLED Dark modes.**
```
