"""
Mirror Router - API endpoints for the Full Mirroring Architecture.

Endpoints:
  GET  /api/mirror/listings        - Get live listings from browser DOM
  POST /api/mirror/action          - Execute action on a listing (sold/pending/refresh/delete)
  GET  /listings-mirror            - Page: Mirror listings view (Phase 1)
  WS   /ws/mirror/{account_id}     - WebSocket: real-time mirror updates
"""
from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from typing import Optional
import asyncio

from app.templates_config import templates
from app.services.account_service import AccountService
from app.services.mirror.mirror_engine import mirror_engine
from app.services.mirror.action_relay import action_relay
from app.services.mirror.ws_mirror import ws_mirror
from app.services.ws_manager import log_info, log_error

router = APIRouter(prefix="/api/mirror", tags=["mirror"])


# ─── DEBUG: DOM diagnostic ───────────────────────────────────────────────────

@router.get("/debug/dom")
async def debug_dom(account_id: int):
    """Temporary debug endpoint to see what's actually in the browser DOM."""
    try:
        page = await mirror_engine.navigate_to_selling(account_id)
        result = await page.evaluate("""() => {
            const allSpans = document.querySelectorAll('span[dir="auto"]');
            const rpSpans = [];
            for (const s of allSpans) {
                const t = s.textContent || '';
                if (t.includes('Rp')) {
                    rpSpans.push(t.substring(0, 80));
                }
            }
            const opsiButtons = document.querySelectorAll('div[aria-label^="Opsi lainnya"]');
            const bodyText = document.body.textContent || '';
            return {
                url: window.location.href,
                totalSpans: allSpans.length,
                rpSpanCount: rpSpans.length,
                rpSpanSamples: rpSpans.slice(0, 10),
                opsiButtonCount: opsiButtons.length,
                hasDitawarkan: bodyText.includes('Ditawarkan'),
                hasTerjual: bodyText.includes('Terjual'),
                hasRp: bodyText.includes('Rp'),
                bodySnippet: bodyText.substring(0, 1000)
            };
        }""")
        return result
    except Exception as e:
        return {"error": str(e)}


# ─── Data Models ────────────────────────────────────────────────────────────

class ActionRequest(BaseModel):
    account_id: int
    action: str               # "sold" | "pending" | "refresh" | "delete"
    fb_listing_id: str
    listing_title: Optional[str] = ""


# ─── API: Live Listings ──────────────────────────────────────────────────────

@router.get("/listings")
async def get_mirror_listings(account_id: int, force_refresh: bool = False):
    """
    Return live listings read directly from the FB DOM.
    No database involved — browser is the source of truth.
    """
    listings = await mirror_engine.get_listings(account_id, force_refresh=force_refresh)
    return {
        "account_id": account_id,
        "count": len(listings),
        "listings": [
            {
                "fb_listing_id": lst.fb_listing_id,
                "title": lst.title,
                "price": lst.price,
                "price_int": lst.price_int,
                "status": lst.status,
                "image_url": lst.image_url,
                "listing_url": lst.listing_url,
            }
            for lst in listings
        ],
    }


# ─── API: Execute Action ─────────────────────────────────────────────────────

@router.post("/action")
async def execute_action(req: ActionRequest):
    """
    Execute an action (sold/pending/refresh/delete) on a specific listing.
    Uses positive identification and DOM verification.
    """
    if req.action not in ("sold", "pending", "refresh", "delete"):
        raise HTTPException(status_code=400, detail=f"Invalid action: {req.action}")

    log_info(
        f"account_{req.account_id}",
        f"Mirror action: {req.action} on {req.fb_listing_id} ({req.listing_title})",
        "mirror_router"
    )

    result = await action_relay.execute(
        account_id=req.account_id,
        action=req.action,
        fb_listing_id=req.fb_listing_id,
        listing_title=req.listing_title or "",
    )

    return {
        "success": result.success,
        "verified": result.verified,
        "new_status": result.new_status,
        "error": result.error,
        "message": result.message,
    }


# ─── API: Fleet Health Status ────────────────────────────────────────────────

@router.get("/fleet/status")
async def fleet_status():
    """
    Return health status for all browser instances managed by the fleet.
    Used by the health check dashboard.
    """
    from app.services.mirror.browser_fleet import browser_fleet
    return {
        "fleet": browser_fleet.get_fleet_status(),
        "total": len(browser_fleet.instances),
        "running": sum(1 for i in browser_fleet.instances.values() if i.status == "running"),
        "error": sum(1 for i in browser_fleet.instances.values() if i.status == "error"),
        "circuit_open": sum(1 for i in browser_fleet.instances.values() if i.circuit_open),
    }


@router.post("/fleet/restart/{account_id}")
async def fleet_restart(account_id: int):
    """Force restart a browser instance (resets circuit breaker)."""
    from app.services.mirror.browser_fleet import browser_fleet
    inst = await browser_fleet.restart_browser(account_id)
    if inst is None:
        raise HTTPException(status_code=404, detail=f"Account {account_id} not in fleet")
    return {"ok": True, "account_id": account_id, "status": inst.status}


# ─── API: HTMX Partial (listings grid) ──────────────────────────────────────

@router.get("/listings/fragment", response_class=HTMLResponse)
async def get_listings_fragment(request: Request, account_id: int, status: str = "", force_refresh: bool = False):
    """
    HTMX partial: returns the listings grid HTML for a specific account.
    """
    listings = await mirror_engine.get_listings(account_id, force_refresh=force_refresh)

    # Filter by status if requested
    if status:
        listings = [lst for lst in listings if lst.status == status]

    return templates.TemplateResponse(
        request,
        "partials/mirror_grid.html",
        {"listings": listings, "account_id": account_id},
    )

@router.get("/inbox/fragment", response_class=HTMLResponse)
async def get_inbox_fragment(request: Request, account_id: int, force_refresh: bool = False):
    """
    HTMX partial: returns the inbox threads HTML for a specific account.
    """
    threads = await mirror_engine.get_inbox_threads(account_id)

    return templates.TemplateResponse(
        request,
        "partials/mirror_inbox.html",
        {"threads": threads, "account_id": account_id},
    )


# ─── WebSocket: Real-time Updates ───────────────────────────────────────────

@router.websocket("/ws/{account_id}")
async def ws_mirror_endpoint(websocket: WebSocket, account_id: int):
    """
    WebSocket connection for real-time mirror updates for an account.
    Sends JSON events when listings change.
    """
    await websocket.accept()
    ws_mirror.start_monitoring(account_id)
    
    try:
        while True:
            # Keep connection alive; actual events pushed via ws_manager.broadcast
            await asyncio.sleep(30)
            await websocket.send_json({"event": "ping", "account_id": account_id})
    except WebSocketDisconnect:
        pass
    except Exception as e:
        log_error(f"account_{account_id}", f"WS mirror disconnect: {e}", "mirror_router")
