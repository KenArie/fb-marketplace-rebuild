"""
Cookie Manager Service - Handles FB cookie save/load via CDP.
Integrates with CloakBrowser and the new CloakBrowser profile system.
"""
import asyncio
import json
import sqlite3
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Any
from pathlib import Path
from dataclasses import dataclass, asdict

from app.database import get_connection
from app.services.telegram_service import get_telegram_service


@dataclass
class CookieInfo:
    """Cookie information."""
    name: str
    value: str
    domain: str = "facebook.com"
    path: str = "/"
    expires: int = 0
    http_only: bool = True
    secure: bool = True
    same_site: str = "Lax"  # Lax, Strict, None

    def to_cdp_format(self) -> Dict[str, Any]:
        """Convert to CDP cookie format."""
        return {
            "name": self.name,
            "value": self.value,
            "domain": self.domain,
            "path": self.path,
            "expires": self.expires,
            "httpOnly": self.http_only,
            "secure": self.secure,
            "sameSite": self.same_site,
        }

    @classmethod
    def from_cdp(cls, cdp_cookie: Dict[str, Any]) -> "CookieInfo":
        """Create from CDP cookie format."""
        return cls(
            name=cdp_cookie.get("name", ""),
            value=cdp_cookie.get("value", ""),
            domain=cdp_cookie.get("domain", "facebook.com"),
            path=cdp_cookie.get("path", "/"),
            expires=int(cdp_cookie.get("expires", 0)),
            http_only=cdp_cookie.get("httpOnly", True),
            secure=cdp_cookie.get("secure", True),
            same_site=cdp_cookie.get("sameSite", "Lax"),
        )


class CookieManager:
    """Manage FB cookies per account via CDP and database."""

    # Essential FB cookies that must be present
    ESSENTIAL_COOKIES = {
        "c_user": "Facebook user ID",
        "xs": "Session token",
        "fr": "Facebook browser ID",
        "datr": "Browser tracking",
        "sb": "Browser state",
        "presence": "Chat presence",
        "wd": "Window dimensions",
        "dpr": "Device pixel ratio",
    }

    def __init__(self):
        self._profiles: Dict[int, Dict] = {}  # account_id -> profile info

    def _get_account_profile_dir(self, account_id: int) -> Path:
        """Get the profile directory for an account."""
        from app.services.account_service import AccountService
        account = AccountService.get_by_id(account_id)
        if not account:
            raise ValueError(f"Account {account_id} not found")
        
        # Use the cloak profile path from account
        base_path = Path(account.cloak_profile_path).parent if account.cloak_profile_path else Path.home() / ".hermes" / "cloakbrowser" / "profiles"
        return base_path / f"account_{account_id}"

    def _get_cookie_file_path(self, account_id: int) -> Path:
        """Get the cookie file path for an account."""
        profile_dir = self._get_account_profile_dir(account_id)
        return profile_dir / "cookies.json"

    def _get_local_storage_path(self, account_id: int) -> Path:
        """Get the localStorage file path for an account."""
        profile_dir = self._get_account_profile_dir(account_id)
        return profile_dir / "local_storage.json"

    def _get_session_storage_path(self, account_id: int) -> Path:
        """Get the sessionStorage file path for an account."""
        profile_dir = self._get_account_profile_dir(account_id)
        return profile_dir / "session_storage.json"

    def _save_cookies_sync(self, account_id: int, cookies: List[Dict]) -> Dict:
        try:
            profile_dir = self._get_account_profile_dir(account_id)
            profile_dir.mkdir(parents=True, exist_ok=True)

            cookie_file = self._get_cookie_file_path(account_id)
            with open(cookie_file, 'w') as f:
                json.dump(cookies, f, indent=2, ensure_ascii=False)

            self._save_to_db(account_id, "cookies", cookies)
            self._update_last_used(account_id)

            return {
                "success": True,
                "message": f"Saved {len(cookies)} cookies",
                "count": len(cookies)
            }
        except Exception as e:
            return {"success": False, "error": str(e)}

    async def save_cookies(self, account_id: int, cookies: List[Dict]) -> Dict:
        """Save cookies to file and database."""
        return await asyncio.to_thread(self._save_cookies_sync, account_id, cookies)

    def _load_cookies_sync(self, account_id: int) -> List[Dict]:
        cookie_file = self._get_cookie_file_path(account_id)
        if cookie_file.exists():
            try:
                with open(cookie_file, 'r') as f:
                    return json.load(f)
            except Exception:
                pass
        return []

    async def load_cookies(self, account_id: int) -> List[Dict]:
        """Load cookies from file."""
        return await asyncio.to_thread(self._load_cookies_sync, account_id)

    def _save_to_db(self, account_id: int, key: str, value: Any):
        """Save to settings table."""
        try:
            with get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("""
                    INSERT OR REPLACE INTO settings (key, value, updated_at)
                    VALUES (?, ?, ?)
                """, (f"cookie_{account_id}_{key}", json.dumps(value, ensure_ascii=False), datetime.now().isoformat()))
                conn.commit()
        except Exception as e:
            print(f"Error saving to DB: {e}")

    def _load_from_db(self, account_id: int, key: str) -> Optional[Any]:
        """Load from settings table."""
        try:
            with get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT value FROM settings WHERE key = ?", (f"cookie_{account_id}_{key}",))
                row = cursor.fetchone()
                if row:
                    return json.loads(row["value"])
        except Exception as e:
            print(f"Error loading from DB: {e}")
        return None

    def _update_last_used(self, account_id: int):
        """Update last used timestamp."""
        try:
            with get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "UPDATE settings SET value = ?, updated_at = ? WHERE key = ?",
                    (datetime.now().isoformat(), datetime.now().isoformat(), f"cookie_{account_id}_last_used")
                )
                conn.commit()
        except Exception:
            pass

    def get_cookie_status(self, account_id: int) -> Dict:
        """Get cookie status for an account."""
        cookies = self.load_cookies(account_id)
        
        if not cookies:
            return {
                "account_id": account_id,
                "status": "never_saved",
                "valid": False,
                "count": 0,
                "essential": {},
                "expires_at": None,
                "last_updated": None
            }

        # Check essential cookies
        cookie_map = {c["name"]: c for c in cookies}
        essential_status = {}
        min_expires = None

        for cookie_name, description in self.ESSENTIAL_COOKIES.items():
            cookie = cookie_map.get(cookie_name)
            if cookie:
                expires = cookie.get("expires", 0)
                is_expired = expires > 0 and expires < (datetime.now() + timedelta(days=7)).timestamp()
                if expires > 0:
                    expires_dt = datetime.fromtimestamp(expires)
                    if min_expires is None or expires_dt < min_expires:
                        min_expires = expires_dt
                    is_expired = expires < datetime.now().timestamp()
                else:
                    is_expired = False
                    expires_dt = None

                essential_status[cookie_name] = {
                    "present": True,
                    "description": description,
                    "expired": is_expired,
                    "expires_at": expires_dt.isoformat() if expires_dt else None,
                    "domain": cookie.get("domain", ""),
                }
            else:
                essential_status[cookie_name] = {
                    "present": False,
                    "description": description,
                    "expired": True,
                    "expires_at": None,
                    "domain": "",
                }

        # Calculate overall status
        missing_essential = sum(1 for v in essential_status.values() if not v["present"])
        has_expired = sum(1 for v in essential_status.values() if v["expired"])

        if missing_essential == 0 and has_expired == 0:
            status = "valid"
        elif missing_essential == 0 and has_expired > 0:
            status = "expiring_soon"
        else:
            status = "invalid"

        # Get last updated from DB
        last_used = self._load_from_db(account_id, "last_used")
        if not last_used:
            # Try to get from file mtime
            cookie_file = Path.home() / ".hermes" / "cloakbrowser" / "profiles" / f"account_{account_id}" / "cookies.json"
            if cookie_file.exists():
                last_used = datetime.fromtimestamp(cookie_file.stat().st_mtime).isoformat()

        return {
            "account_id": account_id,
            "status": status,
            "valid": status == "valid",
            "count": len(cookies),
            "essential": essential_status,
            "missing_essential": missing_essential,
            "expires_at": min_expires.isoformat() if min_expires else None,
            "last_updated": last_used
        }

    async def save_cookies_from_browser(self, account_id: int) -> Dict:
        """Trigger cookie save from browser via CDP."""
        from app.services.cloak_manager import cloak_manager
        
        inst = cloak_manager.get_instance(account_id)
        if not inst or inst.status != "running":
            return {"success": False, "error": "Browser not running"}
        
        try:
            cookies = await cloak_manager.get_cookies(account_id)
            return self.save_cookies(account_id, cookies)
        except Exception as e:
            return {"success": False, "error": str(e)}

    async def load_cookies_to_browser(self, account_id: int) -> Dict:
        """Load cookies to browser via CDP."""
        from app.services.cloak_manager import cloak_manager
        
        inst = cloak_manager.get_instance(account_id)
        if not inst or inst.status != "running":
            return {"success": False, "error": "Browser not running"}
        
        cookies = self.load_cookies(account_id)
        if not cookies:
            return {"success": False, "error": "No cookies to import"}
        
        try:
            await self._set_cookies_via_cdp(inst, account_id, cookies)
            return {"success": True, "message": f"Loaded {len(cookies)} cookies", "count": len(cookies)}
        except Exception as e:
            return {"success": False, "error": str(e)}

    async def _set_cookies_via_cdp(self, inst, account_id: int, cookies: List[Dict]):
        """Set cookies via CDP."""
        from app.services.cloak_manager import cloak_manager
        
        for cookie in cookies:
            cdp_cookie = {
                "name": cookie.get("name"),
                "value": cookie.get("value"),
                "domain": cookie.get("domain", "facebook.com"),
                "path": cookie.get("path", "/"),
                "secure": cookie.get("secure", True),
                "httpOnly": cookie.get("httpOnly", True),
                "sameSite": cookie.get("sameSite", "Lax"),
            }
            if cookie.get("expires", 0) > 0:
                cdp_cookie["expires"] = cookie["expires"]
            
            await cloak_manager.cdp_command(
                inst.account_id, 
                "Network.setCookie", 
                cdp_cookie
            )

    def parse_cookie_string(self, cookie_string: str) -> List[Dict]:
        """Parse cookie string from DevTools format."""
        cookies = []
        parts = cookie_string.split(";")
        for part in parts:
            part = part.strip()
            if "=" in part:
                name, value = part.split("=", 1)
                cookies.append({
                    "name": name.strip(),
                    "value": value.strip(),
                    "domain": "facebook.com",
                    "path": "/",
                    "secure": True,
                    "httpOnly": True,
                    "sameSite": "Lax"
                })
        return cookies

    def validate_cookies(self, cookies: List[Dict]) -> Dict:
        """Validate cookies for completeness."""
        cookie_map = {c["name"]: c for c in cookies}
        
        missing = []
        expiring = []
        
        for cookie_name, desc in self.ESSENTIAL_COOKIES.items():
            cookie = cookie_map.get(cookie_name)
            if not cookie:
                missing.append(f"{cookie_name} ({desc})")
                continue
            
            expires = cookie.get("expires", 0)
            if expires > 0 and expires < (datetime.now() + timedelta(days=14)).timestamp():
                expiring.append(f"{cookie_name} (expires {datetime.fromtimestamp(expires).strftime('%Y-%m-%d')})")
        
        return {
            "valid": len(missing) == 0,
            "missing_essential": missing,
            "expiring_soon": expiring,
            "total_cookies": len(cookies)
        }


# Global instance
cookie_manager = CookieManager()