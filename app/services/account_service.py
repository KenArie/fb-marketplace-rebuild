from typing import List, Optional
from datetime import datetime
import sqlite3

from app.database import get_connection, get_db_path
from app.models.account import Account


class AccountService:
    @staticmethod
    def create(account: Account) -> Account:
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                INSERT INTO accounts (
                    name, cloak_profile_path, cdp_port,
                    proxy_type, proxy_host, proxy_port, proxy_username, proxy_password,
                    status, health_score
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    account.name,
                    account.cloak_profile_path,
                    account.cdp_port,
                    account.proxy_type,
                    account.proxy_host,
                    account.proxy_port,
                    account.proxy_username,
                    account.proxy_password,
                    account.status,
                    account.health_score,
                ),
            )
            conn.commit()
            account.id = cursor.lastrowid
            # Fetch created timestamps
            cursor.execute(
                "SELECT created_at, updated_at FROM accounts WHERE id = ?",
                (account.id,),
            )
            row = cursor.fetchone()
            if row:
                account.created_at = datetime.fromisoformat(row["created_at"])
                account.updated_at = datetime.fromisoformat(row["updated_at"])
        return account

    @staticmethod
    def get_by_id(account_id: int) -> Optional[Account]:
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM accounts WHERE id = ?", (account_id,))
            row = cursor.fetchone()
            return Account.from_row(row) if row else None

    @staticmethod
    def get_by_name(name: str) -> Optional[Account]:
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM accounts WHERE name = ?", (name,))
            row = cursor.fetchone()
            return Account.from_row(row) if row else None

    @staticmethod
    def get_all() -> List[Account]:
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM accounts ORDER BY created_at DESC")
            rows = cursor.fetchall()
            return [Account.from_row(row) for row in rows]

    @staticmethod
    def update(account: Account) -> Account:
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
                UPDATE accounts SET
                    name = ?,
                    cloak_profile_path = ?,
                    cdp_port = ?,
                    proxy_type = ?,
                    proxy_host = ?,
                    proxy_port = ?,
                    proxy_username = ?,
                    proxy_password = ?,
                    status = ?,
                    health_score = ?,
                    action_mode = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    account.name,
                    account.cloak_profile_path,
                    account.cdp_port,
                    account.proxy_type,
                    account.proxy_host,
                    account.proxy_port,
                    account.proxy_username,
                    account.proxy_password,
                    account.status,
                    account.health_score,
                    (account.action_mode or "auto"),
                    account.id,
                ),
            )
            conn.commit()
            # Refresh timestamps
            cursor.execute(
                "SELECT created_at, updated_at FROM accounts WHERE id = ?",
                (account.id,),
            )
            row = cursor.fetchone()
            if row:
                account.created_at = datetime.fromisoformat(row["created_at"])
                account.updated_at = datetime.fromisoformat(row["updated_at"])
        return account

    @staticmethod
    def update_status(account_id: int, status: str, health_score: int = None) -> bool:
        """Update only status and optionally health_score for an account."""
        with get_connection() as conn:
            cursor = conn.cursor()
            if health_score is not None:
                cursor.execute(
                    "UPDATE accounts SET status = ?, health_score = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (status, health_score, account_id)
                )
            else:
                cursor.execute(
                    "UPDATE accounts SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    (status, account_id)
                )
            conn.commit()
            return cursor.rowcount > 0

    @staticmethod
    def set_action_mode(account_id: int, action_mode: str) -> bool:
        mode = (action_mode or "auto").strip().lower()
        if mode not in {"auto", "mirror", "fallback"}:
            mode = "auto"
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE accounts SET action_mode = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (mode, account_id),
            )
            conn.commit()
            return cursor.rowcount > 0

    @staticmethod
    def get_action_mode(account_id: int) -> str:
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT action_mode FROM accounts WHERE id = ?", (account_id,))
            row = cursor.fetchone()
            if not row:
                return "auto"
            val = row["action_mode"] if isinstance(row, sqlite3.Row) else row[0]
            mode = (val or "auto").strip().lower()
            return mode if mode in {"auto", "mirror", "fallback"} else "auto"

    @staticmethod
    def delete(account_id: int) -> bool:
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
            conn.commit()
            return cursor.rowcount > 0

    @staticmethod
    def get_next_cdp_port() -> int:
        """Get next available CDP port starting from 9222."""
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT MAX(cdp_port) as max_port FROM accounts")
            row = cursor.fetchone()
            max_port = row["max_port"] if row and row["max_port"] else 9221
            return max_port + 1

    @staticmethod
    def is_cdp_port_taken(port: int) -> bool:
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT 1 FROM accounts WHERE cdp_port = ?", (port,))
            return cursor.fetchone() is not None

    @staticmethod
    def is_name_taken(name: str) -> bool:
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT 1 FROM accounts WHERE name = ?", (name,))
            return cursor.fetchone() is not None