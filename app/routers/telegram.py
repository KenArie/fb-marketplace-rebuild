from fastapi import APIRouter, HTTPException, Query, Request, Body
from fastapi.responses import StreamingResponse, JSONResponse, Response
from typing import List, Optional, Dict, Any
from pydantic import BaseModel

from app.services.telegram_service import get_telegram_service
from app.templates_config import templates
from app.database import get_connection


router = APIRouter(prefix="/api/telegram", tags=["telegram"])


class WebhookUpdate(BaseModel):
    update_id: int
    message: Optional[Dict] = None
    callback_query: Optional[Dict] = None


class SettingsRequest(BaseModel):
    bot_token: str = ""
    webhook_url: str = ""
    chat_id: int = 0
    enabled: bool = False
    notifications: Dict[str, bool] = {}
    per_account_notifications: Dict[str, Dict[str, bool]] = {}


class SendTestRequest(BaseModel):
    text: str = "Test message from FB Marketplace Bot"
    chat_id: Optional[int] = None


@router.get("/settings")
async def get_telegram_settings():
    """Get current Telegram settings."""
    ts = get_telegram_service()
    return {
        "bot_token": "***" if ts.settings.get("bot_token") else "",
        "webhook_url": ts.settings.get("webhook_url", ""),
        "chat_id": ts.settings.get("chat_id", 0),
        "enabled": ts.settings.get("enabled", False),
        "notifications": ts.settings.get("notifications", {}),
        "per_account_notifications": ts.settings.get("per_account_notifications", {}),
    }


@router.post("/settings")
async def save_telegram_settings(settings: SettingsRequest):
    """Save Telegram settings."""
    ts = get_telegram_service()
    settings_dict = settings.dict()
    # Merge with existing
    current = ts.settings.copy()
    current.update(settings_dict)

    success = ts.save_settings(current)
    if success:
        # Restart polling if enabled changed
        if settings.enabled:
            await ts.start_polling()
        else:
            await ts.stop_polling()
        return {"success": True, "message": "Settings saved"}
    raise HTTPException(status_code=500, detail="Failed to save settings")


@router.post("/set-webhook")
async def set_webhook(url: str = Body(...), secret_token: str = Body("")):
    """Set webhook URL."""
    ts = get_telegram_service()
    result = await ts.set_webhook(url, secret_token)
    return result


@router.get("/status")
async def get_telegram_status():
    """Get bot status."""
    ts = get_telegram_service()
    result = await ts.get_me()
    webhook_info = await ts.get_webhook_info()

    return {
        "bot": result if result.get("ok") else None,
        "webhook": webhook_info if webhook_info.get("ok") else None,
        "enabled": ts.settings.get("enabled", False),
        "chat_id": ts.settings.get("chat_id", 0),
    }


@router.post("/send-test")
async def send_test_message(request: SendTestRequest):
    """Send test message."""
    ts = get_telegram_service()
    result = await ts.send_message(
        chat_id=request.chat_id or ts.settings.get("chat_id", 0),
        text=request.text
    )
    return result


@router.post("/webhook")
async def telegram_webhook(request: Request, update: WebhookUpdate):
    """Telegram webhook endpoint."""
    ts = get_telegram_service()
    # Get secret token from header
    secret_token = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")

    result = await ts.handle_webhook(
        update.dict(exclude_none=True),
        secret_token
    )
    return JSONResponse(content=result)


# Page route
@router.get("/page")
async def telegram_page(request: Request):
    """Telegram settings page."""
    return templates.TemplateResponse(
        "pages/telegram.html",
        {"request": request, "active": "telegram"}
    )


# Notification test endpoints
@router.post("/notify/scrape-complete")
async def test_notify_scrape_complete(
    account_id: int = Body(...),
    listings_found: int = Body(10),
    new_listings: int = Body(2),
    updated_listings: int = Body(1),
    duration_seconds: float = Body(5.5)
):
    """Test scrape complete notification."""
    ts = get_telegram_service()
    await ts.notify_scrape_complete(
        account_id, listings_found, new_listings, updated_listings, duration_seconds
    )
    return {"success": True, "message": "Notification sent"}


@router.post("/notify/new-lead")
async def test_notify_new_lead(
    account_id: int = Body(...),
    buyer_name: str = Body("Test Buyer"),
    listing_title: str = Body("Test Listing"),
    message_preview: str = Body("Halo, apakah barang ini masih tersedia?"),
    thread_id: str = Body("thread_123")
):
    """Test new lead notification."""
    ts = get_telegram_service()
    await ts.notify_new_lead(
        account_id, buyer_name, listing_title, message_preview, thread_id
    )
    return {"success": True, "message": "Notification sent"}


@router.post("/notify/price-alert")
async def test_notify_price_alert(
    account_id: int = Body(...),
    listing_title: str = Body("Test Listing"),
    current_price: int = Body(15000000),
    suggested_min: int = Body(12000000),
    suggested_max: int = Body(15000000)
):
    """Test price alert notification."""
    ts = get_telegram_service()
    await ts.notify_price_alert(
        account_id, listing_title, current_price, suggested_min, suggested_max
    )
    return {"success": True, "message": "Notification sent"}


@router.post("/notify/cron-error")
async def test_notify_cron_error(
    job_name: str = Body("Daily Scrape"),
    error: str = Body("Connection timeout"),
    account_id: Optional[int] = Body(None)
):
    """Test cron error notification."""
    ts = get_telegram_service()
    await ts.notify_cron_error(job_name, error, account_id)
    return {"success": True, "message": "Notification sent"}


@router.post("/notify/cookie-expiry")
async def test_notify_cookie_expiry(
    account_id: int = Body(...),
    account_name: str = Body("Toko Sepatu")
):
    """Test cookie expiry notification."""
    ts = get_telegram_service()
    await ts.notify_cookie_expiry(account_id, account_name)
    return {"success": True, "message": "Notification sent"}


@router.post("/notify/photo-upload")
async def test_notify_photo_upload(
    account_id: int = Body(...),
    filename: str = Body("photo_20260611_abc123.jpg"),
    listing_title: Optional[str] = Body(None)
):
    """Test photo upload notification."""
    ts = get_telegram_service()
    await ts.notify_photo_upload(account_id, filename, listing_title)
    return {"success": True, "message": "Notification sent"}


# HTMX fragment for settings
@router.get("/fragment/settings")
async def telegram_settings_fragment(request: Request):
    """HTMX fragment for telegram settings."""
    ts = get_telegram_service()
    return templates.TemplateResponse(
        "partials/telegram_settings.html",
        {"request": request, "settings": ts.settings}
    )