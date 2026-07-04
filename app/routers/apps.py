from fastapi import APIRouter, HTTPException, Query, Request, Body
from typing import List, Optional
from pydantic import BaseModel
from datetime import datetime
from dataclasses import asdict

from app.services.apps_menu_service import (
    apps_menu_service, 
    AppConfig, 
    AppInstance,
    AppStatus, 
    AppCategory
)

router = APIRouter(prefix="/api/apps", tags=["apps"])


# Pydantic Models
class AppCreateRequest(BaseModel):
    name: str
    description: str
    version: str = "1.0.0"
    category: AppCategory
    author: str
    price: float = 0.0
    repo_url: str = ""
    entry_point: str = "main.py"
    requirements: str = "requirements.txt"
    port: int = 0
    env_vars: dict = {}
    icon: str = "📦"
    color: str = "blue"
    tags: List[str] = []
    landing_page_url: str = ""
    purchase_url: str = ""


class AppUpdateRequest(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    version: Optional[str] = None
    price: Optional[float] = None
    repo_url: Optional[str] = None
    entry_point: Optional[str] = None
    requirements: Optional[str] = None
    port: Optional[int] = None
    env_vars: Optional[dict] = None
    icon: Optional[str] = None
    color: Optional[str] = None
    tags: Optional[List[str]] = None
    landing_page_url: Optional[str] = None
    purchase_url: Optional[str] = None


class InstallRequest(BaseModel):
    env_overrides: dict = {}


class RunRequest(BaseModel):
    pass


class AppResponse(BaseModel):
    app_id: str
    name: str
    description: str
    version: str
    category: str
    author: str
    price: float
    currency: str
    repo_url: str
    entry_point: str
    requirements: str
    port: int
    env_vars: dict
    icon: str
    color: str
    tags: List[str]
    landing_page_url: str
    purchase_url: str
    status: str
    installed_at: Optional[str]
    last_run: Optional[str]
    run_count: int
    health_score: int


class InstanceResponse(BaseModel):
    instance_id: str
    app_id: str
    status: str
    started_at: str
    pid: Optional[int]
    port: Optional[int]
    url: Optional[str]


# ============================================================
# App Registry Endpoints
# ============================================================

@router.get("")
async def list_apps(
    category: Optional[AppCategory] = None,
    status: Optional[AppStatus] = None
):
    """List all apps with optional filters."""
    apps = apps_menu_service.get_all_apps(category, status)
    return [asdict(app) for app in apps]


@router.get("/categories")
async def get_categories():
    """Get app categories with counts."""
    return apps_menu_service.get_categories()


@router.get("/{app_id}")
async def get_app(app_id: str):
    """Get app details."""
    app = apps_menu_service.get_app(app_id)
    if not app:
        raise HTTPException(status_code=404, detail="App not found")
    return asdict(app)


@router.post("", status_code=201)
async def create_app(data: AppCreateRequest):
    """Register a new app."""
    if apps_menu_service.get_app(data.name.lower().replace(" ", "-")):
        raise HTTPException(status_code=400, detail="App with this name already exists")
    
    app = AppConfig(
        app_id=data.name.lower().replace(" ", "-"),
        **data.dict()
    )
    
    apps_menu_service.apps[app.app_id] = app
    apps_menu_service._save_app(app)
    
    return asdict(app)


@router.patch("/{app_id}")
async def update_app(app_id: str, data: AppUpdateRequest):
    """Update app configuration."""
    app = apps_menu_service.get_app(app_id)
    if not app:
        raise HTTPException(status_code=404, detail="App not found")
    
    updates = data.dict(exclude_unset=True)
    for key, value in updates.items():
        if hasattr(app, key):
            setattr(app, key, value)
    
    apps_menu_service._save_app(app)
    return asdict(app)


@router.delete("/{app_id}")
def delete_app(app_id: str):
    """Delete app from registry."""
    app = apps_menu_service.get_app(app_id)
    if not app:
        raise HTTPException(status_code=404, detail="App not found")
    
    # Uninstall first if installed
    if app.status != AppStatus.AVAILABLE:
        apps_menu_service.uninstall_app(app_id)
    
    # Remove from registry
    del apps_menu_service.apps[app_id]
    
    # Remove from DB
    try:
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM apps WHERE app_id = ?", (app_id,))
            conn.commit()
    except:
        pass
    
    return {"success": True, "message": "App deleted"}


# ============================================================
# Installation Endpoints
# ============================================================

@router.post("/{app_id}/install")
async def install_app(app_id: str, req: InstallRequest = InstallRequest()):
    """Install an app."""
    result = apps_menu_service.install_app(app_id, req.env_overrides)
    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("error", "Install failed"))
    return result


@router.post("/{app_id}/uninstall")
async def uninstall_app(app_id: str):
    """Uninstall an app."""
    result = apps_menu_service.uninstall_app(app_id)
    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("error", "Uninstall failed"))
    return result


# ============================================================
# Runtime Endpoints
# ============================================================

@router.post("/{app_id}/run")
async def run_app(app_id: str, req: RunRequest = RunRequest()):
    """Run an installed app."""
    result = apps_menu_service.run_app(app_id)
    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("error", "Run failed"))
    return result


@router.post("/{app_id}/stop")
async def stop_app(app_id: str, instance_id: Optional[str] = Query(None)):
    """Stop a running app."""
    result = apps_menu_service.stop_app(app_id, instance_id)
    if not result.get("success"):
        raise HTTPException(status_code=400, detail=result.get("error", "Stop failed"))
    return result


@router.get("/{app_id}/instances", response_model=List[InstanceResponse])
async def get_app_instances(app_id: str):
    """Get running instances for an app."""
    instances = [i for i in apps_menu_service.instances.values() if i.app_id == app_id]
    return [asdict(i) for i in instances]


@router.get("/instances", response_model=List[InstanceResponse])
async def get_all_instances():
    """Get all running instances."""
    return [asdict(i) for i in apps_menu_service.instances.values()]


# ============================================================
# Apps Page Endpoint
# ============================================================

@router.get("/page/marketplace")
async def get_marketplace_page():
    """Get data for marketplace page."""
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
    installed = len([a for a in apps if a.status == AppStatus.INSTALLED])
    running = len([a for a in apps if a.status == AppStatus.RUNNING])
    
    return {
        "stats": {
            "total": total,
            "installed": installed,
            "running": running,
            "free": len([a for a in apps if a.price == 0]),
            "paid": len([a for a in apps if a.price > 0])
        },
        "categories": categorized
    }


@router.get("/page/installed")
async def get_installed_page():
    """Get data for installed apps page."""
    apps = [a for a in apps_menu_service.get_all_apps() if a.status != AppStatus.AVAILABLE]
    return [asdict(app) for app in apps]


@router.get("/page/running")
async def get_running_page():
    """Get data for running apps page."""
    instances = apps_menu_service.get_running_instances()
    return [asdict(inst) for inst in instances]


# Helper imports
from app.database import get_connection
import json