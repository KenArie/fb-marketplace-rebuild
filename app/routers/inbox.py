from fastapi import APIRouter, HTTPException, Query, Request, BackgroundTasks
from fastapi.responses import JSONResponse
from typing import List, Optional
import asyncio
from datetime import datetime
from app.services.inbox_service import inbox_service
from app.services.account_service import AccountService
from app.services.ws_manager import ws_manager
from app.database import get_connection
from app.templates_config import templates


router = APIRouter(prefix="/api/inbox", tags=["inbox"])


async def _run_scrape_async(account_id: int):
    """Run inbox scrape in background, broadcasting progress via WebSocket."""
    channel = f"inbox_scrape_{account_id}"

    async def _run():
        async def progress_callback(event):
            await ws_manager.broadcast_event(channel, event)

        try:
            await inbox_service.scrape_inbox(account_id, progress_callback)
            await ws_manager.broadcast_event(channel, {"status": "complete", "progress": 100, "message": "Inbox scraping completed"})
        except Exception as e:
            await ws_manager.broadcast_event(channel, {"status": "error", "progress": 0, "message": str(e)})

    asyncio.create_task(_run())


async def _run_sync_async(account_id: int):
    """Run inbox sync in background, broadcasting progress via WebSocket."""
    channel = f"inbox_sync_{account_id}"

    async def _run():
        async def progress_callback(event):
            await ws_manager.broadcast_event(channel, event)

        try:
            await inbox_service.sync_inbox(account_id, progress_callback)
            await ws_manager.broadcast_event(channel, {"status": "complete", "progress": 100, "message": "Inbox sync completed"})
        except Exception as e:
            await ws_manager.broadcast_event(channel, {"status": "error", "progress": 0, "message": str(e)})

    asyncio.create_task(_run())


def _fetch_account_stats_sync():
    """Sync helper to fetch account stats from database."""
    from app.services.cloak_manager import cloak_manager
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id, name, status FROM accounts")
        accounts = [dict(row) for row in cursor.fetchall()]

    result = []
    for acc in accounts:
        aid = acc["id"]
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT COUNT(DISTINCT thread_id) as thread_count,
                       SUM(CASE WHEN is_read = 0 THEN 1 ELSE 0 END) as unread_count,
                       MAX(timestamp) as last_message_time
                FROM messages WHERE account_id = ?
            """, (aid,))
            stats = dict(cursor.fetchone())

        # Check if browser is running (account is logged in)
        inst = cloak_manager.get_instance(aid)
        is_logged_in = inst is not None and inst.status == "running"

        result.append({
            "account_id": aid,
            "account_name": acc["name"],
            "account_status": acc["status"],
            "is_logged_in": is_logged_in,
            "thread_count": stats.get("thread_count", 0) or 0,
            "unread_count": stats.get("unread_count", 0) or 0,
            "last_scraped": stats.get("last_message_time"),
        })
    return result


def _fetch_leads_sync(account_id: Optional[int] = None):
    """Sync helper to fetch leads from database."""
    with get_connection() as conn:
        cursor = conn.cursor()
        query = """
            SELECT m.*, 
                   COALESCE(m.listing_title, l.title) as listing_title,
                   COALESCE(m.fb_listing_id, l.fb_listing_id) as fb_listing_id
            FROM messages m
            LEFT JOIN listings l ON m.fb_listing_id = l.fb_listing_id 
                AND m.account_id = l.account_id
            WHERE 1=1
        """
        params = []
        if account_id:
            query += " AND m.account_id = ?"
            params.append(account_id)
        query += " ORDER BY m.timestamp DESC LIMIT 100"
        cursor.execute(query, params)
        return [dict(row) for row in cursor.fetchall()]


def _mark_thread_read_sync(thread_id: str, account_id: int):
    """Sync helper to mark all messages in a thread as read."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT 1 FROM messages WHERE thread_id = ? AND account_id = ? LIMIT 1", (thread_id, account_id))
        if not cursor.fetchone():
            raise HTTPException(status_code=404, detail="Thread not found for this account")
        cursor.execute("UPDATE messages SET is_read = 1 WHERE thread_id = ? AND account_id = ?", (thread_id, account_id))
        conn.commit()
        return {"success": True, "updated": cursor.rowcount}


def _verify_thread_sync(thread_id: str, account_id: int):
    """Sync helper to verify thread belongs to account."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT 1 FROM messages WHERE thread_id = ? AND account_id = ? LIMIT 1", (thread_id, account_id))
        return cursor.fetchone() is not None


# --- Sync endpoints (run on FastAPI threadpool, event loop stays free) ---

@router.get("")
def get_threads(
    account_id: Optional[int] = Query(None),
    marketplace_only: bool = Query(False),
    sort_by: str = Query("newest")  # newest | unread | name
):
    """Get all inbox threads with account info."""
    threads = inbox_service.get_threads(account_id=account_id, marketplace_only=marketplace_only)
    # Enrich with account info
    enriched = []
    for t in threads:
        acc = AccountService.get_by_id(t.get("account_id"))
        enriched.append({
            **t,
            "account_name": acc.name if acc else "unknown",
            "account_status": acc.status if acc else "stopped",
        })
    # Sort
    if sort_by == "unread":
        enriched.sort(key=lambda x: x.get("unread_count", 0), reverse=True)
    elif sort_by == "name":
        enriched.sort(key=lambda x: (x.get("buyers") or "").lower())
    else:  # newest (default)
        enriched.sort(key=lambda x: x.get("last_msg_time") or "", reverse=True)
    return enriched


@router.get("/account-stats")
def get_account_stats():
    """Get per-account inbox stats: thread count, unread count, last scraped."""
    return _fetch_account_stats_sync()


@router.get("/account-stats/fragment")
def get_account_stats_fragment(request: Request):
    """HTMX fragment for inbox account tabs."""
    accounts = _fetch_account_stats_sync()
    return templates.TemplateResponse(
        request,
        "partials/inbox_account_tabs.html",
        {"accounts": accounts}
    )


@router.get("/thread/{thread_id}")
def get_thread_messages(thread_id: str, account_id: Optional[int] = Query(None)):
    """Get all messages for a specific thread."""
    messages = inbox_service.get_thread_messages(thread_id, account_id)
    return {"thread_id": thread_id, "messages": messages, "count": len(messages)}


@router.get("/scrape")
async def scrape_inbox(account_id: int = Query(...)):
    """Start scraping inbox for an account.
    Returns JSON immediately; progress broadcast via WebSocket channel `inbox_scrape_{account_id}`.
    """
    channel = f"inbox_scrape_{account_id}"
    _run_scrape_async(account_id)
    return JSONResponse({
        "status": "started",
        "channel": channel,
        "message": f"Inbox scraping started for account {account_id}. Subscribe to WS channel '{channel}' for progress."
    })


@router.get("/sync")
async def sync_inbox(account_id: int = Query(...)):
    """Lightweight sync: only thread metadata from sidebar (no message extraction).

    Much faster than /scrape - use for auto-refresh and periodic updates.
    Returns JSON immediately; progress broadcast via WebSocket channel `inbox_sync_{account_id}`.
    """
    channel = f"inbox_sync_{account_id}"
    _run_sync_async(account_id)
    return JSONResponse({
        "status": "started",
        "channel": channel,
        "message": f"Inbox sync started for account {account_id}. Subscribe to WS channel '{channel}' for progress."
    })


@router.get("/leads")
def get_leads(account_id: Optional[int] = Query(None)):
    """Get marketplace leads with listing matching."""
    return _fetch_leads_sync(account_id)


@router.post("/mark-read")
async def mark_thread_read(thread_id: str, account_id: int = Query(...)):
    """Mark all messages in a thread as read. Uses action executor (mirror/fallback)."""
    from app.services.inbox_action_executor import inbox_action_executor
    try:
        result = await inbox_action_executor.execute_action(
            account_id=account_id,
            thread_id=thread_id,
            action="mark_read"
        )
        if result.get("success"):
            return {"success": True, "updated": result.get("updated", 0), "executor": result.get("executor", "unknown")}
        else:
            raise HTTPException(status_code=500, detail=result.get("error", "Mark read failed"))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/reply")
async def reply_to_thread(
    thread_id: str,
    account_id: int = Query(...),
    content: str = Query(...)
):
    """Send a reply to a thread using inbox action executor (mirror/fallback)."""
    from app.services.inbox_action_executor import inbox_action_executor

    result = await inbox_action_executor.execute_action(
        account_id=account_id,
        thread_id=thread_id,
        action="reply",
        content=content
    )
    if result.get("success"):
        return {"success": True, "executor": result.get("executor", "unknown")}
    else:
        raise HTTPException(status_code=500, detail=result.get("error", "Reply failed"))


@router.post("/open-fb")
async def open_fb_thread(
    thread_id: str = Query(...),
    account_id: int = Query(...)
):
    """Open the thread URL in the account's CloakBrowser on a physical display."""
    from app.services.cloak_manager import cloak_manager
    from app.services.account_service import AccountService
    import asyncio

    account = await asyncio.to_thread(AccountService.get_by_id, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")

    target_url = f"https://www.facebook.com/marketplace/inbox/?thread_id={thread_id}"

    proxy_config = {}
    if account.proxy_type != "none" and account.proxy_host:
        proxy_config = {
            "type": account.proxy_type,
            "host": account.proxy_host,
            "port": account.proxy_port,
            "username": account.proxy_username,
            "password": account.proxy_password,
        }

    try:
        inst = cloak_manager.get_instance(account_id)
        # If the browser is running, and it was started with background=True (which is the default for Xvfb on linux),
        # the user won't be able to see it. We should restart it with background=False.
        # But `inst` doesn't track `background` explicitly. 
        # The safest approach is to restart it to ensure it's visible if it wasn't.
        # Let's just always restart it in foreground for this action, since the user explicitly requested to view it.
        # Wait, if we restart it, we need to stop it first if it's running.
        if inst and inst.status == "running":
            await cloak_manager.stop_browser(account_id)

        inst = await cloak_manager.start_browser(
            account_id=account.id,
            account_name=account.name,
            cdp_port=account.cdp_port,
            profile_path=account.cloak_profile_path,
            proxy_config=proxy_config if proxy_config.get("host") else None,
            initial_url=target_url,
            background=False  # Visible window
        )
        account.status = inst.status
        account.health_score = inst.health_score
        await asyncio.to_thread(AccountService.update, account)

        return {"success": True, "message": "Browser started and navigated to thread"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to open browser: {str(e)}")


@router.post("/refresh-thread")
def refresh_thread(thread_id: str, account_id: int = Query(...)):
    """Refresh messages for a specific thread. Account-scoped."""
    # Verify thread belongs to this account
    thread_exists = _verify_thread_sync(thread_id, account_id)
    if not thread_exists:
        raise HTTPException(status_code=404, detail="Thread not found for this account")

    messages = inbox_service.get_thread_messages(thread_id, account_id)
    return {"thread_id": thread_id, "messages": messages, "count": len(messages)}


@router.get("/fragment")
def inbox_fragment(
    request: Request,
    account_id: Optional[int] = Query(None),
    marketplace_only: bool = Query(False)
):
    """HTMX fragment for inbox thread list."""
    threads = inbox_service.get_threads(account_id=account_id, marketplace_only=marketplace_only)
    return templates.TemplateResponse(
        request,
        "partials/inbox_threads.html",
        {"threads": threads, "account_id": account_id}
    )


# --- SSE batch endpoints (must stay async) ---

@router.post("/scrape-batch")
def scrape_batch(
    background_tasks: BackgroundTasks,
    account_ids: List[int] = Query(...),
    max_concurrent: int = Query(2, ge=1, le=5)
):
    """
    Scrape multiple accounts with concurrency limit.
    Returns JSON immediately; progress broadcast via WebSocket channel `inbox_scrape_batch`.
    """
    from app.services.account_service import AccountService
    
    channel = "inbox_scrape_batch"
    total = len(account_ids)
    results = {}
    errors = {}
    
    async def run_batch():
        sem = asyncio.Semaphore(max_concurrent)
        completed = 0
        
        async def run_one(aid: int):
            nonlocal completed
            acc = await asyncio.to_thread(AccountService.get_by_id, aid)
            if not acc:
                errors[aid] = "Account not found"
                completed += 1
                await ws_manager.broadcast_event(channel, {
                    "accounts": {"total": total, "completed": completed, "current": aid, "current_name": None, "results": results, "errors": errors},
                    "overall_progress": int((completed/total)*100)
                })
                return
            
            account_name = acc.name
            async with sem:
                await ws_manager.broadcast_event(channel, {
                    "accounts": {"total": total, "completed": completed, "current": aid, "current_name": account_name, "results": results, "errors": errors},
                    "overall_progress": int((completed/total)*100)
                })
                
                async def batch_cb(event):
                    await ws_manager.broadcast_event(channel, {
                        "accounts": {"total": total, "completed": completed, "current": aid, "current_name": account_name, "results": results, "errors": errors},
                        "overall_progress": int((completed/total)*100),
                        "current_account_progress": event
                    })
                
                try:
                    await inbox_service.scrape_inbox(aid, batch_cb)
                    results[aid] = {"status": "success", "account_name": account_name}
                except Exception as e:
                    results[aid] = {"status": "error", "account_name": account_name, "error": str(e)}
                
                completed += 1
                await ws_manager.broadcast_event(channel, {
                    "accounts": {"total": total, "completed": completed, "current": aid, "current_name": account_name, "results": results, "errors": errors},
                    "overall_progress": int((completed/total)*100)
                })
        
        tasks = [asyncio.create_task(run_one(aid)) for aid in account_ids]
        await asyncio.gather(*tasks)
        await ws_manager.broadcast_event(channel, {
            "accounts": {"total": total, "completed": total, "results": results, "errors": errors},
            "overall_progress": 100
        })
    
    background_tasks.add_task(run_batch)
    return JSONResponse({
        "status": "started",
        "channel": channel,
        "total_accounts": total,
        "message": f"Batch scrape started for {total} accounts. Subscribe to WS channel '{channel}' for progress."
    })
