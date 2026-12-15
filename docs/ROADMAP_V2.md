# AnFlow — Post-V1 Zero-Friction Roadmap & Mobile Dogfooding Plan (`ROADMAP_V2.md`)

> Living post-V1 roadmap covering Japan ↔ Vietnam capture reality, mobile device dogfooding (**Pixel 8** + **iPad mini 7**), and planned V2 capture automation tracks. Updated to reflect V1 implementation changes ([ADR-001](adr/ADR-001-universal-ingestion-and-semantic-resolution.md), [ADR-002](adr/ADR-002-copilot-v2-architecture.md)).

---

## 1. Real-World Bank Alert Reality (Japan vs. Vietnam)

Market verification confirmed a major structural split between Japan and Vietnam that shapes AnFlow's capture UX. In V1 (`ADR-001`), multi-row `batch_screenshot` ingestion was intentionally removed (`HTTP 422`) in favor of **verifiable universal statements** (`CSV/TSV`, 3-tier `Excel .xlsx/.xls`, `Normal & Encrypted PDF`, pasted statements) paired with **`1 image = 1 receipt/transfer confirmation`** and **3s voice**.

| Market | Real-Time Email Alerts? | Primary V1 Implemented & V2 Planned Capture Channels |
| :--- | :--- | :--- |
| **Japan (`JPY`)** | **Yes** for `MUFG` (`text/plain`), `PayPay Card`, `Rakuten Card`, `SMBC`, `Amazon JP`, `Wise`.<br>**No** for `PayPay Wallet`, `Mobile PASMO/Suica` (and `MUFG Direct` transfer emails intentionally omit amounts). | 1. **Email Auto-Forwarding** (Gmail Free / Proton Paid → Cloudflare Worker)<br>2. **Universal Statement Import** (`Shift-JIS` / `UTF-8` CSV, Excel `.xlsx/.xls`, MUFG Eco通帳 PDF — including Chrome Print-to-PDF CID & encrypted PDFs)<br>3. **1-Image Receipt / Transfer Photo** & **3s Voice / Chat** inside `AI Copilot` |
| **Vietnam (`VND`)** | **No** for daily bank balance alerts (`Vietcombank`, `TPBank`, `Agribank`, `Techcombank`, `MB`, `ACB`, `VIB`, `VPBank` rely on free **App OTT Push Notifications**).<br>**Yes** for service receipts (`Grab`, `Shopee`, `Wise`, `Apple`/`Google`/`Netflix`) and monthly statements. | 1. **1-Image Transfer / Receipt Photo** & **3s Code-Switched Voice / Chat** (cash & QR)<br>2. **Universal Statement Import** (VN bank `.xlsx` / HTML-`.xls` / CSV / PDF statements)<br>3. **Email Auto-Forwarding** (`Grab`, `Shopee`, `Wise`, periodic statements)<br>4. *(V2 Android — Planned)* **Whitelisted Notification Listener** |

> **UX Follow-Up (Completed):** `frontend/src/components/analyst/AutoForwardSetup.tsx` (mounted inside `SettingsDrawer`) now includes the honest Vietnam preset (`Grab · Shopee · Wise · Periodic statements`) and the `vietnam-email-reality-note` callout informing Vietnamese users that daily `VCB / TPBank / Agribank / MB / MoMo` alerts arrive via app push rather than email, recommending receipt photo or CSV/PDF upload in `AI Copilot` for daily tracking.

---

## 2. Mobile Dogfooding Plan (Pixel 8 & iPad mini 7)

Both Android Chrome (**Pixel 8**) and iPadOS Safari (**iPad mini 7**) block `navigator.mediaDevices.getUserMedia` (voice capture) and PWA install prompts over plain `http://192.168.x.x` LAN URLs.

### Recommended 1-Link HTTPS Testing Setup (Zero Cost, Zero CORS Friction)
1. **Same-Origin Streaming Proxy in Next.js (`frontend/`) *(Status: Not Yet Implemented)*:**
   - Currently `frontend/next.config.ts` only sets `{ output: "standalone", reactStrictMode: true }` with no `/api/v1/*` rewrites, and `frontend/src/lib/api.ts` calls `NEXT_PUBLIC_API_URL` directly.
   - To test over a single tunnel URL without exposing a second backend tunnel + `CORS_ALLOW_ORIGIN_REGEX`, add a streaming-safe Next.js proxy for `/api/v1/*` (preserving unbuffered SSE for `/api/v1/agent/chat/stream` and `/api/v1/agent/attachments/propose/stream`).
2. **Run with Real Gemini Live Mode:**
   - Set `LLM_MODE=live`, `GEMINI_API_KEY`, and verified live model overrides (e.g. `LLM_TIER1_MODEL=gemini/gemini-3.5-flash-lite`, `LLM_EMBEDDING_MODEL=gemini/gemini-embedding-001`) plus optional Langfuse keys.
3. **Expose via Cloudflare Quick Tunnel (`$0`, no account required):**
   ```bash
   brew install cloudflared
   LLM_MODE=live docker compose up -d --build
   cloudflared tunnel --url http://localhost:3000
   ```
4. **Device Checklist (Current 2-Tab AI-First PWA):**
   - **Pixel 8 (Android Chrome):** Verify PWA install (`Add to Home screen` / standalone mode), guest `"Bắt đầu ngay"` Conversational Onboarding, `audio/webm` inline voice mic in `AI Copilot` and Onboarding, single receipt photo + CSV/Excel/PDF statement Propose-then-Confirm, `Flow` (`SpendingDonutCard`), and `SettingsDrawer`.
   - **iPad mini 7 (iPadOS Safari):** Verify `Share → Add to Home Screen` standalone PWA mode, `audio/mp4` inline voice mic, `localStorage` session persistence across relaunches, and responsive tablet layout.

---

## 3. V2 Zero-Friction Automation Tracks (Planned — Not Yet Built)

### Explicitly Rejected Approach: Automated Phone Screen-Scraping Agent
- **Do NOT build** an agent that opens banking apps on a schedule to auto-screenshot them:
  - Impossible inside iOS/iPadOS sandbox.
  - On Android, blocked by `FLAG_SECURE` (black screenshots), biometric auth, Play Store policy, and VN banking anti-fraud checks that refuse to launch when third-party `AccessibilityService` is enabled.

### Track A — 1-Tap Apple Shortcuts for iPhone & iPad mini 7 *(Planned — `$0`, Zero App Store)*
- Shareable iCloud Shortcut links calling AnFlow's existing ingestion APIs directly with a personal API token:
  - **Shortcut 1 (`AnFlow Receipt/Transfer Snap` — Back Tap / Action Button / Share Sheet):** Share a single transfer confirmation or receipt image directly to `POST /api/v1/ingest/multimodal` (`channel=receipt_photo`, strictly 1 image = 1 transaction; `batch_screenshot` is rejected with `422`) or share a downloaded bank CSV/Excel/PDF statement to `POST /api/v1/ingest/statement`.
  - **Shortcut 2 (`AnFlow 3s Voice` — Lock Screen / Action Button):** Record a 3s voice clip → `POST /api/v1/ingest/multimodal` (`channel=voice`).

### Track B — Lightweight Android Companion (`Pixel 8` & VN Android Users) *(Planned)*
A minimal Kotlin (or Capacitor) companion app focused strictly on capture (UI remains the PWA) with two privacy-first triggers:
1. **Whitelisted `NotificationListenerService` (0-Tap Capture for VN Banks & PayPay):**
   - Reads free OTT push notifications **strictly from user-whitelisted financial package names** (e.g., `jp.ne.paypay.android.app`, VCB Digibank, TPBank, Agribank Plus, MB, MoMo) — **never reads Zalo, Messenger, LINE, or personal SMS**.
   - **Works seamlessly under Do Not Disturb (DND)** and lock-screen sensitive-content hiding.
   - Drops OTP alerts locally (and Android 15+ already redacts OTPs from third-party listeners while keeping balance alerts intact).
   - *Onboarding checklist for Android users:* Guide Android 13–15 sideload *Allow restricted settings*, exempt companion from aggressive battery killers (Xiaomi/Oppo/Samsung), and ensure detailed amount display is enabled inside bank app notification settings.
2. **Privacy-First Receipt / Transfer Watcher (`MediaStore` + On-Device ML Kit OCR `$0`):**
   - Watches `Pictures/Screenshots` for new single-transaction transfer confirmation screenshots.
   - Runs **offline on-device text recognition** (`$0`, `<50ms`) to check for whitelisted banking/currency keywords (`PayPay`, `Vietcombank`, `TPBank`, `Agribank`, `MoMo`, `¥`, `VND`).
   - Non-financial screenshots (chats, IDs, memes) are **discarded locally and never leave the device**.
   - Matched transfer confirmations surface a 1-tap confirmation notification (*"Detected transfer confirmation — Send to AnFlow?"*) or opt-in silent upload.

---

## 4. Competitive Positioning Strategy (Japan ↔ Vietnam Corridor)

- **Do NOT compete head-on** with super-app ecosystems (`MoMo + Moni` for VND-only users) or legacy domestic aggregators (`Money Forward ME` for JPY-only NISA/securities power users).
- **Own the Underserved Cross-Border Corridor (`JPY ↔ VND`, 600k+ Vietnamese in Japan, expandable to expat corridors):**
  - Seamless `MUFG + PayPay + PASMO + Wise + VCB + MoMo` tracking with cross-currency transfer linking (`Wise JPY → VCB VND`), cross-lingual entity resolution (`Matsuya` ↔ `松弁ネット`), code-switched `VN/JP/EN` voice, verify-first universal statements (`ADR-001`), Copilot v2.1 (`ADR-002`), and `$0` self-healing template economics (`< $0.20/user/mo`).
  - **Trust Moat for Independent Builder:** Keep core architecture open-source with **Self-Host / BYOK** support and verifiable multi-suite evaluation benchmarks (modeled on community trust leaders like Actual Budget).
