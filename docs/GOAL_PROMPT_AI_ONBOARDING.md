# Phiên `/goal` #4.6 — AI-Native Reverse Onboarding ("Học Lịch Sử → Tự Setup") & Paycheck-Cycle Safe-to-Spend

> **Co-designed via `/grill-me` (8 locked product decisions):**
> 1. **Core Aha! Moment:** Reverse AI Onboarding — instead of filling out empty forms, users drop their real history (`PayPay`/`VCB`/`MUFG`/`MoMo` screenshots, Shift-JIS/UTF-8 CSV/PDF statements, 10s voice, or 1-tap customizable quick-text bio) and AnFlow learns their wallets, payday, fixed bills, spending habits, and savings plan automatically.
> 2. **Multi-Channel 1-Place Input:** 1–5 history screenshots OR CSV/PDF statements OR 10s voice OR quiet-mode quick-text with 1-tap JP/VN starter templates (usable silently on a Tokyo train or at work).
> 3. **1-Screen Editable Auto-Setup Confirmation ("AnFlow hiểu về bạn"):** 5 pre-filled blocks (Currency & Payday/Income, Detected Wallets, Fixed Bills with toggles, 1–2 Guilt-Free Spending Insights, 3 Calibrated Savings Presets + live daily Safe-to-Spend).
> 4. **Historical Transactions:** Imported into the real Ledger by default (with deduplication & an opt-out toggle) so Day-1 Feed, AI Analyst, and `pgvector` memory work immediately on real user data.
> 5. **Paycheck-Cycle Safe-to-Spend:** Default formula based on payday cycle (`Monthly Income − Fixed Bills (no double-count) − Savings Target − Cycle Variable Spending`), avoiding savings-balance inflation while tracking wallet balances separately for reconciliation & low-cash alerts.
> 6. **Guest-First Entry (Zero Login Wall) & Returning-User Fast Path:** Clicking `"Bắt đầu ngay"` enters Onboarding immediately via an isolated RLS guest session; users attach Email (or Google) only at final `"Xác nhận & Bắt đầu"`. Returning users NEVER repeat onboarding: real/guest PWA sessions persist in `localStorage` (so reopening the installed PWA lands straight on `Dòng tiền`), Landing has `"Đã có tài khoản? Đăng nhập"` going straight to `Dòng tiền`, and accidentally entering an existing email at Step 2 surfaces a 1-tap switch-to-existing-account button (with optional import of newly uploaded transactions).
> 7. **Post-Onboarding Hook:** 1 compact, 1-tap dismissible 2–3 step checklist card on `Dòng tiền` (*Cài ra màn hình chính · Ghi thêm 1 khoản hôm nay · Bật tự động Email phù hợp ngân hàng*).
>
> **How to use:** Open a **new Antigravity session** in `/Users/user/Development/personal-finance-agent`, type `/goal`, and paste the prompt block below (or run `/goal Execute docs/GOAL_PROMPT_AI_ONBOARDING.md`).

---

## Prompt `/goal` Sẵn Sàng Chạy Trên Session Mới

```text
/goal
Read `DESIGN.md`, `docs/ARCHITECTURE.md`, `docs/ROADMAP_V2.md`, and inspect the existing `backend/app/api/auth.py`, `backend/app/ledger/safe_to_spend.py`, `backend/app/ingestion/multimodal.py`, `frontend/src/components/screens/LandingEntry.tsx`, `frontend/src/components/onboarding/`, and `frontend/src/components/screens/FlowScreen.tsx`.

Execute **Milestone 4.6: AI-Native Reverse Onboarding ("Drop History / 10s Bio → Auto-Setup Profile"), Guest-First Zero-Login-Wall Entry, Paycheck-Cycle Safe-to-Spend Calculator, and Unified Post-Onboarding Checklist**.

### Non-Negotiable Product & Design Guardrails
- **Nothing OS × Calm Tokyo Fintech (`DESIGN.md`):** Preserve matte Light (`#F5F5F2`) & OLED Dark (`#080808`), hairline `1px` borders, subtle `.bg-dot-matrix` on hero/header bands only, `font-mono tabular-nums` on every financial figure, `vaul` bottom sheets, `>= 44px` touch targets, ZERO purple/neon gradients.
- **Consumer-First Bilingual (`VI` default + `EN` toggle):** Every new screen, label, insight, checklist item, and toast MUST support both natural, warm, beginner-friendly Vietnamese (`vi`) and plain consumer English (`en`) via `useI18n()`. ZERO technical jargon (`PGVECTOR`, `RLS`, `JWT`, `JSON`, `HITL`, `LLM`, `CSV Shift-JIS` jargon) in end-user copy.
- **Zero Raw-File Retention & Tier 0 Privacy:** Uploaded onboarding screenshots/CSV/PDF/voice MUST pass through the local PII Scrubber and be discarded immediately after structured extraction — NEVER persist raw uploaded files.
- **0% LLM Arithmetic:** Every income estimate, fixed-bill total, category average, savings preset (`Thoải mái / Cân bằng / Tiết kiệm mạnh`), and `Safe-to-Spend` figure MUST be computed deterministically in Python using `Decimal`.
- **100% Backwards Compatibility:** Keep ALL existing backend tests (`pytest`), Recruiter Sandbox (`onboarding_completed=True`, `budget_mode="liquid_balance"`), and 12/12 `evals/run_evals.py --mode offline` regression gates passing cleanly.

---

### Scope to Build (Strictly Milestone 4.6)

#### 1. Backend — Guest-First Session & Account Claim (`backend/app/api/auth.py`)
- Add `POST /api/v1/auth/guest`:
  - Provisions an isolated ephemeral guest `User` (`email=f"guest.{suffix}@guest.anflow.local"`, `settings_json={"is_guest": True, "onboarding_completed": False, "monthly_savings_target": "0", "cycle_start_day": 1}`) protected by full PostgreSQL RLS, and returns a standard `AuthTokenResponse` (`mode="user"`).
- Extend `POST /api/v1/auth/onboarding` (and/or add `POST /api/v1/auth/claim-email`):
  - Accepts optional `claim_email: str | None = None` to upgrade a guest user in-place to their real email (if email is unused, updates `user.email`, sets `is_guest=False`, and returns a fresh JWT; if email already exists, returns HTTP `409 Conflict` with structured `detail` + `code="email_already_exists"` so the UI offers a 1-tap **"Đăng nhập vào tài khoản cũ"** flow instead of forcing the user back to Landing — optionally importing any newly parsed Step 1 transactions into that existing account once signed in).
  - Accepts new onboarding fields:
    - `cycle_start_day: int = Field(default=1, ge=1, le=28)` (detected payday, e.g., `25` in Japan or `1`/`5`/`10` in Vietnam)
    - `monthly_income: Decimal | None = Field(default=None, ge=Decimal("0"))`
    - `budget_mode: Literal["paycheck_cycle", "liquid_balance"] = "paycheck_cycle"`
    - `obligations: list[OnboardingObligationInput] = Field(default_factory=list, max_length=15)` (individual detected/edited recurring bills: `name`, `amount`, `currency`, `due_day`, `enabled`, `merchant_pattern`)
    - `import_transactions: bool = True`
    - `draft_transactions: list[OnboardingDraftTransaction] = Field(default_factory=list, max_length=250)` — when `import_transactions=True`, persist them cleanly through existing FX conversion, idempotent deduplication, entity resolution, and `pgvector` category memory seeding so Day-1 Feed, AI Analyst, and Active Learning are immediately warm!

#### 2. Backend — AI Financial Profiler (`backend/app/intelligence/onboarding_profiler.py` + `POST /api/v1/onboarding/analyze`)
- Add `POST /api/v1/onboarding/analyze` (multipart/form-data accepting:
  - `files`: 0–5 uploaded files (`image/*` screenshots of PayPay/PASMO/VCB/TPBank/Agribank/MoMo/MUFG, OR `.csv`/`.pdf` bank statements including Shift-JIS/`cp932` & `UTF-8-SIG`)
  - `audio`: optional voice recording (`audio/*`)
  - `bio_text`: optional short natural-language description (e.g., `"Lương ngày 25 khoảng 28 man, tiền nhà 7 man, dùng MUFG và PayPay, gửi mẹ 5 triệu"`)
  - `lang`: `"vi"` | `"en"` (default `"vi"`)
):
- **Pipeline:**
  1. Scrub PII locally via `PrivacyGate`; extract structured transactions from all uploaded images/CSV/PDF via existing `MultimodalExtractor` (reusing deterministic `$0` Shift-JIS/UTF-8 CSV parser when possible) AND/OR extract profile hints + transactions from `audio`/`bio_text`.
  2. Support BOTH `LLM_MODE=live` (real multimodal Gemini extraction + bio parsing) AND `LLM_MODE=mock` (rich deterministic parser handling Japanese/Vietnamese CSVs, PayPay/VCB mock PNGs, and natural VN/JP/EN bio sentences such as `"28 man"`, `"7 man"`, `"18 triệu"`, `"5tr"`, `"ngày 25"`, `"mùng 5"`, `"MUFG"`, `"PayPay"`, `"PASMO"`, `"VCB"`, `"TPBank"`, `"Agribank"`, `"MoMo"`) so offline tests and CI run deterministically at `$0`.
  3. **Deterministic `Decimal` Profile Inference (`OnboardingProfiler`):**
     - **Primary currency & timezone:** Inferred from transaction/bio currency majority (`JPY` → `Asia/Tokyo`, `VND` → `Asia/Ho_Chi_Minh`).
     - **Payday (`cycle_start_day`) & Monthly Income:** Inferred from recurring salary/deposit transactions (mode of day-of-month `1..28`) or explicit bio hints; falls back sensibly if absent.
     - **Detected Wallets (`detected_accounts`):** Inferred from institutions/channels/filename hints/bio (`MUFG`, `PayPay`, `PASMO`, `VCB`, `TPBank`, `Agribank`, `MoMo`, `Cash`) + ending balance if detected in statement/bio (optional — never forces a fake balance!).
     - **Detected Recurring Fixed Bills (`detected_obligations`):** Rent, mobile/utilities, subscriptions, regular family remittances (each toggleable by user).
     - **Spending Habit Insights (`insights` — 1–2 calm, guilt-free bullets in `vi` & `en`):** Exact `Decimal` monthly averages rounded cleanly (zero decimals for `JPY`/`VND`), e.g., top 1–2 categories and cross-currency summary.
     - **3 Calibrated Savings Presets (`savings_presets`):** `relaxed` (*Thoải mái*, ~10%), `balanced` (*Cân bằng*, ~20%, recommended), `ambitious` (*Tiết kiệm mạnh*, ~30%) computed deterministically from `max(0, monthly_income - fixed_bills_total)`.
     - **Live Safe-to-Spend Preview + `draft_transactions` payload** (PII-sanitized) + `supports_email_autoforward_banks: list[str]` (e.g., `["MUFG", "PayPay Card", "Rakuten", "SMBC", "Amazon JP", "Wise"]`) so post-onboarding checklist adapts intelligently to Japan vs. Vietnam!

#### 3. Backend — Paycheck-Cycle Safe-to-Spend Calculator (`backend/app/ledger/safe_to_spend.py`)
- Upgrade `SafeToSpendCalculator` cleanly while preserving 100% backwards compatibility:
  - Read `budget_mode = settings_json.get("budget_mode", "liquid_balance")` and `monthly_income` from `user.settings_json` (existing users & Sandbox default to `"liquid_balance"` so all existing Milestone 2/3/4 tests pass untouched; newly onboarded users with `monthly_income > 0` default to `"paycheck_cycle"`!).
  - In `"paycheck_cycle"` mode (using user's `cycle_start_day` payday bounds):
    - Deduct confirmed fixed obligations **WITHOUT double-counting** already-paid fixed bills in the current cycle: match cycle expense transactions whose `merchant_normalized`/`merchant_raw_sanitized` matches a confirmed obligation's `merchant_pattern` (or category `housing_rent`/`subscriptions`/`utilities` matching amount within ±10%), treating them as paid portions of fixed bills rather than subtracting them twice from variable spending!
    - Formula (exact `Decimal`):
      `safe_to_spend_total = monthly_income_base - total_cycle_fixed_obligations_base - monthly_savings_target_base - cycle_variable_spent_base`
    - Still compute `liquid_balance_base` across tracked liquid accounts and return:
      - `budget_mode: Literal["paycheck_cycle", "liquid_balance"]`
      - `monthly_income_base: Decimal`
      - `cycle_variable_spent_base: Decimal`
      - `cash_buffer_warning: bool` (`True` ONLY when `liquid_balance_base > 0` AND `liquid_balance_base < safe_to_spend_total`, gently alerting the user without scary red).
  - Allow switching `budget_mode` and updating `monthly_income` / `cycle_start_day` via `PATCH /api/v1/auth/me`.

#### 4. Frontend — Zero-Friction 2-Step AI-Native Onboarding & Post-Onboarding Checklist
- **Session Persistence & Returning-User Guard (`AppShell.tsx` & `LandingEntry.tsx`):**
  - Persist real & guest user sessions (`mode === "user"`) in **`localStorage`** (while keeping Recruiter Sandbox `mode === "sandbox"` ephemeral in `sessionStorage`) so reopening the installed PWA on Pixel 8 / iPad mini 7 lands straight on `Dòng tiền` without losing login state or ever repeating onboarding.
  - Primary CTA **`Bắt đầu ngay`** (`Get Started`): Immediately calls `POST /api/v1/auth/guest` and opens **Step 1 of AI Onboarding** — ZERO login form blocking Minute 1!
  - Subtle returning-user link directly below: **`Đã có tài khoản? Đăng nhập`** (`Already have an account? Sign in`) expanding the clean Email sign-in form; returning users with `onboarding_completed === true` or `transactions.length > 0` bypass onboarding 100% straight into `Dòng tiền`.
  - Keep prominent **`Dùng thử bản Demo (Không cần đăng nhập)`** (`Launch Live Demo`) for Recruiter Sandbox.
- **Redesigned `QuickOnboardingCard.tsx` (Strictly 2 Ultra-Clean Steps):**
  - **Step 1 — "Cho AnFlow làm quen với bạn" (`BƯỚC 01 / 02`):**
    1. **Multi-File Upload Card (Primary):** Tap/drop **1–5 ảnh lịch sử** (`PayPay`, `PASMO`, `VCB`, `TPBank`, `Agribank`, `MoMo`) **HOẶC file sao kê CSV/PDF** (`MUFG`, `VCB`, `PayPay Card`). Shows selected file chips with remove button + **"Phân tích bằng AI"** CTA.
    2. **Quiet-Mode Quick-Text Bio + 10s Voice Strip:**
       - Inline textarea (*"Hoặc kể nhanh cuộc sống tài chính của bạn (dùng được ngay trên tàu điện / văn phòng)..."*) + mic button (10s voice).
       - **3 tappable JP/VN starter chips** that fill the box so beginners just tweak their numbers:
         - `"Ở Tokyo · lương ngày 25 khoảng 28 man · nhà 7 man · dùng MUFG và PayPay · gửi mẹ 5 triệu"`
         - `"Ở Việt Nam · lương mùng 5 khoảng 18 triệu · tiền trọ 4 triệu · dùng VCB và MoMo"`
         - `"Sống ở Nhật · dùng MUFG, PayPay, PASMO · tiêu ăn uống tầm 4 man/tháng"`
    3. **Calm Privacy Line:** *"Ảnh & sao kê gốc bị xóa ngay sau khi đọc · Tên riêng & số tài khoản tự động được che"*.
    4. **Loading state while analyzing:** Calm monochrome progress indicator (*"AnFlow đang đọc lịch sử & tìm các khoản cố định của bạn..."*).
    5. Subtle footer link: `"Bỏ qua, vào thẳng sổ trống"` (completes onboarding cleanly with empty state).
  - **Step 2 — "AnFlow hiểu về bạn" (`BƯỚC 02 / 02` — 1-Screen Editable Auto-Setup Card):**
    - Displays all **5 pre-filled, 1-tap editable blocks**:
      1. **Tiền tệ & Chu kỳ lương:** `JPY`/`VND` pill + **Ngày nhận lương** picker (`1–28`) + **Thu nhập / chu kỳ** input.
      2. **Nguồn tiền / Ví phát hiện được:** Editable chips/rows (`MUFG`, `PayPay`, `VCB`...) with optional balance input (clearly labeled `"Tùy chọn"`).
      3. **Khoản cố định hàng tháng:** Detected list (rent, phone, subscriptions, family support) with 1-tap ON/OFF switches, editable amounts, and `+ Thêm khoản cố định`.
      4. **Thói quen nổi bật:** 1–2 calm monochrome insight pills derived from their data.
      5. **Mục tiêu tiết kiệm & Hôm nay có thể tiêu:** 3 tactile preset pills (**`Thoải mái`** / **`Cân bằng`** / **`Tiết kiệm mạnh`**) + custom override + live **`HÔM NAY CÓ THỂ TIÊU`** card updating instantly!
    - **Historical Import Toggle (shown when `draft_transactions.length > 0`, default ON):** `"Lưu kèm XX giao dịch lịch sử vào sổ chi tiêu (tự khử trùng)"`.
    - **Lightweight Save Account Box (for guest users):** Compact optional email input right above **`Xác nhận & Bắt đầu`** (*"Nhập email để lưu sổ chi tiêu lâu dài (hoặc để trống để dùng thử trước)"*). If the entered email already belongs to an existing account (`409`), surface a calm inline 1-tap button **`Email này đã có tài khoản · Đăng nhập ngay`** (with an optional checkbox to also import any newly parsed Step 1 transactions into that existing account).
- **Hero `Safe-to-Spend` Card (`FlowScreen.tsx`):**
  - Clearly reflects `paycheck_cycle` breakdown (`Thu nhập` − `Cố định` − `Tiết kiệm` − `Đã chi`) OR `liquid_balance` breakdown (`Đang có` − `Hóa đơn tới` − `Tiết kiệm`), plus a calm amber notice (never scary red) if `cash_buffer_warning === true`.
- **Unified Dismissible Post-Onboarding Checklist (`OnboardingChecklistCard.tsx` on `FlowScreen.tsx`):**
  - Replaces separate stacked `PwaInstallBanner` + `AutoForwardNudgeCard` with **1 clean, compact, 1-tap dismissible card** (`"Hoàn tất để dùng nhàn 100%"` / `"Finish for effortless tracking"`):
    1. **Cài AnFlow ra màn hình chính (PWA)** — triggers native `beforeinstallprompt` on Android Chrome or shows concise Safari `Share → Add to Home Screen` tip (auto-checked in standalone mode).
    2. **Ghi thêm 1 khoản chi hôm nay** — opens `QuickCaptureSheet` (auto-checked after first post-onboarding manual/voice/screenshot capture).
    3. **Tự động nhận hóa đơn qua Email** — smart copy based on detected banks: if Japanese email-capable bank detected (`MUFG`/`PayPay Card`/`Rakuten`/`SMBC`/`Amazon JP`/`Wise`), highlights *"Bật tự động nhận email MUFG/thẻ Nhật trên máy tính"*; if VN-only user, frames honestly as *"Tự động gom hóa đơn Grab / Shopee / Wise qua Email (tùy chọn)"*. Deep-links directly to `AutoForwardSetup` (auto-checked once `verified`).

---

### Definition of Done (Must Verify Before Finishing)
1. **Backend Tests & Quality Gates:**
   - Add thorough unit & integration tests in `backend/tests/test_onboarding_profiler.py` covering:
     - `POST /api/v1/auth/guest` + RLS isolation + `claim_email` upgrade (including `409` duplicate email handling).
     - `POST /api/v1/onboarding/analyze` across (a) Shift-JIS Japanese bank CSV, (b) VN/JP natural-language bio (`"Lương ngày 25 khoảng 28 man, nhà 7 man, gửi mẹ 5 triệu, dùng MUFG và PayPay"`), and (c) multi-screenshot payload — verifying payday detection, fixed bills, 3 `Decimal` savings presets, and zero PII leakage.
     - `Paycheck-Cycle Safe-to-Spend` exact `Decimal` math (verifying no double-counting of already-paid rent, payday cycle bounds on day 25, and `cash_buffer_warning` trigger).
     - `POST /api/v1/auth/onboarding` with `import_transactions=True` vs `False`.
   - Run `cd backend && uv run ruff check . && uv run mypy app tests && uv run pytest` — **100% green**.
   - Run `PYTHONPATH=.:backend backend/.venv/bin/python -m evals.run_evals --mode offline` — **12/12 regression gates PASS**.
2. **Frontend & Worker Quality Gates:**
   - `cd frontend && npm run lint && npm run typecheck && npm run build` — **0 errors/warnings**.
   - `cd workers/cloudflare-email && npm run typecheck && npm test` — **100% green**.
3. **Rebuild Docker & Real Browser Visual E2E Verification (`390×844` Mobile & `1280×800` Desktop):**
   - Run `docker compose up -d --build backend frontend`.
   - Verify end-to-end in the live browser at `http://localhost:3000`:
     - Click **`Bắt đầu ngay`** → lands IMMEDIATELY on Step 1 Onboarding with ZERO login wall.
     - Test 1-tap JP/VN starter chip → click **`Phân tích bằng AI`** → verify Step 2 (**"AnFlow hiểu về bạn"**) pre-fills `JPY`, payday `25`, `MUFG + PayPay`, fixed bills, spending insight, and 3 live savings presets (`Thoải mái / Cân bằng / Tiết kiệm mạnh`).
     - Test uploading a Shift-JIS CSV statement → verify Step 2 shows detected transactions count + toggle `"Lưu kèm XX giao dịch lịch sử"`.
     - Confirm & enter `Dòng tiền` → verify Paycheck-Cycle `HÔM NAY CÓ THỂ TIÊU` displays accurately, unified 3-step checklist card appears cleanly and dismisses in 1 tap, and zero horizontal overflow / zero overlap occurs on `390×844` in both Light and OLED Dark modes.
     - Verify Recruiter **`Dùng thử bản Demo`** still boots directly into the 90-day seeded dashboard without onboarding.
```
