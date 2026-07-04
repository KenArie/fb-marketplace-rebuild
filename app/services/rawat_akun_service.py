"""
Rawat Akun Service - Account Warming / Humanization Activities.
Uses validated DOM selectors from rawat_akun.json.
Implements human-like behavior with random delays, probabilities, and action ordering.
"""
import asyncio
import random
import json
import time
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Any, Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from app.services.cloak_manager import cloak_manager
from app.database import get_connection


class ActivityType(str, Enum):
    """Types of warming activities."""
    SCROLL_FEED = "scroll_feed"
    WATCH_REELS = "watch_reels"
    RANDOM_LIKE = "random_like"
    POST_REACTION = "post_reaction"
    POST_COMMENT = "post_comment"
    STORY_VIEW = "story_view"
    MARKETPLACE_BROWSE = "marketplace_browse"
    GROUP_ACTIVITY = "group_activity"
    PROFILE_VISIT = "profile_visit"
    FRIEND_SUGGESTION_INTERACT = "friend_suggestion_interact"


@dataclass
class HumanizationConfig:
    """Configuration for humanization behavior."""
    # Delay ranges (seconds)
    min_action_delay: float = 2.0
    max_action_delay: float = 5.0
    min_between_actions: float = 10.0
    max_between_actions: float = 60.0
    
    # Probability per action (0.0 - 1.0)
    prob_like: float = 0.20      # 20% chance to like a post
    prob_reaction: float = 0.10   # 10% chance to react
    prob_comment: float = 0.05    # 5% chance to comment
    prob_share: float = 0.03      # 3% chance to share
    prob_scroll: float = 1.0      # Always scroll between actions
    prob_watch_reel: float = 0.30  # 30% chance to watch a reel
    prob_view_story: float = 0.20  # 20% chance to view a story
    prob_profile_visit: float = 0.10  # 10% chance to visit profile
    
    # Scroll settings
    min_scroll_pixels: int = 300
    max_scroll_pixels: int = 800
    min_scroll_pause: float = 0.5
    max_scroll_pause: float = 2.0
    
    # Reel watching
    min_reel_watch_seconds: float = 3.0
    max_reel_watch_seconds: float = 30.0
    
    # Story view
    min_story_view_seconds: float = 2.0
    max_story_view_seconds: float = 10.0
    
    # Session limits
    max_actions_per_session: int = 50
    max_session_minutes: int = 30
    
    def to_dict(self) -> dict:
        return {
            "min_action_delay": self.min_action_delay,
            "max_action_delay": self.max_action_delay,
            "min_between_actions": self.min_between_actions,
            "max_between_actions": self.max_between_actions,
            "prob_like": self.prob_like,
            "prob_reaction": self.prob_reaction,
            "prob_comment": self.prob_comment,
            "prob_share": self.prob_share,
            "prob_scroll": self.prob_scroll,
            "prob_watch_reel": self.prob_watch_reel,
            "prob_view_story": self.prob_view_story,
            "prob_profile_visit": self.prob_profile_visit,
            "min_scroll_pixels": self.min_scroll_pixels,
            "max_scroll_pixels": self.max_scroll_pixels,
            "min_scroll_pause": self.min_scroll_pause,
            "max_scroll_pause": self.max_scroll_pause,
            "min_reel_watch_seconds": self.min_reel_watch_seconds,
            "max_reel_watch_seconds": self.max_reel_watch_seconds,
            "min_story_view_seconds": self.min_story_view_seconds,
            "max_story_view_seconds": self.max_story_view_seconds,
            "max_actions_per_session": self.max_actions_per_session,
            "max_session_minutes": self.max_session_minutes,
        }

    @classmethod
    def from_dict(cls, data: dict) -> 'HumanizationConfig':
        config = cls()
        for key, value in data.items():
            if hasattr(config, key):
                setattr(config, key, value)
        return config

    def get_default() -> 'HumanizationConfig':
        """Return default conservative config."""
        return HumanizationConfig()


class ActivityResult:
    """Result of an activity execution."""
    def __init__(self, success: bool, action: str, details: str = "", error: str = ""):
        self.success = success
        self.action = action
        self.details = details
        self.error = error
        self.timestamp = datetime.now().isoformat()


class RawatAkunService:
    """Main service for account warming/humanization activities."""
    
    # Load selectors from rawat_akun.json
    SELECTORS_FILE = Path(__file__).parent.parent.parent / "data" / "rawat_akun.json"
    
    def __init__(self):
        self.selectors = self._load_selectors()
        self.config = HumanizationConfig.get_default()
        self._running = False
        self._current_account_id = None
        self._session_stats = {
            "actions_count": 0,
            "scrolls": 0,
            "likes": 0,
            "reactions": 0,
            "comments": 0,
            "shares": 0,
            "reels_watched": 0,
            "stories_viewed": 0,
            "profiles_visited": 0,
            "start_time": None,
        }
        self._session_start = None
        self._abort_requested = False
    
    def _load_selectors(self) -> Dict:
        """Load selectors from rawat_akun.json."""
        try:
            with open(self.SELECTORS_FILE, 'r') as f:
                return json.load(f)
        except Exception as e:
            print(f"Error loading selectors: {e}")
            return {}
    
    def _get_selector(self, path: str) -> Optional[str]:
        """Get selector by dot-separated path (e.g., 'activities.feed_scroll.selector_actual')."""
        parts = path.split('.')
        current = self.selectors
        for part in parts:
            if isinstance(current, dict) and part in current:
                current = current[part]
            else:
                return None
        return current if isinstance(current, str) else None
    
    # ============================================================
    # CDP Helper Methods
    # ============================================================
    
    async def _cdp_scroll(self, account_id: int, direction: str = "down", pixels: Optional[int] = None) -> ActivityResult:
        """Scroll the page via CDP."""
        try:
            scroll_pixels = pixels or random.randint(self.config.min_scroll_pixels, self.config.max_scroll_pixels)
            await cloak_manager.cdp_command(account_id, "Input.dispatchMouseEvent", {
                "type": "mouseWheel",
                "deltaX": 0,
                "deltaY": scroll_pixels if direction == "down" else -scroll_pixels,
                "pointerType": "mouse"
            })
            pause = random.uniform(self.config.min_scroll_pause, self.config.max_scroll_pause)
            await asyncio.sleep(pause)
            return ActivityResult(True, "scroll", f"Scrolled {direction} by {scroll_pixels}px")
        except Exception as e:
            return ActivityResult(False, "scroll", error=str(e))
    
    async def _cdp_click(self, account_id: int, selector: str) -> ActivityResult:
        """Click element via CDP using selector."""
        try:
            # Get element position via CDP
            result = await cloak_manager.cdp_command(self._current_account_id, "Runtime.evaluate", {
                "expression": f"""
                    (() => {{
                        const el = document.querySelector('{selector}');
                        if (!el) return null;
                        const rect = el.getBoundingClientRect();
                        return {{x: rect.left + rect.width/2, y: rect.top + rect.height/2}};
                    }})()
                """,
                "returnByValue": True
            })
            
            coords = result.get("result", {}).get("result", {}).get("value")
            if not coords:
                return ActivityResult(False, "click", error=f"Element not found: {selector}")
            
            # Click at element center
            await cloak_manager.cdp_command(self._current_account_id, "Input.dispatchMouseEvent", {
                "type": "mousePressed",
                "x": coords["x"],
                "y": coords["y"],
                "button": "left",
                "clickCount": 1
            })
            await asyncio.sleep(0.1)
            await cloak_manager.cdp_command(self._current_account_id, "Input.dispatchMouseEvent", {
                "type": "mouseReleased",
                "x": coords["x"],
                "y": coords["y"],
                "button": "left",
                "clickCount": 1
            })
            return ActivityResult(True, "click", f"Clicked: {selector}")
        except Exception as e:
            return ActivityResult(False, "click", error=str(e))
    
    async def _cdp_get_elements(self, account_id: int, selector: str) -> List[Dict]:
        """Get all elements matching selector."""
        try:
            result = await cloak_manager.cdp_command(account_id, "Runtime.evaluate", {
                "expression": f"""
                    (() => {{
                        const elements = document.querySelectorAll('{selector}');
                        return Array.from(elements).map(el => {{
                            const rect = el.getBoundingClientRect();
                            return {{
                                text: el.innerText?.substring(0, 100),
                                rect: {{x: rect.left, y: rect.top, width: rect.width, height: rect.height}},
                                tagName: el.tagName,
                                className: el.className
                            }};
                        }});
                    }})()
                """,
                "returnByValue": True
            })
            return result.get("result", {}).get("result", {}).get("value", [])
        except Exception as e:
            print(f"Error getting elements: {e}")
            return []
    
    async def _cdp_navigate(self, account_id: int, url: str) -> ActivityResult:
        """Navigate to URL."""
        try:
            # Use CDP to navigate
            await cloak_manager.cdp_command(account_id, "Page.navigate", {"url": url})
            # Wait for load
            await asyncio.sleep(random.uniform(2.0, 4.0))
            return ActivityResult(True, "navigate", f"Navigated to {url}")
        except Exception as e:
            return ActivityResult(False, "navigate", error=str(e))
    
    # ============================================================
    # Activity Implementations
    # ============================================================
    
    async def _do_scroll_feed(self) -> ActivityResult:
        """Scroll the main feed naturally."""
        self._session_stats["scrolls"] += 1
        pixels = random.randint(self.config.min_scroll_pixels, self.config.max_scroll_pixels)
        result = await self._cdp_scroll(self._current_account_id, "down")
        
        # Random pause after scroll
        pause = random.uniform(self.config.min_scroll_pause, self.config.max_scroll_pause)
        await asyncio.sleep(pause)
        
        return ActivityResult(True, "scroll_feed", f"Scrolled down by {result.details.split()[-1]}")
    
    async def _do_random_like(self) -> ActivityResult:
        """Like a random post in feed with probability."""
        if random.random() > self.config.prob_like:
            return ActivityResult(True, "random_like", "Skipped (probability)")
        
        # Find like buttons
        like_selector = self._get_selector("activities.post_like.selector_actual")
        if not like_selector:
            return ActivityResult(False, "random_like", error="No like selector")
        
        like_buttons = await self._cdp_get_elements(self._current_account_id, like_selector)
        if not like_buttons:
            return ActivityResult(False, "random_like", error="No like buttons found")
        
        # Pick random visible like button
        button = random.choice(like_buttons)
        result = await self._cdp_click(self._current_account_id, f"document.elementFromPoint({button['rect']['x'] + button['rect']['width']/2}, {button['rect']['y'] + button['rect']['height']/2})")
        
        if result.success:
            self._session_stats["likes"] += 1
            self._session_stats["actions_count"] += 1
            return ActivityResult(True, "random_like", f"Liked a post")
        return result
    
    async def _do_reaction(self) -> ActivityResult:
        """React to a post with emoji."""
        if random.random() > self.config.prob_reaction:
            return ActivityResult(True, "reaction", "Skipped (probability)")
        
        reaction_selector = self._get_selector("activities.post_reaction.selector_actual")
        if not reaction_selector:
            return ActivityResult(False, "reaction", error="No reaction selector")
        
        # Click reaction button first
        reaction_buttons = await self._cdp_get_elements(self._current_account_id, reaction_selector)
        if not reaction_buttons:
            return ActivityResult(False, "reaction", error="No reaction buttons found")
        
        button = random.choice(reaction_buttons)
        result = await self._cdp_click(self._current_account_id, f"document.elementFromPoint({button['rect']['x'] + button['rect']['width']/2}, {button['rect']['y'] + button['rect']['height']/2})")
        
        if not result.success:
            return result
        
        await asyncio.sleep(random.uniform(0.5, 1.5))
        
        # Now pick a reaction type
        reaction_types = ["❤️", "😂", "😮", "😢", "😡"]
        chosen = random.choice(reaction_types)
        reaction_detail_selector = f"[role='button'] text='{chosen}'"
        
        reaction_detail_buttons = await self._cdp_get_elements(self._current_account_id, reaction_detail_selector)
        if reaction_detail_buttons:
            detail = random.choice(reaction_detail_buttons)
            await self._cdp_click(self._current_account_id, f"document.elementFromPoint({detail['rect']['x'] + detail['rect']['width']/2}, {detail['rect']['y'] + detail['rect']['height']/2})")
        
        self._session_stats["reactions"] += 1
        self._session_stats["actions_count"] += 1
        return ActivityResult(True, "reaction", f"Reacted with {chosen}")
    
    async def _do_comment(self) -> ActivityResult:
        """Add a comment to a post."""
        if random.random() > self.config.prob_comment:
            return ActivityResult(True, "comment", "Skipped (probability)")
        
        comment_selector = self._get_selector("activities.post_comment.selector_actual")
        if not comment_selector:
            return ActivityResult(False, "comment", error="No comment selector")
        
        comment_buttons = await self._cdp_get_elements(self._current_account_id, comment_selector)
        if not comment_buttons:
            return ActivityResult(False, "comment", error="No comment buttons found")
        
        button = random.choice(comment_buttons)
        result = await self._cdp_click(self._current_account_id, f"document.elementFromPoint({button['rect']['x'] + button['rect']['width']/2}, {button['rect']['y'] + button['rect']['height']/2})")
        
        if not result.success:
            return result
        
        await asyncio.sleep(random.uniform(0.5, 1.0))
        
        # Type comment
        comments = [
            "Bagus banget!",
            "Keren nih",
            "Mantap!",
            "Nice post",
            "Suka banget ini",
            "Wah keren",
            "Mantap jiwa",
        ]
        comment_text = random.choice(comments)
        
        try:
            # Type in the comment box
            await cloak_manager.cdp_command(self._current_account_id, "Input.insertText", {
                "text": comment_text
            })
            await asyncio.sleep(random.uniform(0.5, 1.0))
            
            # Submit comment (Enter key)
            await cloak_manager.cdp_command(self._current_account_id, "Input.dispatchKeyEvent", {
                "type": "keyDown",
                "key": "Enter",
                "code": "Enter"
            })
            await cloak_manager.cdp_command(self._current_account_id, "Input.dispatchKeyEvent", {
                "type": "keyUp",
                "key": "Enter",
                "code": "Enter"
            })
            
            self._session_stats["comments"] += 1
            self._session_stats["actions_count"] += 1
            return ActivityResult(True, "comment", f"Commented: {comment_text}")
        except Exception as e:
            return ActivityResult(False, "comment", error=str(e))
    
    async def _do_watch_reels(self) -> ActivityResult:
        """Watch Reels with random duration."""
        if random.random() > self.config.prob_watch_reel:
            return ActivityResult(True, "watch_reels", "Skipped (probability)")
        
        # Navigate to Reels section
        reel_selector = self._get_selector("reels.reel_item.selector_actual")
        if not reel_selector:
            return ActivityResult(False, "watch_reels", error="No reel selector")
        
        # Find first reel
        reels = await self._cdp_get_elements(self._current_account_id, reel_selector)
        if not reels:
            return ActivityResult(False, "watch_reels", error="No reels found")
        
        # Click first reel
        reel = reels[0]
        result = await self._cdp_click(self._current_account_id, f"document.elementFromPoint({reel['rect']['x'] + reel['rect']['width']/2}, {reel['rect']['y'] + reel['rect']['height']/2})")
        if not result.success:
            return result
        
        # Watch for random duration
        watch_time = random.uniform(self.config.min_reel_watch_seconds, self.config.max_reel_watch_seconds)
        await asyncio.sleep(watch_time)
        
        # Maybe watch next reel
        next_selector = self._get_selector("reels.next_item_button.selector_actual")
        if random.random() < 0.5 and next_selector:
            next_buttons = await self._cdp_get_elements(self._current_account_id, next_selector)
            if next_buttons:
                next_btn = next_buttons[0]
                await self._cdp_click(self._current_account_id, f"document.elementFromPoint({next_btn['rect']['x'] + next_btn['rect']['width']/2}, {next_btn['rect']['y'] + next_btn['rect']['height']/2})")
                await asyncio.sleep(random.uniform(self.config.min_reel_watch_seconds, self.config.max_reel_watch_seconds))
                self._session_stats["reels_watched"] += 2
                return ActivityResult(True, "watch_reels", f"Watched 2 reels for {watch_time:.1f}s each")
        
        self._session_stats["reels_watched"] += 1
        self._session_stats["actions_count"] += 1
        return ActivityResult(True, "watch_reels", f"Watched 1 reel for {watch_time:.1f}s")
    
    async def _do_story_view(self) -> ActivityResult:
        """View a story."""
        if random.random() > self.config.prob_view_story:
            return ActivityResult(True, "story_view", "Skipped (probability)")
        
        # Click on a story circle
        story_selector = self._get_selector("stories.story_item.selector_actual")
        if not story_selector:
            return ActivityResult(False, "story_view", error="No story selector")
        
        stories = await self._cdp_get_elements(self._current_account_id, story_selector)
        if not stories:
            return ActivityResult(False, "story_view", error="No stories found")
        
        story = random.choice(stories)
        result = await self._cdp_click(self._current_account_id, f"document.elementFromPoint({story['rect']['x'] + story['rect']['width']/2}, {story['rect']['y'] + story['rect']['height']/2})")
        if not result.success:
            return result
        
        # View story for random duration
        view_time = random.uniform(self.config.min_story_view_seconds, self.config.max_story_view_seconds)
        await asyncio.sleep(view_time)
        
        self._session_stats["stories_viewed"] += 1
        self._session_stats["actions_count"] += 1
        return ActivityResult(True, "story_view", f"Viewed story for {view_time:.1f}s")
    
    async def _do_marketplace_browse(self) -> ActivityResult:
        """Browse Marketplace as a buyer."""
        result = await self._cdp_navigate(self._current_account_id, "https://www.facebook.com/marketplace/")
        if not result.success:
            return result
        
        # Scroll a few times
        for _ in range(random.randint(2, 5)):
            await self._do_scroll_feed()
            await asyncio.sleep(random.uniform(1.0, 3.0))
        
        self._session_stats["actions_count"] += 1
        return ActivityResult(True, "marketplace_browse", "Browsed Marketplace")
    
    async def _do_group_activity(self) -> ActivityResult:
        """Visit Groups page."""
        group_selector = self._get_selector("activities.group_activity.selector_actual")
        if not group_selector:
            return ActivityResult(False, "group_activity", error="No group selector")
        
        group_buttons = await self._cdp_get_elements(self._current_account_id, group_selector)
        if not group_buttons:
            return ActivityResult(False, "group_activity", error="No group button found")
        
        button = group_buttons[0]
        result = await self._cdp_click(self._current_account_id, f"document.elementFromPoint({button['rect']['x'] + button['rect']['width']/2}, {button['rect']['y'] + button['rect']['height']/2})")
        if not result.success:
            return result
        
        await asyncio.sleep(random.uniform(2.0, 5.0))
        
        # Scroll in groups
        for _ in range(random.randint(2, 4)):
            await self._do_scroll_feed()
            await asyncio.sleep(random.uniform(1.0, 3.0))
        
        self._session_stats["actions_count"] += 1
        return ActivityResult(True, "group_activity", "Visited Groups")
    
    async def _do_profile_visit(self) -> ActivityResult:
        """Visit a random profile from feed."""
        if random.random() > self.config.prob_profile_visit:
            return ActivityResult(True, "profile_visit", "Skipped (probability)")
        
        # Find author link in feed
        author_selector = self._get_selector("feed_posts.post_item.author_link.selector_actual")
        if not author_selector:
            return ActivityResult(False, "profile_visit", error="No author selector")
        
        authors = await self._cdp_get_elements(self._current_account_id, author_selector)
        if not authors:
            return ActivityResult(False, "profile_visit", error="No author links found")
        
        author = random.choice(authors)
        result = await self._cdp_click(self._current_account_id, f"document.elementFromPoint({author['rect']['x'] + author['rect']['width']/2}, {author['rect']['y'] + author['rect']['height']/2})")
        if not result.success:
            return result
        
        await asyncio.sleep(random.uniform(2.0, 5.0))
        
        # Scroll on profile
        for _ in range(random.randint(1, 3)):
            await self._do_scroll_feed()
            await asyncio.sleep(random.uniform(1.0, 2.0))
        
        self._session_stats["profiles_visited"] += 1
        self._session_stats["actions_count"] += 1
        return ActivityResult(True, "profile_visit", "Visited a profile")
    
    async def _do_friend_suggestion_interact(self) -> ActivityResult:
        """Interact with friend suggestions (remove, not add)."""
        # Only remove suggestions, don't add friends (per validation notes)
        remove_selector = self._get_selector("activities.friend_suggestion_interact.remove")
        if not remove_selector:
            return ActivityResult(False, "friend_suggestion", error="No remove selector")
        
        # Randomly remove some suggestions
        remove_buttons = await self._cdp_get_elements(self._current_account_id, remove_selector)
        if not remove_buttons:
            return ActivityResult(True, "friend_suggestion", "No suggestions to remove")
        
        for btn in random.sample(remove_buttons, min(len(remove_buttons), random.randint(1, 3))):
            await self._cdp_click(self._current_account_id, f"document.elementFromPoint({btn['rect']['x'] + btn['rect']['width']/2}, {btn['rect']['y'] + btn['rect']['height']/2})")
            await asyncio.sleep(random.uniform(1.0, 2.0))
        
        return ActivityResult(True, "friend_suggestion", f"Removed {len(remove_buttons)} suggestions")
    
    # ============================================================
    # Main Session Runner
    # ============================================================
    
    def is_running(self) -> bool:
        return self._running
    
    def request_stop(self):
        """Request graceful stop."""
        self._abort_requested = True
    
    async def run_session(
        self,
        account_id: int,
        config: Optional[HumanizationConfig] = None,
        progress_callback: Optional[Callable[[Dict], Any]] = None
    ) -> Dict:
        """Run a complete warming session for an account."""
        self._current_account_id = account_id
        self._running = True
        self._abort_requested = False
        self._session_start = datetime.now()
        self._session_stats = {
            "actions_count": 0,
            "scrolls": 0,
            "likes": 0,
            "reactions": 0,
            "comments": 0,
            "shares": 0,
            "reels_watched": 0,
            "stories_viewed": 0,
            "profiles_visited": 0,
            "start_time": datetime.now().isoformat(),
        }
        
        if config:
            self.config = config
        
        session_results = []
        
        try:
            # Ensure browser is running
            from app.services.cloak_manager import cloak_manager
            inst = cloak_manager.get_instance(account_id)
            if not inst or inst.status != "running":
                # Try to start browser
                from app.services.account_service import AccountService
                account = AccountService.get_by_id(account_id)
                if account:
                    from app.services.cloak_manager import cloak_manager
                    proxy_config = None
                    if account.proxy_type != "none" and account.proxy_host:
                        proxy_config = {
                            "type": account.proxy_type,
                            "host": account.proxy_host,
                            "port": account.proxy_port,
                            "username": account.proxy_username,
                            "password": account.proxy_password,
                        }
                    await cloak_manager.start_browser(
                        account_id=account.id,
                        account_name=account.name,
                        cdp_port=account.cdp_port,
                        profile_path=account.cloak_profile_path,
                        proxy_config=proxy_config
                    )
            
            # Navigate to Facebook home
            await self._cdp_navigate(account_id, "https://www.facebook.com/")
            await asyncio.sleep(random.uniform(3.0, 5.0))
            
            # Define activity pool with weights
            activities = [
                ("scroll_feed", self._do_scroll_feed, 1.0),  # Always scroll
                ("random_like", self._do_random_like, self.config.prob_like),
                ("reaction", self._do_reaction, self.config.prob_reaction),
                ("comment", self._do_comment, self.config.prob_comment),
                ("watch_reels", self._do_watch_reels, self.config.prob_watch_reel),
                ("story_view", self._do_story_view, self.config.prob_view_story),
                ("marketplace_browse", self._do_marketplace_browse, 0.2),
                ("group_activity", self._do_group_activity, 0.15),
                ("profile_visit", self._do_profile_visit, self.config.prob_profile_visit),
                ("friend_suggestion", self._do_friend_suggestion_interact, 0.1),
            ]
            
            session_start = time.time()
            max_session_seconds = self.config.max_session_minutes * 60
            
            while self._running and not self._abort_requested:
                # Check session limits
                elapsed = time.time() - session_start
                if elapsed > max_session_seconds:
                    break
                if self._session_stats["actions_count"] >= self.config.max_actions_per_session:
                    break
                
                # Pick activity based on weights
                valid_activities = [(name, func, prob) for name, func, prob in activities if random.random() < prob]
                if not valid_activities:
                    # Force scroll if nothing else
                    name, func, _ = ("scroll_feed", self._do_scroll_feed, 1.0)
                else:
                    name, func, _ = random.choices(valid_activities, weights=[p[2] for p in valid_activities])[0]
                
                # Execute activity
                try:
                    result = await func()
                    session_results.append({
                        "action": name,
                        "success": result.success,
                        "details": result.details,
                        "error": result.error,
                        "timestamp": result.timestamp
                    })
                    
                    # Progress callback
                    if progress_callback:
                        await progress_callback({
                            "account_id": self._current_account_id,
                            "action": name,
                            "success": result.success,
                            "stats": self._session_stats.copy()
                        })
                    
                    # Random delay between actions
                    delay = random.uniform(self.config.min_between_actions, self.config.max_between_actions)
                    await asyncio.sleep(delay)
                    
                except Exception as e:
                    session_results.append({
                        "action": name,
                        "success": False,
                        "details": "",
                        "error": str(e),
                        "timestamp": datetime.now().isoformat()
                    })
            
            # Final stats
            self._session_stats["end_time"] = datetime.now().isoformat()
            self._session_stats["duration_seconds"] = int(time.time() - session_start)
            
            return {
                "success": True,
                "account_id": account_id,
                "stats": self._session_stats,
                "results": session_results,
                "duration_seconds": int(time.time() - session_start)
            }
            
        except Exception as e:
            return {
                "success": False,
                "error": str(e),
                "stats": self._session_stats,
                "results": session_results
            }
        finally:
            self._running = False
    
    def get_stats(self) -> Dict:
        """Get current session stats."""
        stats = self._session_stats.copy()
        if self._session_start:
            stats["elapsed_seconds"] = int(time.time() - self._session_start.timestamp())
        return stats


# Global instance
rawat_akun_service = RawatAkunService()