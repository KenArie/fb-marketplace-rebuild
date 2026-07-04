"""
DOM Helpers - Utilities for extracting structured data from FB Marketplace DOM.
These are used by MirrorEngine to read live listing data via Playwright.

Updated for 2026 Facebook DOM structure where the selling page uses
div[role="button"][aria-label] cards instead of anchor links to /marketplace/item/.
"""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Optional, List, Any
import re
import logging
import asyncio
import hashlib

logger = logging.getLogger(__name__)


@dataclass
class RawListing:
    """Raw listing data extracted directly from the DOM."""
    fb_listing_id: Optional[str] = None    # from URL /marketplace/item/{id} or hash fallback
    title: str = ""
    price: str = ""
    price_int: int = 0
    status: str = "aktif"                  # aktif | terjual | menunggu | kedaluwarsa
    image_url: str = ""
    date_str: str = ""
    location: str = ""
    views: int = 0
    clicks: int = 0
    leads: int = 0
    listing_url: str = ""


def _parse_price_int(price_str: str) -> int:
    """Parse 'Rp1.200.000' -> 1200000."""
    digits = re.sub(r"[^0-9]", "", price_str)
    return int(digits) if digits else 0


# ─── Primary extraction: selling page cards ─────────────────────────────────

# NOTE: The JavaScript below is passed to page.evaluate() as a raw string.
# We use a separate constant to avoid any f-string escaping issues.

_EXTRACT_JS = """async () => {
    const listingsMap = new Map();

    const extractVisible = () => {
        const textSpans = document.querySelectorAll('span[dir="auto"]');

        for (const span of textSpans) {
            const spanText = span.textContent || span.innerText || '';
            if (!spanText.includes('Rp')) continue;

            // Found the price anchor! Go up until we find the row container
            // that contains the "Opsi lainnya" action button.
            let container = span;
            let foundContainer = false;
            for (let i = 0; i < 12; i++) {
                if (container.parentElement) {
                    container = container.parentElement;
                    if (container.querySelector('div[aria-label^="Opsi lainnya"]')) {
                        foundContainer = true;
                        break;
                    }
                }
            }
            if (!foundContainer) continue;

            const text = container.textContent || '';
            if (!text.includes('Rp')) continue;

            const lines = text.split('\\n').map(l => l.trim()).filter(Boolean);
            if (lines.length < 2) continue;

            let title = '';
            let price = '';
            for (let j = 0; j < lines.length; j++) {
                const l = lines[j];
                if (/^Rp[\\d.,]+$/.test(l)) {
                    price = l;
                    // Title is the line immediately before the price
                    if (j > 0) {
                        title = lines[j - 1];
                    }
                    break;
                }
            }
            if (!price || !title) continue;

            // Skip if title looks like a FB prompt/banner
            if (/^(Tips:|Perbarui|Lihat|Kategori)/i.test(title)) {
                // Try the line before that
                const priceIdx = lines.indexOf(price);
                if (priceIdx >= 2) {
                    title = lines[priceIdx - 2];
                } else {
                    continue;
                }
            }

            // Hash ID for uniqueness
            let hash = 0;
            const str = title + price;
            for (let i = 0; i < str.length; i++) {
                hash = ((hash << 5) - hash) + str.charCodeAt(i);
                hash = hash & hash;
            }
            const fbId = 'fb_' + Math.abs(hash).toString();

            // Status
            let status = 'aktif';
            const lowerText = text.toLowerCase();
            if (lowerText.includes('terjual')) status = 'terjual';
            else if (lowerText.includes('menunggu')) status = 'menunggu';
            else if (lowerText.includes('kedaluwarsa') || lowerText.includes('berakhir')) status = 'kedaluwarsa';

            // Image (look inside the container)
            let imageUrl = '';
            const imgs = container.querySelectorAll('img');
            for (const img of imgs) {
                if (img.src && img.src.startsWith('http') && !img.src.includes('data:image')) {
                    if (img.naturalWidth > 15 || img.width > 15 || img.src.includes('scontent')) {
                        imageUrl = img.src;
                        break;
                    }
                }
            }

            // Date
            let dateStr = '';
            const dateMatch = text.match(/Ditawarkan pada (\\d+\\/\\d+)/);
            if (dateMatch) dateStr = dateMatch[1];

            // Clicks & Leads
            let clicks = 0;
            const clickMatch = text.match(/(\\d+)\\s*klik/i);
            if (clickMatch) clicks = parseInt(clickMatch[1]) || 0;

            let leads = 0;
            const leadMatch = text.match(/(\\d+)\\s*(pesan|chat|prospek)/i);
            if (leadMatch) leads = parseInt(leadMatch[1]) || 0;

            let href = '';

            listingsMap.set(fbId, {
                fbId, title, price, status, imageUrl, dateStr, clicks, leads, href
            });
        }
    };

    // Initial extract before scrolling
    extractVisible();

    // If we found zero items, the page might not be the selling page.
    // Do a quick check and bail early instead of scrolling for 60 seconds.
    if (listingsMap.size === 0) {
        // Wait a moment and try once more
        await new Promise(r => setTimeout(r, 2000));
        extractVisible();
        if (listingsMap.size === 0) {
            // Genuinely no listings — return immediately
            return [];
        }
    }

    let currentHeight = document.body.scrollHeight;
    let stableRounds = 0;

    // Scroll loop - max 50 iterations
    for (let i = 0; i < 50; i++) {
        window.scrollBy(0, 1500);
        await new Promise(r => setTimeout(r, 1200));
        extractVisible();

        let newHeight = document.body.scrollHeight;
        if (newHeight === currentHeight) {
            stableRounds++;
            if (stableRounds >= 6) {
                break; // Stable for 6 rounds (~7.2s) = page is done
            }
        } else {
            stableRounds = 0;
            currentHeight = newHeight;
        }
    }

    window.scrollTo(0, 0);
    return Array.from(listingsMap.values());
}"""


async def extract_listings_from_page(page: Any) -> List[RawListing]:
    """
    Extract all listings from the current FB Marketplace selling page.
    Scrolls through the page to capture virtualized elements.
    """
    try:
        raw = await page.evaluate(_EXTRACT_JS)

        listings = []
        for r in raw:
            lst = RawListing(
                fb_listing_id=r.get("fbId"),
                title=r.get("title", ""),
                price=r.get("price", ""),
                price_int=_parse_price_int(r.get("price", "")),
                status=r.get("status", "aktif"),
                image_url=r.get("imageUrl", ""),
                date_str=r.get("dateStr", ""),
                clicks=r.get("clicks", 0),
                leads=r.get("leads", 0),
                listing_url=r.get("href", ""),
            )
            listings.append(lst)

        logger.info(f"Extracted {len(listings)} listings from page")
        return listings

    except Exception as e:
        logger.error(f"Error extracting listings from DOM: {e}")
        return []


async def extract_listing_insights(page: Any, listing_card: Any) -> dict:
    """Extract insight data (views/clicks/leads) from an open listing detail page."""
    try:
        insights = await page.evaluate("""
        (card) => {
            const text = card ? card.innerText : document.body.innerText;
            const result = { views: 0, clicks: 0, leads: 0 };
            
            const viewMatch = text.match(/(\\d[\\d.,]*)\\s*(kali dilihat|tayangan|views)/i);
            if (viewMatch) result.views = parseInt(viewMatch[1].replace(/[.,]/g, '')) || 0;
            
            const clickMatch = text.match(/(\\d[\\d.,]*)\\s*(klik|click)/i);
            if (clickMatch) result.clicks = parseInt(clickMatch[1].replace(/[.,]/g, '')) || 0;
            
            const leadMatch = text.match(/(\\d[\\d.,]*)\\s*(pesan|chat|lead)/i);
            if (leadMatch) result.leads = parseInt(leadMatch[1].replace(/[.,]/g, '')) || 0;
            
            return result;
        }
        """, listing_card)
        return insights
    except Exception as e:
        logger.error(f"Error extracting insights: {e}")
        return {"views": 0, "clicks": 0, "leads": 0}


# ─── Find card by ID (for action relay) ─────────────────────────────────────

_FIND_CARD_JS_TEMPLATE = """() => {{
    const targetId = "{fb_listing_id}";
    const textSpans = document.querySelectorAll('span[dir="auto"]');
    for (const span of textSpans) {{
        const spanText = span.textContent || span.innerText || '';
        if (!spanText.includes('Rp')) continue;

        let container = span;
        let foundContainer = false;
        for (let i = 0; i < 12; i++) {{
            if (container.parentElement) {{
                container = container.parentElement;
                if (container.querySelector('div[aria-label^="Opsi lainnya"]')) {{
                    foundContainer = true;
                    break;
                }}
            }}
        }}
        if (!foundContainer) continue;

        const text = container.textContent || '';
        if (!text.includes('Rp')) continue;

        const lines = text.split('\\n').map(l => l.trim()).filter(Boolean);
        if (lines.length < 2) continue;

        let title = '';
        let price = '';
        for (let j = 0; j < lines.length; j++) {{
            const l = lines[j];
            if (/^Rp[\\d.,]+$/.test(l)) {{
                price = l;
                if (j > 0) {{
                    title = lines[j - 1];
                }}
                break;
            }}
        }}
        if (!price || !title) continue;

        let hash = 0;
        const str = title + price;
        for (let i = 0; i < str.length; i++) {{
            hash = ((hash << 5) - hash) + str.charCodeAt(i);
            hash = hash & hash;
        }}
        const fbId = 'fb_' + Math.abs(hash).toString();

        if (fbId === targetId) {{
            return container;
        }}
    }}
    return null;
}}"""


async def find_listing_card_by_id(page: Any, fb_listing_id: str) -> Optional[Any]:
    """
    Find a listing card element on the selling page by its FB listing ID hash.
    Since FB removed unique hrefs from the selling page cards, we recalculate 
    the title+price hash to find the matching card.
    """
    try:
        js_code = _FIND_CARD_JS_TEMPLATE.format(fb_listing_id=fb_listing_id)
        handle = await page.evaluate_handle(js_code)
        
        # Check if handle actually points to an element
        val = await handle.json_value()
        if val is None:
            return None
            
        return handle
    except Exception as e:
        logger.error(f"Error finding card for listing {fb_listing_id}: {e}")
        return None
