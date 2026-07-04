from typing import List
from fastapi import APIRouter, HTTPException, status, Request, BackgroundTasks
from pydantic import BaseModel, Field, HttpUrl, model_validator
from typing import Optional
from pathlib import Path

from app.services.account_service import AccountService
from app.services.cloak_manager import cloak_manager, BrowserInstance
from app.services.cookie_manager import cookie_manager
from app.services.ws_manager import ws_manager
from app.services.listing_service import listing_service
from app.models.account import Account
from app.templates_config import templates
import asyncio

router = APIRouter(prefix="/api/accounts", tags=["accounts"])


# Request/Response models
class ProxyConfig(BaseModel):
    type: str = "none"  # none, static, rotating
    host: Optional[str] = None
    port: Optional[int] = None
    username: Optional[str] = None
    password: Optional[str] = None

    @model_validator(mode="after")
    def validate_proxy(self):
        if self.type in ("static", "rotating") and (not self.host or not self.port):
            raise ValueError("host and port are required when proxy type is static or rotating")
        if self.type == "none":
            self.host = None
            self.port = None
            self.username = None
            self.password = None
        return self


class AccountCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    cdp_port: Optional[int] = None  # auto-assign if not provided
    proxy: ProxyConfig = ProxyConfig()
    login_method: str = "manual"  # manual, inject_cookies
    cookies_json: Optional[str] = None  # for inject_cookies method
    cookies_file: Optional[str] = None  # path to uploaded cookies file


class AccountUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    cdp_port: Optional[int] = None
    proxy: Optional[ProxyConfig] = None
    status: Optional[str] = None
    health_score: Optional[int] = None


class AccountResponse(BaseModel):
    id: int
    name: str
    cloak_profile_path: str
    cdp_port: int
    proxy_type: str
    proxy_host: Optional[str] = None
    proxy_port: Optional[int] = None
    proxy_username: Optional[str] = None
    proxy_password: Optional[str] = None
    status: str
    health_score: int
    created_at: Optional[str] = None
    updated_at: Optional[str] = None

    class Config:
        from_attributes = True


class AccountListResponse(BaseModel):
    accounts: List[AccountResponse]
    total: int


def account_to_response(acc: Account) -> AccountResponse:
    return AccountResponse(
        id=acc.id,
        name=acc.name,
        cloak_profile_path=acc.cloak_profile_path,
        cdp_port=acc.cdp_port,
        proxy_type=acc.proxy_type,
        proxy_host=acc.proxy_host,
        proxy_port=acc.proxy_port,
        proxy_username=acc.proxy_username,
        proxy_password=acc.proxy_password,
        status=acc.status,
        health_score=acc.health_score,
        created_at=acc.created_at.isoformat() if acc.created_at else None,
        updated_at=acc.updated_at.isoformat() if acc.updated_at else None,
    )


def render_account_card(account: Account) -> str:
    """Render account card HTML partial for HTMX swaps."""
    return templates.get_template("components/account_card.html").render(
        {"account": account, "request": None}
    )


@router.get("/status")
async def get_accounts_status():
    """Get lightweight status for all accounts (browser online/offline)."""
    accounts = await asyncio.to_thread(AccountService.get_all)
    result = []
    for a in accounts:
        inst = cloak_manager.get_instance(a.id)
        result.append({
            "id": a.id,
            "name": a.name,
            "status": "running" if (inst and inst.status == "running") else "stopped",
        })
    return result


@router.get("", response_model=AccountListResponse)
async def list_accounts():
    accounts = await asyncio.to_thread(AccountService.get_all)
    return AccountListResponse(
        accounts=[account_to_response(a) for a in accounts],
        total=len(accounts),
    )


@router.get("/next-port")
async def get_next_port():
    port = await asyncio.to_thread(AccountService.get_next_cdp_port)
    return {"port": port}


# Modal endpoints for HTMX (must come before /{account_id})
@router.get("/new-modal")
async def new_account_modal(request: Request):
    """Render new account modal (3-step form)."""
    from fastapi.templating import Jinja2Templates
    templates = Jinja2Templates(directory="app/templates")
    # Get next available port
    next_port = await asyncio.to_thread(AccountService.get_next_cdp_port)
    return templates.TemplateResponse(
        request,
        "components/account_modal.html",
        {"mode": "create", "next_port": next_port, "account": None, "current_step": 1}
    )


@router.get("/{account_id}", response_model=AccountResponse)
async def get_account(account_id: int):
    account = await asyncio.to_thread(AccountService.get_by_id, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    return account_to_response(account)


@router.post("", response_model=AccountResponse, status_code=status.HTTP_201_CREATED)
async def create_account(data: AccountCreate):
    # Validate name
    if await asyncio.to_thread(AccountService.is_name_taken, data.name):
        raise HTTPException(status_code=400, detail="Account name already exists")

    # Determine CDP port
    cdp_port = data.cdp_port or await asyncio.to_thread(AccountService.get_next_cdp_port)
    if await asyncio.to_thread(AccountService.is_cdp_port_taken, cdp_port):
        raise HTTPException(status_code=400, detail=f"CDP port {cdp_port} already in use")

    # Build profile path
    import os
    profile_path = os.path.expanduser(f"~/.hermes/cloakbrowser_profiles/{data.name}/")

    # Create account
    account = Account(
        name=data.name,
        cloak_profile_path=profile_path,
        cdp_port=cdp_port,
        proxy_type=data.proxy.type,
        proxy_host=data.proxy.host,
        proxy_port=data.proxy.port,
        proxy_username=data.proxy.username,
        proxy_password=data.proxy.password,
        status="stopped",
        health_score=100,
    )

    created = await asyncio.to_thread(AccountService.create, account)
    return account_to_response(created)


@router.patch("/{account_id}", response_model=AccountResponse)
async def update_account(account_id: int, data: AccountUpdate):
    account = await asyncio.to_thread(AccountService.get_by_id, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")

    # Validate name uniqueness if changing
    if data.name and data.name != account.name:
        if await asyncio.to_thread(AccountService.is_name_taken, data.name):
            raise HTTPException(status_code=400, detail="Account name already exists")
        account.name = data.name

    # Validate CDP port uniqueness if changing
    if data.cdp_port and data.cdp_port != account.cdp_port:
        if await asyncio.to_thread(AccountService.is_cdp_port_taken, data.cdp_port):
            raise HTTPException(status_code=400, detail=f"CDP port {data.cdp_port} already in use")
        account.cdp_port = data.cdp_port

    # Update proxy config
    if data.proxy:
        account.proxy_type = data.proxy.type
        account.proxy_host = data.proxy.host
        account.proxy_port = data.proxy.port
        account.proxy_username = data.proxy.username
        account.proxy_password = data.proxy.password

    # Update status/health
    if data.status:
        account.status = data.status
    if data.health_score is not None:
        account.health_score = data.health_score

    updated = await asyncio.to_thread(AccountService.update, account)
    return account_to_response(updated)


@router.delete("/{account_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_account(account_id: int):
    if not await asyncio.to_thread(AccountService.get_by_id, account_id):
        raise HTTPException(status_code=404, detail="Account not found")
    await asyncio.to_thread(AccountService.delete, account_id)


# Browser control endpoints (integrated with CloakBrowser manager)
@router.post("/{account_id}/browser/start")
async def start_browser(account_id: int):
    account = await asyncio.to_thread(AccountService.get_by_id, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    
    # Prepare proxy config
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
        inst = await cloak_manager.start_browser(
            account_id=account.id,
            account_name=account.name,
            cdp_port=account.cdp_port,
            profile_path=account.cloak_profile_path,
            proxy_config=proxy_config if proxy_config.get("host") else None,
            initial_url="https://www.facebook.com",
            background=True
        )
        account.status = inst.status
        account.health_score = inst.health_score
        await asyncio.to_thread(AccountService.update, account)
        # Return updated account card HTML for HTMX swap
        from fastapi.responses import HTMLResponse
        return HTMLResponse(render_account_card(account))
    except Exception as e:
        account.status = "error"
        account.health_score = 0
        await asyncio.to_thread(AccountService.update, account)
        raise HTTPException(status_code=500, detail=f"Failed to start browser: {str(e)}")


@router.post("/{account_id}/browser/stop")
async def stop_browser(account_id: int):
    account = await asyncio.to_thread(AccountService.get_by_id, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    
    try:
        await cloak_manager.stop_browser(account_id)
        account.status = "stopped"
        await asyncio.to_thread(AccountService.update, account)
        # Return updated account card HTML for HTMX swap
        from fastapi.responses import HTMLResponse
        return HTMLResponse(render_account_card(account))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to stop browser: {str(e)}")


@router.post("/{account_id}/browser/restart")
async def restart_browser(account_id: int):
    account = await asyncio.to_thread(AccountService.get_by_id, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    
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
        inst = await cloak_manager.restart_browser(account_id)
        account.status = inst.status
        account.health_score = inst.health_score
        await asyncio.to_thread(AccountService.update, account)
        # Return updated account card HTML for HTMX swap
        from fastapi.responses import HTMLResponse
        return HTMLResponse(render_account_card(account))
    except Exception as e:
        account.status = "error"
        account.health_score = 0
        await asyncio.to_thread(AccountService.update, account)
        raise HTTPException(status_code=500, detail=f"Failed to restart browser: {str(e)}")


# ============================================================
# Listing Action + Scrape Routes (must be before cookie routes)
# ============================================================
@router.post("/{account_id}/action/{action}/{listing_id}")
async def account_listing_action(account_id: int, action: str, listing_id: int):
    """Execute real Facebook action for a listing (sold/available/update/delete)."""
    account = await asyncio.to_thread(AccountService.get_by_id, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")

    action_map = {
        "mark_sold": "sold",
        "mark_available": "available",
        "sold": "sold",
        "available": "available",
        "update": "update",
        "delete": "delete",
    }
    mapped = action_map.get(action)
    if not mapped:
        raise HTTPException(status_code=400, detail=f"Unknown action: {action}")

    result = await listing_service.update_listing_on_facebook(account_id, listing_id, mapped)
    return result


async def _run_scrape_wrapper(account_id: int, include_insights: bool):
    from app.services.mirror.mirror_engine import mirror_engine
    try:
        await mirror_engine.get_listings(account_id, include_insights=include_insights)
    except Exception as e:
        from app.services.websocket_manager import ws_manager
        import traceback
        traceback.print_exc()
        ws_manager.log_error(f"account_{account_id}", f"Scrape failed: {e}", "scraper")

@router.post("/{account_id}/scrape")
async def account_scrape(background_tasks: BackgroundTasks, account_id: int):
    """Start scraping listings for an account."""
    background_tasks.add_task(_run_scrape_wrapper, account_id, True)
    return {"status": "started", "message": "Scraping started. Progress will be sent via WebSocket."}


@router.post("/{account_id}/cookies/export")
async def export_cookies(account_id: int):
    account = await asyncio.to_thread(AccountService.get_by_id, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    
    inst = cloak_manager.get_instance(account_id)
    if not inst or inst.status != "running":
        raise HTTPException(status_code=400, detail="Browser not running")
    
    try:
        cookies = await cloak_manager.get_cookies(account_id)
        return {"cookies": cookies, "account_id": account_id, "count": len(cookies)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to export cookies: {str(e)}")


@router.post("/{account_id}/cookies/import")
async def import_cookies(account_id: int, request: Request):
    account = await asyncio.to_thread(AccountService.get_by_id, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")

    # Check browser running via DB status (works across server restarts)
    if account.status != "running":
        raise HTTPException(status_code=400, detail="Browser not running")

    # Try to get instance, create if missing (handles server restart)
    inst = cloak_manager.get_instance(account_id)
    if not inst:
        # Reconstruct instance tracking for running browser
        inst = BrowserInstance(
            account_id=account.id,
            account_name=account.name,
            cdp_port=account.cdp_port,
            profile_path=Path(account.cloak_profile_path).expanduser(),
            proxy_config={"type": account.proxy_type, "host": account.proxy_host, "port": account.proxy_port, "username": account.proxy_username, "password": account.proxy_password} if account.proxy_type != "none" else {},
            status="running",
            started_at=account.updated_at,
        )
        cloak_manager.instances[account_id] = inst
        ws_manager.log_info(account.name, f"Reconstructed instance tracking for account {account.name}", "cookies_import")
        
        # Fetch CDP WebSocket URL from running browser
        try:
            import httpx
            async with httpx.AsyncClient() as client:
                resp = await client.get(f'http://localhost:{account.cdp_port}/json/version', timeout=5.0)
                data = resp.json()
                if data.get('webSocketDebuggerUrl'):
                    inst.cdp_ws_url = data['webSocketDebuggerUrl']
                    inst.health_score = 100
                    inst.last_health_check = datetime.now()
        except Exception as e:
            ws_manager.log_warning(account.name, f"Could not fetch CDP WS URL: {e}", "cookies_import")
    elif inst.status != "running":
        raise HTTPException(status_code=400, detail="Browser not running")

    # Parse form data
    form = await request.form()
    import_method = form.get("import_method")
    cookies_json = None

    if import_method == "file":
        cookies_file = form.get("cookies_file")
        if cookies_file and hasattr(cookies_file, 'file'):
            import json
            content = await cookies_file.read()
            cookies_json = content.decode('utf-8')
    elif import_method == "string":
        cookies_json = form.get("cookies_string")

    if not cookies_json:
        raise HTTPException(status_code=400, detail="No cookie data provided")

    try:
        import json
        cookies = json.loads(cookies_json)
        await cloak_manager.set_cookies(account_id, cookies)
        return {"message": "Cookies imported successfully", "account_id": account_id, "count": len(cookies)}
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid JSON format")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to import cookies: {str(e)}")


@router.get("/{account_id}/edit-modal")
async def edit_account_modal(account_id: int, request: Request):
    """Render edit account modal."""
    from fastapi.templating import Jinja2Templates
    templates = Jinja2Templates(directory="app/templates")
    account = await asyncio.to_thread(AccountService.get_by_id, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    return templates.TemplateResponse(
        request,
        "components/account_modal.html",
        {"mode": "edit", "account": account, "current_step": 1}
    )


@router.get("/{account_id}/cookies/import-modal")
async def import_cookies_modal(account_id: int, request: Request):
    """Render cookie import modal."""
    from fastapi.templating import Jinja2Templates
    templates = Jinja2Templates(directory="app/templates")
    account = await asyncio.to_thread(AccountService.get_by_id, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    return templates.TemplateResponse(
        request,
        "components/cookie_import_modal.html",
        {"account": account}
    )


# Screenshot/Streaming endpoints
@router.get("/{account_id}/screenshot")
async def get_screenshot(account_id: int, format: str = "png", quality: int = 80):
    """Capture screenshot from browser via CDP."""
    account = await asyncio.to_thread(AccountService.get_by_id, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")

    inst = cloak_manager.get_instance(account_id)
    if not inst or inst.status != "running":
        raise HTTPException(status_code=400, detail="Browser not running")

    try:
        # Use enhanced streaming service for screenshot with timeout
        from app.services.enhanced_streaming import enhanced_streaming_service, StreamConfig
        screenshot = await enhanced_streaming_service._capture_screenshot(account_id, StreamConfig(format=format, quality=quality))

        if not screenshot:
            raise HTTPException(status_code=500, detail="Failed to capture screenshot")

        from fastapi.responses import Response
        return Response(
            content=screenshot,
            media_type=f"image/{format}",
            headers={"Cache-Control": "no-cache"}
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Screenshot failed: {str(e)}")


@router.get("/{account_id}/stream-info")
async def get_stream_info(account_id: int):
    """Get stream info for an account. Auto-recover if account should be running."""
    account = await asyncio.to_thread(AccountService.get_by_id, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    
    inst = cloak_manager.get_instance(account_id)
    if not inst or inst.status != "running":
        # Browser not in memory or not running — try to auto-start if account has valid cookies
        # This fixes: server restart clears in-memory state but DB/browser should still be usable
        if cloak_manager._has_valid_cookies(account_id):
            ws_manager.log_info(account.name, f"Auto-starting browser for stream (cookies found, instance={inst is not None})", "streaming")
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
                inst = await cloak_manager.start_browser(
                    account_id=account.id,
                    account_name=account.name,
                    cdp_port=account.cdp_port,
                    profile_path=account.cloak_profile_path,
                    proxy_config=proxy_config if proxy_config.get("host") else None,
                    background=True  # Background since already logged in
                )
                # Wait for browser to be ready
                for _ in range(10):
                    await asyncio.sleep(1)
                    inst = cloak_manager.get_instance(account_id)
                    if inst and inst.status == "running":
                        break
                # Update DB status to running
                await asyncio.to_thread(AccountService.update_status, account_id, "running", 100)
            except Exception as e:
                ws_manager.log_error(account.name, f"Auto-start failed for stream: {e}", "streaming")
       
        # Re-check after potential recovery
        inst = cloak_manager.get_instance(account_id)
    
    if not inst:
        return {
            "account_id": account_id,
            "account_name": account.name,
            "status": account.status,
            "cdp_port": account.cdp_port,
            "stream_url": f"/api/accounts/{account_id}/screenshot",
            "cdp_ws_url": None,
            "running": False
        }
    
    return {
        "account_id": account_id,
        "account_name": account.name,
        "status": inst.status,
        "cdp_port": inst.cdp_port,
        "stream_url": f"/api/accounts/{account_id}/screenshot",
        "cdp_ws_url": inst.cdp_ws_url,
        "running": inst.status == "running",
        "health_score": inst.health_score
    }


# ============================================================
# Cookie Manager Endpoints
# ============================================================

@router.get("/{account_id}/cookies/status")
async def get_cookie_status(account_id: int):
    """Get cookie status for an account."""
    account = await asyncio.to_thread(AccountService.get_by_id, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    
    status = cookie_manager.get_cookie_status(account_id)
    return status


@router.post("/{account_id}/cookies/save")
async def save_cookies(account_id: int):
    """Save cookies from browser to storage."""
    account = await asyncio.to_thread(AccountService.get_by_id, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    
    result = await cookie_manager.save_cookies_from_browser(account_id)
    if not result.get("success"):
        raise HTTPException(status_code=500, detail=result.get("error", "Failed to save cookies"))
    return result


@router.post("/{account_id}/cookies/load")
async def load_cookies(account_id: int):
    """Load cookies from storage to browser."""
    account = await asyncio.to_thread(AccountService.get_by_id, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    
    result = await cookie_manager.load_cookies_to_browser(account_id)
    if not result.get("success"):
        raise HTTPException(status_code=500, detail=result.get("error", "Failed to load cookies"))
    return result


@router.get("/{account_id}/cookies/validate")
async def validate_cookies(account_id: int):
    """Validate cookies for completeness."""
    account = await asyncio.to_thread(AccountService.get_by_id, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    
    cookies = cookie_manager.load_cookies(account_id)
    if not cookies:
        return {"valid": False, "missing_essential": ["No cookies found"], "expiring_soon": [], "total_cookies": 0}
    
    validation = cookie_manager.validate_cookies(cookies)
    return validation


@router.get("/{account_id}/cookies/status-modal")
async def cookie_status_modal(account_id: int, request: Request):
    """Render cookie status modal."""
    from fastapi.templating import Jinja2Templates
    templates = Jinja2Templates(directory="app/templates")
    account = await asyncio.to_thread(AccountService.get_by_id, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    
    status = cookie_manager.get_cookie_status(account_id)
    return templates.TemplateResponse(
        request,
        "components/cookie_status_modal.html",
        {"account": account, "status": status}
    )


@router.get("/{account_id}/login-modal")
async def login_manual_modal(account_id: int, request: Request):
    """Render login manual modal."""
    from fastapi.templating import Jinja2Templates
    templates = Jinja2Templates(directory="app/templates")
    account = await asyncio.to_thread(AccountService.get_by_id, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    
    return templates.TemplateResponse(
        request,
        "components/login_manual_modal.html",
        {"account": account}
    )


@router.post("/{account_id}/login-manual/start")
async def start_login_manual(account_id: int):
    """Start headful browser on PHYSICAL display for manual login."""
    account = await asyncio.to_thread(AccountService.get_by_id, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    
    from app.services.cloak_manager import cloak_manager
    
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
        # Use PHYSICAL display for manual login (visible on desktop)
        # Cross-OS: :0 on Linux, native window on Mac/Win
        inst = await cloak_manager.start_browser(
            account_id=account.id,
            account_name=account.name,
            cdp_port=account.cdp_port,
            profile_path=account.cloak_profile_path,
            proxy_config=proxy_config if proxy_config.get("host") else None,
            initial_url="https://www.facebook.com",
            background=False  # Visible window for manual login (cross-OS)
        )
        account.status = inst.status
        account.health_score = inst.health_score
        await asyncio.to_thread(AccountService.update, account)
        return {
            "message": "Browser started for manual login on physical display",
            "cdp_port": account.cdp_port,
            "status": inst.status,
            "cdp_ws_url": inst.cdp_ws_url
        }
    except Exception as e:
        account.status = "error"
        account.health_score = 0
        await asyncio.to_thread(AccountService.update, account)
        raise HTTPException(status_code=500, detail=f"Failed to start browser: {str(e)}")


@router.post("/{account_id}/login-manual/complete")
async def complete_login_manual(account_id: int):
    """Complete manual login - save cookies and RESTART browser on VIRTUAL display."""
    account = await asyncio.to_thread(AccountService.get_by_id, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    
    from app.services.cloak_manager import cloak_manager
    
    # Save cookies
    result = await cookie_manager.save_cookies_from_browser(account_id)
    if not result.get("success"):
        raise HTTPException(status_code=500, detail=result.get("error", "Failed to save cookies"))
    
    # Stop browser on physical display
    await cloak_manager.stop_browser(account_id)
    
    # Restart browser in BACKGROUND mode (cross-OS: Xvfb on Linux, headless on Mac/Win)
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
        inst = await cloak_manager.start_browser(
            account_id=account.id,
            account_name=account.name,
            cdp_port=account.cdp_port,
            profile_path=account.cloak_profile_path,
            proxy_config=proxy_config if proxy_config.get("host") else None,
            initial_url="https://www.facebook.com",
            background=True  # Cross-OS background mode (Xvfb on Linux, headless on Mac/Win)
        )
        account.status = inst.status
        account.health_score = inst.health_score
        await asyncio.to_thread(AccountService.update, account)
        return {
            "message": "Login completed, cookies saved, browser running in background",
            "cdp_port": account.cdp_port,
            "status": inst.status,
            "cdp_ws_url": inst.cdp_ws_url
        }
    except Exception as e:
        account.status = "error"
        account.health_score = 0
        await asyncio.to_thread(AccountService.update, account)
        raise HTTPException(status_code=500, detail=f"Failed to restart browser in background: {str(e)}")


@router.get("/{account_id}/cookie-status-modal")
async def cookie_status_modal(account_id: int, request: Request):
    """Render cookie status modal (alias for status-modal)."""
    return await cookie_status_modal(account_id, request)


# ============================================================
# Rawat Akun Endpoints
# ============================================================

@router.get("/{account_id}/rawat-akun/start-modal")
async def rawat_akun_start_modal(account_id: int, request: Request):
    """Render Rawat Akun start modal."""
    from fastapi.templating import Jinja2Templates
    templates = Jinja2Templates(directory="app/templates")
    account = await asyncio.to_thread(AccountService.get_by_id, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    return templates.TemplateResponse(
        request,
        "components/rawat_akun_start_modal.html",
        {"account": account}
    )


@router.post("/{account_id}/rawat-akun/start")
async def start_rawat_akun(account_id: int, request: Request):
    """Start Rawat Akun (account warming) session."""
    account = await asyncio.to_thread(AccountService.get_by_id, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    
    from app.services.cloak_manager import cloak_manager
    
    proxy_config = {}
    if account.proxy_type != "none" and account.proxy_host:
        proxy_config = {
            "type": account.proxy_type,
            "host": account.proxy_host,
            "port": account.proxy_port,
            "username": account.proxy_username,
            "password": account.proxy_password,
        }
    
    # Start browser if not running
    inst = cloak_manager.get_instance(account_id)
    if not inst or inst.status != "running":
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
            inst = await cloak_manager.start_browser(
                account_id=account.id,
                account_name=account.name,
                cdp_port=account.cdp_port,
                profile_path=account.cloak_profile_path,
                proxy_config=proxy_config if proxy_config.get("host") else None
            )
            account.status = inst.status
            account.health_score = inst.health_score
            await asyncio.to_thread(AccountService.update, account)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Failed to start browser: {str(e)}")
    
    # Wait for browser to be ready
    import asyncio
    for _ in range(10):  # Wait up to 10 seconds
        inst = cloak_manager.get_instance(account_id)
        if inst and inst.status == "running":
            break
        await asyncio.sleep(1)
    
    # Check if browser is running
    inst = cloak_manager.get_instance(account_id)
    if not inst or inst.status != "running":
        raise HTTPException(status_code=400, detail="Browser not running")
    
    # Return modal with progress tracking
    from fastapi.templating import Jinja2Templates
    templates = Jinja2Templates(directory="app/templates")
    return templates.TemplateResponse(
        request,
        "components/rawat_akun_progress_modal.html",
        {"account": account}
    )


@router.post("/{account_id}/rawat-akun/run")
async def run_rawat_akun(account_id: int, config: Optional[dict] = None):
    """Run Rawat Akun session with optional custom config."""
    account = await asyncio.to_thread(AccountService.get_by_id, account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    
    from app.services.rawat_akun_service import rawat_akun_service
    from app.services.rawat_akun_service import HumanizationConfig
    
    # Parse custom config if provided
    config = HumanizationConfig.from_dict(config) if config else None
    
    # Ensure browser is running
    inst = cloak_manager.get_instance(account_id)
    if not inst or inst.status != "running":
        raise HTTPException(status_code=400, detail="Browser not running. Start browser first.")
    
    # Run session
    result = await rawat_akun_service.run_session(
        account_id=account_id,
        config=config
    )
    
    return {
        "success": result.get("success", False),
        "message": "Rawat Akun session completed" if result.get("success") else "Rawat Akun session failed",
        "stats": result.get("stats", {}),
        "duration_seconds": result.get("duration_seconds", 0),
        "results_count": len(result.get("results", []))
    }


@router.post("/{account_id}/rawat-akun/stop")
async def stop_rawat_akun(account_id: int):
    """Stop Rawat Akun session (alias for stopping browser)."""
    from app.services.cloak_manager import cloak_manager
    await cloak_manager.stop_browser(account_id)
    return {"message": "Rawat Akun session stopped", "account_id": account_id}