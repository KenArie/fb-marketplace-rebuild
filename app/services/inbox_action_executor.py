"""
Inbox Action Executor - Mirror-based executor for inbox operations.

Dual-mode executor (same pattern as listing action_executor):
  - SelectorFallbackExecutor: existing browser automation flow (stable).
  - MirrorActionExecutor: direct CDP page relay for inbox actions.

Backend tries mirror first when account.action_mode == 'mirror'.
When 'auto', it tries mirror and falls back to selector on failure.
When 'fallback', it uses selector directly.

Supported actions:
  - reply: Send a reply to a thread
  - mark_read: Mark a thread as read
  - open_thread: Navigate to a thread in the browser
"""
from __future__ import annotations

import asyncio
import time
from typing import Dict, Optional, Any

from app.services.account_service import AccountService
from app.services.cloak_manager import cloak_manager
from app.database import get_connection


def _get_buyer_for_thread(account_id: int, thread_id: str) -> str:
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT DISTINCT buyer_name FROM messages WHERE account_id = ? AND thread_id = ? LIMIT 1",
            (account_id, thread_id),
        )
        row = cursor.fetchone()
        return row[0] if row and row[0] else ""


class BaseInboxExecutor:
    async def execute(self, account_id: int, thread_id: str, action: str, **kwargs) -> Dict:
        raise NotImplementedError


class SelectorFallbackExecutor(BaseInboxExecutor):
    """Delegate to the existing inbox_service browser automation."""

    async def execute(self, account_id: int, thread_id: str, action: str, **kwargs) -> Dict:
        from app.services.inbox_service import inbox_service

        result = {"executor": "fallback", "success": False}

        if action == "reply":
            content = kwargs.get("content", "")
            if not content:
                return {**result, "error": "Missing content for reply"}
            try:
                if thread_id.startswith("mp_"):
                    buyer = _get_buyer_for_thread(account_id, thread_id)
                    if not buyer:
                        return {**result, "error": "Unknown buyer for thread"}
                    thread_id_to_use = buyer
                else:
                    thread_id_to_use = thread_id
                await inbox_service.send_reply(account_id, thread_id_to_use, content)
                return {**result, "success": True, "action": "reply"}
            except Exception as e:
                return {**result, "error": str(e)}

        elif action == "mark_read":
            try:
                from app.database import get_connection
                with get_connection() as conn:
                    cursor = conn.cursor()
                    cursor.execute(
                        "UPDATE messages SET is_read = 1 WHERE thread_id = ? AND account_id = ?",
                        (thread_id, account_id),
                    )
                    conn.commit()
                    updated = cursor.rowcount
                return {**result, "success": True, "action": "mark_read", "updated": updated}
            except Exception as e:
                return {**result, "error": str(e)}

        elif action == "open_thread":
            # Use existing send_reply flow but without content - just navigate
            try:
                inst = cloak_manager.get_instance(account_id)
                if not inst or inst.status != "running":
                    return {**result, "error": "Browser not running"}

                cdp_ws_url = inst.cdp_ws_url
                if not cdp_ws_url:
                    await cloak_manager._update_cdp_url(inst)
                    cdp_ws_url = inst.cdp_ws_url

                if not cdp_ws_url:
                    return {**result, "error": "CDP URL not available"}

                from playwright.async_api import async_playwright

                playwright = await async_playwright().start()
                try:
                    browser = await playwright.chromium.connect_over_cdp(cdp_ws_url)
                    contexts = browser.contexts
                    if not contexts:
                        return {**result, "error": "No browser context"}
                    page = contexts[0].pages[0] if contexts[0].pages else await contexts[0].new_page()

                    if thread_id.startswith("mp_"):
                        buyer = _get_buyer_for_thread(account_id, thread_id)
                        if not buyer:
                            return {**result, "error": "Unknown buyer for thread"}
                        target_url = "https://www.facebook.com/marketplace/inbox/"
                        if target_url not in page.url:
                            await page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
                            await page.wait_for_timeout(3000)
                        await page.evaluate("""(buyer) => {
                            const buttons = Array.from(document.querySelectorAll('div[role="button"]'));
                            const btn = buttons.find(b => {
                                const t = (b.innerText || b.textContent || '').toLowerCase();
                                return t.includes(buyer.toLowerCase());
                            });
                            if (btn) btn.click();
                        }""", buyer)
                        await page.wait_for_timeout(2000)
                        return {**result, "success": True, "action": "open_thread", "url": page.url}
                    else:
                        thread_url = f"https://www.facebook.com/messages/t/{thread_id}/"
                        await page.goto(thread_url, wait_until="domcontentloaded", timeout=30000)
                        return {**result, "success": True, "action": "open_thread", "url": thread_url}
                finally:
                    await playwright.stop()
            except Exception as e:
                return {**result, "error": str(e)}

        return {**result, "error": f"Unknown action: {action}"}


class MirrorActionExecutor(BaseInboxExecutor):
    """
    Direct browser relay executor.

    For inbox, 'mirror' means: navigate the browser to the correct page,
    interact with the DOM directly, and capture the result.
    This is more reliable than selector-based because it works with the
    actual page state.
    """

    async def execute(self, account_id: int, thread_id: str, action: str, **kwargs) -> Dict:
        result = {"executor": "mirror", "success": False}

        # Get browser page
        try:
            inst = cloak_manager.get_instance(account_id)
            if not inst or inst.status != "running":
                return {**result, "error": "Browser not running for account"}

            cdp_ws_url = inst.cdp_ws_url
            if not cdp_ws_url:
                await cloak_manager._update_cdp_url(inst)
                cdp_ws_url = inst.cdp_ws_url
            if not cdp_ws_url:
                return {**result, "error": "CDP URL not available"}

            from playwright.async_api import async_playwright

            playwright = await async_playwright().start()
            try:
                browser = await playwright.chromium.connect_over_cdp(cdp_ws_url)
                contexts = browser.contexts
                if not contexts:
                    return {**result, "error": "No browser context"}
                page = contexts[0].pages[0] if contexts[0].pages else await contexts[0].new_page()

                if action == "reply":
                    return await self._mirror_reply(page, thread_id, kwargs.get("content", ""), result)
                elif action == "mark_read":
                    return await self._mirror_mark_read(page, thread_id, result)
                elif action == "open_thread":
                    return await self._mirror_open_thread(page, thread_id, result)
                else:
                    return {**result, "error": f"Unknown action: {action}"}
            finally:
                await playwright.stop()

        except Exception as e:
            return {**result, "error": str(e)}

    async def _mirror_reply(self, page, thread_id: str, content: str, result: Dict) -> Dict:
        """Reply to a thread by navigating and interacting with the actual page."""
        if not content:
            return {**result, "error": "Missing content"}

        try:
            if thread_id.startswith("mp_"):
                account_id = result.get("account_id")
                buyer = _get_buyer_for_thread(account_id, thread_id) if account_id else ""
                target_url = "https://www.facebook.com/marketplace/inbox/"
                if target_url not in page.url:
                    await page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
                    await page.wait_for_timeout(3000)
                if buyer:
                    await page.evaluate(
                        """(buyer) => {
                            const buttons = Array.from(document.querySelectorAll('div[role="button"]'));
                            const btn = buttons.find(b => {
                                const t = (b.innerText || b.textContent || '').toLowerCase();
                                return t.includes(buyer.toLowerCase());
                            });
                            if (btn) btn.click();
                        }""",
                        buyer,
                    )
                    await page.wait_for_timeout(3000)
                # Find and interact with reply input using multiple selectors
                reply_selectors = [
                    'div[contenteditable="true"][role="textbox"]',
                    '[role="textbox"][contenteditable="true"]',
                    '[aria-label*="Balas"][contenteditable="true"]',
                    '[aria-label*="Kirim"][contenteditable="true"]',
                    'div[contenteditable="true"]',
                ]

                reply_input = None
                for selector in reply_selectors:
                    try:
                        el = page.locator(selector).first
                        if await el.is_visible(timeout=3000):
                            reply_input = el
                            break
                    except Exception:
                        continue

                if not reply_input:
                    return {**result, "error": "Reply input not found"}

                await reply_input.click()
                await page.wait_for_timeout(500)
                await reply_input.fill(content)
                await page.wait_for_timeout(500)
                await page.keyboard.press("Enter")
                await page.wait_for_timeout(2000)

                return {**result, "success": True, "action": "reply"}
            else:
                thread_url = f"https://www.facebook.com/messages/t/{thread_id}/"
                await page.goto(thread_url, wait_until="domcontentloaded", timeout=30000)
                await page.wait_for_timeout(2000)

                reply_selectors = [
                    "[role='textbox'][contenteditable='true']",
                    "[aria-label*='Balas'][contenteditable='true']",
                    "[aria-label*='Reply'][contenteditable='true']",
                    'div[contenteditable="true"][data-lexical-editor="true"]',
                ]

                reply_input = None
                for selector in reply_selectors:
                    try:
                        el = page.locator(selector).first
                        if await el.is_visible(timeout=3000):
                            reply_input = el
                            break
                    except Exception:
                        continue

                if not reply_input:
                    return {**result, "error": "Reply input not found"}

                await reply_input.click()
                await page.wait_for_timeout(500)
                await reply_input.fill(content)
                await page.wait_for_timeout(500)
                await page.keyboard.press("Enter")
                await page.wait_for_timeout(2000)

                return {**result, "success": True, "action": "reply"}
        except Exception as e:
            return {**result, "error": f"Reply failed: {str(e)}"}

    async def _mirror_mark_read(self, page, thread_id: str, result: Dict) -> Dict:
        """Mark thread as read via DB (mirror doesn't add value here, delegate to DB update)."""
        try:
            from app.database import get_connection

            with get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "UPDATE messages SET is_read = 1 WHERE thread_id = ? AND account_id = ?",
                    (thread_id, result.get("account_id", 0)),
                )
                conn.commit()
            return {**result, "success": True, "action": "mark_read"}
        except Exception as e:
            return {**result, "error": str(e)}

    async def _mirror_open_thread(self, page, thread_id: str, result: Dict) -> Dict:
        """Navigate to the thread in the browser."""
        try:
            if thread_id.startswith("mp_"):
                account_id = result.get("account_id")
                buyer = _get_buyer_for_thread(account_id, thread_id) if account_id else ""
                target_url = "https://www.facebook.com/marketplace/inbox/"
                if target_url not in page.url:
                    await page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
                    await page.wait_for_timeout(3000)
                if buyer:
                    await page.evaluate(
                        """(buyer) => {
                            const buttons = Array.from(document.querySelectorAll('div[role="button"]'));
                            const btn = buttons.find(b => {
                                const t = (b.innerText || b.textContent || '').toLowerCase();
                                return t.includes(buyer.toLowerCase());
                            });
                            if (btn) btn.click();
                        }""",
                        buyer,
                    )
                    await page.wait_for_timeout(2000)
                return {**result, "success": True, "action": "open_thread", "url": page.url}
            else:
                thread_url = f"https://www.facebook.com/messages/t/{thread_id}/"
                await page.goto(thread_url, wait_until="domcontentloaded", timeout=30000)
                await page.wait_for_timeout(2000)
                return {**result, "success": True, "action": "open_thread", "url": thread_url}
        except Exception as e:
            return {**result, "error": str(e)}


class InboxActionExecutorService:
    """Per-account inbox action executor with mode selection and concurrency control."""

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

    async def execute_action(
        self, account_id: int, thread_id: str, action: str, **kwargs
    ) -> Dict:
        """Execute an inbox action with mode-based executor selection."""
        result: Dict = {
            "account_id": account_id,
            "thread_id": thread_id,
            "action": action,
            "executor": None,
            "fallback_used": False,
        }

        async with self._lock:
            current = self._current.get(account_id)
            if current and current.get("thread_id") == thread_id:
                result["queued"] = True
                return result
            self._semaphores.setdefault(account_id, asyncio.Semaphore(1))

        semaphore = self._semaphores[account_id]
        async with semaphore:
            self._current[account_id] = {
                "thread_id": thread_id,
                "action": action,
                "started_at": time.time(),
            }
            try:
                account = self._get_account(account_id)
                mode = self._effective_mode(account)

                if mode == "fallback":
                    result["executor"] = "fallback"
                    exec_result = await self._fallback.execute(
                        account_id, thread_id, action, **kwargs
                    )
                    result.update(exec_result)
                    return result

                # Try mirror for mirror|auto, fallback on failure
                result["executor"] = "mirror"
                try:
                    mirror_result = await self._mirror.execute(
                        account_id, thread_id, action, **kwargs
                    )
                except Exception as exc:
                    mirror_result = {"success": False, "error": str(exc)}

                if mirror_result.get("success"):
                    result.update(mirror_result)
                    return result

                if mode == "auto":
                    result["fallback_used"] = True
                    result["fallback_reason"] = mirror_result.get(
                        "reason"
                    ) or mirror_result.get("error") or "mirror_failed"
                    result["executor"] = "fallback"
                    exec_result = await self._fallback.execute(
                        account_id, thread_id, action, **kwargs
                    )
                    result.update(exec_result)
                    return result

                result.update(mirror_result)
                return result
            finally:
                self._current.pop(account_id, None)


# Global instance
inbox_action_executor = InboxActionExecutorService()
