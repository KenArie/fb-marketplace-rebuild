import os
import sys
import time
from contextlib import asynccontextmanager
from dataclasses import asdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import FastAPI, Request, Query
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.gzip import GZipMiddleware
import asyncio
import json
from fastapi.websockets import WebSocket, WebSocketDisconnect

from app.database import init_db, get_connection
from app.routers import accounts, upload, listings, inbox, scheduler, photos, ai_tools, telegram, self_healing, streaming, apps, mirror
from app.services.account_service import AccountService
from app.services.ws_manager import ws_manager, log_info, log_success, log_warning, log_error
from app.services.cloak_manager import cloak_manager
from app.services.mirror.browser_fleet import browser_fleet
from app.services.mirror.ws_mirror import ws_mirror
from app.services.listing_service import listing_service
from app.models.listing import ListingPeriod
from app.templates_config import templates

PAGES = ["dashboard", "accounts", "upload", "listings", "reports", "inbox", "streaming",
         "photos", "ai_tools", "maintenance", "scheduler", "settings", "skills", "telegram", "apps"]


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    # Test log entries
    log_info("system", "Server started", "startup")
    log_success("system", "Database initialized", "startup")
    # Mulai auto-recovery & background tasks
    await browser_fleet.start()
    await ws_mirror.start()
    log_info("system", "Facebook Marketplace Dashboard started", "startup")
    # Start Telegram bot polling if enabled
    from app.services.telegram_service import get_telegram_service
    ts = get_telegram_service()
    if ts.settings.get("enabled"):
        await ts.start_polling()
        log_info("system", "Telegram bot polling started", "startup")
    # Initialize self-healing service and recover crashed tasks
    from app.services.self_healing_service import self_healing_service
    await self_healing_service.recover_crashed_tasks()
    log_info("system", "Self-healing service initialized", "startup")
    # Start WebSocket heartbeat loop
    asyncio.create_task(ws_manager.heartbeat_loop())
    log_info("system", "WebSocket heartbeat started", "startup")
    yield
    log_info("system", "Server shutting down", "shutdown")
    await ws_mirror.stop()
    await browser_fleet.stop()
    log_success("system", "All browser managers stopped", "shutdown")
    await ts.stop_polling()
    log_info("system", "Telegram bot polling stopped", "shutdown")

app = FastAPI(title="FB Marketplace Manager", lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=1000)

# Request timing middleware - log slow endpoints for bottleneck detection
@app.middleware("http")
async def timing_middleware(request, call_next):
    # Skip timing for SSE endpoints, static files, and health checks
    if request.url.path.endswith('/sse') or '/events/' in request.url.path or request.url.path.startswith('/static'):
        return await call_next(request)

    start = time.perf_counter()
    response = await call_next(request)
    duration_ms = (time.perf_counter() - start) * 1000

    # Log all requests > 100ms to identify slow endpoints
    if duration_ms > 100:
        print(f"SLOW: {request.method} {request.url.path} took {duration_ms:.0f}ms (status={response.status_code})", flush=True)

    return response
# Caching assets for 1 day
app.mount("/static", StaticFiles(directory="app/static", html=True, check_dir=False), name="static")

# Routers
app.include_router(accounts.router)
app.include_router(upload.router)
app.include_router(listings.router)
app.include_router(inbox.router)
app.include_router(scheduler.router)
app.include_router(photos.router)
app.include_router(ai_tools.router)
app.include_router(telegram.router)
app.include_router(self_healing.router)
app.include_router(streaming.router)
app.include_router(apps.router)
app.include_router(mirror.router)


def render(request: Request, name: str, **kwargs):
    return templates.TemplateResponse(request, f"pages/{name}.html", {"active": name, **kwargs})


# Health
@app.get("/health")
async def health():
    return {"status": "ok"}


# Pages
@app.get("/")
def dashboard(request: Request):
    return render(request, "dashboard")


@app.get("/accounts")
def accounts_page(request: Request):
    accounts_list = AccountService.get_all()
    return render(request, "accounts", accounts=accounts_list)


@app.get("/upload")
def upload_page(request: Request):
    return render(request, "upload")


@app.get("/listings")
def listings_page(request: Request):
    """Full Mirroring Architecture: Live Mirror — reads data directly from browser DOM."""
    accounts_list = AccountService.get_all()
    return templates.TemplateResponse(
        request,
        "pages/listings_mirrored.html",
        {"active": "listings", "accounts": accounts_list}
    )


@app.get("/fleet-health")
def fleet_health_page(request: Request):
    """Phase 5: Browser Fleet health check dashboard."""
    return templates.TemplateResponse(
        request,
        "pages/fleet_health.html",
        {"active": "fleet_health"}
    )


@app.get("/inbox")
def inbox_page(request: Request):
    from app.services.inbox_service import inbox_service
    from app.services.account_service import AccountService
    
    accounts_list = AccountService.get_all()
    
    # Get threads enriched with account info (same as API endpoint)
    threads_raw = inbox_service.get_threads()
    threads = []
    for t in threads_raw:
        acc = AccountService.get_by_id(t.get("account_id"))
        threads.append({
            **t,
            "account_name": acc.name if acc else "unknown",
            "account_status": acc.status if acc else "stopped",
        })
    
    # Check which accounts are actually logged in (browser running)
    for acc in accounts_list:
        inst = cloak_manager.get_instance(acc.id) or browser_fleet.instances.get(acc.id)
        acc.is_logged_in = inst is not None and inst.status == "running"
    
    return render(request, "inbox", accounts=accounts_list, threads=threads)


@app.get("/reports")
def reports_page(request: Request):
    from app.services.metrics_photo_cache import CacheService
    from app.services.listing_service import listing_service
    cache = CacheService.load()
    if cache:
        report_data = cache["listings"]
    else:
        report_data = [l.to_dict() for l in listing_service.get_listings()]
    return render(request, "reports", report_data=report_data)


@app.get("/scheduler")
def scheduler_page(request: Request):
    from app.services.scheduler_service import scheduler_service
    from datetime import datetime, timedelta
    jobs = scheduler_service.get_all_jobs()
    return render(request, "scheduler", jobs=jobs, now=datetime.now(), now_plus_1h=datetime.now() + timedelta(hours=1))


@app.get("/photos")
def photos_page(request: Request):
    from app.services.photo_service import photo_service
    photos = photo_service.get_all()
    return render(request, "photos", photos=photos, listings=[])


@app.get("/ai-tools")
def ai_tools_page(request: Request):
    from app.routers.ai_tools import list_skills
    skills = list_skills()
    return render(request, "ai_tools", skills=skills)


@app.get("/telegram")
def telegram_page(request: Request):
    from app.services.telegram_service import get_telegram_service
    ts = get_telegram_service()
    return render(request, "telegram", settings=ts.settings)


@app.get("/apps")
def apps_page(request: Request):
    from app.services.apps_menu_service import apps_menu_service
    apps = apps_menu_service.get_all_apps()
    
    # Group by category
    categorized = {}
    for app in apps:
        cat = app.category.value
        if cat not in categorized:
            categorized[cat] = []
        categorized[cat].append(asdict(app))
    
    # Stats
    total = len(apps)
    installed = len([a for a in apps if a.status.value == "installed"])
    running = len([a for a in apps if a.status.value == "running"])
    free = len([a for a in apps if a.price == 0])
    paid = len([a for a in apps if a.price > 0])
    
    stats = {
        "total": total,
        "installed": installed,
        "running": running,
        "free": free,
        "paid": paid
    }
    
    return render(request, "apps", categories=categorized, stats=stats)


@app.get("/maintenance")
def maintenance_page(request: Request):
    from app.services.account_service import AccountService
    from app.services.scheduler_service import scheduler_service
    accounts_list = AccountService.get_all()
    
    # Calculate stats
    accounts_running = len([a for a in accounts_list if a.status == "running"])
    avg_health = sum(a.health_score for a in accounts_list) // len(accounts_list) if accounts_list else 0
    accounts_without_proxy = len([a for a in accounts_list if not a.proxy_host or a.proxy_type == "none"])
    
    jobs = scheduler_service.get_all_jobs()
    rawat_akun_jobs = [j for j in jobs if j.get("type") == "rawat_akun"]
    jobs_enabled = len([j for j in rawat_akun_jobs if j.get("enabled")])
    
    # Get warming history from cron job runs (simplified - could be from a dedicated table)
    # For now, we'll use the scheduler job's last_run info
    warming_history = []
    for job in rawat_akun_jobs:
        last_run = job.get("last_run")
        if last_run:
            warming_history.append({
                "job_name": job.get("name", "unknown"),
                "account_name": "heesyam",
                "started_at": last_run.isoformat() if hasattr(last_run, 'isoformat') else str(last_run),
                "actions_count": 0,
                "scrolls": 0,
                "likes": 0,
                "reels_watched": 0,
                "duration_seconds": 0,
                "success": True
            })
    
    # Count sessions today
    from datetime import datetime, timedelta
    today = datetime.now().date()
    sessions_today = sum(1 for j in rawat_akun_jobs
                         if j.get("last_run") and hasattr(j.get("last_run"), 'date')
                         and j.get("last_run").date() == today)
    
    return render(request, "maintenance", 
        accounts=accounts_list,
        avg_health=avg_health,
        accounts_running=accounts_running,
        jobs_enabled=jobs_enabled,
        sessions_today=sessions_today,
        accounts_without_proxy=accounts_without_proxy,
        warming_history=warming_history
    )


for page in [p for p in PAGES if p not in ["dashboard", "accounts", "upload", "listings", "reports", "inbox", "scheduler", "photos", "ai_tools", "telegram", "apps", "maintenance"]]:
    @app.get(f"/{page.replace('_','-')}")
    def page_handler(request: Request, p=page):
        return render(request, p)


# Unified WebSocket endpoint - replaces ALL SSE connections
@app.websocket("/ws/events")
async def ws_events(websocket: WebSocket):
    await websocket.accept()
    await ws_manager.handle_connection(websocket)


# Notification REST endpoints
@app.get("/api/notifications")
async def get_notifications(unread_only: bool = False, limit: int = 50):
    notifs = ws_manager.get_notifications(unread_only=unread_only, limit=limit)
    return [n.to_dict() for n in notifs]


@app.post("/api/notifications/mark-all-read")
async def mark_all_read():
    count = ws_manager.mark_all_read()
    return {"ok": True, "marked": count}


@app.post("/api/notifications/{notification_id}/read")
async def mark_notification_read(notification_id: str):
    success = ws_manager.mark_as_read(notification_id)
    return {"ok": success}


# Test endpoint to generate sample logs/notifications
from pydantic import BaseModel

class TestLogRequest(BaseModel):
    level: str = "info"
    account: str = "test_account"
    message: str = "Test log message"

class TestNotifRequest(BaseModel):
    type: str = "info"
    title: str = "Test Notification"
    message: str = "Test message"
    account: str = None
    sound: bool = False

@app.post("/api/test/log")
async def test_log(req: TestLogRequest):
    level_map = {
        "debug": log_info,
        "info": log_info,
        "warning": log_warning,
        "error": log_error,
        "success": log_success,
    }
    func = level_map.get(req.level, log_info)
    func(req.account, req.message, "test")
    return {"ok": True, "level": req.level}


@app.post("/api/test/notification")
async def test_notification(req: TestNotifRequest):
    notif_map = {
        "info": ws_manager.notify_info,
        "success": ws_manager.notify_success,
        "warning": ws_manager.notify_warning,
        "error": ws_manager.notify_error,
    }
    func = notif_map.get(req.type, ws_manager.notify_info)
    func(req.title, req.message, req.account, req.sound)
    return {"ok": True, "type": req.type}


# Dashboard stats API (real data)
def _fetch_dashboard_stats_sync():
    from app.database import get_connection
    from datetime import date
    
    with get_connection() as conn:
        cursor = conn.cursor()

        # Total accounts
        cursor.execute("SELECT COUNT(*) as count FROM accounts")
        account_count = cursor.fetchone()["count"]

        # Total listings
        cursor.execute("SELECT COUNT(*) as count FROM listings")
        listing_count = cursor.fetchone()["count"]

        # Active listings (active)
        cursor.execute("SELECT COUNT(*) as count FROM listings WHERE status = 'active'")
        active_listings = cursor.fetchone()["count"]

        # Messages today
        today = date.today().isoformat()
        cursor.execute("SELECT COUNT(*) as count FROM messages WHERE date(timestamp) = ?", (today,))
        today_messages = cursor.fetchone()["count"]

        # Unread messages
        cursor.execute("SELECT COUNT(*) as count FROM messages WHERE is_read = 0")
        unread = cursor.fetchone()["count"]

        # Running browsers
        cursor.execute("SELECT COUNT(*) as count FROM accounts WHERE status = 'running'")
        running_browsers = cursor.fetchone()["count"]

        # Draft listings
        cursor.execute("SELECT COUNT(*) as count FROM listings WHERE status = 'draft'")
        draft_listings = cursor.fetchone()["count"]
    
    return {
        "account_count": account_count,
        "listing_count": listing_count,
        "active_listings": active_listings,
        "draft_listings": draft_listings,
        "today_messages": today_messages,
        "unread": unread,
        "running_browsers": running_browsers,
    }


@app.get("/api/dashboard/stats")
def dashboard_stats():
    return _fetch_dashboard_stats_sync()


# Dashboard: Per-account stats (for table)
# Dashboard: Per-account stats (for table)
def _fetch_dashboard_account_stats_sync():
    from app.database import get_connection
    with get_connection() as conn:
        cursor = conn.cursor()
        # Listings per account
        cursor.execute("""
            SELECT account_id,
                   COUNT(*) as listing_count,
                   SUM(CASE WHEN status = 'draft' THEN 1 ELSE 0 END) as draft_count,
                   SUM(CASE WHEN status = 'active' THEN 1 ELSE 0 END) as active_count
            FROM listings
            GROUP BY account_id
        """)
        listing_stats = {row["account_id"]: dict(row) for row in cursor.fetchall()}

        # Messages per account
        cursor.execute("SELECT account_id, COUNT(*) as message_count FROM messages GROUP BY account_id")
        message_stats = {row["account_id"]: row["message_count"] for row in cursor.fetchall()}

        # Accounts
        cursor.execute("SELECT id, name, status FROM accounts")
        accounts = [dict(row) for row in cursor.fetchall()]

    result = []
    for acc in accounts:
        ls = listing_stats.get(acc["id"], {})
        result.append({
            "id": acc["id"],
            "name": acc["name"],
            "status": acc["status"],
            "listing_count": ls.get("listing_count", 0),
            "draft_count": ls.get("draft_count", 0),
            "published_count": ls.get("active_count", 0),
            "message_count": message_stats.get(acc["id"], 0),
        })
    return result


@app.get("/api/dashboard/account-stats")
def dashboard_account_stats():
    return _fetch_dashboard_account_stats_sync()


# Dashboard: Recent activity (for table)
def _fetch_dashboard_recent_activity_sync(limit: int = 10):
    from app.database import get_connection
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT a.name as account, m.content, m.timestamp, m.is_read
            FROM messages m
            JOIN accounts a ON m.account_id = a.id
            ORDER BY m.timestamp DESC
            LIMIT ?
        """, (limit,))
        return [dict(row) for row in cursor.fetchall()]


@app.get("/api/dashboard/recent-activity")
def dashboard_recent_activity(limit: int = 10):
    return _fetch_dashboard_recent_activity_sync(limit)


# Dashboard: Attention items (items needing action)
def _fetch_dashboard_attention_sync():
    from app.database import get_connection
    with get_connection() as conn:
        cursor = conn.cursor()
        # Unread messages count
        cursor.execute("SELECT COUNT(*) as count FROM messages WHERE is_read = 0")
        unread = cursor.fetchone()["count"]
        # Draft listings
        cursor.execute("SELECT COUNT(*) as count FROM listings WHERE status = 'draft'")
        drafts = cursor.fetchone()["count"]
        # Listings needing update (status = needs_update)
        cursor.execute("SELECT COUNT(*) as count FROM listings WHERE status = 'needs_update'")
        needs_update = cursor.fetchone()["count"]

    items = []
    if unread > 0:
        items.append({"type": "messages", "label": "Pesan belum dibaca", "count": unread, "url": "/inbox"})
    if drafts > 0:
        items.append({"type": "drafts", "label": "Draft listing", "count": drafts, "url": "/listings"})
    if needs_update > 0:
        items.append({"type": "updates", "label": "Perlu diperbarui", "count": needs_update, "url": "/listings"})

    return {"items": items}


@app.get("/api/dashboard/attention")
def dashboard_attention():
    return _fetch_dashboard_attention_sync()


# Dashboard: Attention accounts (accounts with issues needing attention)
def _fetch_dashboard_attention_accounts_sync():
    from app.database import get_connection
    from app.services.cloak_manager import cloak_manager
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT id, name, status, health_score FROM accounts")
        accounts = cursor.fetchall()

    result = []
    for acc in accounts:
        reasons = []
        if acc["status"] == "error":
            reasons.append("Browser error")
        if acc["status"] == "stopped":
            reasons.append("Browser stopped")
        if acc["health_score"] < 50:
            reasons.append(f"Health low ({acc['health_score']})")
        # Check if browser instance is missing
        inst = cloak_manager.get_instance(acc["id"]) or browser_fleet.instances.get(acc["id"])
        if acc["status"] == "running" and (not inst or inst.status != "running"):
            reasons.append("Instance lost")
        if reasons:
            result.append({
                "id": acc["id"],
                "name": acc["name"],
                "status": acc["status"],
                "health_score": acc["health_score"],
                "reason": ", ".join(reasons),
            })
    return result


@app.get("/api/dashboard/attention-accounts")
def dashboard_attention_accounts():
    return _fetch_dashboard_attention_accounts_sync()
