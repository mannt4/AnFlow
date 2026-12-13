# AnFlow — Mobile-First Design System (`DESIGN.md`)

> **Brand Contract & Visual Guardrails** for **AnFlow** (`frontend/` — Next.js App Router + Tailwind CSS + `shadcn/ui` + `vaul`).
> Every screen, component, and micro-interaction in Milestones 3 & 3.5 MUST conform strictly to this specification.

---

## 1. Aesthetic Direction: "Nothing OS × Calm Tokyo Fintech"

**Core Feeling:** Swiss-industrial minimalist precision with a restrained futuristic hardware touch (inspired by **Nothing OS / Nothing Phone**, Teenage Engineering telemetry, and Linear clarity), adapted to **An / 安心 (Anshin)** — calm, guilt-free financial awareness.

### Visual Principles (Non-Negotiable)
1. **Monochrome Hairline Architecture:** Flat matte surfaces separated by razor-sharp `1px` borders — NO muddy drop shadows, NO glossy glassmorphism blobs, NO purple-blue "AI slop" gradients.
2. **Tactile Futuristic Accents:** Subtle CSS **dot-matrix / micro-grid motifs** (used sparingly on the Safe-to-Spend hero surface, active SSE pipeline trace, and Recruiter Telemetry Drawer) + monospaced uppercase metadata labels (`SAFE TO SPEND · TOKYO / SAIGON`).
3. **Zero Guilt-Inducing Color Usage:**
   * **Nothing Signal Red (`#D71921`)** is strictly reserved for **hardware-style live telemetry dots** (active voice recording pulse, live AI node pulse, template drift simulation badge) — **NEVER** to turn a user's budget dashboard into an alarming red wall of shame.
   * **Calm Emerald (`#059669` light / `#10B981` dark)** represents positive *Safe-to-Spend* headroom and verified deterministic grounding (`RLS SAFE SQL · VERIFIED`).
4. **Thumb-Zone First (Mobile 390×844):** Primary capture controls (Batch Screenshot, Receipt, Hold-to-Talk 3s Voice, Quick Text) live in the bottom thumb zone via a physical **`vaul` Bottom Sheet** — never desktop-style centered modals on mobile.
5. **Declarative Generative UI (A2UI Philosophy, Zero Untrusted HTML):** The AI Analyst NEVER outputs raw HTML/CSS or long walls of prose. It maps Milestone 2's structured `AgentChatResponse` directly into **6 strongly typed React UI Blocks**.

---

## 2. Design Tokens (Light Default + OLED Dark Mode)

Implement these exact CSS variables in `frontend/src/app/globals.css` (supporting `class="dark"` toggle, defaulting cleanly to Light Matte or system preference):

```css
:root {
  /* Surfaces — Warm Matte Paper (Nothing Light) */
  --bg-canvas: #F5F5F2;
  --bg-surface: #FFFFFF;
  --bg-subtle: #ECECE8;
  --bg-elevated: #FAFAF8;

  /* Ink & Borders — Crisp Swiss Contrast */
  --fg-primary: #0D0D0D;
  --fg-secondary: #575752;
  --fg-muted: #8A8A84;
  --border-hairline: #E2E2DC;
  --border-strong: #C8C8C0;

  /* Semantic Accents — Hyper-Restrained */
  --accent-signal: #D71921;        /* Nothing Red: live pulse / recording dot / drift alert ONLY */
  --accent-safe: #059669;          /* Safe-to-Spend headroom / verified badge */
  --accent-safe-soft: #ECFDF5;
  --accent-warn: #B45309;          /* Gentle amber for HITL needs-review / upcoming renewal */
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

  /* Ink & Borders */
  --fg-primary: #F5F5F2;
  --fg-secondary: #A3A39E;
  --fg-muted: #6B6B66;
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

### Signature Nothing Dot-Matrix Utility (Subtle, Low-Opacity)
```css
.bg-dot-matrix {
  background-image: radial-gradient(circle, currentColor 0.75px, transparent 0.75px);
  background-size: 12px 12px;
}
```
*Rule:* Apply `.bg-dot-matrix` at `opacity-[0.06]` (light) or `opacity-[0.09]` (dark) ONLY as a subtle backdrop inside the **Safe-to-Spend Hero Card**, **3-Step Quick Onboarding Header Band**, **Live Voice / Quick Capture Sheets**, and **Recruiter AI Telemetry Drawer**. Never cover dense text tables or form inputs with dots.

---

## 3. Multilingual Typography & Financial Number Rules (`VN` + `JP` + `EN`)

Load via `next/font/google`:
* **UI Sans (Latin + Vietnamese Diacritics + Japanese Kanji/Kana):** `Plus Jakarta Sans` (weights 400, 500, 600, 700) paired with `Noto Sans JP` (400, 500, 700) fallback so both `"Phở Bò · ₫55,000"` and `"三菱UFJ · 渋谷駅 · ¥1,100"` render with zero glyph weight mismatch.
* **Telemetry & Money Mono:** `JetBrains Mono` (400, 500, 600) — **MANDATORY `font-mono tabular-nums`** on:
  * Every monetary figure (`¥42,800`, `₫1,250,000`, `$12.40`)
  * Exchange rates (`1 JPY = 168.4 VND`)
  * Timestamps, percentages, latency (`18ms`), and LLM cost (`$0.0000`)
* **Micro Labels (Nothing Hardware Vibe):** `text-[11px] font-mono uppercase tracking-[0.14em] text-[var(--fg-muted)]` (e.g., `SAFE TO SPEND / DAY`, `TIER 1 · TEMPLATE HIT`, `RLS SAFE SQL`).
* **Hierarchy Scale:**
  * Safe-to-Spend Hero Figure: `text-4xl sm:text-5xl font-mono font-semibold tracking-tight tabular-nums`
  * Section Headers: `text-sm font-mono uppercase tracking-[0.12em]`
  * Transaction Merchant: `text-[15px] font-medium leading-snug`
  * Secondary Converted Amount: `text-xs font-mono tabular-nums text-[var(--fg-muted)]`

---

## 4. Layout, Navigation & Mobile PWA Ergonomics

* **Mobile Viewport (`390×844` baseline):**
  * Centered app shell max-width `max-w-md mx-auto` on mobile, smoothly expanding to a clean split/centered `max-w-2xl` (or `max-w-5xl` with sticky side telemetry in Sandbox Mode) on desktop (`1280×800`).
  * **Fixed Bottom Navigation (3 Tabs + Center/Floating Thumb-Zone Capture Trigger):**
    1. `Flow` (Screen 1 — Safe-to-Spend & Feed)
    2. `Capture` (Screen 2 — Quick Capture + HITL badge count)
    3. `Analyst` (Screen 3 — AI Analyst & Auto-Forward Setup)
  * Respect iOS notch/home-indicator safe areas: `pb-[calc(env(safe-area-inset-bottom)+4.5rem)]` on scrollable content, `pb-[env(safe-area-inset-bottom)]` on bottom nav.
  * **Minimum touch target:** Every interactive button, category chip, and row action MUST be `>= 44×44px` (`min-h-[44px]`).
* **Bottom Sheets (`vaul`):**
  * Use `vaul` (`Drawer.Root`) for:
    * **Quick Capture Sheet** (Batch Screenshot upload, Receipt camera/file, Hold-to-Talk 3s Voice recorder with live Nothing red pulse + waveform dots, Quick-Text input, CSV/PDF import)
    * **Guilt-Free Reconciliation Sheet** (select account -> type actual cash/bank balance -> preview calm adjustment diff -> confirm)
    * **Report Parse Error (Redacted Preview) Sheet** (shows exact PII-scrubbed snippet before opt-in submit)
    * **Recruiter AI Engineering Showcase Drawer** (Sandbox Mode telemetry & simulation controls)

---

## 5. Screen-by-Screen Specification (Strictly 3 Core Screens)

### Screen 1: Safe-to-Spend & Multi-Currency Feed (`Flow`)
1. **Top Minimal Header:** `ANFLOW` wordmark (mono tracking) + subtle `JPY / VND` base-currency toggle pill + Dark/Light toggle + `SANDBOX` pill (if in Recruiter Demo mode).
2. **Hero Safe-to-Spend Card (`.bg-dot-matrix` accent):**
   * Micro-label: `SAFE TO SPEND · TODAY` + pulsing emerald status dot.
   * Large mono figure (`¥4,250` or `₫715,000`) + compact breakdown bar showing `Liquid - Upcoming Bills - Savings Goal` (zero scary red; if tight, display calm neutral slate/amber `"TIGHT · ADJUST PLAN"`).
   * Single clean action pill inside card: **`Reconcile Balance`** (opens `vaul` Guilt-Free Reconciliation sheet).
3. **Multi-Currency Transaction Feed (Grouped by Date):**
   * Clean flat rows with hairline dividers (`border-b border-[var(--border-hairline)]`), NO nested card-in-card clutter:
     * Left: Monochrome category icon pill + Merchant Name (`7-Eleven Shibuya` / `Phở Thìn`) + subtle source tag (`EMAIL`, `SCREENSHOT`, `VOICE`) & merged-duplicate indicator (`2 MERGED`) or transfer link badge (`JPY → VND TRANSFER`).
     * Right: Exact original amount (`¥680`) in primary `tabular-nums` + converted base currency (`≈ ₫114,500`) underneath in muted mono.
   * Tapping a row opens a crisp `vaul` detail sheet with category edit & opt-in **"Report Parse Error (Redacted Preview)"**.

### Screen 2: Quick Capture & 1-Tap HITL Inbox (`Capture`)
1. **Thumb-Zone Quick Capture Grid (5 Zero-Friction Lanes):**
   * Primary large tactile card: **Batch History Screenshot** (`PayPay · PASMO · VCB · MoMo — 8–15 rows / 1 image`).
   * Primary large tactile card: **Hold-to-Talk 3s Voice** (`VN · JP · EN mixed` — pressing animates a Nothing Signal Red pulse dot + live timer `00:03`).
   * Compact secondary strip: **Receipt Photo**, **CSV/PDF Statement**, and inline **Quick-Text Bar** (`"ramen 1100y, gửi mẹ 5tr"` + instant send button).
2. **Actionable Receipt / Transaction Cards (HITL Review Queue):**
   * Displays newly captured or low-confidence (`< 0.80`) items as clean **Actionable Cards** with:
     * Original & converted amount (`tabular-nums`), merchant, confidence meter (`74% CONF`), and extraction tier badge (`TIER 1 · $0` or `MULTIMODAL`).
     * **1-Tap Category Pills** (top 3 predicted categories + "Transfer" toggle) + crisp **`Confirm`** button.
     * Confirming immediately calls `POST /api/v1/hitl/...`, animates the card out cleanly, and shows a minimal monospace toast: `MEMORY UPDATED · PGVECTOR LEARNED`.

### Screen 3: AI Financial Analyst & Auto-Forward Setup (`Analyst`)
1. **Live SSE Node Pipeline Indicator (Nothing Telemetry Style):**
   * Consumes `POST /api/v1/agent/chat/stream` (SSE) and displays real-time graph steps in a single horizontal mono strip:
     `● ROUTER  →  ● TYPED_TOOL / SAFE_SQL  →  ● SYNTHESIZER`
2. **Declarative Generative UI Blocks (Mapped 1-to-1 to `AgentChatResponse`):**
   * NEVER render raw LLM HTML. Map `AgentChatResponse` fields deterministically into **6 sleek typed components**:
     1. `<SafeToSpendBlock />` (`intent === "safe_to_spend"`): Compact Safe-to-Spend readout + remaining days breakdown.
     2. `<InlineMiniBarChart />` (`tool_name === "get_spending_breakdown"` or category summary in `data`/`table_rows`): Crisp monochrome/emerald horizontal proportional progress bars with right-aligned `tabular-nums` amounts + `%` shares right inside the chat bubble.
     3. `<SubscriptionRadarCard />` (`tool_name === "detect_recurring_subscriptions"`): Recurring merchants, cadence, next due date, and estimated annual cost.
     4. `<AnomalySignalCard />` (`tool_name === "detect_spending_anomalies"`): Highlighted spike delta with calm amber indicator and exact baseline comparison.
     5. `<GroundedTableCard />` (`table_columns.length > 0 && table_rows.length > 0`): Compact horizontally scrollable monospace table with exact numbers + `citations` chips.
     6. `<ExecutionTracePill />` (every response): Subtle collapsible mono badge (`TYPED TOOL · 0% LLM MATH` or `SANDBOXED SQL · RLS VERIFIED`) expanding to show `sql_query`, `sql_validation_log`, `execution_path`, and `trace_id`.
   * Suggested starter prompt chips above input bar (thumb-friendly):
     * `"Hôm nay mình tiêu an toàn được bao nhiêu?"`
     * `"So sánh chi ăn uống JPY vs VND tháng này"`
     * `"Có subscription nào sắp tự trừ tiền không?"`
3. **Progressive Onboarding & Auto-Forward Settings Section (Collapsible / Sub-tab):**
   * Clearly framed as **"Upgrade to 100% Auto-Ingest (Desktop Setup)"** so mobile users are NEVER blocked on Day 1.
   * Provider tabs: **Gmail (Free Auto-Forward)** and **Proton Mail (Paid Plus/Unlimited — with clear tip to route MUFG alerts to Gmail for Proton Free users)**.
   * Region filter presets (`Japan: MUFG · PayPay Card · Rakuten · SMBC · Amazon JP · Wise`, `Vietnam: VCB · TCB · MB · Grab · Shopee`, `Both`) with 1-tap Copy button + user's unique alias (`u_xxx@ingest.anflow.app`).
   * Auto-surfaced **"Confirm Email Forwarding"** action banner whenever the backend captures a Gmail/Proton verification email.

### First-Time Empty State & 3-Step Quick Onboarding (Milestone 3.5)
* **Visibility Gate:** Shown ONLY on Screen 1 (`Flow`) when a real (non-sandbox) user has `settings_json.onboarding_completed !== true` AND `0` transactions. Recruiter Sandbox users automatically receive `onboarding_completed = true` and boot straight into the 90-day seeded dashboard.
* **Card Shell (Nothing OS × Calm Tokyo Fintech):** Single monochrome hairline card (`rounded-[16px]`, `1px` `--border-hairline`) with subtle `.bg-dot-matrix` header band, monospace step indicator (`STEP 01 / 03` → `STEP 03 / 03`), thin 3-segment monochrome progress bar, `font-mono tabular-nums` figures, `>= 44px` touch targets, and zero gradients.
* **3-Step 30-Second Mobile Flow:**
  1. **Step 1 — Currency & Region (`1 tap`):** Two full-width tactile monochrome cards (`JPY ¥ (Japan)` · `Asia/Tokyo` and `VND ₫ (Vietnam)` · `Asia/Ho_Chi_Minh`) that advance immediately on tap, paired with a calm reassurance note that multi-currency `JPY + VND` works automatically either way.
  2. **Step 2 — Quick Starting Snapshot (Skippable):** Region-ordered starter wallet preset chips (`MUFG`, `PayPay`, `PASMO`, `VCB`, `MoMo`, `Cash`) for 1–3 opening balances (each supporting inline `JPY`/`VND` toggle) + optional monthly fixed bills (`recurring_obligations`) and `monthly_savings_target`, driving a live deterministic **`SAFE TO SPEND · TODAY`** preview (with calm amber `TIGHT · ADJUST PLAN` if tight, never alarming red). Includes explicit **`Skip`** action.
  3. **Step 3 — First "Aha!" Capture (10s Mobile Action):** Persists onboarding via `POST /api/v1/auth/onboarding` (`onboarding_completed = true`) and presents two thumb-friendly CTAs jumping straight into `vaul` bottom sheets — **"Drop 1 PayPay / VCB History Screenshot"** (`QuickCaptureSheet`) and **"Hold to Talk (3s Voice)"** (`VoiceCaptureSheet`, featuring Nothing Signal Red `00:03` live dot) — plus a subtle **`Skip for now`** link leading straight to Screen 1's live `Safe-to-Spend` card.
* **Post-Onboarding Progressive Elements (Zero Day-1 Blocking):**
  * **PWA Install Hint Banner (Dismissible):** Lightweight monochrome hairline banner shown after onboarding completes (suppressed when already in standalone PWA mode or dismissed in `localStorage`) explaining **"Add to Home Screen"** on iOS Safari and Android Chrome (with native `beforeinstallprompt` install button when supported).
  * **Progressive Auto-Forward Nudge (Dismissible):** Shown on `Flow` ONLY after the user has logged `>= 1` transaction and has not yet verified email forwarding — subtle monochrome card inviting them to upgrade to 100% Auto-Ingest on desktop and deep-linking straight to Screen 3's expanded `AutoForwardSetup` wizard.
  * **Empty Feed & Zero-Account Fallbacks:** If a user skips Step 2 or Step 3, Screen 1 shows a calm `"READY FOR YOUR FIRST CAPTURE"` card with 1-tap `Drop Screenshot` / `3s Voice` pills, and `ReconcileSheet` offers a 1-step inline starter wallet form when `0` liquid accounts exist.

### Recruiter Sandbox Mode & AI Engineering Showcase Drawer
* Entry landing screen offers two ultra-clean paths: **Sign In** and prominent **`LAUNCH LIVE DEMO (NO SIGN-IN)`** (calls `POST /api/v1/sandbox/start`).
* Inside Sandbox Mode, a subtle floating mono pill **`AI TELEMETRY`** opens a `vaul` drawer styled like a Nothing developer diagnostic overlay containing:
  1. **`Simulate Bank Template Drift`** button -> live step-by-step readout of *PII Scrubber → Template Miss → LLM Synthesis → Shadow Valid → `$0` Active Hit (<20ms) → HTML Drift → Self-Healing Recovery*.
  2. **`Simulate Prompt Injection`** button -> live readout showing malicious email neutralized + 0 ledger corruption.
  3. **Live Cost & Tier Telemetry** (`Template Hit Rate`, `P95 Latency`, `Estimated Cost / Tx`).

---

## 6. Anti-AI-Slop Quality Audit Checklist (Mandatory Before Milestone 3 Sign-Off)

Every build MUST be visually inspected on **Mobile (`390×844`)** and **Desktop (`1280×800`)** against these checks:
- [ ] **Zero purple/indigo gradients**, zero glowing neon borders, zero unnecessary nested cards.
- [ ] **Every single money amount** uses `font-mono tabular-nums` and never wraps awkwardly mid-number (`whitespace-nowrap`).
- [ ] **Vietnamese diacritics & Japanese Kanji/Kana** render crisply with consistent line-height and zero clipping.
- [ ] **No horizontal overflow** on `390px` mobile width across all 3 screens, tables, and drawers.
- [ ] **Bottom Sheets (`vaul`)** open smoothly on mobile with clear drag handles and safe-area bottom padding.
- [ ] **No scary red budgeting walls**; Nothing Signal Red appears ONLY on tiny live telemetry/recording/drift indicators.
- [ ] **Both Light (Matte Paper) and Dark (OLED Carbon) modes** meet WCAG AA text contrast (`>= 4.5:1`).
- [ ] **First-Time Onboarding & Sandbox Isolation:** Fresh real users (`0` transactions, `onboarding_completed !== true`) see the 3-step onboarding card (and can complete or skip Step 2 cleanly into an accurate `Safe-to-Spend` card); Recruiter Sandbox Mode bypasses onboarding straight into the 90-day seeded dashboard.
