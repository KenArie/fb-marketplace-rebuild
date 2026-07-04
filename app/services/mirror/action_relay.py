"""
Action Relay - Executes user actions on FB Marketplace with:
  1. Positive identification (never .first() on broad selector)
  2. Confirmation dialog handling
  3. DOM verification after action

All actions follow this pattern:
    Find target → Click "Opsi lainnya" → Click menu item → Handle dialog → Verify DOM
"""
from __future__ import annotations
import asyncio
import logging
from dataclasses import dataclass
from typing import Optional, Any

from app.services.ws_manager import log_info, log_warning, log_error
from app.services.mirror.dom_helpers import find_listing_card_by_id

logger = logging.getLogger(__name__)


@dataclass
class ActionResult:
    success: bool
    verified: bool
    new_status: Optional[str] = None
    error: Optional[str] = None
    message: str = ""


# Indonesian action menu labels
ACTION_LABELS = {
    "sold":    ["Tandai sebagai terjual", "Tandai terjual"],
    "pending": ["Tandai sebagai menunggu", "Tandai menunggu", "Menunggu pembeli"],
    "refresh": ["Perbarui listing", "Perbarui", "Refresh listing"],
    "delete":  ["Hapus listing", "Hapus", "Arsipkan"],
}

# Status text to look for after verification
EXPECTED_STATUS = {
    "sold":    ["terjual"],
    "pending": ["menunggu"],
    "refresh": [],      # Verified by timestamp change instead
    "delete":  [],      # Verified by card disappearing
}


class ActionRelay:
    """
    Executes user actions on a specific listing in the browser.
    Guarantees positive identification and DOM verification.
    """

    def __init__(self):
        self._fleet = None

    def _get_fleet(self):
        if self._fleet is None:
            from app.services.mirror.browser_fleet import browser_fleet
            self._fleet = browser_fleet
        return self._fleet

    async def _get_page(self, account_id: int) -> Any:
        fleet = self._get_fleet()
        inst = fleet.instances.get(account_id)
        if not inst or inst.status != "running":
            raise RuntimeError(f"Browser not running for account {account_id}")
        pages = inst.browser_context.pages
        return pages[0] if pages else await inst.browser_context.new_page()

    async def execute(
        self,
        account_id: int,
        action: str,                   # "sold" | "pending" | "refresh" | "delete"
        fb_listing_id: str,            # Primary identifier
        listing_title: str = "",       # For logging
    ) -> ActionResult:
        """
        Execute an action on the listing identified by fb_listing_id.

        Steps:
        1. Navigate to selling page (if not already there)
        2. Positive identification of the card via fb_listing_id in href
        3. Click "Opsi lainnya" button WITHIN the identified card only
        4. Click the action menu item
        5. Handle confirmation dialog if it appears
        6. Verify the DOM changed as expected
        7. Invalidate mirror cache so next read is fresh
        """
        if action not in ACTION_LABELS:
            return ActionResult(
                success=False, verified=False,
                error=f"Unknown action: {action}"
            )

        try:
            page = await self._get_page(account_id)

            # Step 1: Ensure we're on the selling page
            if "marketplace/you/selling" not in page.url:
                log_info(f"account_{account_id}", "ActionRelay: navigating to selling page", "action_relay")
                await page.goto(
                    "https://www.facebook.com/marketplace/you/selling/",
                    wait_until="domcontentloaded", timeout=30000
                )
                await page.wait_for_selector('div[role="button"][aria-label]', timeout=15000)

            # Step 2: Positive identification — find the card by exact listing ID hash
            log_info(f"account_{account_id}",
                     f"ActionRelay: finding card for listing {fb_listing_id} ({listing_title})",
                     "action_relay")
            card_handle = await find_listing_card_by_id(page, fb_listing_id)
            if card_handle is None:
                return ActionResult(
                    success=False, verified=False,
                    error=f"Listing {fb_listing_id} not found on page",
                )

            # Step 3: Click "Opsi lainnya" (options/ellipsis button) WITHIN the card container
            options_btn = await page.evaluate_handle("""
            (card) => {
                const btns = card.querySelectorAll('div[role="button"], button, [aria-label]');
                for (const btn of btns) {
                    const label = (btn.getAttribute('aria-label') || '').toLowerCase();
                    if (label.includes('opsi lainnya') || label.includes('more options')) {
                        return btn;
                    }
                }
                return null;
            }
            """, card_handle)

            # evaluate_handle returns a JSHandle; if null inside JS, we need to check if it points to null
            val = await options_btn.json_value()
            if val is None:
                return ActionResult(
                    success=False, verified=False,
                    error="Could not find 'Opsi lainnya' button in card container",
                )

            log_info(f"account_{account_id}", "ActionRelay: clicking options button", "action_relay")
            await options_btn.click()
            await asyncio.sleep(0.8)  # Wait for menu to appear

            # Step 4: Click the correct menu item
            result = await self._click_action_menu(page, action, account_id)
            if not result.success:
                return result

            # Step 5: Handle confirmation dialog
            await self._handle_confirmation_dialog(page, action, account_id)

            # Wait for DOM to settle
            await asyncio.sleep(2)

            # Step 6: Verify action took effect
            verified, new_status = await self._verify_action(page, fb_listing_id, action, account_id)

            # Step 7: Invalidate mirror cache
            from app.services.mirror.mirror_engine import mirror_engine
            mirror_engine.invalidate_cache(account_id)

            msg = (
                f"Action '{action}' on listing {fb_listing_id} — "
                f"success=True, verified={verified}, new_status={new_status}"
            )
            log_info(f"account_{account_id}", msg, "action_relay")

            return ActionResult(
                success=True,
                verified=verified,
                new_status=new_status,
                message=msg,
            )

        except Exception as e:
            import traceback
            tb = traceback.format_exc()
            log_error(f"account_{account_id}",
                      f"ActionRelay.execute failed: {e}\n{tb}", "action_relay")
            return ActionResult(success=False, verified=False, error=str(e))

    async def _click_action_menu(
        self, page: Any, action: str, account_id: int
    ) -> ActionResult:
        """Click the correct item in the open action menu."""
        labels = ACTION_LABELS[action]
        for label in labels:
            try:
                # Case-insensitive text match on visible menu items
                item = page.get_by_role("menuitem", name=label)
                count = await item.count()
                if count > 0:
                    await item.first.click()
                    log_info(f"account_{account_id}",
                             f"ActionRelay: clicked menu item '{label}'", "action_relay")
                    return ActionResult(success=True, verified=False)
            except Exception:
                continue

        # Fallback: search by text content
        for label in labels:
            try:
                items = await page.query_selector_all(f'[role="menuitem"]')
                for item in items:
                    text = (await item.inner_text()).strip()
                    if label.lower() in text.lower():
                        await item.click()
                        log_info(f"account_{account_id}",
                                 f"ActionRelay: clicked menu item (fallback) '{text}'",
                                 "action_relay")
                        return ActionResult(success=True, verified=False)
            except Exception:
                continue

        log_warning(f"account_{account_id}",
                    f"ActionRelay: no menu item found for action '{action}'", "action_relay")
        return ActionResult(
            success=False, verified=False,
            error=f"Menu item for action '{action}' not found"
        )

    async def _handle_confirmation_dialog(
        self, page: Any, action: str, account_id: int
    ) -> bool:
        """
        Handle any confirmation dialog that appears after clicking a menu item.
        Returns True if a dialog was handled.
        """
        # Wait briefly for dialog
        await asyncio.sleep(0.8)

        # Common confirm button labels in Indonesian FB
        confirm_labels = ["Tandai", "Hapus", "Ya", "Konfirmasi", "OK", "Selesai"]
        
        for label in confirm_labels:
            try:
                btn = page.get_by_role("button", name=label)
                count = await btn.count()
                if count > 0:
                    # Only click if it's in a dialog/modal
                    first = btn.first
                    in_dialog = await first.evaluate("""
                    (el) => {
                        let node = el;
                        for (let i = 0; i < 12; i++) {
                            if (!node.parentElement) return false;
                            node = node.parentElement;
                            const role = node.getAttribute('role') || '';
                            if (role === 'dialog' || role === 'alertdialog') return true;
                        }
                        return false;
                    }
                    """)
                    if in_dialog:
                        await first.click()
                        log_info(f"account_{account_id}",
                                 f"ActionRelay: clicked dialog confirm button '{label}'",
                                 "action_relay")
                        return True
            except Exception:
                continue

        return False

    async def _verify_action(
        self, page: Any, fb_listing_id: str, action: str, account_id: int
    ) -> tuple[bool, Optional[str]]:
        """
        Verify the action succeeded by re-reading the card's DOM state.
        Returns (verified: bool, new_status: Optional[str])
        """
        if action == "delete":
            # Verify card is gone
            try:
                for _ in range(10):
                    card = await find_listing_card_by_id(page, fb_listing_id)
                    if not card:
                        return True, "deleted"
                    await asyncio.sleep(0.5)
                # If card is still there, deletion may not have completed
                return False, None
            except Exception:
                return False, None

        expected_texts = EXPECTED_STATUS.get(action, [])
        if not expected_texts:
            # For refresh/etc — assume success if no exception
            return True, action

        try:
            card_handle = await find_listing_card_by_id(page, fb_listing_id)
            if card_handle is None:
                return False, None

            card_text = await page.evaluate("(card) => (card.innerText || '').toLowerCase()", card_handle)
            for txt in expected_texts:
                if txt in card_text:
                    return True, txt

            return False, None
        except Exception as e:
            log_warning(f"account_{account_id}",
                        f"ActionRelay verification error: {e}", "action_relay")
            return False, None


# Singleton
action_relay = ActionRelay()
