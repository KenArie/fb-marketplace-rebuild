#!/usr/bin/env python3
"""
Scheduler Service - Dynamic cron job management with defaults.
Supports both cron expressions and interval-based scheduling.
"""
import asyncio
import json
import croniter
from datetime import datetime, timedelta
from typing import List, Dict, Any, Optional, Callable
from dataclasses import dataclass, field
from enum import Enum

from app.database import get_connection
from app.services.listing_service import listing_service
from app.services.inbox_service import inbox_service
from app.services.cloak_manager import cloak_manager
from app.services.account_service import AccountService
from app.services.ws_manager import log_info, log_error, log_warning


class JobType(str, Enum):
    SCRAPE_LISTINGS = "scrape_listings"
    SCRAPE_INBOX = "scrape_inbox"
    AUTO_UPDATE = "auto_update"
    AUTO_CHECK_MESSAGES = "auto_check_messages"
    ACCOUNT_WARMING = "account_warming"
    DAILY_METRICS = "daily_metrics"
    RAWAT_AKUN = "rawat_akun"


class ScheduleType(str, Enum):
    CRON = "cron"           # Cron expression (e.g., "0 0 * * *" = daily 00:00)
    INTERVAL = "interval"   # Fixed interval in minutes


@dataclass
class CronJobConfig:
    """Configuration for a cron job."""
    # For scrape_listings
    account_ids: List[int] = None
    
    # For auto_update
    status_filter: str = "needs_update"  # needs_update, draft, etc.
    
    # For auto_check_messages
    check_interval_hours: int = 2
    
    # For account_warming
    actions_per_session: int = 5
    pause_between_actions: int = 30  # seconds
    
    # For rawat_akun
    humanization_config: Dict[str, Any] = field(default_factory=dict)
    
    def to_json(self) -> str:
        return json.dumps({
            "account_ids": self.account_ids,
            "status_filter": self.status_filter,
            "check_interval_hours": self.check_interval_hours,
            "actions_per_session": self.actions_per_session,
            "pause_between_actions": self.pause_between_actions,
            "humanization_config": self.humanization_config,
        })
    
    @classmethod
    def from_json(cls, json_str: str) -> "CronJobConfig":
        if not json_str:
            return cls()
        data = json.loads(json_str)
        return cls(**data)


# Default cron jobs configuration
DEFAULT_CRON_JOBS = [
    {
        "name": "Daily Listings Scrape",
        "type": JobType.SCRAPE_LISTINGS,
        "schedule_type": ScheduleType.CRON,
        "cron_expression": "0 0 * * *",  # Daily at 00:00 WIB
        "timezone": "Asia/Jakarta",
        "enabled": True,
        "config_json": CronJobConfig(account_ids=None).to_json(),  # All running accounts
    },
    {
        "name": "Auto Update Stale Listings",
        "type": JobType.AUTO_UPDATE,
        "schedule_type": ScheduleType.CRON,
        "cron_expression": "0 */6 * * *",  # Every 6 hours
        "timezone": "Asia/Jakarta",
        "enabled": False,
        "config_json": CronJobConfig(status_filter="needs_update").to_json(),
    },
    {
        "name": "Check Messages",
        "type": JobType.AUTO_CHECK_MESSAGES,
        "schedule_type": ScheduleType.INTERVAL,
        "interval_minutes": 120,  # Every 2 hours
        "timezone": "Asia/Jakarta",
        "enabled": False,
        "config_json": CronJobConfig(check_interval_hours=2).to_json(),
    },
    {
        "name": "Account Warming",
        "type": JobType.ACCOUNT_WARMING,
        "schedule_type": ScheduleType.CRON,
        "cron_expression": "0 9 * * *",  # Daily at 09:00 WIB
        "timezone": "Asia/Jakarta",
        "enabled": False,
        "config_json": CronJobConfig(actions_per_session=5, pause_between_actions=30).to_json(),
    },
    {
        "name": "Daily Metrics Collection",
        "type": JobType.DAILY_METRICS,
        "schedule_type": ScheduleType.CRON,
        "cron_expression": "0 1 * * *",  # Daily at 01:00 WIB (after scrape)
        "timezone": "Asia/Jakarta",
        "enabled": True,
        "config_json": CronJobConfig().to_json(),
    },
    {
        "name": "Rawat Akun (Account Warming)",
        "type": JobType.RAWAT_AKUN,
        "schedule_type": ScheduleType.CRON,
        "cron_expression": "0 10 * * *",  # Daily at 10:00 WIB (after morning peak)
        "timezone": "Asia/Jakarta",
        "enabled": False,
        "config_json": CronJobConfig(
            humanization_config={
                "min_action_delay": 2.0,
                "max_action_delay": 5.0,
                "min_between_actions": 10.0,
                "max_between_actions": 60.0,
                "prob_like": 0.20,
                "prob_reaction": 0.10,
                "prob_comment": 0.05,
                "prob_share": 0.03,
                "prob_watch_reel": 0.30,
                "prob_view_story": 0.20,
                "prob_profile_visit": 0.10,
                "min_scroll_pixels": 300,
                "max_scroll_pixels": 800,
                "min_scroll_pause": 0.5,
                "max_scroll_pause": 2.0,
                "min_reel_watch_seconds": 3.0,
                "max_reel_watch_seconds": 30.0,
                "min_story_view_seconds": 2.0,
                "max_story_view_seconds": 10.0,
                "max_actions_per_session": 50,
                "max_session_minutes": 30,
            }
        ).to_json(),
    },
]


class SchedulerService:
    """Manage dynamic cron jobs with defaults."""
    
    def __init__(self):
        self._running = False
        self._scheduler_task = None
        self._job_handlers = {
            JobType.SCRAPE_LISTINGS: self._run_scrape_listings,
            JobType.SCRAPE_INBOX: self._run_scrape_inbox,
            JobType.AUTO_UPDATE: self._run_auto_update,
            JobType.AUTO_CHECK_MESSAGES: self._run_auto_check_messages,
            JobType.ACCOUNT_WARMING: self._run_account_warming,
            JobType.DAILY_METRICS: self._run_daily_metrics,
            JobType.RAWAT_AKUN: self._run_rawat_akun,
        }
    
    async def initialize(self):
        """Initialize default cron jobs if none exist."""
        await asyncio.to_thread(self._initialize_sync)
    
    def _initialize_sync(self):
        """Sync helper for initialize - runs in threadpool."""
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) FROM cron_jobs")
            count = cursor.fetchone()[0]
            
            if count == 0:
                log_info("scheduler", "No cron jobs found, creating defaults", "init")
                for job in DEFAULT_CRON_JOBS:
                    self._create_job(job)
                # Calculate next_run for all
                self._recalculate_all_next_runs()
    
    def _create_job(self, job: Dict[str, Any]) -> int:
        """Create a new cron job."""
        # For backward compatibility, set schedule field
        schedule_val = job.get("cron_expression") or (f"interval:{job.get('interval_minutes')}" if job.get("interval_minutes") else "")
        
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                INSERT INTO cron_jobs (
                    name, type, schedule, schedule_type, cron_expression, interval_minutes,
                    timezone, enabled, config_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))
            """, (
                job["name"],
                job["type"],
                schedule_val,
                job["schedule_type"],
                job.get("cron_expression"),
                job.get("interval_minutes"),
                job["timezone"],
                job["enabled"],
                job["config_json"],
            ))
            conn.commit()
            return cursor.lastrowid
    
    # CRUD Operations
    def get_all_jobs(self) -> List[Dict]:
        """Get all cron jobs."""
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM cron_jobs ORDER BY created_at DESC")
            return [dict(row) for row in cursor.fetchall()]
    
    def get_job(self, job_id: int) -> Optional[Dict]:
        """Get single cron job."""
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM cron_jobs WHERE id = ?", (job_id,))
            row = cursor.fetchone()
            return dict(row) if row else None
    
    def create_job(self, job_data: Dict[str, Any]) -> int:
        """Create cron job with validation."""
        # Validate required fields
        required = ["name", "type", "schedule_type", "timezone"]
        for field in required:
            if field not in job_data:
                raise ValueError(f"Missing required field: {field}")
        
        if job_data["schedule_type"] == "cron" and not job_data.get("cron_expression"):
            raise ValueError("cron_expression required for cron schedule_type")
        if job_data["schedule_type"] == "interval" and not job_data.get("interval_minutes"):
            raise ValueError("interval_minutes required for interval schedule_type")
        
        return self._create_job(job_data)
    
    def update_job(self, job_id: int, updates: Dict[str, Any]) -> bool:
        """Update cron job."""
        allowed = {"name", "type", "schedule_type", "cron_expression", "interval_minutes",
                   "timezone", "enabled", "config_json"}
        fields = {k: v for k, v in updates.items() if k in allowed}
        if not fields:
            return False
        
        fields["updated_at"] = datetime.now().isoformat()
        
        with get_connection() as conn:
            cursor = conn.cursor()
            set_clause = ", ".join(f"{k} = ?" for k in fields)
            cursor.execute(
                f"UPDATE cron_jobs SET {set_clause} WHERE id = ?",
                list(fields.values()) + [job_id]
            )
            conn.commit()
            
            if cursor.rowcount > 0:
                self._recalculate_next_run(job_id)
            return cursor.rowcount > 0
    
    def delete_job(self, job_id: int) -> bool:
        """Delete cron job."""
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM cron_jobs WHERE id = ?", (job_id,))
            conn.commit()
            return cursor.rowcount > 0
    
    def enable_job(self, job_id: int, enabled: bool = True) -> bool:
        """Enable/disable cron job."""
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE cron_jobs SET enabled = ?, updated_at = datetime('now') WHERE id = ?",
                (enabled, job_id)
            )
            conn.commit()
            
            if cursor.rowcount > 0 and enabled:
                self._recalculate_next_run(job_id)
            return cursor.rowcount > 0
    
    def _recalculate_all_next_runs(self):
        """Recalculate next_run for all enabled jobs."""
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM cron_jobs WHERE enabled = 1")
            for row in cursor.fetchall():
                self._recalculate_next_run(row["id"])
    
    def _recalculate_next_run(self, job_id: int):
        """Calculate next run time for a job."""
        job = self.get_job(job_id)
        if not job or not job["enabled"]:
            return
        
        now = datetime.now()
        next_run = None
        
        if job["schedule_type"] == "cron" and job["cron_expression"]:
            try:
                cron = croniter.croniter(job["cron_expression"], now)
                next_run = cron.get_next(datetime)
            except Exception as e:
                log_error("scheduler", f"Invalid cron expression for job {job_id}: {e}", "cron")
        elif job["schedule_type"] == "interval" and job["interval_minutes"]:
            next_run = now + timedelta(minutes=job["interval_minutes"])
        
        if next_run:
            with get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute(
                    "UPDATE cron_jobs SET next_run = ? WHERE id = ?",
                    (next_run.isoformat(), job_id)
                )
                conn.commit()
    
    # Scheduler Loop
    async def start(self):
        """Start the scheduler loop."""
        if self._running:
            return
        self._running = True
        await self.initialize()
        self._scheduler_task = asyncio.create_task(self._scheduler_loop())
        log_info("scheduler", "Scheduler started", "start")
    
    async def stop(self):
        """Stop the scheduler loop."""
        self._running = False
        if self._scheduler_task:
            self._scheduler_task.cancel()
            try:
                await self._scheduler_task
            except asyncio.CancelledError:
                pass
        log_info("scheduler", "Scheduler stopped", "stop")
    
    async def _scheduler_loop(self):
        """Main scheduler loop - checks every minute."""
        while self._running:
            try:
                await self._check_and_run_jobs()
            except Exception as e:
                log_error("scheduler", f"Scheduler loop error: {e}", "loop")
            await asyncio.sleep(60)  # Check every minute
    
    async def _check_and_run_jobs(self):
        """Check for due jobs and execute them."""
        now = datetime.now()
        
        due_jobs = await asyncio.to_thread(self._fetch_due_jobs, now.isoformat())
        
        for job in due_jobs:
            await self._execute_job(job)
            # Recalculate next run
            self._recalculate_next_run(job["id"])
    
    def _fetch_due_jobs(self, now_iso: str):
        """Sync helper - fetch due jobs from DB."""
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT * FROM cron_jobs 
                WHERE enabled = 1 
                AND next_run IS NOT NULL 
                AND next_run <= ?
            """, (now_iso,))
            return [dict(row) for row in cursor.fetchall()]
    
    async def _execute_job(self, job: Dict[str, Any]):
        """Execute a single cron job."""
        job_type = job["type"]
        handler = self._job_handlers.get(job_type)
        
        if not handler:
            log_warning("scheduler", f"No handler for job type: {job_type}", "execute")
            return
        
        log_info("scheduler", f"Executing job: {job['name']} ({job_type})", "execute")
        
        try:
            config = CronJobConfig.from_json(job.get("config_json") or "{}")
            await handler(job, config)
            
            # Update last_run
            await asyncio.to_thread(self._update_last_run, job["id"])
            
            log_info("scheduler", f"Job completed: {job['name']}", "execute")
        except Exception as e:
            log_error("scheduler", f"Job failed: {job['name']} - {e}", "execute")
    
    def _update_last_run(self, job_id: int):
        """Sync helper - update last_run timestamp."""
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE cron_jobs SET last_run = datetime('now') WHERE id = ?",
                (job_id,)
            )
            conn.commit()
    
    # Job Handlers
    async def _run_scrape_listings(self, job: Dict, config: CronJobConfig):
        """Scrape listings for accounts."""
        accounts = AccountService.get_all()
        target_accounts = []
        
        if config.account_ids:
            target_accounts = [a for a in accounts if a.id in config.account_ids]
        else:
            target_accounts = [a for a in accounts if a.status == "running"]
        
        if not target_accounts:
            log_warning("scrape_listings", "No target accounts to scrape", "handler")
            return
        
        await cloak_manager.start()
        try:
            for account in target_accounts:
                try:
                    await listing_service.scrape_all_listings(account.id)
                except Exception as e:
                    log_error("scrape_listings", f"Account {account.name} failed: {e}", "handler")
        finally:
            await cloak_manager.stop()
    
    async def _run_scrape_inbox(self, job: Dict, config: CronJobConfig):
        """Scrape inbox for accounts."""
        accounts = AccountService.get_all()
        target_accounts = [a for a in accounts if a.status == "running"]
        
        await cloak_manager.start()
        try:
            for account in target_accounts:
                try:
                    await inbox_service.scrape_inbox(account.id)
                except Exception as e:
                    log_error("scrape_inbox", f"Account {account.name} failed: {e}", "handler")
        finally:
            await cloak_manager.stop()
    
    async def _run_auto_update(self, job: Dict, config: CronJobConfig):
        """Auto-update listings with status filter."""
        accounts = AccountService.get_all()
        target_accounts = [a for a in accounts if a.status == "running"]
        
        await cloak_manager.start()
        try:
            for account in target_accounts:
                listings = listing_service.get_listings(account_id=account.id, status=config.status_filter)
                for listing in listings:
                    if listing.fb_listing_id:
                        try:
                            await listing_service.execute_action(account.id, listing.fb_listing_id, "update")
                            await asyncio.sleep(5)  # Anti-robot pause
                        except Exception as e:
                            log_error("auto_update", f"Update failed for {listing.title}: {e}", "handler")
        finally:
            await cloak_manager.stop()
    
    async def _run_auto_check_messages(self, job: Dict, config: CronJobConfig):
        """Check for new messages and notify."""
        await self._run_scrape_inbox(job, config)
        # Additional notification logic would go here
    
    async def _run_account_warming(self, job: Dict, config: CronJobConfig):
        """Run account warming (random likes, scrolls)."""
        accounts = AccountService.get_all()
        target_accounts = [a for a in accounts if a.status == "running"]
        
        await cloak_manager.start()
        try:
            for account in target_accounts:
                try:
                    await self._warm_account(account.id, config)
                except Exception as e:
                    log_error("account_warming", f"Account {account.name} failed: {e}", "handler")
        finally:
            await cloak_manager.stop()
    
    async def _warm_account(self, account_id: int, config: CronJobConfig):
        """Warm a single account with random actions."""
        inst = cloak_manager.get_instance(account_id)
        if not inst or inst.status != "running":
            return
        
        cdp_ws_url = inst.cdp_ws_url
        if not cdp_ws_url:
            return
        
        from playwright.async_api import async_playwright
        import random
        
        playwright = await async_playwright().start()
        browser = await playwright.chromium.connect_over_cdp(cdp_ws_url)
        contexts = browser.contexts
        if not contexts:
            return
        page = contexts[0].pages[0] if contexts[0].pages else await contexts[0].new_page()
        
        # Navigate to marketplace feed
        await page.goto("https://www.facebook.com/marketplace/")
        await page.wait_for_load_state("networkidle")
        await page.wait_for_timeout(3000)
        
        # Random scroll and likes
        for _ in range(config.actions_per_session):
            # Scroll
            await page.mouse.wheel(0, random.randint(300, 800))
            await page.wait_for_timeout(random.randint(2000, 5000))
            
            # Random like (if visible)
            if random.random() < 0.3:
                try:
                    like_btn = page.locator("[role='button'][aria-label*='Suka']").first
                    if await like_btn.is_visible():
                        await like_btn.click()
                        await page.wait_for_timeout(1000)
                except:
                    pass
            
            await page.wait_for_timeout(config.pause_between_actions * 1000)
    
    async def _run_daily_metrics(self, job: Dict, config: CronJobConfig):
        """Collect daily metrics (already handled by scrape)."""
        log_info("daily_metrics", "Daily metrics collection triggered", "handler")

    async def _run_rawat_akun(self, job: Dict, config: CronJobConfig):
        """Run account warming using Rawat Akun service with humanization config."""
        from app.services.rawat_akun_service import rawat_akun_service
        
        accounts = AccountService.get_all()
        target_accounts = [a for a in accounts if a.status == "running"]
        
        if not target_accounts:
            log_warning("rawat_akun", "No running accounts to warm", "handler")
            return
        
        # Parse humanization config
        humanization_config = config.humanization_config if config.humanization_config else {}
        hc = HumanizationConfig.from_dict(humanization_config) if humanization_config else HumanizationConfig.get_default()
        
        log_info("rawat_akun", f"Starting account warming for {len(target_accounts)} accounts", "handler")
        
        await cloak_manager.start()
        try:
            for account in target_accounts:
                try:
                    # Progress callback for real-time updates
                    async def progress_cb(update):
                        log_info("rawat_akun", f"Account {update['account_id']}: {update['action']} - actions: {update['stats']['actions_count']}", "progress")
                    
                    result = await rawat_akun_service.run_session(
                        account_id=account.id,
                        config=hc,
                        progress_callback=progress_cb
                    )
                    
                    log_info("rawat_akun", f"Account {account.name} completed: {result['stats']['actions_count']} actions in {result['duration_seconds']}s", "handler")
                    
                except Exception as e:
                    log_error("rawat_akun", f"Account {account.name} failed: {e}", "handler")
        finally:
            await cloak_manager.stop()
            log_info("rawat_akun", "Account warming batch completed", "handler")


# Global instance
scheduler_service = SchedulerService()