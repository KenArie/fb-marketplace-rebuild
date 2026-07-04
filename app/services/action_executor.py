"""
Action executor abstraction for listing actions (Kelola Postingan).

Dual-mode executor with feature-flagged rollout:
  - SelectorFallbackExecutor: current DOM-selector flow (stable).
  - MirrorActionExecutor  : observer/mirror-backed automation.

Backend tries mirror first when account.action_mode == 'mirror'.
When 'auto', it tries mirror and falls back to selector on failure/timeout.
When 'fallback', it uses selector directly.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any

from app.services.account_service import AccountService
from app.services.cloak_manager import cloak_manager


@dataclass
class QueuedAction:
    account_id: int
    listing_id: int
    action: str
    queued_at: float = field(default_factory=time.time)


class ActionQueue:
    """Per-account in-memory queue to prevent concurrent collisions."""

    def __init__(self) -> None:
        self._queue: asyncio.Queue = asyncio.Queue()
        self._processing: Optional[Dict[str, Any]] = None
        self._ready: asyncio.Event = asyncio.Event()
        self._ready.set()

    async def enqueue(self, account_id: int, listing_id: int, action: str) -> Dict:
        if self._processing and self._processing.get("listing_id") == listing_id:
            return {
                "queued": True,
                "listing_id": listing_id,
                "reason": "already_processing",
            }

        await self._queue.put(QueuedAction(account_id, listing_id, action))
        return {
            "queued": True,
            "listing_id": listing_id,
            "reason": "queued",
        }

    async def drain(self) -> Optional[QueuedAction]:
        await self._ready.wait()
        try:
            item = self._queue.get_nowait()
        except asyncio.QueueEmpty:
            return None
        self._processing = {
            "account_id": item.account_id,
            "listing_id": item.listing_id,
            "action": item.action,
            "queued_at": item.queued_at,
        }
        self._ready.clear()
        return item

    def release(self) -> None:
        self._processing = None
        self._ready.set()

    def current(self) -> Optional[Dict[str, Any]]:
        return self._processing


class BaseActionExecutor:
    async def execute(self, account_id: int, listing_id: int, action: str) -> Dict:
        raise NotImplementedError


class SelectorFallbackExecutor(BaseActionExecutor):
    """Delegate to the existing selector-based action flow."""

    async def execute(self, account_id: int, listing_id: int, action: str) -> Dict:
        # Local import to avoid circular dependency at startup.
        from app.services.listing_service import listing_service
        return await listing_service._legacy_selector_action(
            account_id=account_id,
            listing_id=listing_id,
            action=action,
        )


class MirrorActionExecutor(BaseActionExecutor):
    """Observer-backed executor that replays the captured UI event path."""

    async def execute(self, account_id: int, listing_id: int, action: str) -> Dict:
        from app.services.listing_service import listing_service
        return await listing_service._perform_browser_action(
            account_id=account_id,
            listing_id=listing_id,
            action=action,
        )


class ActionExecutorService:
    def __init__(self) -> None:
        self._fallback = SelectorFallbackExecutor()
        self._mirror = MirrorActionExecutor()
        self._semaphores: Dict[int, asyncio.Semaphore] = {}
        self._current: Dict[int, Dict[str, Any]] = {}
        self._lock = asyncio.Lock()

    def _get_account(self, account_id: int):
        return AccountService.get_by_id(account_id)

    def _effective_mode(self, account) -> str:
        if not account:
            return "fallback"
        return account.effective_action_mode()

    async def execute_action(self, account_id: int, listing_id: int, action: str) -> Dict:
        result: Dict = {
            "account_id": account_id,
            "listing_id": listing_id,
            "action": action,
            "executor": None,
            "fallback_used": False,
            "queued": False,
        }

        async with self._lock:
            current = self._current.get(account_id)
            if current and current.get("listing_id") == listing_id:
                result["queued"] = True
                return result
            self._semaphores.setdefault(account_id, asyncio.Semaphore(1))

        semaphore = self._semaphores[account_id]
        async with semaphore:
            self._current[account_id] = {
                "listing_id": listing_id,
                "action": action,
                "started_at": time.time(),
            }
            try:
                account = self._get_account(account_id)
                mode = self._effective_mode(account)

                if mode == "fallback":
                    result["executor"] = "fallback"
                    exec_result = await self._fallback.execute(account_id, listing_id, action)
                    result.update(exec_result)
                    return result

                # Try mirror for mirror|auto, fallback on failure
                result["executor"] = "mirror"
                try:
                    mirror_result = await self._mirror.execute(account_id, listing_id, action)
                except Exception as exc:
                    mirror_result = {"success": False, "error": str(exc)}

                if mirror_result.get("success"):
                    result.update(mirror_result)
                    return result

                if mode == "auto":
                    result["fallback_used"] = True
                    result["fallback_reason"] = mirror_result.get("reason") or mirror_result.get("error") or "mirror_failed"
                    result["executor"] = "fallback"
                    exec_result = await self._fallback.execute(account_id, listing_id, action)
                    result.update(exec_result)
                    return result

                result.update(mirror_result)
                return result
            finally:
                self._current.pop(account_id, None)

    async def process_queued(self, account_id: int) -> None:
        semaphore = self._semaphores.get(account_id)
        if not semaphore:
            return

        async with semaphore:
            pass


# Global service instance
action_executor = ActionExecutorService()
