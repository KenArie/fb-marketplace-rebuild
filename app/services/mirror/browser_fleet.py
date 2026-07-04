import asyncio
"""
Browser Fleet Manager - Multi-account browser lifecycle management for Full Mirroring Architecture.
Uses Playwright persistent contexts and exposes CDP ports for the Mirror Engine.

Phase 5 additions:
  - Circuit breaker per account (prevents crash loops)
  - Exponential backoff on restart
  - Auto-recovery on startup for accounts that were previously "running"
  - Health score degradation + auto-restart when depleted
  - Detailed WS log events for each lifecycle transition
"""
import os
import platform
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, Optional, Any, List
import logging
import time
import json

try:
    from playwright.async_api import async_playwright
    from cloakbrowser import build_args
    CLOAKBROWSER_AVAILABLE = True
except ImportError as e:
    CLOAKBROWSER_AVAILABLE = False
    CLOAKBROWSER_ERROR = str(e)

from app.services.ws_manager import log_info, log_warning, log_error, log_success

logger = logging.getLogger(__name__)

HOME = Path.home()
HERMES_DIR = HOME / ".hermes"
PROFILES_DIR = HERMES_DIR / "cloakbrowser_profiles"

SYSTEM = platform.system()
VIRTUAL_DISPLAY = ":99" if SYSTEM == "Linux" else None
PHYSICAL_DISPLAY = ":0" if SYSTEM == "Linux" else None

# Circuit breaker config
MAX_CONSECUTIVE_FAILURES = 5    # trips the circuit after this many failures
CIRCUIT_RESET_MINUTES = 10      # open circuit resets after this many minutes
RESTART_BACKOFF = [2, 5, 10, 30, 60]  # seconds between restart attempts


@dataclass
class BrowserInstance:
    """Tracks a running Browser instance."""
    account_id: int
    account_name: str
    cdp_port: int
    profile_path: Path
    proxy_config: Dict[str, Any] = field(default_factory=dict)

    # Playwright objects
    playwright: Any = None
    browser_context: Any = None
    task: Optional[asyncio.Task] = None

    started_at: Optional[datetime] = None
    status: str = "stopped"       # stopped | starting | running | error | stopping
    health_score: int = 100
    last_health_check: Optional[datetime] = None
    cdp_ws_url: Optional[str] = None
    _display: Optional[str] = None

    # Circuit breaker state
    consecutive_failures: int = 0
    circuit_open: bool = False          # True = circuit tripped, no restart allowed
    circuit_tripped_at: Optional[datetime] = None
    total_restarts: int = 0


class BrowserFleetManager:
    """
    Manages the lifecycle of persistent browser contexts.
    
    Features (Phase 5):
      - Circuit breaker: halts restart loop after MAX_CONSECUTIVE_FAILURES
      - Exponential backoff on restart
      - Auto-recovery on server startup for accounts that were "running"
      - Health score with auto-restart when health depleted
    """

    def __init__(self):
        self.instances: Dict[int, BrowserInstance] = {}
        self._health_check_task: Optional[asyncio.Task] = None
        self._running = False

    async def start(self):
        self._running = True
        self._health_check_task = asyncio.create_task(self._health_check_loop())
        log_info("system", "BrowserFleetManager started", "browser_fleet")
        # Phase 5: auto-recover previously running accounts
        asyncio.create_task(self._auto_recover())

    async def stop(self):
        self._running = False
        if self._health_check_task:
            self._health_check_task.cancel()
            try:
                await self._health_check_task
            except asyncio.CancelledError:
                pass
        for account_id in list(self.instances.keys()):
            await self.stop_browser(account_id)
        log_info("system", "BrowserFleetManager stopped", "browser_fleet")

    # ─── Auto-recovery ────────────────────────────────────────────────────────

    async def attach_to_existing(self, account_id: int, account_name: str,
                                 cdp_port: int, profile_path: str,
                                 proxy_config: Optional[Dict[str, Any]] = None) -> Optional[BrowserInstance]:
        """
        Attach to an ALREADY RUNNING browser via its CDP port.
        Does NOT launch a new browser process — safe for sessions that are
        already logged in to Facebook.
        """
        # 1. Check if the CDP port actually responds
        try:
            import httpx
            async with httpx.AsyncClient() as client:
                resp = await client.get(
                    f"http://localhost:{cdp_port}/json/version", timeout=5.0
                )
                if resp.status_code != 200:
                    return None
                version_data = resp.json()
                cdp_ws_url = version_data.get("webSocketDebuggerUrl")
                if not cdp_ws_url:
                    return None
        except Exception:
            return None

        log_info(account_name,
                 f"Attaching to existing browser on CDP port {cdp_port}",
                 "browser_fleet")

        # 2. Connect Playwright over CDP (read-only attach, no new process)
        try:
            pw = await async_playwright().start()
            browser = await pw.chromium.connect_over_cdp(f"http://localhost:{cdp_port}")

            # Get the default context (the one the user is already logged into)
            contexts = browser.contexts
            if contexts:
                context = contexts[0]
            else:
                context = await browser.new_context()

            inst = BrowserInstance(
                account_id=account_id,
                account_name=account_name,
                cdp_port=cdp_port,
                profile_path=Path(profile_path).expanduser(),
                proxy_config=proxy_config or {},
                playwright=pw,
                browser_context=context,
                status="running",
                health_score=100,
                started_at=datetime.now(),
                cdp_ws_url=cdp_ws_url,
            )
            # Store the browser object so we can clean up later
            inst._browser = browser

            self.instances[account_id] = inst
            log_success(account_name,
                        f"Attached to existing browser: {account_name} on port {cdp_port} "
                        f"({len(context.pages)} pages open)",
                        "browser_fleet")
            return inst

        except Exception as e:
            log_error(account_name,
                      f"Failed to attach to existing browser for {account_name}: {e}",
                      "browser_fleet")
            return None

    async def _auto_recover(self):
        """Reconnect to browsers that are already running from a previous session.
        
        Strategy: FIRST try to attach to existing CDP ports (safe, no new browser).
        Only fall back to start_browser if the CDP port is not responding AND
        cookies exist.
        """
        await asyncio.sleep(3)   # wait for DB to be ready
        try:
            from app.services.account_service import AccountService
            accounts = AccountService.get_all()
            to_recover = [a for a in accounts if a.status == "running"]
            if not to_recover:
                return

            log_info("system",
                     f"Auto-recovering {len(to_recover)} browser(s) from previous session",
                     "browser_fleet")

            for acc in to_recover:
                # PRIORITY: Try to attach to an already-running browser (safe)
                inst = await self.attach_to_existing(
                    account_id=acc.id,
                    account_name=acc.name,
                    cdp_port=acc.cdp_port,
                    profile_path=acc.cloak_profile_path,
                )
                if inst:
                    log_success(acc.name, f"Browser re-attached: {acc.name}", "browser_fleet")
                    await asyncio.sleep(1)
                    continue

                # FALLBACK: CDP port not responding — browser is truly dead
                # Only launch a new one if cookies exist
                if not self._has_cookies(acc.id):
                    log_warning(acc.name,
                                f"Skipping recovery for {acc.name}: no saved cookies and no running browser",
                                "browser_fleet")
                    AccountService.update_status(acc.id, "stopped")
                    continue

                proxy_config = {}
                if getattr(acc, "proxy_type", "none") != "none" and getattr(acc, "proxy_host", None):
                    proxy_config = {
                        "host": acc.proxy_host,
                        "port": acc.proxy_port,
                        "username": getattr(acc, "proxy_username", ""),
                        "password": getattr(acc, "proxy_password", ""),
                    }

                try:
                    await self.start_browser(
                        account_id=acc.id,
                        account_name=acc.name,
                        cdp_port=acc.cdp_port,
                        profile_path=acc.cloak_profile_path,
                        proxy_config=proxy_config or None,
                        background=True,
                    )
                    log_success(acc.name, f"Browser recovered (new launch): {acc.name}", "browser_fleet")
                except Exception as e:
                    log_error(acc.name, f"Recovery failed for {acc.name}: {e}", "browser_fleet")
                    AccountService.update_status(acc.id, "stopped")

                await asyncio.sleep(2)   # stagger to avoid resource spike

        except Exception as e:
            log_error("system", f"Auto-recovery error: {e}", "browser_fleet")

    def _has_cookies(self, account_id: int) -> bool:
        """Check if account has valid cookies saved in its profile directory."""
        profile_path = PROFILES_DIR / f"account_{account_id}"
        
        # Check both possible cookie locations (Playwright and Chrome CDP)
        json_cookies = profile_path / "cookies.json"
        sqlite_cookies = profile_path / "Default" / "Cookies"
        
        return (json_cookies.exists() and json_cookies.stat().st_size > 0) or \
               (sqlite_cookies.exists() and sqlite_cookies.stat().st_size > 0)

    # ─── Browser Control ──────────────────────────────────────────────────────

    async def start_browser(
        self,
        account_id: int,
        account_name: str,
        cdp_port: int,
        profile_path: str,
        proxy_config: Optional[Dict[str, Any]] = None,
        background: bool = True,
        initial_url: Optional[str] = None,
    ) -> BrowserInstance:
        """Launch a browser context for an account."""
        if account_id in self.instances:
            inst = self.instances[account_id]
            if inst.status in ("running", "starting"):
                if initial_url:
                    async def delayed_navigate():
                        for _ in range(30):
                            if inst.status == "running":
                                await self.navigate(inst.account_id, initial_url)
                                break
                            await asyncio.sleep(1)
                    asyncio.create_task(delayed_navigate())
                return inst
            # Check circuit breaker
            if inst.circuit_open:
                elapsed = (datetime.now() - inst.circuit_tripped_at).total_seconds() / 60
                if elapsed < CIRCUIT_RESET_MINUTES:
                    log_warning(account_name,
                                f"Circuit open for {account_name} — "
                                f"{CIRCUIT_RESET_MINUTES - int(elapsed)}m until reset",
                                "browser_fleet")
                    if initial_url:
                        async def delayed_navigate():
                            for _ in range(30):
                                if inst.status == "running":
                                    await self.navigate(inst.account_id, initial_url)
                                    break
                                await asyncio.sleep(1)
                        asyncio.create_task(delayed_navigate())
                    return inst
                else:
                    # Reset circuit
                    inst.circuit_open = False
                    inst.consecutive_failures = 0
                    log_info(account_name, f"Circuit reset for {account_name}", "browser_fleet")

        inst_display = VIRTUAL_DISPLAY if background else PHYSICAL_DISPLAY

        inst = BrowserInstance(
            account_id=account_id,
            account_name=account_name,
            cdp_port=cdp_port,
            profile_path=Path(profile_path).expanduser(),
            proxy_config=proxy_config or {},
            status="starting",
            started_at=datetime.now(),
            _display=inst_display,
        )
        self.instances[account_id] = inst
        inst.profile_path.mkdir(parents=True, exist_ok=True)

        task = asyncio.create_task(self._run_browser(inst))
        inst.task = task
        task.add_done_callback(self._browser_task_done)
        if initial_url:
            async def delayed_navigate():
                for _ in range(30):
                    if inst.status == "running":
                        await self.navigate(inst.account_id, initial_url)
                        break
                    await asyncio.sleep(1)
            asyncio.create_task(delayed_navigate())
        return inst

    def _browser_task_done(self, task: asyncio.Task):
        try:
            task.result()
        except asyncio.CancelledError:
            pass
        except Exception as e:
            log_error("system", f"Browser task exception: {e}", "browser_fleet")

    async def _run_browser(self, inst: BrowserInstance):
        """Main browser run loop with exponential backoff restart."""
        attempt = 0
        while self._running:
            try:
                await self._launch_context(inst)
                # Successful launch — reset failure counter
                inst.consecutive_failures = 0
                attempt = 0

                # Keep-alive
                while self._running and inst.status == "running":
                    await asyncio.sleep(5)

            except asyncio.CancelledError:
                break
            except Exception as e:
                inst.consecutive_failures += 1
                inst.status = "error"
                inst.health_score = 0
                log_error(inst.account_name,
                          f"Browser {inst.account_name} crashed (failure #{inst.consecutive_failures}): {e}",
                          "browser_fleet")

                # Trip circuit breaker
                if inst.consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                    inst.circuit_open = True
                    inst.circuit_tripped_at = datetime.now()
                    log_error(inst.account_name,
                              f"Circuit OPEN for {inst.account_name} after "
                              f"{MAX_CONSECUTIVE_FAILURES} failures — pausing restarts for "
                              f"{CIRCUIT_RESET_MINUTES}m",
                              "browser_fleet")
                    break

                # Exponential backoff before retry
                backoff = RESTART_BACKOFF[min(attempt, len(RESTART_BACKOFF) - 1)]
                log_warning(inst.account_name,
                            f"Retrying {inst.account_name} in {backoff}s (attempt {attempt + 1})",
                            "browser_fleet")
                await asyncio.sleep(backoff)
                attempt += 1
                inst.total_restarts += 1

            finally:
                await self._cleanup_playwright(inst)

        inst.status = "stopped"
        try:
            from app.services.account_service import AccountService
            AccountService.update_status(inst.account_id, "stopped")
        except Exception:
            pass

    async def _launch_context(self, inst: BrowserInstance):
        """One-shot launch of a CloakBrowser stealth context."""
        if not CLOAKBROWSER_AVAILABLE:
            raise RuntimeError(f"CloakBrowser not available: {CLOAKBROWSER_ERROR}")

        # Set DISPLAY env for CloakBrowser/Chromium process on Linux
        if SYSTEM == "Linux":
            os.environ["DISPLAY"] = inst._display or ":99"
            os.environ.pop("WAYLAND_DISPLAY", None)

        is_background = (inst._display == VIRTUAL_DISPLAY) if SYSTEM == "Linux" else not inst._display
        # On Linux: always use headed mode on Xvfb (headless is detectable by FB)
        # On other OS: use headless when running in background
        use_headless = False if SYSTEM == "Linux" else (not is_background is False)

        # Build proxy string for CloakBrowser
        proxy_url = None
        proxy = inst.proxy_config
        if proxy and proxy.get("host"):
            proxy_str = f"{proxy['host']}:{proxy.get('port', '')}"
            if proxy.get("username") and proxy.get("password"):
                proxy_str = f"{proxy['username']}:{proxy['password']}@{proxy_str}"
            proxy_url = f"http://{proxy_str}"

        # Extra args: CDP remote debugging port so we can control the browser
        extra_args = [
            f"--remote-debugging-port={inst.cdp_port}",
            "--remote-allow-origins=*",
            "--no-sandbox",
            "--disable-setuid-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--disable-background-timer-throttling",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
            "--memory-pressure-off",
        ]

        log_info(inst.account_name,
                 f"Launching CloakBrowser for {inst.account_name} "
                 f"(headless={use_headless}, DISPLAY={os.environ.get('DISPLAY', 'N/A')}, cdp_port={inst.cdp_port})",
                 "browser_fleet")

        # Use CloakBrowser's native launch_persistent_context_async
        # This uses the patched stealth binary, NOT stock Playwright Chromium
        from cloakbrowser import launch_persistent_context_async

        inst.browser_context = await launch_persistent_context_async(
            user_data_dir=str(inst.profile_path),
            headless=use_headless,
            proxy=proxy_url,
            args=extra_args,
            stealth_args=True,
            timezone="Asia/Jakarta",
            locale="id-ID",
        )
        inst.playwright = None  # CloakBrowser handles pw lifecycle internally

        await asyncio.sleep(2)
        await self._update_cdp_url(inst)

        inst.status = "running"
        inst.health_score = 100
        inst.started_at = datetime.now()

        from app.services.account_service import AccountService
        AccountService.update_status(inst.account_id, "running", 100)
        log_success(inst.account_name,
                    f"CloakBrowser running: {inst.account_name} on port {inst.cdp_port}",
                    "browser_fleet")

    # ─── CDP / Health ─────────────────────────────────────────────────────────

    async def _update_cdp_url(self, inst: BrowserInstance):
        try:
            import httpx
            async with httpx.AsyncClient() as client:
                resp = await client.get(
                    f"http://localhost:{inst.cdp_port}/json/version", timeout=2.0
                )
                data = resp.json()
                if data.get("webSocketDebuggerUrl"):
                    inst.cdp_ws_url = data["webSocketDebuggerUrl"]
        except Exception:
            pass

    async def _cleanup_playwright(self, inst: BrowserInstance):
        for obj, name in [(inst.browser_context, "context"), (inst.playwright, "playwright")]:
            if obj:
                try:
                    await obj.close() if name == "context" else await obj.stop()
                except Exception:
                    pass
        inst.browser_context = None
        inst.playwright = None

    async def _health_check_loop(self):
        """Every 30s: ping each running browser's CDP port. Degrade score on failure."""
        while self._running:
            await asyncio.sleep(30)
            for inst in list(self.instances.values()):
                if inst.status != "running":
                    continue
                healthy = await self._ping_cdp(inst)
                if healthy:
                    inst.health_score = min(100, inst.health_score + 10)
                    inst.last_health_check = datetime.now()
                else:
                    inst.health_score = max(0, inst.health_score - 25)
                    log_warning(inst.account_name,
                                f"Health check failed for {inst.account_name} "
                                f"(score={inst.health_score})",
                                "browser_fleet")
                    if inst.health_score <= 0:
                        log_error(inst.account_name,
                                  f"Health depleted for {inst.account_name} — marking error",
                                  "browser_fleet")
                        inst.status = "error"
                        # Cancel the keep-alive task so _run_browser retries
                        if inst.task and not inst.task.done():
                            inst.task.cancel()

    async def _ping_cdp(self, inst: BrowserInstance) -> bool:
        try:
            import httpx
            async with httpx.AsyncClient() as client:
                resp = await client.get(
                    f"http://localhost:{inst.cdp_port}/json/version", timeout=4.0
                )
                return resp.status_code == 200
        except Exception:
            return False

    # ─── Stop / Restart ───────────────────────────────────────────────────────

    async def stop_browser(self, account_id: int) -> bool:
        if account_id not in self.instances:
            return False
        inst = self.instances[account_id]
        if inst.status == "stopped":
            return True

        inst.status = "stopping"
        if inst.task and not inst.task.done():
            inst.task.cancel()
            try:
                await inst.task
            except (asyncio.CancelledError, Exception):
                pass

        await self._cleanup_playwright(inst)
        try:
            subprocess.run(["fuser", "-k", f"{inst.cdp_port}/tcp"], capture_output=True)
        except Exception:
            pass

        inst.status = "stopped"
        from app.services.account_service import AccountService
        AccountService.update_status(inst.account_id, "stopped")
        log_info(inst.account_name, f"Browser stopped: {inst.account_name}", "browser_fleet")
        return True

    async def restart_browser(self, account_id: int) -> Optional[BrowserInstance]:
        """Force restart a browser (resets circuit breaker)."""
        inst = self.instances.get(account_id)
        if not inst:
            return None
        # Reset circuit breaker state
        inst.circuit_open = False
        inst.consecutive_failures = 0
        await self.stop_browser(account_id)
        await asyncio.sleep(2)
        return await self.start_browser(
            account_id=inst.account_id,
            account_name=inst.account_name,
            cdp_port=inst.cdp_port,
            profile_path=str(inst.profile_path),
            proxy_config=inst.proxy_config,
        )

    # ─── Status API ───────────────────────────────────────────────────────────

    def get_fleet_status(self) -> list:
        """Return a list of dicts summarising each instance (for health dashboard)."""
        result = []
        for inst in self.instances.values():
            result.append({
                "account_id": inst.account_id,
                "account_name": inst.account_name,
                "cdp_port": inst.cdp_port,
                "status": inst.status,
                "health_score": inst.health_score,
                "circuit_open": inst.circuit_open,
                "consecutive_failures": inst.consecutive_failures,
                "total_restarts": inst.total_restarts,
                "started_at": inst.started_at.isoformat() if inst.started_at else None,
                "last_health_check": inst.last_health_check.isoformat() if inst.last_health_check else None,
                "cdp_ws_url": inst.cdp_ws_url,
            })
        return result


    async def cdp_command(self, account_id: int, method: str, params: Dict = None) -> Any:
        """Send a CDP command to a browser instance."""
        inst = self.instances.get(account_id)
        if not inst or inst.status != "running":
            raise ValueError(f"Browser not running for account {account_id}")
        
        if not inst.cdp_ws_url:
            raise ValueError("CDP WebSocket URL not available")
        
        # Use websockets for persistent connection
        import websockets
        
        try:
            async with websockets.connect(inst.cdp_ws_url) as ws:
                msg_id = int(time.time() * 1000)
                command = {
                    "id": msg_id,
                    "method": method,
                    "params": params or {}
                }
                await ws.send(json.dumps(command))
                
                # Wait for response
                async for message in ws:
                    response = json.loads(message)
                    if response.get("id") == msg_id:
                        if "error" in response:
                            raise Exception(f"CDP error: {response['error']}")
                        return response.get("result")
        except Exception as e:
            log_error(inst.account_name, f"CDP command failed for {inst.account_name}: {e}", "cloak_manager")
            raise
    
    async def get_cookies(self, account_id: int) -> List[Dict]:
        """Get all cookies from a browser instance using Playwright context directly."""
        inst = self.instances.get(account_id)
        if not inst or inst.status != "running":
            raise ValueError(f"Browser not running for account {account_id}")
        
        # PRIMARY: Use Playwright context directly (most reliable, no websocket issues in FastAPI)
        try:
            log_info(inst.account_name, f"Getting cookies via Playwright context for {inst.account_name}", "cloak_manager")
            if inst.browser_context:
                pages = inst.browser_context.pages
                if pages:
                    page = pages[0]
                    # Get cookies via Playwright
                    playwright_cookies = await page.context.cookies()
                    if playwright_cookies:
                        log_info(inst.account_name, f"Got {len(playwright_cookies)} cookies via Playwright directly", "cloak_manager")
                        return [
                            {
                                "name": c["name"],
                                "value": c["value"],
                                "domain": c["domain"],
                                "path": c["path"],
                                "expires": c.get("expires", -1),
                                "size": len(c["name"]) + len(c["value"]),
                                "httpOnly": c.get("httpOnly", True),
                                "secure": c.get("secure", True),
                                "session": c.get("expires", -1) == -1,
                                "sameSite": c.get("sameSite", "Lax"),
                                "priority": "Medium",
                                "sameParty": False,
                                "sourceScheme": "Secure",
                                "sourcePort": 443
                            }
                            for c in playwright_cookies
                        ]
        except Exception as e:
            log_error(inst.account_name, f"Playwright direct cookies failed for {inst.account_name}: {e}", "cloak_manager")
        
        # FALLBACK: Use CDP websockets (for cases where Playwright context not available)
        # Get page target CDP WS URL
        try:
            async with httpx.AsyncClient() as client:
                resp = await client.get(f'http://localhost:{inst.cdp_port}/json/list', timeout=5.0)
                targets = resp.json()
            
            page_target = None
            for t in targets:
                if t.get("type") == "page":
                    page_target = t
                    break
            
            if not page_target or not page_target.get("webSocketDebuggerUrl"):
                raise ValueError("No page target with websocket URL found")
            
            page_ws_url = page_target["webSocketDebuggerUrl"]
            
        except Exception as e:
            log_error(inst.account_name, f"Failed to get page target for cookies: {e}", "cloak_manager")
            raise
        
        # Try websockets with timeout
        import websockets
        import time
        last_error = None
        for attempt in range(3):
            try:
                async with asyncio.timeout(15):
                    async with websockets.connect(page_ws_url) as ws:
                        msg_id = int(time.time() * 1000)
                        command = {
                            "id": msg_id,
                            "method": "Network.getAllCookies",
                            "params": {}
                        }
                        await ws.send(json.dumps(command))
                        
                        async for message in ws:
                            response = json.loads(message)
                            if response.get("id") == msg_id:
                                if "error" in response:
                                    raise Exception(f"CDP error: {response['error']}")
                                log_info(inst.account_name, f"Got cookies via CDP websockets fallback", "cloak_manager")
                                return response.get("result", {}).get("cookies", [])
            except asyncio.TimeoutError:
                last_error = Exception(f"Timeout getting cookies from browser (attempt {attempt+1}/3)")
                log_warning(inst.account_name, f"CDP get_cookies timeout attempt {attempt+1}/3 for {inst.account_name}", "cloak_manager")
                await asyncio.sleep(1)
            except Exception as e:
                last_error = e
                log_warning(inst.account_name, f"CDP get_cookies attempt {attempt+1}/3 failed: {e}", "cloak_manager")
                await asyncio.sleep(1)
        
        # All retries failed
        raise last_error or Exception("Failed to get cookies via all methods")
    
    async def set_cookies(self, account_id: int, cookies: List[Dict]) -> bool:
        """Set cookies in a browser instance using page-level session."""
        inst = self.instances.get(account_id)
        if not inst or inst.status != "running":
            raise ValueError(f"Browser not running for account {account_id}")
        if not inst.cdp_ws_url:
            raise ValueError("CDP WebSocket URL not available")

        import websockets
        
        async with websockets.connect(inst.cdp_ws_url) as ws:
            # First get page target
            msg_id = int(time.time() * 1000)
            await ws.send(json.dumps({"id": msg_id, "method": "Target.getTargets", "params": {}}))
            page_target = None
            async for message in ws:
                response = json.loads(message)
                if response.get("id") == msg_id:
                    for t in response.get("result", {}).get("targetInfos", []):
                        if t.get("type") == "page":
                            page_target = t.get("targetId")
                            break
                    break
            
            if not page_target:
                raise ValueError("No page target found for cookie injection")
            
            # Attach to page target to get session ID
            msg_id = int(time.time() * 1000)
            await ws.send(json.dumps({
                "id": msg_id,
                "method": "Target.attachToTarget",
                "params": {"targetId": page_target, "flatten": True}
            }))
            session_id = None
            async for message in ws:
                response = json.loads(message)
                if response.get("id") == msg_id:
                    session_id = response.get("result", {}).get("sessionId")
                    break
            
            if not session_id:
                raise ValueError("Could not attach to page target")
            
            # Set each cookie using the page session
            for cookie in cookies:
                msg_id = int(time.time() * 1000)
                cmd = {
                    "id": msg_id,
                    "method": "Network.setCookie",
                    "params": cookie,
                    "sessionId": session_id
                }
                await ws.send(json.dumps(cmd))
                async for message in ws:
                    response = json.loads(message)
                    if response.get("id") == msg_id:
                        if "error" in response:
                            log_error(inst.account_name, f"CDP setCookie error: {response['error']}", "cloak_manager")
                            # Continue with other cookies instead of failing
                        break
        return True
    
    async def get_page_html(self, account_id: int) -> str:
        """Get current page HTML via CDP."""
        # Get targets
        result = await self.cdp_command(account_id, "Target.getTargets", {})
        page_target = None
        for target in result.get("targetInfos", []):
            if target.get("type") == "page":
                page_target = target
                break
        
        if not page_target:
            raise ValueError("No page target found")
        
        # Attach to page
        await self.cdp_command(account_id, "Target.attachToTarget", {
            "targetId": page_target["targetId"],
            "flatten": True
        })
        
        # Get document
        result = await self.cdp_command(account_id, "Dom.getDocument", {"depth": -1, "pierce": True})
        root_id = result.get("root", {}).get("nodeId")
        
        if not root_id:
            raise ValueError("Could not get document root")
        
        # Get outerHTML
        result = await self.cdp_command(account_id, "Dom.getOuterHTML", {"nodeId": root_id})
        return result.get("outerHTML", "")
    
    async def navigate(self, account_id: int, url: str) -> bool:
        """Navigate to a URL."""
        result = await self.cdp_command(account_id, "Page.navigate", {"url": url})
        return "frameId" in result
    
    def get_instance(self, account_id: int) -> Optional[BrowserInstance]:
        """Get instance by account ID."""
        return self.instances.get(account_id)
    
    def get_all_instances(self) -> List[BrowserInstance]:
        """Get all instances."""
        return list(self.instances.values())
    
    def get_running_count(self) -> int:
        """Get count of running instances."""
        return sum(1 for i in self.instances.values() if i.status == "running")


# Singleton
browser_fleet = BrowserFleetManager()
