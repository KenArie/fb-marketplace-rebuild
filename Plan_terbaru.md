# Plan Terbaru — FB Marketplace Dashboard Rebuild (Full Mirroring Architecture)

**Tanggal:** 29 Juni 2026  
**Status:** DRAFT — Final Review  
**Tujuan:** Rebuild total dari app yang ada menjadi arsitektur Full Mirroring yang deterministic, tanpa miss, tanpa bugs, tanpa data mismatch antara dashboard dan FB asli.

---

## 1. Pemahaman Root Problem (Kenapa App Sekarang Rusak)

### 1.1 Arsitektur Sekarang: "Scrape & Store" (Broken by Design)

App yang ada menggunakan pola **Extract-Store-Render**:

```
FB Asli → Scrape (JS extraction) → SQLite DB → Render HTML Template
                    ↑                    ↓
              Aksi dari UI ←—— Update DB (optimistic)
```

**Masalah fundamental:**
- Data di DB adalah **snapshot statis** dari FB yang sering invalid
- Scraping JS extraction menggunakan selectors yang fragile (aria-label, class dinamis)
- Aksi (sold/pending/update/delete) dikirim ke browser, tapi **tidak ada mekanisme verifikasi** bahwa aksi benar-benar berhasil di FB
- Tidak ada real-time sync — dashboard menampilkan data lama sementara FB sudah berubah
- Multi-account: browser contexts bisa bocor (salah account, salah listing)

### 1.2 Bugs Kritis yang Teridentifikasi

| Bug | Root Cause | Dampak |
|-----|-----------|--------|
| Title = nama penjual | Extraction dari `aria-label` tombol opsi, bukan judul listing | Data salah di DB, aksi salah target |
| Price = Rp0 | Regex tidak match format FB terbaru | Filter/sort tidak berfungsi |
| Date kosong | Selector `<time>` tidak ditemukan | "Tanggal tidak tersedia" semua |
| Clicks/Leads = 0 | Pattern text tidak match insight row baru | Analytics palsu |
| Aksi klik listing salah | `.first` selector + tidak ada positive identification | Terjual/Menunggu klik listing yang salah |
| Confirmation dialog tidak di-handle | Tidak ada wait/deteksi dialog setelah klik menu | Aksi "berhasil" tapi FB tidak berubah |
| `progress_callback` tidak awaited | Coroutine tidak di-await di `generate_scrape_events` | RuntimeWarning, progress tidak muncul |
| Account bleed | Tidak ada strict account isolation di action flow | Aksi account A ke browser account B |

### 1.3 Kenapa "Patch" Tidak Cukup

Semua plan sebelumnya (FASE 1, SCRAPER_FIX, SCRAPING_FIX) berusaha **memperbaiki extraction** — tapi ini adalah **approach yang salah**:

- FB DOM berubah terus — selectors yang fix hari ini rusak minggu depan
- Extraction dari HTML selalu punya edge case (dynamic content, A/B testing, regional differences)
- Data di DB akan **selalu stale** dibanding FB asli — tidak ada jaminan sync
- Aksi yang berbasis "cari di DB lalu klik di browser" punya race condition dan miss target

**Kesimpulan:** Scraping sebagai sumber kebenaran adalah anti-pattern untuk app yang membutuhkan reliability. Kita perlu arsitektur yang berbeda total.

---

## 2. Arsitektur Baru: Full Mirroring (CDP Relay + Live DOM)

### 2.1 Prinsip Dasar

> **Dashboard bukan replica data — Dashboard adalah remote control dari browser FB asli.**

Setiap card, setiap tombol, setiap angka di dashboard **langsung merefleksikan state browser FB yang sedang berjalan**. Tidak ada DB sebagai middleman untuk data live.

```
┌─────────────────────────────────────────────────────────────┐
│                     DASHBOARD (FastAPI + HTMX)              │
│  ┌─────────────┐  ┌─────────────┐  ┌─────────────────────┐  │
│  │  Card Grid  │  │  Aksi Btn   │  │  Real-time Status   │  │
│  │  (mirrored) │  │  (relay)    │  │  (WebSocket/CDP)    │  │
│  └──────┬──────┘  └──────┬──────┘  └──────────┬──────────┘  │
│         │                │                     │             │
│         └────────────────┴─────────────────────┘             │
│                          │                                   │
│                    ┌─────┴─────┐                            │
│                    │  Mirror    │  ← Tidak ada DB untuk       │
│                    │  Engine    │    data live               │
│                    │  (Python)  │                             │
│                    └─────┬─────┘                             │
│                          │                                   │
│         ┌────────────────┼────────────────┐                 │
│         │                │                │                 │
│    ┌────┴────┐     ┌────┴────┐     ┌────┴────┐           │
│    │ Account │     │ Account │     │ Account │           │
│    │   A     │     │   B     │     │   C     │           │
│    │Browser  │     │Browser  │     │Browser  │           │
│    │(CDP:9222│     │(CDP:9223│     │(CDP:9224│           │
│    └────┬────┘     └────┬────┘     └────┬────┘           │
│         │                │                │                 │
│    ┌────┴────────────────┴────────────────┴────┐           │
│    │         FB MARKETPLACE (Real)              │           │
│    │   marketplace/you/selling/                 │           │
│    └────────────────────────────────────────────┘           │
└─────────────────────────────────────────────────────────────┘
```

### 2.2 Layer Architecture

#### Layer 1: Browser Fleet (CloakBrowser + Playwright Persistent Context)
- Setiap account = 1 persistent browser context (isolated profile dir)
- Browser berjalan 24/7 (atau on-demand dengan fast warm-up)
- CDP port per account untuk remote control
- Proxy per account (isolated)
- **Tidak pernah scrape ke DB — browser adalah sumber kebenaran**

#### Layer 2: Mirror Engine (Python Service)
- **DOM Mirror:** Membaca DOM FB langsung via CDP/Playwright, merender ke dashboard
- **Action Relay:** Menerima aksi dari dashboard, mengeksekusi di browser via CDP, verifikasi hasil
- **State Sync:** WebSocket/CDP events untuk push perubahan real-time ke dashboard
- **Cache Layer:** Hanya cache untuk optimasi (bukan sumber kebenaran), dengan TTL sangat pendek

#### Layer 3: Dashboard (FastAPI + HTMX)
- **Grid View:** HTMX partials yang di-update via WebSocket atau polling CDP
- **Action Buttons:** HTMX POST yang trigger Action Relay, return hasil verifikasi
- **Real-time Status:** WebSocket connection untuk live updates (listing sold, new messages, etc)

### 2.3 Data Flow: Baca (Read)

```
User buka /listings
    → Dashboard minta Mirror Engine: "get listings for account 17"
    → Mirror Engine connect ke CDP port 9222 (account 17)
    → Playwright evaluate: baca DOM marketplace/you/selling/
    → Extract: title, price, status, image, date, insights DARI DOM LANGSUNG
    → Return JSON ke Dashboard
    → Dashboard render HTMX partial
    → [Tidak ada penyimpanan ke DB untuk data live]
```

**Keuntungan:**
- Data selalu fresh (real-time dari FB)
- Tidak perlu maintenance selectors (baca dari DOM yang sedang aktif)
- Tidak ada stale data
- Tidak perlu scrape button — data selalu live

### 2.4 Data Flow: Aksi (Write)

```
User klik "Tandai Terjual" pada listing X
    → Dashboard POST /action/sold dengan: account_id=17, listing_title="Sepatu Adidas", fb_listing_id="12345"
    → Action Relay:
        1. Connect ke browser account 17 (CDP 9222)
        2. Navigate ke marketplace/you/selling/ (jika belum)
        3. CARI listing dengan POSITIVE IDENTIFICATION:
           - Exact match: fb_listing_id di href
           - Starts-with: title starts with "Sepatu Adidas"
           - Strict word-hit: >=2 significant words match
        4. Klik tombol "Opsi lainnya" untuk listing YANG TEPAT
        5. Klik "Tandai sebagai terjual" dari menu
        6. TUNGGU dan DETEKSI confirmation dialog
        7. Klik "Tandai" pada dialog
        8. VERIFIKASI: cek DOM — apakah listing sekarang punya status "Terjual"?
        9. Return: {success: true, verified: true, new_status: "sold"}
    → Dashboard update card status via HTMX swap
    → [DB di-update hanya untuk histori/audit, BUKAN untuk display]
```

**Keuntungan:**
- Aksi selalu ke listing yang benar (positive identification)
- Verifikasi DOM setelah aksi — tidak ada "berhasil" palsu
- Confirmation dialog selalu di-handle
- Account isolation strict — tidak mungkin salah account


---

## 4. Implementation Plan (Phase by Phase)

### Phase 0: Foundation (Week 1)

**Goal:** Siapkan infrastructure baru tanpa mengganggu app yang berjalan.

- [ ] Buat branch `rebuild/mirror-architecture`
- [ ] Setup struktur folder baru:
  ```
  app/services/mirror/
    ├── __init__.py
    ├── browser_fleet.py      # Ganti cloak_manager
    ├── mirror_engine.py      # Core mirroring logic
    ├── action_relay.py       # Action execution dengan verification
    ├── dom_helpers.py        # DOM extraction utilities
    └── ws_mirror.py          # WebSocket untuk mirror updates
  ```
- [ ] Implement `BrowserFleetManager` dengan Playwright persistent context
- [ ] Test multi-account launch (2-3 account) dengan isolation
- [ ] Verifikasi tidak ada account bleed (cookies, proxy, session)

### Phase 1: Read Mirror (Week 2)

**Goal:** Dashboard bisa baca listing langsung dari FB tanpa DB.

- [ ] Implement `MirrorEngine.get_listings()` — baca DOM langsung
- [ ] Buat endpoint `/api/mirror/listings?account_id=X` — return live data
- [ ] Buat HTMX partial `listings_mirrored.html` — render dari live data
- [ ] Tambah endpoint `/listings-mirror` — page baru (parallel dengan /listings lama)
- [ ] Test: buka /listings-mirror, verifikasi data = FB asli (bukan DB)
- [ ] Performance test: berapa lama load 50 listings? Target: < 3 detik

### Phase 2: Action Relay (Week 3)

**Goal:** Aksi dari dashboard benar-benar dieksekusi dan diverifikasi di FB.

- [ ] Implement `ActionRelay` dengan positive identification
- [ ] Implement confirmation dialog handler
- [ ] Implement verification logic (cek DOM setelah aksi)
- [ ] Buat endpoint `/api/mirror/action` — POST dengan verifikasi
- [ ] Test matrix:
  - [ ] Terjual — verifikasi badge "Terjual" muncul
  - [ ] Menunggu — verifikasi badge "Menunggu" muncul
  - [ ] Perbarui — verifikasi timestamp update
  - [ ] Hapus — verifikasi card hilang
- [ ] Test negative: klik aksi untuk listing yang sudah terjual -> error handled

### Phase 3: Real-time Sync (Week 4)

**Goal:** Dashboard update otomatis ketika FB berubah (external atau via aksi).

- [ ] Implement WebSocket `/ws/mirror/{account_id}`
- [ ] Implement CDP event listener (DOM mutations, network events)
- [ ] Implement push updates ke dashboard
- [ ] Implement auto-refresh pada status change
- [ ] Test: ubah status di FB langsung -> dashboard update dalam 5 detik

### Phase 4: Migration & Cleanup (Week 5)

**Goal:** Ganti app lama dengan arsitektur baru, cleanup code lama.

- [ ] Redirect `/listings` -> `/listings-mirror`
- [ ] Hapus `listing_service.py` scraping logic (backup dulu)
- [ ] Hapus `listings.html` template lama
- [ ] Update `WALKTHROUGH.md`
- [ ] Hapus field `fb_tip`, `insights_clicks`, etc dari display (tetap di DB untuk histori)
- [ ] Final test: end-to-end flow untuk 3 account

### Phase 5: Polish & Monitoring (Week 6)

**Goal:** App production-ready dengan monitoring dan error handling.

- [ ] Implement circuit breaker untuk browser connection
- [ ] Implement retry logic dengan exponential backoff
- [ ] Implement health check dashboard (browser status per account)
- [ ] Implement error logging ke WebSocket (real-time error display)
- [ ] Implement session recovery (auto-reconnect jika browser crash)
- [ ] Performance monitoring: track mirror latency, action latency
- [ ] Dokumentasi lengkap untuk developer berikutnya

---

## 5. Key Design Decisions

### 5.1 Kenapa tidak pakai DB untuk data live?

| Aspek | DB as Source of Truth | Browser as Source of Truth (Mirror) |
|-------|---------------------|-------------------------------------|
| Data freshness | Stale (perlu scrape ulang) | Real-time (langsung dari DOM) |
| Selector maintenance | High (DOM berubah -> extraction rusak) | Low (baca DOM yang sedang aktif) |
| Aksi reliability | Medium (optimistic update) | High (verifikasi DOM setelah aksi) |
| Multi-account safety | Medium (risiko bleed) | High (strict isolation per CDP port) |
| Complexity | Medium (DB + sync logic) | High (browser fleet management) |
| Resource usage | Low (DB query) | Medium (browser memory) |

**Trade-off:** Mirror lebih kompleks tapi lebih reliable. Untuk app yang mengelola uang (listing = inventory), reliability > simplicity.

### 5.2 Kenapa Playwright persistent context, bukan CDP raw?

- Persistent context = full browser profile (cookies, localStorage, IndexedDB, cache)
- CDP raw = hanya session sementara, tidak persist state
- FB sangat sensitif terhadap browser fingerprint — persistent context lebih stealth
- Playwright provide abstraction yang cukup untuk reliability, tapi tetap expose CDP untuk advanced cases

### 5.3 Kenapa HTMX, bukan React/Vue?

- HTMX = server-rendered HTML partials, cocok untuk app yang datanya selalu berubah (mirror)
- React/Vue = client-side state management, akan menambah complexity untuk sync dengan browser state
- HTMX + WebSocket = pattern yang paling natural untuk real-time server push
- App yang ada sudah pakai HTMX — migration lebih smooth

### 5.4 Kenapa tidak pakai Meta API (Graph API)?

- FB Marketplace tidak punya public API untuk listing management
- Graph API hanya untuk Pages, Groups, Ads — bukan Marketplace
- Marketplace adalah product FB yang "closed" — hanya bisa diakses via browser
- Jadi browser automation adalah satu-satunya cara yang feasible

---

## 6. Risk & Mitigation

| Risk | Probability | Impact | Mitigation |
|------|-------------|--------|------------|
| FB deteksi automation dan ban account | Medium | High | CloakBrowser stealth, human-like delays, proxy rotation, persistent context |
| Browser crash/memory leak | Medium | High | Auto-restart, health check, session recovery, max session duration |
| CDP connection drop | High | Medium | Auto-reconnect, connection pooling, fallback ke re-launch |
| DOM structure FB berubah total | Low | High | Abstraction layer di DOM helpers, easy to update selectors, monitoring |
| Performance issue (50+ listings) | Medium | Medium | Pagination, lazy loading, cache 5-detik, CDN untuk images |
| Concurrent aksi collision | Medium | High | Per-account action queue, semaphore, atomic operations |
| Proxy failure | Medium | High | Proxy health check, auto-fallback, multiple proxy pools |

---

## 7. Success Criteria

### Functional
- [ ] Dashboard menampilkan listing yang **identik** dengan FB asli (title, price, status, image)
- [ ] Aksi "Terjual", "Menunggu", "Perbarui", "Hapus" **selalu** ke listing yang benar (0% miss)
- [ ] Setelah aksi, status di dashboard **langsung** reflect perubahan di FB (within 5 seconds)
- [ ] Multi-account: tidak pernah ada bleed (aksi account A tidak pernah ke browser account B)
- [ ] Tidak ada confirmation dialog yang "terlewat" — semua dialog di-handle

### Performance
- [ ] Load listings grid: < 3 detik untuk 50 listings
- [ ] Action execution: < 10 detik end-to-end (klik -> verifikasi)
- [ ] WebSocket update latency: < 5 detik dari perubahan FB ke dashboard
- [ ] Browser memory: < 500MB per account

### Reliability
- [ ] Uptime browser session: > 99% (auto-recovery untuk crash)
- [ ] Action success rate: > 95% (dengan verification)
- [ ] Zero data mismatch antara dashboard dan FB asli

---

## 8. Appendix: Code Pattern Examples

### A. Positive Identification (Critical)

NEVER use .first() on broad selector. Always verify identity dengan:
1. Exact fb_listing_id match dari href
2. Title starts-with match
3. Strict word-hit (>=2 significant words)
4. Score-based ranking untuk confidence tertinggi

### B. Action with Verification

Setiap aksi HARUS:
1. Find target dengan positive identification
2. Click options button WITHIN the card
3. Click menu item untuk aksi
4. Handle confirmation dialog jika muncul
5. Verify hasil dengan re-read DOM
6. Return status: success + verified

### C. WebSocket Mirror Updates

Server-side: subscribe ke CDP events untuk DOM mutations, push ke client via WebSocket.
Client-side: HTMX-style DOM swap untuk update tanpa full page reload.

---

## 9. Kesimpulan

Rebuild ini bukan "fix" — ini adalah **arsitektur ulang total** dari fundamental:

| Dari (Broken) | Ke (Reliable) |
|---------------|---------------|
| Scrape -> DB -> Render | Browser -> Mirror -> Dashboard |
| Data stale, selectors fragile | Data real-time, DOM langsung |
| Aksi optimistic, no verification | Aksi dengan positive ID + verification |
| Account bleed possible | Strict isolation per CDP port |
| Confirmation dialog terlewat | Explicit dialog detection & handling |
| progress_callback not awaited | Proper async/await semua callback |
| 179 listings, 177 date kosong | Data selalu valid = FB asli |

**Full Mirroring** adalah satu-satunya cara untuk memastikan dashboard dan FB asli **selalu sinkron** dengan reliability yang tinggi. Ini lebih kompleks, tapi untuk app yang mengelola inventory dan uang, **complexity adalah harga untuk correctness**.

---

*Plan ini akan di-review dan di-approve sebelum implementasi dimulai. Setiap phase memiliki definition of done yang jelas dan test criteria yang harus dilewati sebelum lanjut ke phase berikutnya.*

---

**Tanda Tangan:**
- Dibuat: 29 Juni 2026
- Reviewer: [To be filled]
- Status: DRAFT — Menunggu Approval
