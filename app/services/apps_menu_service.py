"""
Apps Menu Service - External app marketplace and registry.
Manages third-party apps that can be launched from dashboard.
"""
import asyncio
import json
import os
import subprocess
from datetime import datetime
from typing import Dict, List, Optional, Any
from dataclasses import dataclass, field, asdict
from enum import Enum
from pathlib import Path

from app.database import get_connection


class AppStatus(str, Enum):
    AVAILABLE = "available"
    INSTALLED = "installed"
    RUNNING = "running"
    ERROR = "error"
    UPDATING = "updating"


class AppCategory(str, Enum):
    MARKETPLACE = "marketplace"      # Tokopedia, Shopee, Lazada
    AUTOMATION = "automation"        # Auto-reply, bulk operations
    ANALYTICS = "analytics"          # Reports, insights
    COMMUNICATION = "communication"  # WhatsApp, Telegram, Email
    UTILITY = "utility"              # File tools, converters


@dataclass
class AppConfig:
    """Configuration for an external app."""
    app_id: str
    name: str
    description: str
    version: str
    category: AppCategory
    author: str
    price: float = 0.0  # 0 = free
    currency: str = "IDR"
    
    # Technical
    repo_url: str = ""           # Git repo
    entry_point: str = "main.py"  # Start script
    requirements: str = "requirements.txt"
    port: int = 0                # 0 = auto-assign
    env_vars: Dict[str, str] = field(default_factory=dict)
    
    # UI
    icon: str = "📦"
    color: str = "blue"
    tags: List[str] = field(default_factory=list)
    
    # Landing page integration
    landing_page_url: str = ""
    purchase_url: str = ""
    
    # Runtime
    status: AppStatus = AppStatus.AVAILABLE
    installed_at: Optional[str] = None
    last_run: Optional[str] = None
    run_count: int = 0
    health_score: int = 100
    
    # Process
    pid: Optional[int] = None
    process: Any = None


@dataclass
class AppInstance:
    """Running instance of an app."""
    instance_id: str
    app_id: str
    status: AppStatus = AppStatus.RUNNING
    started_at: str = field(default_factory=lambda: datetime.now().isoformat())
    pid: Optional[int] = None
    port: Optional[int] = None
    url: Optional[str] = None
    logs: List[str] = field(default_factory=list)


class AppsMenuService:
    """Manage external apps marketplace and runtime."""
    
    def __init__(self):
        self.apps: Dict[str, AppConfig] = {}
        self.instances: Dict[str, AppInstance] = {}
        self._apps_dir = Path.home() / ".hermes" / "apps"
        self._apps_dir.mkdir(parents=True, exist_ok=True)
        self._load_apps()
    
    def _load_apps(self):
        """Load apps from database and local configs."""
        # Load from local registry
        registry_file = self._apps_dir / "registry.json"
        if registry_file.exists():
            try:
                with open(registry_file, 'r') as f:
                    data = json.load(f)
                    for app_data in data.get("apps", []):
                        app = AppConfig(**app_data)
                        self.apps[app.app_id] = app
            except Exception as e:
                print(f"Error loading apps registry: {e}")
        
        # Load from database
        self._load_from_db()
        
        # Register default apps if none exist
        if not self.apps:
            self._register_default_apps()
    
    def _load_from_db(self):
        """Load apps from database."""
        try:
            with get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS apps (
                        app_id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        description TEXT,
                        version TEXT,
                        category TEXT,
                        author TEXT,
                        price REAL DEFAULT 0,
                        currency TEXT DEFAULT 'IDR',
                        repo_url TEXT,
                        entry_point TEXT,
                        requirements TEXT,
                        port INTEGER DEFAULT 0,
                        env_vars TEXT,
                        icon TEXT,
                        color TEXT,
                        tags TEXT,
                        landing_page_url TEXT,
                        purchase_url TEXT,
                        status TEXT DEFAULT 'available',
                        installed_at TEXT,
                        last_run TEXT,
                        run_count INTEGER DEFAULT 0,
                        health_score INTEGER DEFAULT 100,
                        config_json TEXT,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                """)
                
                cursor.execute("SELECT * FROM apps")
                rows = cursor.fetchall()
                for row in rows:
                    app = AppConfig(
                        app_id=row["app_id"],
                        name=row["name"],
                        description=row["description"],
                        version=row["version"],
                        category=AppCategory(row["category"]),
                        author=row["author"],
                        price=row["price"],
                        currency=row["currency"],
                        repo_url=row["repo_url"],
                        entry_point=row["entry_point"],
                        requirements=row["requirements"],
                        port=row["port"],
                        env_vars=json.loads(row["env_vars"]) if row["env_vars"] else {},
                        icon=row["icon"],
                        color=row["color"],
                        tags=json.loads(row["tags"]) if row["tags"] else [],
                        landing_page_url=row["landing_page_url"],
                        purchase_url=row["purchase_url"],
                        status=AppStatus(row["status"]),
                        installed_at=row["installed_at"],
                        last_run=row["last_run"],
                        run_count=row["run_count"],
                        health_score=row["health_score"]
                    )
                    self.apps[app.app_id] = app
        except Exception as e:
            print(f"Error loading apps from DB: {e}")
    
    def _save_app(self, app: AppConfig):
        """Save app to database."""
        try:
            with get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("""
                    INSERT OR REPLACE INTO apps (
                        app_id, name, description, version, category, author,
                        price, currency, repo_url, entry_point, requirements, port,
                        env_vars, icon, color, tags, landing_page_url, purchase_url,
                        status, installed_at, last_run, run_count, health_score,
                        config_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                """, (
                    app.app_id, app.name, app.description, app.version, app.category.value,
                    app.author, app.price, app.currency, app.repo_url, app.entry_point,
                    app.requirements, app.port, json.dumps(app.env_vars),
                    app.icon, app.color, json.dumps(app.tags),
                    app.landing_page_url, app.purchase_url,
                    app.status.value, app.installed_at, app.last_run,
                    app.run_count, app.health_score,
                    json.dumps(asdict(app))
                ))
                conn.commit()
        except Exception as e:
            print(f"Error saving app: {e}")
    
    def _register_default_apps(self):
        """Register built-in default apps."""
        default_apps = [
            AppConfig(
                app_id="tokopedia-scraper",
                name="Tokopedia Scraper",
                description="Scrape produk, harga, dan review dari Tokopedia",
                version="1.0.0",
                category=AppCategory.MARKETPLACE,
                author="FB Marketplace Team",
                price=0,
                repo_url="https://github.com/example/tokopedia-scraper",
                entry_point="scrape.py",
                requirements="requirements.txt",
                port=8510,
                icon="🛍️",
                color="blue",
                tags=["scraper", "tokopedia", "ecommerce"],
                landing_page_url="https://landing.example.com/tokopedia-scraper",
                purchase_url="https://landing.example.com/tokopedia-scraper/checkout"
            ),
            AppConfig(
                app_id="shopee-auto-reply",
                name="Shopee Auto Reply",
                description="Balas otomatis chat buyer di Shopee",
                version="1.0.0",
                category=AppCategory.AUTOMATION,
                author="FB Marketplace Team",
                price=0,
                repo_url="https://github.com/example/shopee-auto-reply",
                entry_point="bot.py",
                requirements="requirements.txt",
                port=8511,
                icon="💬",
                color="green",
                tags=["automation", "shopee", "chatbot"],
                landing_page_url="https://landing.example.com/shopee-auto-reply",
                purchase_url="https://landing.example.com/shopee-auto-reply/checkout"
            ),
            AppConfig(
                app_id="whatsapp-broadcast",
                name="WhatsApp Broadcast",
                description="Kirim broadcast WhatsApp ke banyak kontak",
                version="1.0.0",
                category=AppCategory.COMMUNICATION,
                author="FB Marketplace Team",
                price=0,
                repo_url="https://github.com/example/whatsapp-broadcast",
                entry_point="broadcast.py",
                requirements="requirements.txt",
                port=8512,
                icon="📱",
                color="purple",
                tags=["whatsapp", "broadcast", "marketing"],
                landing_page_url="https://landing.example.com/whatsapp-broadcast",
                purchase_url="https://landing.example.com/whatsapp-broadcast/checkout"
            ),
            AppConfig(
                app_id="tiktok-shop-sync",
                name="TikTok Shop Sync",
                description="Sinkronkan produk FB Marketplace ke TikTok Shop",
                version="1.0.0",
                category=AppCategory.MARKETPLACE,
                author="FB Marketplace Team",
                price=0,
                repo_url="https://github.com/example/tiktok-shop-sync",
                entry_point="sync.py",
                requirements="requirements.txt",
                port=8513,
                icon="🎵",
                color="red",
                tags=["sync", "tiktok", "crosspost"],
                landing_page_url="https://landing.example.com/tiktok-shop-sync",
                purchase_url="https://landing.example.com/tiktok-shop-sync/checkout"
            )
        ]
        
        for app in default_apps:
            self.apps[app.app_id] = app
            self._save_app(app)
    
    # ============================================================
    # Public API
    # ============================================================
    
    def get_all_apps(self, category: Optional[AppCategory] = None, 
                     status: Optional[AppStatus] = None) -> List[AppConfig]:
        """Get all apps with optional filters."""
        apps = list(self.apps.values())
        if category:
            apps = [a for a in apps if a.category == category]
        if status:
            apps = [a for a in apps if a.status == status]
        return apps
    
    def get_app(self, app_id: str) -> Optional[AppConfig]:
        """Get app by ID."""
        return self.apps.get(app_id)
    
    def install_app(self, app_id: str, env_overrides: Optional[Dict] = None) -> Dict:
        """Install an app."""
        app = self.get_app(app_id)
        if not app:
            return {"success": False, "error": "App not found"}
        
        if app.status == AppStatus.INSTALLED:
            return {"success": False, "error": "App already installed"}
        
        try:
            # Clone repo if needed
            install_dir = self._apps_dir / app_id
            if not install_dir.exists():
                if app.repo_url:
                    result = subprocess.run(
                        ["git", "clone", app.repo_url, str(install_dir)],
                        capture_output=True, text=True, timeout=120
                    )
                    if result.returncode != 0:
                        return {"success": False, "error": f"Git clone failed: {result.stderr}"}
            
            # Install dependencies
            req_file = install_dir / app.requirements
            if req_file.exists():
                result = subprocess.run(
                    ["pip", "install", "-r", str(req_file)],
                    capture_output=True, text=True, timeout=300
                )
                if result.returncode != 0:
                    return {"success": False, "error": f"Pip install failed: {result.stderr}"}
            
            # Update app status
            app.status = AppStatus.INSTALLED
            app.installed_at = datetime.now().isoformat()
            if env_overrides:
                app.env_vars.update(env_overrides)
            self._save_app(app)
            
            return {"success": True, "message": f"App {app.name} installed", "app": asdict(app)}
        
        except Exception as e:
            return {"success": False, "error": str(e)}
    
    def run_app(self, app_id: str) -> Dict:
        """Run an installed app."""
        app = self.get_app(app_id)
        if not app:
            return {"success": False, "error": "App not found"}
        
        if app.status != AppStatus.INSTALLED:
            return {"success": False, "error": "App not installed"}
        
        install_dir = self._apps_dir / app_id
        if not install_dir.exists():
            return {"success": False, "error": "App not installed locally"}
        
        try:
            # Prepare environment
            env = os.environ.copy()
            env.update(app.env_vars)
            env["PORT"] = str(app.port or 0)
            
            # Start process
            process = subprocess.Popen(
                ["python", app.entry_point],
                cwd=install_dir,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE
            )
            
            # Update app
            app.status = AppStatus.RUNNING
            app.pid = process.pid
            app.last_run = datetime.now().isoformat()
            app.run_count += 1
            self._save_app(app)
            
            # Track instance
            instance_id = f"{app_id}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
            instance = AppInstance(
                instance_id=instance_id,
                app_id=app_id,
                pid=process.pid,
                port=app.port
            )
            self.instances[instance_id] = instance
            
            return {
                "success": True,
                "message": f"App {app.name} started",
                "instance_id": instance_id,
                "pid": process.pid,
                "port": app.port,
                "url": f"http://localhost:{app.port}" if app.port else None
            }
        
        except Exception as e:
            app.status = AppStatus.ERROR
            self._save_app(app)
            return {"success": False, "error": str(e)}
    
    def stop_app(self, app_id: str, instance_id: Optional[str] = None) -> Dict:
        """Stop a running app."""
        app = self.get_app(app_id)
        if not app:
            return {"success": False, "error": "App not found"}
        
        try:
            if app.pid:
                import signal
                os.kill(app.pid, signal.SIGTERM)
                app.pid = None
            
            # Stop instances
            if instance_id and instance_id in self.instances:
                del self.instances[instance_id]
            else:
                # Stop all instances for this app
                to_delete = [iid for iid, inst in self.instances.items() if inst.app_id == app_id]
                for iid in to_delete:
                    del self.instances[iid]
            
            app.status = AppStatus.INSTALLED
            self._save_app(app)
            
            return {"success": True, "message": f"App {app.name} stopped"}
        
        except Exception as e:
            return {"success": False, "error": str(e)}
    
    def uninstall_app(self, app_id: str) -> Dict:
        """Uninstall an app."""
        app = self.get_app(app_id)
        if not app:
            return {"success": False, "error": "App not found"}
        
        # Stop if running
        if app.status == AppStatus.RUNNING:
            self.stop_app(app_id)
        
        # Remove install directory
        install_dir = self._apps_dir / app_id
        if install_dir.exists():
            import shutil
            shutil.rmtree(install_dir)
        
        # Update status
        app.status = AppStatus.AVAILABLE
        app.installed_at = None
        app.pid = None
        self._save_app(app)
        
        return {"success": True, "message": f"App {app.name} uninstalled"}
    
    def get_categories(self) -> List[Dict]:
        """Get app categories with counts."""
        categories = []
        for cat in AppCategory:
            apps = [a for a in self.apps.values() if a.category == cat]
            categories.append({
                "category": cat.value,
                "label": cat.value.replace("_", " ").title(),
                "count": len(apps),
                "installed": len([a for a in apps if a.status == AppStatus.INSTALLED]),
                "running": len([a for a in apps if a.status == AppStatus.RUNNING])
            })
        return categories
    
    def get_running_instances(self) -> List[AppInstance]:
        """Get all running app instances."""
        return list(self.instances.values())


# Global instance
apps_menu_service = AppsMenuService()