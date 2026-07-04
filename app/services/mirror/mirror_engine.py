"""
Mirror Engine - Core of the Full Mirroring Architecture.
Reads live listing data directly from the browser DOM via Playwright.
No database involved for live data — browser is the source of truth.
"""
from __future__ import annotations
import asyncio
import logging
from typing import Dict, List, Optional, Any

from app.services.mirror.dom_helpers import RawListing, extract_listings_from_page
from app.services.ws_manager import log_info, log_warning, log_error

logger = logging.getLogger(__name__)

# Short-lived cache to avoid hammering the browser on every request
_CACHE_TTL_SEC = 5
_listing_cache: Dict[int, tuple] = {}  # account_id -> (timestamp, List[RawListing])


class MirrorEngine:
    """
    Provides live listing data by reading the FB Marketplace DOM directly.
    
    Usage:
        engine = MirrorEngine()
        listings = await engine.get_listings(account_id=17)
    """

    def __init__(self):
        self._fleet = None  # Lazy import to avoid circular deps

    def _get_fleet(self):
        if self._fleet is None:
            from app.services.mirror.browser_fleet import browser_fleet
            self._fleet = browser_fleet
        return self._fleet

    async def _get_page(self, account_id: int) -> Any:
        """Get the active Playwright page for an account's browser context."""
        fleet = self._get_fleet()
        inst = fleet.instances.get(account_id)
        if not inst or inst.status != "running":
            raise RuntimeError(f"Browser not running for account {account_id}")
        if not inst.browser_context:
            raise RuntimeError(f"No browser context for account {account_id}")

        pages = inst.browser_context.pages
        if not pages:
            page = await inst.browser_context.new_page()
        else:
            page = pages[0]
        return page

    async def navigate_to_selling(self, account_id: int) -> Any:
        """Navigate to the FB Marketplace selling page for an account."""
        page = await self._get_page(account_id)
        current_url = page.url
        selling_url = "https://www.facebook.com/marketplace/you/selling/"

        if "marketplace/you/selling" not in current_url:
            log_info(
                f"account_{account_id}",
                f"Navigating to selling page for account {account_id}",
                "mirror_engine"
            )
            try:
                # Use networkidle to ensure page is fully settled before evaluate
                await page.goto(selling_url, wait_until="networkidle", timeout=45000)
            except Exception:
                # Fallback: domcontentloaded is enough for DOM access
                try:
                    await page.goto(selling_url, wait_until="domcontentloaded", timeout=30000)
                except Exception as e:
                    log_warning(f"account_{account_id}", f"Navigation failed: {e}", "mirror_engine")

            # Extra settle time to prevent "Execution context destroyed" during evaluate
            await asyncio.sleep(2)

            # Wait for listing cards (optional — don't fail if not found)
            try:
                await page.wait_for_selector(
                    'a[href*="/marketplace/item/"]',
                    timeout=10000
                )
            except Exception:
                log_warning(
                    f"account_{account_id}",
                    "Timeout waiting for listing cards — page may still be loading or no listings",
                    "mirror_engine"
                )

        return page

    async def get_listings(
        self, account_id: int, force_refresh: bool = False
    ) -> List[RawListing]:
        """
        Return live listings for an account by reading the FB DOM directly.
        
        Data flow:
            Dashboard request
                → navigate to marketplace/you/selling/
                → evaluate() JS to extract all listing cards
                → return List[RawListing]  (no DB write for display data)

        Args:
            account_id: The account whose browser to read.
            force_refresh: Skip the 5-second cache and re-read from DOM.
        
        Returns:
            List of RawListing objects, always fresh from the browser.
        """
        import time

        # Check cache
        if not force_refresh and account_id in _listing_cache:
            ts, cached = _listing_cache[account_id]
            if time.time() - ts < _CACHE_TTL_SEC:
                logger.debug(f"Cache hit for account {account_id}")
                return cached

        try:
            page = await self.navigate_to_selling(account_id)

            # Let any lazy-loaded cards settle
            await asyncio.sleep(1)

            listings = await extract_listings_from_page(page)

            # Only cache non-empty results — never cache failures
            if listings:
                _listing_cache[account_id] = (time.time(), listings)
            else:
                # Don't overwrite good cache with empty result
                logger.warning(f"Extraction returned 0 listings for account {account_id}, not caching")

            log_info(
                f"account_{account_id}",
                f"Mirror: got {len(listings)} live listings for account {account_id}",
                "mirror_engine"
            )
            return listings

        except Exception as e:
            log_error(
                f"account_{account_id}",
                f"MirrorEngine.get_listings failed for account {account_id}: {e}",
                "mirror_engine"
            )
            # On error, return cached data if available (don't invalidate good cache)
            if account_id in _listing_cache:
                _, cached = _listing_cache[account_id]
                if cached:  # Only return non-empty cache
                    return cached
            return []

    async def get_listing_by_id(
        self, account_id: int, fb_listing_id: str
    ) -> Optional[RawListing]:
        """Return a single listing by its FB listing ID."""
        listings = await self.get_listings(account_id, force_refresh=True)
        for lst in listings:
            if lst.fb_listing_id == fb_listing_id:
                return lst
        return None

    def invalidate_cache(self, account_id: int):
        """Invalidate the cache for an account after an action."""
        _listing_cache.pop(account_id, None)

    async def navigate_to_inbox(self, account_id: int) -> Any:
        """Navigate to the FB Marketplace inbox page for an account."""
        page = await self._get_page(account_id)
        current_url = page.url
        inbox_url = "https://www.facebook.com/marketplace/inbox/"

        if "marketplace/inbox" not in current_url:
            log_info(
                f"account_{account_id}",
                f"Navigating to inbox page for account {account_id}",
                "mirror_engine"
            )
            try:
                await page.goto(inbox_url, wait_until="networkidle", timeout=45000)
            except Exception:
                try:
                    await page.goto(inbox_url, wait_until="domcontentloaded", timeout=30000)
                except Exception as e:
                    log_warning(f"account_{account_id}", f"Navigation failed: {e}", "mirror_engine")

            await asyncio.sleep(2)
        return page

    async def get_inbox_threads(self, account_id: int) -> List[dict]:
        """
        Return live inbox threads for an account by reading the FB DOM directly.
        """
        try:
            page = await self.navigate_to_inbox(account_id)
            await asyncio.sleep(1)

            # Ensure Marketplace section is active in sidebar
            try:
                mp_btn = page.locator('[role="button"][aria-label*="Marketplace"], [role="button"][aria-label*="Market"]').first
                if await mp_btn.is_visible():
                    await mp_btn.click()
                    await page.wait_for_timeout(1000)
            except:
                pass

            raw_threads = await page.evaluate("""() => {
                const threads = [];
                const buttons = Array.from(document.querySelectorAll('div[role="button"]'));
                for (const btn of buttons) {
                    try {
                        const text = (btn.innerText || btn.textContent || '').trim();
                        const rect = btn.getBoundingClientRect();
                        if (!text || text.length < 4) continue;
                        if (rect.width < 500 || rect.width > 900 || rect.height < 50 || rect.height > 150) continue;

                        const lines = text.split(/\\n/).map(l => l.trim()).filter(Boolean);
                        if (lines.length === 0) continue;
                        const first = lines[0];
                        if (/Lihat semua|Kategori|Marketplace|Belum dibaca|JUAL BELI|Transfer/i.test(first)) continue;
                        
                        let buyer = first;
                        const parts = first.split(' · ').map(s => s.trim()).filter(Boolean);
                        if (parts.length >= 2) {
                            buyer = parts[0];
                        }
                        
                        let unread = text.includes('Belum dibaca') || text.includes('Unread') || btn.querySelector('[aria-label*="Unread"]') !== null;
                        let last_msg = lines.length > 1 ? lines[1] : '';
                        
                        // Clean buyer name
                        buyer = buyer.replace(/(Belum dibaca|Unread)/ig, '').trim();
                        
                        let threadId = 'mp_' + Array.from(new TextEncoder().encode(buyer + last_msg)).reduce((h, c) => (((h << 5) - h) + c) | 0, 0).toString(16);

                        threads.push({
                            thread_id: threadId,
                            buyer_name: buyer,
                            last_message: last_msg,
                            is_unread: unread,
                            preview: text.slice(0, 100)
                        });
                    } catch (e) {}
                }
                return threads;
            }""")
            
            # Deduplicate by buyer name
            seen = set()
            deduped = []
            for t in raw_threads:
                b = t['buyer_name'].lower()
                if b not in seen:
                    seen.add(b)
                    deduped.append(t)
            
            return deduped
        except Exception as e:
            log_error(
                f"account_{account_id}",
                f"MirrorEngine.get_inbox_threads failed for account {account_id}: {e}",
                "mirror_engine"
            )
            return []


# Singleton
mirror_engine = MirrorEngine()
