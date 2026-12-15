# AnFlow — Mobile-First Design System (`DESIGN.md`)

> **Brand Contract & Visual Guardrails** for **AnFlow** (`frontend/` — Next.js 15.5 App Router + React 19 + TypeScript + Tailwind CSS + `vaul`).
> Aligned with the current **2-Tab AI-First PWA** (`AI Copilot` default + `Flow`), **Full-Screen Conversational Onboarding**, unified **`SettingsDrawer`**, **Vietnamese-default (`VI` / `EN`) consumer-first copy**, and strict **`isSandbox` AI Telemetry separation**.

---

## 1. Aesthetic Direction: "Nothing OS × Calm Tokyo Fintech"

**Core Feeling:** Swiss-industrial minimalist precision with a restrained futuristic hardware touch (inspired by **Nothing OS / Nothing Phone**, Teenage Engineering telemetry, and Linear clarity), adapted to **An / 安心 (Anshin)** — calm, guilt-free financial awareness.

### Visual & UX Principles (Non-Negotiable)
1. **Monochrome Hairline Architecture:** Flat matte surfaces separated by razor-sharp `1px` borders — NO muddy drop shadows, NO glossy glassmorphism blobs, NO purple-blue "AI slop" gradients.
2. **Tactile Futuristic Accents:** Subtle CSS **dot-matrix / micro-grid motifs** (used sparingly on the Landing hero, Onboarding summary Safe-to-Spend hero, Flow Safe-to-Spend hero, and Sandbox Telemetry Drawer) + monospaced uppercase metadata labels.
3. **Zero Guilt-Inducing Color Usage:**
   * **Nothing Signal Red (`#D71921` light / `#FF2E36` dark)** is strictly reserved for **hardware-style live telemetry dots** (active voice recording pulse, Sandbox `AI TELEMETRY` pill / live AI node pulse, template drift simulation badge) — **NEVER** to turn a user's budget dashboard into an alarming red wall of shame.
   * **Calm Emerald (`#059669` light / `#10B981` dark)** represents positive *Safe-to-Spend* headroom, verified balance reconciliation, and active status.
   * **Gentle Amber (`#B45309` light / `#F59E0B` dark)** represents calm alerts (`Tight` headroom, HITL needs-confirmation, Amber statement reconciliation discrepancy, upcoming renewal).
4. **Consumer-First Bilingual UX (`VI` Default + `EN` Toggle) & Strict 2-Layer Telemetry Separation:**
   * Default UI language is warm, natural **Vietnamese (`"vi"`)** with instant **`VI / EN`** switching (`useI18n()`, persisted in `localStorage` `anflow_lang_v1`).
   * **Zero AI/Engineering jargon in regular & guest user modes:** Everyday users never see `PGVECTOR`, `RLS`, `SQLGLOT`, `LANGGRAPH`, `HITL`, `TIER 1`, `DETERMINISTIC DECIMAL`, `TRACE ID`, or raw SQL traces.
   * **Recruiter / AI Engineering Telemetry is strictly gated on `isSandbox` (`mode === "sandbox"`):** All 6 engineering telemetry surfaces live cleanly inside the 1-click Recruiter Demo without cluttering daily consumer workflows.
5. **Thumb-Zone First (Mobile `390×844`):** Primary conversational capture (text, inline voice mic, `+` receipt/statement uploader) lives in the sticky bottom thumb zone; settings, balance reconciliation, transaction detail, and Sandbox diagnostics open in physical **`vaul` Bottom Sheets** — never desktop-style centered modals on mobile.
6. **Declarative Generative UI (Zero Untrusted HTML) & 100% Propose-then-Confirm:** The AI Copilot never renders raw LLM HTML. Structured `AgentChatResponse` payloads map deterministically into **9 strongly typed React UI Blocks / Cards** (plus an inline Period Comparison card), and every ledger mutation flows through an explicit Propose-then-Confirm card.

---

## 2. Design Tokens (Light Default + OLED Dark Mode)

Implemented in `frontend/src/app/globals.css` (supporting `class="dark"` toggle via Tailwind `darkMode: ["class"]`, persisted in `anflow_theme_v3`):

```css
:root {
  /* Surfaces — Warm Matte Paper (Nothing Light) */
  --bg-canvas: #F5F5F2;
  --bg-surface: #FFFFFF;
  --bg-subtle: #ECECE8;
  --bg-elevated: #FAFAF8;

  /* Ink & Borders — Crisp Swiss Contrast (WCAG AA tuned) */
  --fg-primary: #0D0D0D;
  --fg-secondary: #575752;
  --fg-muted: #70706A;
  --border-hairline: #E2E2DC;
  --border-strong: #C8C8C0;

  /* Semantic Accents — Hyper-Restrained */
  --accent-signal: #D71921;        /* Nothing Red: live pulse / recording dot / drift alert ONLY */
  --accent-safe: #059669;          /* Safe-to-Spend headroom / verified badge */
  --accent-safe-soft: #ECFDF5;
  --accent-warn: #B45309;          /* Gentle amber for HITL / reconciliation warning / renewal */
  --accent-warn-soft: #FFFBEB;

  /* Radii & Spacing */
  --radius-card: 16px;
  --radius-pill: 9999px;
  --radius-sheet: 24px;
}

.dark {
  /* Surfaces — Pure Nothing OLED Carbon */
  --bg-canvas: #080808;
  --bg-surface: #121212;
  --bg-subtle: #1B1B1B;
  --bg-elevated: #171717;

  /* Ink & Borders (WCAG AA tuned) */
  --fg-primary: #F5F5F2;
  --fg-secondary: #A3A39E;
  --fg-muted: #8A8A84;
  --border-hairline: #242422;
  --border-strong: #383834;

  /* Semantic Accents */
  --accent-signal: #FF2E36;
  --accent-safe: #10B981;
  --accent-safe-soft: rgba(16, 185, 129, 0.12);
  --accent-warn: #F59E0B;
  --accent-warn-soft: rgba(245, 158, 11, 0.12);
}
```

### Signature Nothing Dot-Matrix & Financial Utilities
```css
.bg-dot-matrix {
  background-image: radial-gradient(circle, currentColor 0.75px, transparent 0.75px);
  background-size: 12px 12px;
}
```
*Rule:* Apply `.bg-dot-matrix` at low opacity (`0.06` light / `0.09` dark) ONLY as a subtle backdrop inside the **Landing Hero**, **Onboarding Summary Safe-to-Spend Hero**, **Flow Safe-to-Spend Hero**, and **Sandbox AI Telemetry Drawer**. Never cover dense tables or form inputs with dots.

---

## 3. Multilingual Typography & Financial Number Rules (`VI` + `JP` + `EN`)

Loaded via `next/font/google` in `frontend/src/app/layout.tsx`:
* **UI Sans (Latin + Vietnamese Diacritics + Japanese Kanji/Kana):** `Plus Jakarta Sans` (`latin`, `vietnamese`; weights 400, 500, 600, 700; `--font-plus-jakarta`) paired with `Noto Sans JP` (`latin`; 400, 500, 700; `--font-noto-jp`) so `"Phở Bò · ₫55,000"` and `"三菱UFJ · 渋谷駅 · ¥1,100"` render cleanly without glyph weight mismatch.
* **Telemetry & Money Mono:** `JetBrains Mono` (`latin`, `vietnamese`; 400, 500, 600; `--font-jetbrains-mono`) — **MANDATORY `font-mono tabular-nums` (`.money-num`)** on every monetary figure, exchange rate, timestamp, percentage, latency, and USD cost.
* **Micro Labels (`.micro-label`):** `text-[11px] font-mono uppercase tracking-[0.14em] text-[var(--fg-muted)]`.
* **Hierarchy Scale:**
  * Safe-to-Spend Hero Figure: `text-4xl sm:text-5xl font-mono font-semibold tracking-tight tabular-nums`
  * Section Headers: `text-sm font-mono uppercase tracking-[0.12em]`
  * Transaction Merchant: `text-[15px] font-medium leading-snug`
  * Secondary Converted Amount: `text-xs font-mono tabular-nums text-[var(--fg-muted)]`

---

## 4. Layout, Navigation & Mobile PWA Ergonomics (`AppShell.tsx`)

* **Single App Route (`/`):** `<I18nProvider><AppShell /></I18nProvider>` in `frontend/src/app/page.tsx`.
* **Session Persistence:**
  * Regular & guest users (`mode === "user"`) persist in **`localStorage`** (`anflow_token_v3`, `anflow_mode_v3`) so installed PWA sessions reopen directly into the active app without repeating onboarding.
  * Recruiter Sandbox sessions (`mode === "sandbox"`) persist strictly in tab-scoped **`sessionStorage`**, never overwriting a real user's `localStorage` session.
* **Ultra-Minimal Sticky Top Header (`h-14`):**
  * Left: `ANFLOW` monospace wordmark + subtle emerald-dot `DEMO` badge (**Sandbox-only**).
  * Right: **`AI TELEMETRY`** pill with pulsing Nothing Red dot (**Sandbox-only**, zero overlap over screen content) + single **`Settings`** gear icon opening `SettingsDrawer`.
  * *Note:* `VI/EN`, `JPY/VND`, and Light/Dark controls are consolidated inside `SettingsDrawer` (while Landing keeps `VI/EN` and Light/Dark in its top bar for unauthenticated visitors).
* **Fixed Bottom Navigation (`h-16`, `grid-cols-2` — Strictly 2 AI-First Tabs):**
  1. **`Trợ lí AI` / `AI Copilot`** (`tab = "analyst"`, **default tab on login/onboarding completion**): `Sparkles` icon + amber `pendingHitl.length` badge when items await confirmation.
  2. **`Dòng tiền` / `Flow`** (`tab = "flow"`): `Activity` icon.
* **Safe Areas & Touch Targets:** Respect iOS notch/home-indicator safe areas (`env(safe-area-inset-bottom)`); every interactive button, chip, and row action maintains `>= 44×44px` (`min-h-[44px]`).
* **Unified `vaul` Bottom Sheets (`frontend/src/components/sheets/`):**
  1. **`SettingsDrawer.tsx`** — 4-section drawer: (1) Budget & Fixed Bills (`monthly_income`, `cycle_start_day`, `monthly_savings_target`, recurring obligations CRUD), (2) Wallets & Balance (live `1 JPY = X VND` FX rate, accounts with `usage_mode` badges, `ReconcileSheet` trigger), (3) Email Auto-Forwarding (`AutoForwardSetup`), (4) Display & Account (`VI`/`EN`, `JPY`/`VND` with live income/savings conversion, Light/Dark, Guest `claim-email`, Sign out / Exit Demo).
  2. **`ReconcileSheet.tsx`** — Starter wallet creator if `0` liquid accounts; otherwise compact 1-row horizontally scrollable account chip strip, actual balance input, calm drift preview, optional note, and confirm button above the fold on `390×844`.
  3. **`TransactionDetailSheet.tsx`** — Original + converted amounts, 1-tap `Confirm` when `status === "needs_review"`, editable merchant name, 1-tap category chips, and visible `>= 44px` close button. *(Extraction tier/confidence badge and `"Report a misread"` trigger shown strictly when `isSandbox`.)*
  4. **`AiTelemetryDrawer.tsx`** *(Sandbox-only)* — Live tier hit rate, P95 latency, cost telemetry, **`Simulate Template Drift`**, and **`Simulate Prompt Injection`**.
  5. **`ParseErrorReportSheet.tsx`** *(Sandbox-only)* — Live `preview-redaction` PII scrub preview + mandatory opt-in confirmation checkbox.

---

## 5. Screen-by-Screen Specification

### Entry: Landing Screen (`LandingEntry.tsx`)
* **Top Bar:** `ANFLOW` wordmark (emerald dot) on left; `VI / EN` toggle + Light/Dark toggle on right.
* **Hero Card (`.bg-dot-matrix` overlay):** Badges (`AN / 安心 · NHẬT – VIỆT`, `TIỀN YÊN (¥) & VND (₫)`) and plain human headline emphasizing effortless chat/voice/receipt/statement finance tracking.
* **3 Entry Paths:**
  1. **Primary CTA — `Bắt đầu ngay` / `Get Started`:** Calls `POST /api/v1/auth/guest` and enters full-screen Conversational Onboarding immediately — **zero login wall**.
  2. **Secondary CTA — `Đăng nhập` / `Sign in`:** Expands inline email sign-in (`POST /api/v1/auth/dev-token`), routing returning users straight into the 2-tab app.
  3. **Subtle 2nd-Layer CTA — `Xem Demo Kỹ sư AI` / `View AI Engineer Demo`:** Calls `POST /api/v1/sandbox/start` and boots directly into the 90-day seeded Recruiter Sandbox.
* **Trust Card:** 3 plain-language assurances (*No bank passwords required*, *Auto-combines Yen (¥) & VND (₫)*, *Every ledger change asks your confirmation first*).

### Full-Screen Conversational Onboarding (`frontend/src/components/onboarding/`)
Shown full-screen (hiding top header & bottom nav) whenever `!isSandbox && user.settings_json?.onboarding_completed !== true`.
* **`AdaptiveOnboardingAgent.tsx`:** Orchestrates `POST /api/v1/onboarding/agent/{start,turn,back,commit}`, auto-restarts on `410` expiry, and handles `409 email_already_exists` with 1-tap sign-in + staged data merge (`POST /api/v1/auth/import-staged-from-guest`).
* **`OnboardingQuestionView.tsx` (`phase === "interviewing"`):**
  * Sticky top bar: Back button (`can_go_back`), dynamic progress (`CÂU X / ~Y` / `STEP X / ~Y`), `VI/EN`, theme toggle, sign-out, hairline progress bar.
  * Live tappable **`understood_pills`** strip (`ANFLOW ĐÃ GHI NHẬN` / `ANFLOW NOTED`) allowing 1-tap quick edits of any prior slot.
  * Grounded `assistant_ack` (emerald callout when answering a user question), single focused question, large tactile quick-select chips (`min-h-[54px]`, instant-submit single-select or multi-select with `"Continue (N selected)"`).
  * Unified multimodal composer: optional 1–3 statement upload (`.csv/.tsv/.xlsx/.xls/.pdf`), free-text input, inline `MediaRecorder` voice mic (Nothing Red recording dot + timer), local PII reassurance, and optional `Skip`.
* **`OnboardingSummaryView.tsx` (`phase === "ready_to_confirm"`):**
  * Hero `DAILY SAFE-TO-SPEND` card (`.bg-dot-matrix`) with daily/weekly headroom and 3-column Income / Fixed / Savings strip.
  * Optional grounded AI Coach brief (`coach_summary_brief`).
  * Deterministic **Savings Goal Presets** (`Relaxed 10%`, `Balanced 20%`, `Ambitious 30%`, or custom input), inline editors for Income/Payday (`1–28`), Fixed Bills, auto-tagged Wallets (`usage_mode`: Daily / Trips-Occasional / Savings-Investing), staged transaction import checkbox + Day-1 rules preview.
  * Optional Guest Email Claim input (zero login wall) + primary CTA **`Bắt đầu dùng AnFlow` / `Start using AnFlow`**.

### Tab 1 (Default): AI Copilot (`AnalystScreen.tsx` + `frontend/src/components/analyst/`)
1. **Top Strip & Quick HITL:**
   * Clickable 1-line Safe-to-Spend pill (jumps to `Flow`) + New Chat reset button (`POST /api/v1/agent/threads/reset`).
   * Compact **1-Tap HITL Review Card** surfaced at top whenever `pendingHitl.length > 0` (top 3 category pills + `Transfer` toggle + `Confirm`, calling `POST /api/v1/hitl/{id}/confirm`).
2. **Live Streaming Status:**
   * **Everyday users:** Calm localized status line (`● Đang kiểm tra sổ chi tiêu...`) + `%` progress bar during SSE statement uploads.
   * **Recruiter Sandbox (`isSandbox` only):** Full hardware-style SSE node pipeline strip (`ROUTER → TYPED_TOOL / ACTION_CARD / SAFE_SQL → SYNTHESIZER`).
3. **9 Declarative Generative UI Blocks / Cards (+ Inline Period Comparison):**
   1. `<SafeToSpendBlock />` — Adapts to `paycheck_cycle` (4-col: Income, Fixed bills, Savings, Spent) vs `liquid_balance` (3-col: Available, Upcoming bills, Savings goal). `DETERMINISTIC DECIMAL` badge shown strictly in Sandbox.
   2. `<InlineMiniBarChart />` — Up to 7 monochrome/emerald horizontal proportional bars with right-aligned `tabular-nums` totals and `%` shares.
   3. `<SubscriptionRadarCard />` — Monthly/annual recurring totals, up to 6 subscriptions, cadence, next due date, `<= 3d` amber badge, and unconfirmed ghost indicator.
   4. `<AnomalySignalCard />` — Up to 4 spending spikes with calm amber ratio badge and baseline comparison.
   5. `<GroundedTableCard />` — Typed `TableColumnMeta` formatting (`money`, `percent`, `count`, `date`, `datetime`, `category`, `tx_type`, `text`), strips technical ID columns, sticky first column, 8-row expandable pagination; tucked behind `"Show detail table"` when paired with a specialized card.
   6. `<ExecutionTracePill />` *(Sandbox-only)* — Collapsible mono pill expanding `trace_id`, `execution_path`, `sql_query`, `citations`, and `sql_validation_log`.
   7. `<ActionProposalCard />` — Unified HITL Propose-then-Confirm card for 6 chat mutation types (`log_transaction`, `update_transaction`, `upsert_fixed_obligation`, `update_budget_profile`, `teach_merchant_rule`, `reconcile_account_balance`) with before→after Safe-to-Spend impact, 30-min expiry timer, and `Cancel` / `Confirm`.
   8. `<StatementImportProposalCard />` — Specialized HITL statement import card featuring file chips, `GREEN` balance-verified shield OR `AMBER` discrepancy alert requiring explicit checkbox acknowledgement, `visual_redacted_zdr` privacy disclosure, 2-col Real Expenses vs Auto-Filtered summary, detected income, already-in-ledger duplicate count, quick 1-tap `Role-Flip` (`Real expense <-> Transfer/Card pay`) & `Category` overrides, Safe-to-Spend delta, and a Sandbox-only collapsible **`ENGINEERING AUDIT`** drawer.
   9. `<EntityEvidenceStrip />` — Collapsible consumer evidence strip (*"Combined N statement names · M tx"*) with per-descriptor `Decimal` subtotals and 1-tap **`Exclude`** button (`exclude_entity` negative-alias HITL flow).
   * *Plus* inline **Deterministic Period Comparison Card** (`data.comparison_delta`) and safe `FormattedAssistantText` (Markdown headings, lists, bold/italic, inline code, tables).
4. **Unified Multimodal Composer (Sticky Thumb Zone):**
   * Text input (SSE `POST /api/v1/agent/chat/stream`), inline voice mic (`MediaRecorder` -> `POST /api/v1/agent/transcribe`), `+` menu / drag-and-drop / `Cmd+V` paste supporting **1 receipt/transfer photo** (`image/*`) OR **1–3 statements** (`.csv/.tsv/.xlsx/.xls/.pdf/.txt` via SSE `POST /api/v1/agent/attachments/propose/stream`), auto-detected pasted statement text, and transient in-RAM encrypted PDF password unlock form.
   * Persistent thread history restored on mount (`GET /api/v1/agent/threads/current`).

### Tab 2: Flow (`FlowScreen.tsx` + `frontend/src/components/flow/SpendingDonutCard.tsx`)
1. **Optional 1-Line Proactive Banner:** Shown strictly for `ghost_subscription` (`<= 3d`) or `weekly_digest`; tapping opens `AI Copilot` with a contextual follow-up; `X` dismisses via `POST /api/v1/alerts/{id}/dismiss`.
2. **Block 1 — Pure Hero Safe-to-Spend Card (`.bg-dot-matrix`):**
   * Supports both `paycheck_cycle` and `liquid_balance` progress headroom.
   * Displays `SAFE TO SPEND TODAY` (or calm amber `Tight`), `days_remaining`, large `tabular-nums` daily amount, cycle remaining headroom, and 1 clean emerald/amber progress bar. *(Wallets & Reconciliation live cleanly inside `SettingsDrawer` to keep Flow calm and uncluttered.)*
3. **Block 2 — `<SpendingDonutCard />`:**
   * Thin-stroke SVG donut with restrained 8-color Light/Dark palette (charcoal/bone, emerald, slate, cedar, mist, moss, stone, pewter — zero red).
   * `Kỳ này` / `This cycle` vs `Kỳ trước` / `Prev cycle` segmented toggle; interactive slice focus updating center readout (`REAL SPENT` + tx count, or category total + `%`); expandable hairline category accordion opening `TransactionDetailSheet`.
4. **Block 3 — Filtered Multi-Currency Activity Feed:**
   * Excludes `merged_duplicate`.
   * 4 filter chips: **`Chi tiêu` / `Expenses`** (default — true expenses only), **`Chuyển & Đầu tư` / `Transfers & Investing`**, **`JPY`**, **`VND`**.
   * Grouped by local date (`user.timezone`); flat hairline rows (`border-b border-[var(--border-hairline)]`) with original amount (`money-num`) + `≈` converted base amount. Empty state directs users cleanly to **`AI Copilot`**.

### Email Auto-Forwarding (`AutoForwardSetup.tsx`, Mounted in `SettingsDrawer` Section 3)
* Auto-surfaced emerald `"Confirm Email Forwarding"` banner when `gmail_forward_status === "pending_verification"`.
* Copyable personal alias (`u_xxx@ingest.anflow.app`), **Gmail (Free)** vs **Proton Mail (Paid Plus/Unlimited + amber Proton Free tip)** provider tabs, and 3 region filter presets (`japan`, `vietnam`, `both`).
* Includes the honest **Vietnam Bank Reality Callout**: clearly explains that `VCB / TPBank / Agribank / MB / MoMo` send balance alerts via in-app push rather than email, so the Vietnam email preset targets **`Grab · Shopee · Wise · Periodic statements`**, while daily VN spending is fastest via receipt photo or CSV/PDF upload in AI Copilot.

---

## 6. Anti-AI-Slop Quality Audit Checklist

Every UI change MUST be verified on **Mobile (`390×844`)** and **Desktop (`1280×800`)** against these checks:
- [ ] **Zero purple/indigo gradients**, zero glowing neon borders, zero nested card-in-card clutter.
- [ ] **Every single money amount** uses `font-mono tabular-nums` (`.money-num`) and never wraps mid-number (`whitespace-nowrap`).
- [ ] **Vietnamese diacritics & Japanese Kanji/Kana** render crisply (`Plus Jakarta Sans` + `Noto Sans JP`) with zero clipping.
- [ ] **No horizontal overflow** on `390px` mobile width across Landing, Conversational Onboarding, AI Copilot, Flow, tables, and `vaul` sheets.
- [ ] **Bottom Sheets (`vaul`)** have clear drag handles, visible `>= 44×44px` close targets, and safe-area bottom padding.
- [ ] **No scary red budgeting walls**; Nothing Signal Red appears ONLY on tiny live telemetry/recording/drift indicators.
- [ ] **Both Light (Matte Paper) and Dark (OLED Carbon) modes** meet WCAG AA text contrast (`>= 4.5:1`), including tuned `--fg-muted` (`#70706A` / `#8A8A84`).
- [ ] **Strict 2-Layer Telemetry Separation:** Everyday & guest users see zero AI engineering jargon; Recruiter Sandbox (`isSandbox`) cleanly exposes all 6 telemetry/audit surfaces without overlapping content.
- [ ] **Onboarding & Session Isolation:** Guest `"Get Started"` enters full-screen `AdaptiveOnboardingAgent` with zero login wall; returning real users persist in `localStorage` and land directly on `AI Copilot`; Recruiter Sandbox stays isolated in `sessionStorage` and bypasses onboarding straight into the 90-day demo.
