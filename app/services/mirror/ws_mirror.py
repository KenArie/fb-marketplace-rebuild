"""
WebSocket Mirror - Real-time push updates from browser state to dashboard.
Subscribes to DOM/CDP events and broadcasts changes via the existing ws_manager.
"""
from __future__ import annotations
import asyncio
import logging
from typing import Dict, Optional, Any

from app.services.ws_manager import ws_manager

logger = logging.getLogger(__name__)


class WSMirror:
    """
    Subscribes to each browser's page and monitors for listing changes.
    When a change is detected, it pushes an update to the dashboard WebSocket.
    """

    def __init__(self):
        self._monitors: Dict[int, asyncio.Task] = {}  # account_id -> task
        self._running = False

    async def start(self):
        self._running = True
        logger.info("WSMirror started")

    async def stop(self):
        self._running = False
        for task in self._monitors.values():
            task.cancel()
        await asyncio.gather(*self._monitors.values(), return_exceptions=True)
        self._monitors.clear()
        logger.info("WSMirror stopped")

    def start_monitoring(self, account_id: int):
        """Begin monitoring a browser account for listing changes."""
        if account_id in self._monitors:
            return
        task = asyncio.create_task(self._monitor_account(account_id))
        self._monitors[account_id] = task

    def stop_monitoring(self, account_id: int):
        task = self._monitors.pop(account_id, None)
        if task:
            task.cancel()

    async def _monitor_account(self, account_id: int):
        """
        Periodically re-reads listing count/state for an account.
        On change, broadcasts a ws_mirror_update event so the frontend
        can trigger an HTMX refresh of the listings grid.
        """
        from app.services.mirror.mirror_engine import mirror_engine

        prev_listing_ids = set()
        prev_statuses: Dict[str, str] = {}

        while self._running:
            try:
                await asyncio.sleep(10)  # Check every 10 seconds

                listings = await mirror_engine.get_listings(account_id, force_refresh=True)
                current_ids = {lst.fb_listing_id for lst in listings if lst.fb_listing_id}
                current_statuses = {
                    lst.fb_listing_id: lst.status
                    for lst in listings if lst.fb_listing_id
                }

                changes = []

                # Detect new listings
                new_ids = current_ids - prev_listing_ids
                if new_ids:
                    changes.append({"type": "new", "listing_ids": list(new_ids)})

                # Detect removed listings
                removed_ids = prev_listing_ids - current_ids
                if removed_ids:
                    changes.append({"type": "removed", "listing_ids": list(removed_ids)})

                # Detect status changes
                for fid, status in current_statuses.items():
                    if fid in prev_statuses and prev_statuses[fid] != status:
                        changes.append({
                            "type": "status_change",
                            "listing_id": fid,
                            "old_status": prev_statuses[fid],
                            "new_status": status,
                        })

                if changes:
                    logger.info(f"WSMirror: changes detected for account {account_id}: {changes}")
                    await ws_manager.broadcast({
                        "event": "mirror_update",
                        "account_id": account_id,
                        "changes": changes,
                    })

                prev_listing_ids = current_ids
                prev_statuses = current_statuses

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning(f"WSMirror monitor error for account {account_id}: {e}")
                await asyncio.sleep(5)


# Singleton
ws_mirror = WSMirror()
