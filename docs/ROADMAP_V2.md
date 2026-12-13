# AnFlow — Post-V1 Zero-Friction Roadmap & Mobile Dogfooding Plan (`ROADMAP_V2.md`)

> Captured from post-Milestone 3/4 product strategy, competitive analysis (Japan & Vietnam), and real-world device testing requirements (**Pixel 8** + **iPad mini 7**).

---

## 1. Real-World Bank Alert Reality (Japan vs. Vietnam)

Market verification confirmed a major structural split between Japan and Vietnam that shapes AnFlow's capture UX:

| Market | Real-Time Email Alerts? | Primary Zero/Low-Friction Capture Channels |
| :--- | :--- | :--- |
| **Japan (`JPY`)** | **Yes** for `MUFG` (`text/plain`), `PayPay Card`, `Rakuten Card`, `SMBC`, `Amazon JP`, `Wise`.<br>**No** for `PayPay Wallet`, `Mobile PASMO/Suica` (and `MUFG Direct` transfer emails intentionally omit amounts). | 1. **Email Auto-Forwarding** (Gmail Free / Proton Paid → Cloudflare Worker)<br>2. **Batch History Screenshot** (PayPay, PASMO, MUFG transfers)<br>3. **Shift-JIS (`cp932`) CSV Statement Import** |
| **Vietnam (`VND`)** | **No** for daily bank balance alerts (`Vietcombank`, `TPBank`, `Agribank`, `Techcombank`, `MB`, `ACB`, `VIB`, `VPBank` all rely on free **App OTT Push Notifications**).<br>**Yes** for service receipts (`Grab`, `Shopee`, `Wise`, `Apple`/`Google`/`Netflix`) and monthly statements. | 1. **Batch History Screenshot** (VCB, TPBank, Agribank, MoMo — 8–15 rows/image)<br>2. **3s Code-Switched Voice / Quick Text** (cash & QR)<br>3. **Email Auto-Forwarding** (Grab, Shopee, Wise, statements)<br>4. *(V2 Android)* **Whitelisted Notification Listener** |

> **UX Follow-Up:** Update the `Vietnam` preset description in `frontend/src/components/analyst/AutoForwardSetup.tsx` so Vietnamese users clearly see that Email Auto-Forwarding captures `Grab / Shopee / Wise / Statements`, while daily `VCB / TPBank / Agribank` QR transactions use **Batch Screenshots** (V1) or the **Android Companion** (V2).

---

## 2. Immediate Mobile Dogfooding Plan (Pixel 8 & iPad mini 7)

Both Android Chrome (**Pixel 8**) and iPadOS Safari (**iPad mini 7**) block `navigator.mediaDevices.getUserMedia` (3s Voice Capture) and Chrome's `beforeinstallprompt` (PWA Install) over plain `http://192.168.x.x` LAN URLs.

### Recommended 1-Link HTTPS Testing Setup (Zero Cost, Zero CORS Friction)
1. **Add Same-Origin Streaming Proxy in Next.js (`frontend/`):** Proxy `/api/v1/*` (preserving SSE streaming without buffering for `/api/v1/agent/chat/stream`) to `BACKEND_INTERNAL_URL` so frontend and API share one origin.
2. **Run with Real Gemini Live Mode:**
   - Use verified live models (`gemini/gemini-3.5-flash-lite` + `gemini/gemini-embedding-001`) with `LLM_MODE=live` and Langfuse tracing enabled.
3. **Expose via Cloudflare Quick Tunnel (`$0`, no account required):**
   ```bash
   brew install cloudflared
   LLM_MODE=live docker compose up -d --build
   cloudflared tunnel --url http://localhost:3000
   ```
4. **Device Checklist:**
   - **Pixel 8 (Android Chrome):** Verify `Install App` PWA banner, `audio/webm` Hold-to-Talk 3s Voice, real PayPay/VCB history screenshot upload.
   - **iPad mini 7 (iPadOS Safari):** Verify `Share → Add to Home Screen` standalone PWA mode, `audio/mp4` Hold-to-Talk 3s Voice, and responsive tablet layout (`sm:max-w-2xl`).

---

## 3. V2 Zero-Friction Automation Tracks (Killing Manual Entry)

### Explicitly Rejected Approach: Automated Phone Screen-Scraping Agent
- **Do NOT build** an agent that opens banking apps on a schedule to auto-screenshot them:
  - Impossible inside iOS/iPadOS sandbox.
  - On Android, blocked by `FLAG_SECURE` (black screenshots), biometric auth, Play Store policy, and VN banking anti-fraud checks that refuse to launch when third-party `AccessibilityService` is enabled.

### Track A — 1-Tap Apple Shortcuts for iPhone & iPad mini 7 *(~30 min, `$0`, Zero App Store)*
- Shareable iCloud Shortcut link calling AnFlow's existing `POST /api/v1/ingest/multimodal` directly with a user personal API token:
  - **Shortcut 1 (`AnFlow Snap` — Back Tap / Action Button / Screenshot Share Sheet):** While viewing `PayPay`, `PASMO`, `VCB`, `TPBank`, or `MoMo` history, double-tap the back of the iPhone (or tap Share on the screenshot thumbnail) → uploads image directly to AnFlow without ever opening the app → shows toast notification (`+8 tx · Safe-to-Spend ¥4,250`).
  - **Shortcut 2 (`AnFlow 3s Voice` — Lock Screen / Action Button):** Record 3s voice clip → POST to `/api/v1/ingest/multimodal` (`channel=voice`).

### Track B — Lightweight Android Companion (`Pixel 8` & VN Android Users)
A minimal Kotlin (or Capacitor) companion app focused strictly on capture (UI remains the PWA) with two privacy-first triggers:
1. **Whitelisted `NotificationListenerService` (0-Tap Capture for VN Banks & PayPay):**
   - Reads free OTT push notifications **strictly from user-whitelisted financial package names** (e.g., `jp.ne.paypay.android.app`, VCB Digibank, TPBank, Agribank Plus, MB, MoMo) — **never reads Zalo, Messenger, LINE, or personal SMS**.
   - **Works seamlessly under Do Not Disturb (DND)** and lock-screen sensitive-content hiding.
   - Drops OTP alerts locally (and Android 15+ already redacts OTPs from third-party listeners while keeping balance alerts intact).
   - *Onboarding checklist for Android users:* Guide Android 13–15 sideload *Allow restricted settings*, exempt companion from aggressive battery killers (Xiaomi/Oppo/Samsung), and ensure detailed amount display is enabled inside bank app notification settings.
2. **Privacy-First Screenshot Watcher (`MediaStore` + On-Device ML Kit OCR `$0`):**
   - Watches `Pictures/Screenshots` for new screenshots.
   - Runs **offline on-device text recognition** (`$0`, `<50ms`) to check for whitelisted banking/currency keywords (`PayPay`, `PASMO`, `Vietcombank`, `TPBank`, `Agribank`, `MoMo`, `¥`, `VND`).
   - Non-financial screenshots (chats, IDs, memes) are **discarded locally and never leave the device**.
   - Matched bank history screenshots surface a 1-tap confirmation notification (*"Detected PayPay history — Send to AnFlow?"*) or opt-in silent upload.

---

## 4. Competitive Positioning Strategy (Japan ↔ Vietnam Corridor)

- **Do NOT compete head-on** with super-app ecosystems (`MoMo + Moni` for VND-only users) or legacy domestic aggregators (`Money Forward ME` for JPY-only NISA/securities power users).
- **Own the Underserved Cross-Border Corridor (`JPY ↔ VND`, 600k+ Vietnamese in Japan, expandable to expat corridors):**
  - Seamless `MUFG + PayPay + PASMO + Wise + VCB + MoMo` tracking with cross-currency transfer linking (`Wise JPY → VCB VND`), code-switched `VN/JP/EN` voice, and `$0` self-healing template economics (`< $0.20/user/mo`).
  - **Trust Moat for Independent Builder:** Keep core architecture open-source with **Self-Host / BYOK** support and verifiable 3-layer eval benchmarks (modeled on community trust leaders like Actual Budget).
