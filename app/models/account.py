from dataclasses import dataclass
from datetime import datetime
from typing import Optional
import sqlite3
import json


@dataclass
class Account:
    id: Optional[int] = None
    name: str = ""
    cloak_profile_path: str = ""
    cdp_port: int = 9222
    proxy_type: str = "none"  # none, static, rotating
    proxy_host: Optional[str] = None
    proxy_port: Optional[int] = None
    proxy_username: Optional[str] = None
    proxy_password: Optional[str] = None
    status: str = "stopped"  # stopped, running, error
    health_score: int = 100
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    action_mode: str = "auto"  # auto | mirror | fallback

    def effective_action_mode(self) -> str:
        mode = (self.action_mode or "auto").strip().lower()
        return mode if mode in {"mirror", "fallback", "auto"} else "auto"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "cloak_profile_path": self.cloak_profile_path,
            "cdp_port": self.cdp_port,
            "proxy_type": self.proxy_type,
            "proxy_host": self.proxy_host,
            "proxy_port": self.proxy_port,
            "proxy_username": self.proxy_username,
            "proxy_password": self.proxy_password,
            "status": self.status,
            "health_score": self.health_score,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
            "action_mode": self.action_mode or "auto",
        }

    def proxy_config(self) -> dict:
        return {
            "type": self.proxy_type,
            "host": self.proxy_host,
            "port": self.proxy_port,
            "username": self.proxy_username,
            "password": self.proxy_password,
        }

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "Account":
        return cls(
            id=row["id"],
            name=row["name"],
            cloak_profile_path=row["cloak_profile_path"],
            cdp_port=row["cdp_port"],
            proxy_type=row["proxy_type"],
            proxy_host=row["proxy_host"],
            proxy_port=row["proxy_port"],
            proxy_username=row["proxy_username"],
            proxy_password=row["proxy_password"],
            status=row["status"],
            health_score=row["health_score"],
            created_at=datetime.fromisoformat(row["created_at"]) if row["created_at"] else None,
            updated_at=datetime.fromisoformat(row["updated_at"]) if row["updated_at"] else None,
            action_mode=((row.get("action_mode") if isinstance(row, dict) else row["action_mode"]) or "auto") if "action_mode" in (row.keys() if hasattr(row, "keys") else []) else "auto",
        )