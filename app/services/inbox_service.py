#!/usr/bin/env python3
"""
Inbox Service - Handle Facebook Messenger/Marketplace inbox scraping.
Uses corrected DOM selectors for Facebook's current UI (2024+).
"""
import asyncio
import json
import random
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Any, Optional
from dataclasses import dataclass

from app.database import get_connection
from app.services.cloak_manager import cloak_manager
from app.services.account_service import AccountService


VALIDATED_DATA_DIR = Path(__file__).parent.parent.parent / "data" / "validated"
INBOX_LEADS_FILE = VALIDATED_DATA_DIR / "data" / "inbox_leads.json"
INBOX_UMUM_FILE = VALIDATED_DATA_DIR / "data" / "inbox_umum.json"


# Per-account locks to prevent concurrent operations on same profile
_scrape_locks: Dict[int, asyncio.Lock] = {}
_reply_locks: Dict[int, asyncio.Lock] = {}


def _get_scrape_lock(account_id: int) -> asyncio.Lock:
    if account_id not in _scrape_locks:
        _scrape_locks[account_id] = asyncio.Lock()
    return _scrape_locks[account_id]


def _get_reply_lock(account_id: int) -> asyncio.Lock:
    if account_id not in _reply_locks:
        _reply_locks[account_id] = asyncio.Lock()
    return _reply_locks[account_id]


@dataclass
class Message:
    id: Optional[int] = None
    account_id: int = 0
    thread_id: str = ""
    buyer_name: str = ""
    content: str = ""
    direction: str = "incoming"  # incoming/outgoing
    timestamp: Optional[datetime] = None
    is_read: bool = False
    listing_title: str = ""
    fb_listing_id: str = ""
    listing_price: str = ""
    buyer_avatar: str = ""
    listing_photo: str = ""


@dataclass
class Thread:
    thread_id: str
    title: str  # "Sedang Aktif {buyer} Pesan dan telepon..." format
    buyer_name: str
    listing_title: str
    last_message: str
    last_message_time: str
    unread_count: int
    is_marketplace_lead: bool
    messages: List[Message]


class InboxService:
    """Service for scraping and managing inbox messages."""

    def __init__(self):
        self.selectors = self._load_selectors()

    def _load_selectors(self) -> Dict[str, Any]:
        """Load validated DOM selectors from inbox_leads.json."""
        selectors = {}
        if INBOX_LEADS_FILE.exists():
            with open(INBOX_LEADS_FILE, "r") as f:
                data = json.load(f)
                selectors["leads"] = data.get("inbox_leads_marketplace", {})
                selectors["thread"] = data.get("thread", {})
        if INBOX_UMUM_FILE.exists():
            with open(INBOX_UMUM_FILE, "r") as f:
                data = json.load(f)
                selectors["umum"] = data.get("inbox_umum", {})
        return selectors

    # ============================================================
    # NEW: Per-account scrape with granular progress & parallel fetch
    # ============================================================
    async def scrape_inbox(self, account_id: int, progress_callback=None) -> List[Dict]:
        """
        Scrape all marketplace threads for an account.
        Phases: browser_ready (0-10%) -> navigate (10-20%) -> extract_threads (20-50%) 
                -> fetch_messages (50-90%) -> save (90-100%)
        """
        lock = _get_scrape_lock(account_id)
        async with lock:
            return await self._scrape_inbox_impl(account_id, progress_callback)

    async def _scrape_inbox_impl(self, account_id: int, progress_callback=None) -> List[Dict]:
        account = AccountService.get_by_id(account_id)
        if not account:
            raise ValueError(f"Account {account_id} not found")

        # Phase 1: Ensure browser ready (reuse if healthy)
        await progress_callback({"status": "browser_ready", "progress": 5, "message": "Memeriksa browser..."})
        inst = await self._ensure_browser_ready(account_id, progress_callback)
        if not inst or inst.status != "running":
            raise ValueError(f"Browser tidak berjalan untuk akun {account_id}")

        cdp_ws_url = inst.cdp_ws_url
        if not cdp_ws_url:
            await cloak_manager._update_cdp_url(inst)
            cdp_ws_url = inst.cdp_ws_url
            if not cdp_ws_url:
                raise ValueError(f"CDP WebSocket URL tidak tersedia")

        from playwright.async_api import async_playwright
        playwright = await async_playwright().start()
        browser = await playwright.chromium.connect_over_cdp(cdp_ws_url)
        
        try:
            await progress_callback({"status": "connecting", "progress": 10, "message": "Menghubungkan ke browser..."})
            
            # Find best available page: prefer an existing Facebook page over blank pages
            page = None
            contexts = browser.contexts
            for ctx in contexts:
                for p in ctx.pages:
                    url = p.url
                    if "facebook.com" in url and url != "about:blank":
                        page = p
                        break
                if page:
                    break
            
            # Fallback to existing page or new page if no FB page found
            if not page:
                page = contexts[0].pages[0] if contexts and contexts[0].pages else await contexts[0].new_page()

            await progress_callback({"status": "navigating", "progress": 15, "message": "Menavigasi ke Marketplace Inbox..."})
            
            # Navigate only if not already on the inbox page
            if "facebook.com/marketplace/inbox" not in page.url:
                await progress_callback({"status": "navigating", "progress": 15, "message": "Menavigasi ke Marketplace Inbox..."})
                await page.goto("https://www.facebook.com/marketplace/inbox/", wait_until="domcontentloaded", timeout=60000)
            
            await progress_callback({"status": "waiting_load", "progress": 20, "message": "Menunggu halaman Facebook termuat..."})
            await page.wait_for_timeout(5000)

            # Click Marketplace section in sidebar to expand
            try:
                mp_btn = page.locator("[role='button'][aria-label*='Marketplace']").first
                if await mp_btn.is_visible():
                    await mp_btn.click()
                    await page.wait_for_timeout(2000)
            except:
                pass

            # Phase 3: Extract ALL threads from sidebar (single pass)
            await progress_callback({"status": "extracting", "progress": 25, "message": "Membaca daftar percakapan..."})
            raw_threads = await self._extract_all_threads_from_sidebar(page, progress_callback)
            
            if not raw_threads:
                await progress_callback({"status": "complete", "progress": 100, "message": "Tidak ada percakapan ditemukan"})
                return []

            await progress_callback({"status": "extracted", "progress": 50, "message": f"Ditemukan {len(raw_threads)} percakapan, mengambil pesan..."})

            # Phase 4: Fetch messages in parallel (max 3 concurrent tabs)
            messages_by_thread = await self._fetch_messages_parallel(browser, raw_threads, progress_callback)

            # Merge messages into threads
            for t in raw_threads:
                custom_id = t.get('customId', '')
                t['messages'] = messages_by_thread.get(custom_id, [])

            # Phase 5: Save to database
            await progress_callback({"status": "saving", "progress": 95, "message": "Menyimpan ke database..."})
            await asyncio.to_thread(self._save_threads, account_id, raw_threads, preserve_history=True)

            await progress_callback({"status": "complete", "progress": 100, "message": f"Berhasil scrape {len(raw_threads)} percakapan"})
            return raw_threads

        except Exception as e:
            if progress_callback:
                await progress_callback({"status": "error", "progress": 0, "message": f"Error: {str(e)}"})
            raise
        finally:
            try:
                await playwright.stop()
            except:
                pass

    async def _ensure_browser_ready(self, account_id: int, progress_callback=None) -> Optional[Any]:
        """Check if browser is running and healthy; start if needed. NO restart if already good."""
        import urllib.request
        inst = cloak_manager.get_instance(account_id)
        
        # 1. Try existing in-memory instance
        if inst and inst.status == "running" and inst.cdp_ws_url:
            try:
                from playwright.async_api import async_playwright
                playwright = await async_playwright().start()
                browser = await playwright.chromium.connect_over_cdp(inst.cdp_ws_url)
                page = browser.contexts[0].pages[0] if browser.contexts and browser.contexts[0].pages else None
                if page:
                    await page.evaluate("1+1")  # sanity check
                await playwright.stop()
                if progress_callback:
                    await progress_callback({"status": "browser_ready", "progress": 10, "message": "Browser ready (reuse)"})
                return inst
            except Exception as e:
                print(f"DEBUG: Browser health check failed for {account_id}: {e}")

        # 2. If instance missing, try to reconnect via CDP port directly (resilience against server restart)
        account = AccountService.get_by_id(account_id)
        if not account:
            raise ValueError(f"Account {account_id} not found")
            
        try:
            if progress_callback:
                await progress_callback({"status": "reconnecting", "progress": 5, "message": "Mencari browser yang sedang berjalan..."})
            json_url = f"http://127.0.0.1:{account.cdp_port}/json/version"
            with urllib.request.urlopen(json_url, timeout=5) as response:
                data = json.loads(response.read().decode())
                ws_url = data.get("webSocketDebuggerUrl")
                if ws_url:
                    print(f"DEBUG: Found existing browser at {ws_url} for {account_id}")
                    
                    # Verify connection via Playwright
                    from playwright.async_api import async_playwright
                    playwright = await async_playwright().start()
                    browser = await playwright.chromium.connect_over_cdp(ws_url)
                    page = browser.contexts[0].pages[0] if browser.contexts and browser.contexts[0].pages else None
                    if page:
                        await page.evaluate("1+1")
                    await playwright.stop()
                    
                    # If inst is None (server restart), create a lightweight proxy object
                    if inst is None:
                        from types import SimpleNamespace
                        inst = SimpleNamespace(account_id=account_id, status="running", cdp_ws_url=ws_url)
                        # Optionally register back to manager if needed
                        cloak_manager.instances[account_id] = inst
                    else:
                        inst.status = "running"
                        inst.cdp_ws_url = ws_url
                    
                    if progress_callback:
                        await progress_callback({"status": "browser_ready", "progress": 10, "message": "Browser terdeteksi (auto-reconnect)"})
                    return inst
        except Exception as e:
            print(f"DEBUG: Auto-reconnect failed: {e}")

        # 3. If all else fails, actually start a new browser
        if progress_callback:
            await progress_callback({"status": "starting", "progress": 5, "message": "Memulai browser baru..."})
        
        # Clear stale manager state to prevent early-return on cached instance
        if account_id in cloak_manager.instances:
            del cloak_manager.instances[account_id]
        
        proxy_config = {}
        if account.proxy_type != "none" and account.proxy_host:
            proxy_config = {
                "type": account.proxy_type,
                "host": account.proxy_host,
                "port": account.proxy_port,
                "username": account.proxy_username,
                "password": account.proxy_password,
            }

        inst = await cloak_manager.start_browser(
            account_id=account.id,
            account_name=account.name,
            cdp_port=account.cdp_port,
            profile_path=account.cloak_profile_path,
            proxy_config=proxy_config if proxy_config.get("host") else None,
            initial_url="https://www.facebook.com/",
            background=True
        )
        
        if not inst:
             raise ValueError("Failed to start browser instance")

        # Wait for browser to be ready
        max_wait = 60
        waited = 0
        while inst.status != "running" and waited < max_wait:
            await asyncio.sleep(2)
            waited += 2
            inst = cloak_manager.get_instance(account_id)
            if not inst:
                raise ValueError(f"Browser instance disappeared during startup")
        
        if inst.status != "running":
            raise ValueError(f"Browser failed to start within {max_wait}s. Status: {inst.status}")
        
        if progress_callback:
            await progress_callback({"status": "browser_ready", "progress": 10, "message": "Browser siap"})
        
        await asyncio.sleep(3)
        return inst

    async def _extract_all_threads_from_sidebar(self, page, progress_callback) -> List[Dict]:
        """
        Extract ALL thread metadata from Facebook Marketplace sidebar.
        Marketplace inbox uses div[role="button"] with multi-line text (buyer, listing, preview).
        NOT treeitem or /messages/t/ paths.
        """
        await page.wait_for_timeout(2500)

        # Ensure Marketplace section is active
        try:
            mp_btn = page.locator('[role="button"][aria-label*="Marketplace"], [role="button"][aria-label*="Market"]').first
            if await mp_btn.is_visible():
                await mp_btn.click()
                await page.wait_for_timeout(2500)
        except:
            pass

        # Inject helpers
        await page.evaluate("""() => {
            window._parseThreadText = function(text) {
                if (!text || typeof text !== 'string') return null;
                const lines = text.split(/\\n/).map(l => l.trim()).filter(Boolean);
                // Skip clearly non-thread items
                if (lines.length === 0) return null;
                const first = lines[0];
                if (/Lihat semua|Kategori|Marketplace|Belum dibaca|JUAL BELI|Transfer/i.test(first)) return null;
                // Skip location/area filters (contain "km" or comma-separated location)
                if (/\d+\s*km|,\s*(Indonesia|Jawa|Sumatera|Kalimantan|Sulawesi|Bali|Nusa)/i.test(first)) return null;
                let buyer = first;
                const parts = first.split(' · ').map(s => s.trim()).filter(Boolean);
                if (parts.length >= 2) {
                    buyer = parts[0];
                }
                if (buyer.length < 2) return null;
                if (/^\\d+$/.test(buyer)) return null;
                // Strip leading bullet from listing line
                const rawListing = (lines[1] && lines[1].length > 4 && !/^Rp\\s/i.test(lines[1])) ? lines[1] : '';
                const listing = rawListing.replace(/^\\s*·\\s*/, '').trim();
                const other = lines.slice(listing ? 2 : 1).join(' ');
                const preview = other.replace(/^\\s*·\\s*/, '').trim();
                return {
                    buyer,
                    listing,
                    preview
                };
            };

            window._extractThreadIdFromLink = function(href) {
                if (!href) return '';
                try {
                    let m = href.match(/marketplace\\/profile\\/([^\\/?]+)/);
                    if (m) return 'mp_' + m[1];
                } catch {}
                return '';
            };
        }""")

        # Scroll sidebar to load everything
        await self._scroll_sidebar_to_load_all(page, progress_callback)

        result = await page.evaluate("""() => {
            const threads = [];
            const seen = new Set();
            const buttons = Array.from(document.querySelectorAll('div[role="button"]'));
            for (const btn of buttons) {
                try {
                    const text = (btn.innerText || btn.textContent || '').trim();
                    const rect = btn.getBoundingClientRect();
                    if (!text || text.length < 4) continue;
                    // Marketplace inbox thread items are wide (~768px) with multi-line text
                    if (rect.width < 500 || rect.width > 900 || rect.height < 50 || rect.height > 150) continue;

                    let threadId = '';
                    const profileLink = btn.querySelector('a[href*="marketplace/profile"]') || btn.querySelector('a');
                    if (profileLink) {
                        const href = profileLink.getAttribute('href') || profileLink.href || '';
                        threadId = window._extractThreadIdFromLink(href);
                    }
                    if (!threadId) {
                        const parts = window._parseThreadText(text) || {};
                        const seed = [parts.buyer || '', parts.listing || ''].join('|');
                        threadId = 'mp_' + Array.from(new TextEncoder().encode(seed || text)).reduce((h, c) => (((h << 5) - h) + c) | 0, 0).toString(16);
                    }
                    if (!threadId || seen.has(threadId)) continue;
                    seen.add(threadId);

                    const parts = window._parseThreadText(text);
                    if (!parts || !parts.buyer) continue;

                    // avatar (not typically present in current sidebar UI, but check anyway)
                    let buyerAvatar = '';
                    const avatarImg = btn.querySelector('img[src*="profile"], img[src*="avatar"], img[class*="avatar"]');
                    if (avatarImg) buyerAvatar = avatarImg.src || '';

                    // price
                    let listingPrice = '';
                    const pm = text.match(/Rp[\\s,\\.\\u202f\\xa0]*([\\d][\\d.,]*)/);
                    if (pm) listingPrice = 'Rp ' + pm[1];

                    // listing photo
                    let listingPhoto = '';
                    for (const img of btn.querySelectorAll('img')) {
                        const s = (img.getAttribute('src') || img.src || '').toLowerCase();
                        if ((s.includes('marketplace') || s.includes('photo') || s.includes('cdn-fb')) &&
                            !s.includes('profile') && !s.includes('avatar')) {
                            listingPhoto = img.src || '';
                            break;
                        }
                    }
                    threads.push({
                        threadId,
                        customId: 'thread_' + threadId,
                        buyer: parts.buyer,
                        listing: parts.listing,
                        preview: parts.preview,
                        buyer_avatar: buyerAvatar,
                        listing_price: listingPrice,
                        listing_photo: listingPhoto,
                        allText: text.slice(0, 300)
                    });
                } catch {}
            }
            return {
                threads,
                debugInfo: {
                    candidateCount: buttons.length,
                    threadCount: threads.length,
                    threads: threads.map(t => ({
                        threadId: t.threadId,
                        buyer: t.buyer,
                        hasAvatar: !!t.buyer_avatar,
                        hasPrice: !!t.listing_price,
                        hasListing: !!t.listing
                    }))
                }
            };
        }""")

        threads = result.get('threads', [])
        print(f"DEBUG: Extracted {len(threads)} threads from sidebar (Marketplace format)")
        if threads:
            print(f"DEBUG: First thread: {threads[0]}")
        return threads

    async def _scroll_sidebar_to_load_all(self, page, progress_callback):
        """Scroll sidebar / main scrollable area to load all conversations."""
        try:
            # Marketplace inbox sidebar scroll container
            sidebar = await page.query_selector(
                '[data-testid="marketplace_inbox_list"], '
                '[role="complementary"] [role="list"], '
                'div[role="list"], '
                'div[style*="overflow-y"]:has(div[role="button"])'
            )
            if sidebar:
                last_count = 0
                stable_count = 0
                for i in range(30):
                    await sidebar.evaluate("el => { el.scrollTop = el.scrollHeight; }")
                    await page.wait_for_timeout(2500)
                    current_count = await page.evaluate("""() => {
                        return document.querySelectorAll('div[role="button"]').length;
                    }""")
                    if progress_callback:
                        await progress_callback({
                            "status": "extracting",
                            "progress": 20 + min(i * 2, 20),
                            "message": f"Memuat percakapan... ({current_count})"
                        })
                    if current_count == last_count:
                        stable_count += 1
                        if stable_count >= 3:
                            break
                    else:
                        stable_count = 0
                    last_count = current_count
            else:
                # Fallback: scroll whole page
                for i in range(8):
                    await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    await page.wait_for_timeout(1500)
        except Exception as e:
            print(f"DEBUG: Scroll error: {e}")

    async def _fetch_messages_parallel(self, browser, raw_threads: List[Dict], progress_callback) -> Dict[str, List[Dict]]:
        """
        Fetch messages for each thread by clicking sidebar button and reading right panel.
        Uses SAME main page to avoid tab bomb.
        """
        threads_with_id = [t for t in raw_threads if t.get('threadId')]
        if not threads_with_id:
            return {}

        if not browser.contexts or not browser.contexts[0].pages:
            return {}
        main_page = browser.contexts[0].pages[0]

        messages_by_thread = {}

        for i, thread in enumerate(threads_with_id):
            custom_id = thread['customId']
            thread_id = thread['threadId']
            buyer_name = thread.get('buyer', 'Unknown')
            listing_title = (thread.get('listing') or '').strip()

            try:
                await main_page.evaluate("""(buyer) => {
                    // Clear old messages from DOM to prevent cross-thread leakage
                    const oldNodes = Array.from(document.querySelectorAll('[data-message-id]'));
                    oldNodes.forEach(n => n.remove());

                    const buttons = Array.from(document.querySelectorAll('div[role="button"]'));
                    const btn = buttons.find(b => {
                        const t = (b.innerText || b.textContent || '').toLowerCase();
                        return t.includes(buyer.toLowerCase());
                    });
                    if (btn) btn.click();
                }""", buyer_name)
                await main_page.wait_for_timeout(3500)

                # Phase B fix: cross-thread bleed prevention.
                # After clicking a buyer, the right panel retains older thread's
                # [data-message-id] nodes from previous clicks. A fixed slice like
                # slice(0,12) becomes unreliable once the DOM accumulates stale
                # nodes. We now take a wider window and filter by the active
                # thread identity (buyer name) instead of trusting DOM order.
                msgs = await main_page.evaluate("""(buyer) => {
                  const nodes = Array.from(document.querySelectorAll('[data-message-id]'));
                  const msgs = [];
                  for (const el of nodes) {
                    const text = (el.innerText || '').trim();
                    if (!text) continue;
                    const aria = (el.getAttribute('aria-label') || '').toLowerCase();
                    const lowerText = text.toLowerCase();
                    const isOutgoing = aria.includes('anda') || aria.includes('you') || lowerText.startsWith('anda ') || lowerText.startsWith('you ');
                    const matchesThread = isOutgoing || lowerText.includes((buyer || '').toLowerCase());
                    if (!matchesThread) continue;
                    let sender = '';
                    let direction = 'incoming';
                    if (isOutgoing) {
                      sender = 'Anda';
                      direction = 'outgoing';
                    }
                    msgs.push({
                      sender,
                      content: text,
                      timestamp: new Date().toISOString(),
                      direction,
                      raw_aria: aria,
                      has_data_message_id: true
                    });
                  }
                  return msgs;
                }""", buyer_name)
                # fallback: if zero msgs, try broad selectors once
                if not msgs:
                    msgs = await main_page.evaluate("""() => {
                        const msgs = [];
                        const candidates = Array.from(document.querySelectorAll(
                            '[data-testid="message"], [role="listitem"][data-testid="message"], div[role="listitem"]'
                        ));
                        for (const el of candidates) {
                            const text = (el.innerText || '').trim();
                            if (!text) continue;
                            msgs.push({sender: 'Unknown', content: text, timestamp: new Date().toISOString(), direction: 'incoming'});
                        }
                        return msgs;
                    }""")

                # Keep all fetched messages; listing filter often collapses real conversation.

                # The right panel can retain old [data-message-id] nodes from previous
                # threads, so raw counts blow up after a few clicks.
                # 1) De-duplicate identical (sender, content, timestamp)
                seen = {}
                for m in msgs:
                    key = (
                        (m.get('sender') or '').strip().lower(),
                        (m.get('content') or '').strip().lower(),
                        (m.get('timestamp') or '').strip(),
                    )
                    if not key[1]:
                        continue
                    seen[key] = m
                msgs = list(seen.values())

                # 2) Sort by timestamp when available
                try:
                    from datetime import datetime
                    def _sort_key(m):
                        ts = m.get('timestamp') or ''
                        if ts:
                            try:
                                return datetime.fromisoformat(ts.replace('Z', '+00:00'))
                            except Exception:
                                pass
                        return datetime.min
                    msgs.sort(key=_sort_key)
                except Exception:
                    pass

                # 3) Cap to recent window so this fast scrape doesn't balloon
                msgs = msgs[:20]

                messages_by_thread[custom_id] = msgs

            except Exception as e:
                print(f"DEBUG: Error fetching messages for {buyer_name}: {e}")
                messages_by_thread[custom_id] = []

            if progress_callback:
                await progress_callback({
                    "status": "messages",
                    "progress": 50 + int(((i + 1) / len(threads_with_id)) * 40),
                    "message": f"Pesan {i+1}/{len(threads_with_id)} ({len(messages_by_thread.get(custom_id, []))} pesan)"
                })

        return messages_by_thread

    def _save_threads(self, account_id: int, threads: List, preserve_history: bool = True):
        """Save threads and messages to database."""
        with get_connection() as conn:
            cursor = conn.cursor()
            
            # Pre-load listings for this account
            cursor.execute("SELECT fb_listing_id, title FROM listings WHERE account_id = ?", (account_id,))
            db_listings = cursor.fetchall()
            listing_lookup = {}
            for row in db_listings:
                fb_id = row[0]
                title = row[1]
                norm_title = title.lower().strip()
                norm_simple = re.sub(r'[^a-z0-9\s]', ' ', norm_title)
                norm_simple = re.sub(r'\s+', ' ', norm_simple).strip()
                listing_lookup[norm_simple] = fb_id

            for thread in threads:
                thread_id = thread.get('threadId') or thread.get('thread_id', '')
                if not thread_id:
                    continue
                
                buyer = thread.get('buyer', 'Unknown')
                listing_title = thread.get('listing', '')
                listing_price = thread.get('listing_price', '')
                listing_photo = thread.get('listing_photo', '')
                buyer_avatar = thread.get('buyer_avatar', '')
                
                # Clean buyer name (remove artifacts)
                buyer = re.sub(r'(Belum dibaca|Unread|jam|minut|menit|hari|yesterday|today)', '', buyer, flags=re.I).strip()
                buyer = re.sub(r'\s+', ' ', buyer).strip()
                if not buyer or len(buyer) < 2:
                    buyer = "Unknown Buyer"
                
                # Match listing to FB ID
                fb_listing_id = thread.get('fb_listing_id', '') or ''
                if listing_title and not fb_listing_id:
                    norm_listing = listing_title.lower().strip()
                    norm_simple = re.sub(r'[^a-z0-9\s]', ' ', norm_listing)
                    norm_simple = re.sub(r'\s+', ' ', norm_simple).strip()
                    if norm_simple in listing_lookup:
                        fb_listing_id = listing_lookup[norm_simple]
                
                # Save messages
                messages = thread.get('messages', [])
                for msg in messages:
                    cursor.execute("""
                        INSERT OR REPLACE INTO messages 
                        (account_id, thread_id, buyer_name, content, direction, timestamp, 
                         is_read, listing_title, fb_listing_id, listing_price, buyer_avatar, listing_photo)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        account_id, thread_id, buyer,
                        msg.get('content', ''),
                        msg.get('direction', 'incoming'),
                        msg.get('timestamp', datetime.now().isoformat()),
                        msg.get('is_read', False),
                        listing_title, fb_listing_id, listing_price,
                        buyer_avatar, listing_photo
                    ))
                
                # Save thread metadata as a summary message if no messages exist
                if not messages:
                    cursor.execute("""
                        INSERT OR REPLACE INTO messages 
                        (account_id, thread_id, buyer_name, content, direction, 
                         is_read, listing_title, fb_listing_id, listing_price, buyer_avatar, listing_photo)
                        VALUES (?, ?, ?, ?, 'incoming', 0, ?, ?, ?, ?, ?)
                    """, (
                        account_id, thread_id, buyer,
                        thread.get('preview', thread.get('allText', ''))[:200],
                        listing_title, fb_listing_id, listing_price,
                        buyer_avatar, listing_photo
                    ))
            
            conn.commit()

    async def sync_inbox(self, account_id: int, progress_callback=None) -> List[Dict]:
        """
        Lightweight sync: only scrape thread metadata from sidebar.
        Much faster than full scrape_inbox().
        """
        account = AccountService.get_by_id(account_id)
        if not account:
            raise ValueError(f"Account {account_id} not found")

        # Phase A fix: reuse auto-reconnect from _ensure_browser_ready instead of
        # requiring an in-memory 'running' instance. This stops the useless 60s loop
        # when CDP is alive but cloak_manager state is stale (accounts show 'stopped'
        # in DB while browser process is actually running).
        inst = await self._ensure_browser_ready(account_id, progress_callback)
        if not inst or inst.status != "running":
            raise ValueError(f"Browser tidak berjalan untuk akun {account_id}")

        cdp_ws_url = inst.cdp_ws_url
        if not cdp_ws_url:
            await cloak_manager._update_cdp_url(inst)
            cdp_ws_url = inst.cdp_ws_url
        if not cdp_ws_url:
            raise ValueError("CDP WebSocket URL tidak tersedia")

        from playwright.async_api import async_playwright
        playwright = await async_playwright().start()
        try:
            browser = await playwright.chromium.connect_over_cdp(cdp_ws_url)

            await progress_callback({"status": "connecting", "progress": 10, "message": "Menghubungkan ke browser..."})

            # Find best available page
            page = None
            contexts = browser.contexts
            for ctx in contexts:
                for p in ctx.pages:
                    url = p.url
                    if "facebook.com" in url and url != "about:blank":
                        page = p
                        break
                if page:
                    break
            if not page:
                page = contexts[0].pages[0] if contexts and contexts[0].pages else await contexts[0].new_page()

            await progress_callback({"status": "navigating", "progress": 15, "message": "Menavigasi ke Marketplace Inbox..."})

            if "facebook.com/marketplace/inbox" not in page.url:
                try:
                    await page.goto("https://www.facebook.com/marketplace/inbox/", wait_until="domcontentloaded", timeout=60000)
                except Exception as e:
                    if "facebook.com" not in page.url:
                        raise e
                    print(f"DEBUG: Navigation timeout but landed on {page.url}, proceeding...")

            await progress_callback({"status": "waiting_load", "progress": 20, "message": "Menunggu halaman Facebook termuat..."})
            await page.wait_for_timeout(5000)

            if progress_callback:
                await progress_callback({"status": "extracting", "progress": 30, "message": "Membaca thread..."})
            raw_threads = await self._extract_all_threads_from_sidebar(page, progress_callback)

            if not raw_threads:
                if progress_callback:
                    await progress_callback({"status": "complete", "progress": 100, "message": "Tidak ada thread ditemukan"})
                return []

            if progress_callback:
                await progress_callback({"status": "saving", "progress": 70, "message": f"Menyimpan {len(raw_threads)} thread..."})
            await asyncio.to_thread(self._save_thread_metadata_only, account_id, raw_threads)

            if progress_callback:
                await progress_callback({"status": "complete", "progress": 100, "message": f"Sync {len(raw_threads)} thread selesai"})
            return raw_threads

        finally:
            try:
                await playwright.stop()
            except:
                pass

    def _save_thread_metadata_only(self, account_id: int, threads: List):
        """Save/update thread metadata without extracting individual messages."""
        with get_connection() as conn:
            cursor = conn.cursor()
            
            cursor.execute("SELECT thread_id FROM messages WHERE account_id = ? GROUP BY thread_id", (account_id,))
            existing_threads = {row[0] for row in cursor.fetchall()}
            
            for thread in threads:
                thread_id = thread.get('threadId') or thread.get('thread_id', '')
                if not thread_id:
                    continue
                
                buyer = thread.get('buyer', '')
                # Clean buyer name
                buyer = re.sub(r'(Belum dibaca|Unread|jam|minut|menit|hari|yesterday|today)', '', buyer, flags=re.I).strip()
                buyer = re.sub(r'\s+', ' ', buyer).strip()
                if not buyer or len(buyer) < 2:
                    buyer = "Unknown Buyer"
                    
                preview = thread.get('preview', '') or thread.get('allText', '')[:150]
                buyer_avatar = thread.get('buyer_avatar', '')
                listing_title = thread.get('listing', '')
                listing_price = thread.get('listing_price', '')
                listing_photo = thread.get('listing_photo', '')
                
                cursor.execute("SELECT id FROM messages WHERE account_id = ? AND thread_id = ? LIMIT 1", (account_id, thread_id))
                existing = cursor.fetchone()
                
                if existing:
                    cursor.execute("""
                        UPDATE messages SET 
                            buyer_name = ?,
                            content = ?,
                            buyer_avatar = ?,
                            listing_title = ?,
                            listing_price = ?,
                            listing_photo = ?,
                            timestamp = CURRENT_TIMESTAMP
                        WHERE account_id = ? AND thread_id = ?
                    """, (buyer, preview, buyer_avatar, listing_title, listing_price, listing_photo, account_id, thread_id))
                else:
                    cursor.execute("""
                        INSERT INTO messages 
                        (account_id, thread_id, buyer_name, content, direction, 
                         is_read, listing_title, listing_price, buyer_avatar, listing_photo)
                        VALUES (?, ?, ?, ?, 'incoming', 0, ?, ?, ?, ?)
                    """, (account_id, thread_id, buyer, preview, listing_title, listing_price, buyer_avatar, listing_photo))
            
            conn.commit()

    def get_threads(self, account_id: Optional[int] = None, marketplace_only: bool = True) -> List[Dict]:
        """Get all threads grouped by thread_id."""
        with get_connection() as conn:
            cursor = conn.cursor()
            
            # Filter out garbage data (entries with no valid buyer name or obviously corrupted data)
            agg_query = """
                SELECT
                    m.account_id,
                    m.thread_id,
                    COUNT(*) as msg_count,
                    SUM(CASE WHEN m.is_read = 0 THEN 1 ELSE 0 END) as unread_count,
                    MAX(m.timestamp) as last_msg_time,
                    GROUP_CONCAT(DISTINCT m.buyer_name) as buyers_raw,
                    MAX(m.listing_title) as listing_title,
                    MAX(m.listing_price) as listing_price,
                    MAX(m.listing_photo) as listing_photo,
                    MAX(m.buyer_avatar) as buyer_avatar,
                    MAX(m.fb_listing_id) as fb_listing_id
                FROM messages m
                WHERE 1=1
                  AND m.buyer_name NOT LIKE 'Belum dibaca%'
                  AND m.buyer_name NOT LIKE 'Transfer informasi%'
                  AND m.buyer_name NOT LIKE 'JUAL BELI%'
                  AND LENGTH(m.buyer_name) > 2
            """
            params = []
            if account_id:
                agg_query += " AND m.account_id = ?"
                params.append(account_id)
            agg_query += " GROUP BY m.account_id, m.thread_id"
            
            last_msg_query = """
                SELECT m1.thread_id, m1.buyer_name, m1.content as last_content
                FROM messages m1
                INNER JOIN (
                    SELECT thread_id, MAX(timestamp) as max_ts
                    FROM messages
                    WHERE 1=1
                      AND buyer_name NOT LIKE 'Belum dibaca%'
                      AND buyer_name NOT LIKE 'Transfer informasi%'
                      AND buyer_name NOT LIKE 'JUAL BELI%'
                      AND LENGTH(buyer_name) > 2
                """
            last_params = []
            if account_id:
                last_msg_query += " AND account_id = ?"
                last_params.append(account_id)
                last_msg_query += """
                    GROUP BY thread_id ) m2 ON m1.thread_id = m2.thread_id AND m1.timestamp = m2.max_ts
                """
            else:
                last_msg_query += " GROUP BY thread_id ) m2 ON m1.thread_id = m2.thread_id AND m1.timestamp = m2.max_ts"
            
            full_query = f"""
                SELECT
                    a.account_id,
                    a.thread_id,
                    a.msg_count,
                    a.unread_count,
                    a.last_msg_time,
                    l.buyer_name,
                    l.last_content,
                    a.listing_title,
                    a.listing_price,
                    a.listing_photo,
                    a.buyer_avatar,
                    a.fb_listing_id
                FROM ({agg_query}) a
                LEFT JOIN ({last_msg_query}) l ON a.thread_id = l.thread_id
                ORDER BY a.last_msg_time DESC
            """
            cursor.execute(full_query, params + last_params)
            rows = []
            for row in cursor.fetchall():
                d = dict(row)
                buyer_name = d.get('buyer_name', '') or ''
                if not buyer_name:
                    buyer_name = d.get('buyers_raw', '') or ''
                buyer_name = re.sub(r'(Belum dibaca|Unread|jam|minut|menit|hari|yesterday|today)', '', buyer_name, flags=re.I).strip()
                buyer_name = re.sub(r'\s+', ' ', buyer_name).strip()
                d['buyer_name'] = buyer_name
                d['buyers'] = buyer_name
                d['contents'] = d.pop('last_content', '') or ''
                d['last_message'] = d['contents']
                d['is_marketplace'] = bool(d.get('listing_title'))
                rows.append(d)
            if marketplace_only:
                rows = [r for r in rows if r['is_marketplace']]
            return rows

    def get_thread_messages(self, thread_id: str, account_id: Optional[int] = None) -> List[Dict]:
        """Get all messages for a thread."""
        with get_connection() as conn:
            cursor = conn.cursor()
            query = "SELECT * FROM messages WHERE thread_id = ?"
            params = [thread_id]
            if account_id:
                query += " AND account_id = ?"
                params.append(account_id)
            query += " ORDER BY timestamp ASC"
            cursor.execute(query, params)
            return [dict(row) for row in cursor.fetchall()]

    async def send_reply(self, account_id: int, thread_id: str, content: str) -> Dict:
        """Send a reply message to a thread via browser automation."""
        from app.services.cloak_manager import cloak_manager
        from playwright.async_api import async_playwright

        account = AccountService.get_by_id(account_id)
        if not account:
            return {"success": False, "error": f"Account {account_id} not found"}

        inst = cloak_manager.get_instance(account_id)
        if not inst or inst.status != "running":
            return {"success": False, "error": "Browser tidak berjalan untuk akun ini"}

        cdp_ws_url = inst.cdp_ws_url
        if not cdp_ws_url:
            await cloak_manager._update_cdp_url(inst)
            cdp_ws_url = inst.cdp_ws_url
        if not cdp_ws_url:
            return {"success": False, "error": "CDP URL tidak tersedia"}

        playwright = await async_playwright().start()
        try:
            browser = await playwright.chromium.connect_over_cdp(cdp_ws_url)
            contexts = browser.contexts
            if not contexts:
                return {"success": False, "error": "Tidak ada browser context"}

            page = contexts[0].pages[0] if contexts[0].pages else await contexts[0].new_page()

            if "facebook.com/marketplace/inbox" not in page.url:
                try:
                    await page.goto("https://www.facebook.com/marketplace/inbox/", wait_until="domcontentloaded", timeout=60000)
                except Exception as e:
                    if "facebook.com" not in page.url:
                        raise e
                    print(f"DEBUG: Navigation timeout but landed on {page.url}, proceeding...")
            await page.wait_for_timeout(2000)

            buyer_name = thread_id.replace("mp_", "")
            await page.evaluate("""(buyer) => {
                const buttons = Array.from(document.querySelectorAll('div[role="button"]'));
                const btn = buttons.find(b => {
                    const t = (b.innerText || b.textContent || '').toLowerCase();
                    return t.includes(buyer.toLowerCase());
                });
                if (btn) btn.click();
            }""", buyer_name)
            await page.wait_for_timeout(3000)

            await page.evaluate("""() => {
                const names = ['Kirim tanggapan', 'Balas', 'Kirim', 'Tulis pesan', 'ketuba', 'ketik pesan'];
                const candidates = Array.from(document.querySelectorAll('div[contenteditable="true"], [role="textbox"]'));
                const el = candidates.find(n => {
                    const t = (n.innerText || n.textContent || '').toLowerCase();
                    return names.some(name => t.includes(name));
                });
                if (el) el.click();
            }""")

            reply_selectors = [
                'div[contenteditable="true"][role="textbox"]',
                '[role="textbox"][contenteditable="true"]',
                '[aria-label*="Balas"][contenteditable="true"]',
                '[aria-label*="Kirim"][contenteditable="true"]',
                'div[contenteditable="true"]',
            ]

            reply_input = None
            for selector in reply_selectors:
                try:
                    el = page.locator(selector).first
                    if await el.is_visible(timeout=5000):
                        reply_input = el
                        break
                except Exception:
                    continue

            if not reply_input:
                return {"success": False, "error": "Input balasan tidak ditemukan"}

            await reply_input.click()
            await page.wait_for_timeout(400)
            await reply_input.fill(content)
            await page.wait_for_timeout(300)

            button_labels = ["Kirim tanggapan cepat", "Kirim tanggapan", "Kirim", "Send", "Balas"]
            send_clicked = False
            for label in button_labels:
                try:
                    btn = page.locator(f"//div[contains(@role,'button') and contains(., '{label}')]").first
                    if await btn.count() > 0 and await btn.is_visible(timeout=2000):
                        await btn.click()
                        send_clicked = True
                        break
                except Exception:
                    continue

            if not send_clicked:
                try:
                    await page.keyboard.press("Enter")
                except Exception:
                    pass

            await page.wait_for_timeout(2000)

            with get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    """INSERT INTO messages 
                    (account_id, thread_id, buyer_name, content, direction, timestamp, is_read)
                    VALUES (?, ?, 'Anda', ?, 'outgoing', CURRENT_TIMESTAMP, 1)""",
                    (account_id, thread_id, content)
                )
                conn.commit()

            return {"success": True, "message": "Balasan terkirim"}

        except Exception as e:
            print(f"DEBUG: send_reply error: {e}")
            return {"success": False, "error": str(e)}
        finally:
            try:
                await playwright.stop()
            except:
                pass


inbox_service = InboxService()
