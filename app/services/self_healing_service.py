"""
Self-Healing Service - Circuit breaker, checkpoint/resume, crash recovery.
Provides resilience for browser automation tasks.
"""
import asyncio
import json
import time
import traceback
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Any, Callable
from dataclasses import dataclass, field, asdict
from enum import Enum
from pathlib import Path

from app.database import get_connection
from app.services.ws_manager import log_info, log_error, log_warning
from app.services.cloak_manager import cloak_manager
from app.services.account_service import AccountService


class CircuitState(str, Enum):
    CLOSED = "closed"      # Normal operation
    OPEN = "open"          # Failing, reject requests
    HALF_OPEN = "half_open"  # Testing if recovered


@dataclass
class CircuitBreakerConfig:
    failure_threshold: int = 3
    success_threshold: int = 2
    timeout_seconds: int = 60
    half_open_max_calls: int = 3


@dataclass
class CircuitBreaker:
    """Circuit breaker for preventing cascading failures."""
    name: str
    config: CircuitBreakerConfig = field(default_factory=CircuitBreakerConfig)
    state: CircuitState = CircuitState.CLOSED
    failure_count: int = 0
    success_count: int = 0
    last_failure_time: Optional[datetime] = None
    half_open_calls: int = 0
    
    def record_success(self):
        if self.state == CircuitState.HALF_OPEN:
            self.success_count += 1
            if self.success_count >= self.config.success_threshold:
                self.state = CircuitState.CLOSED
                self.failure_count = 0
                self.success_count = 0
                log_info("circuit_breaker", f"Circuit {self.name} CLOSED after recovery", "recovery")
        elif self.state == CircuitState.CLOSED:
            self.failure_count = 0
    
    def record_failure(self):
        self.failure_count += 1
        self.last_failure_time = datetime.now()
        
        if self.state == CircuitState.HALF_OPEN:
            self.state = CircuitState.OPEN
            self.half_open_calls = 0
            log_warning("circuit_breaker", f"Circuit {self.name} OPEN after half-open failure", "failure")
        elif self.state == CircuitState.CLOSED and self.failure_count >= self.config.failure_threshold:
            self.state = CircuitState.OPEN
            log_warning("circuit_breaker", f"Circuit {self.name} OPEN after {self.failure_count} failures", "failure")
    
    def can_execute(self) -> bool:
        if self.state == CircuitState.CLOSED:
            return True
        
        if self.state == CircuitState.OPEN:
            if self.last_failure_time:
                elapsed = (datetime.now() - self.last_failure_time).total_seconds()
                if elapsed >= self.config.timeout_seconds:
                    self.state = CircuitState.HALF_OPEN
                    self.half_open_calls = 0
                    self.success_count = 0
                    log_info("circuit_breaker", f"Circuit {self.name} HALF_OPEN for testing", "test")
                    return True
            return False
        
        # HALF_OPEN
        if self.half_open_calls < self.config.half_open_max_calls:
            self.half_open_calls += 1
            return True
        return False
    
    def get_status(self) -> Dict:
        return {
            "name": self.name,
            "state": self.state.value,
            "failure_count": self.failure_count,
            "success_count": self.success_count,
            "half_open_calls": self.half_open_calls,
            "last_failure": self.last_failure_time.isoformat() if self.last_failure_time else None
        }


@dataclass
class CheckpointData:
    """Checkpoint data for task resumption."""
    task_id: str
    task_type: str
    account_id: int
    step: int
    total_steps: int
    data: Dict
    created_at: str
    updated_at: str


class SelfHealingService:
    """Main self-healing service with circuit breakers, checkpoints, and crash recovery."""
    
    def __init__(self):
        self.circuit_breakers: Dict[str, CircuitBreaker] = {}
        self.checkpoints: Dict[str, CheckpointData] = {}
        self._running = False
        self._recovery_task = None
        
        # Initialize default circuit breakers
        self._init_default_circuits()
        
        # Load persisted checkpoints
        self._load_checkpoints()
    
    def _init_default_circuits(self):
        """Initialize default circuit breakers for browser operations."""
        self.circuit_breakers["browser_start"] = CircuitBreaker(
            "browser_start",
            CircuitBreakerConfig(failure_threshold=3, timeout_seconds=60)
        )
        self.circuit_breakers["browser_cdp"] = CircuitBreaker(
            "browser_cdp",
            CircuitBreakerConfig(failure_threshold=5, timeout_seconds=30)
        )
        self.circuit_breakers["scrape_listings"] = CircuitBreaker(
            "scrape_listings",
            CircuitBreakerConfig(failure_threshold=3, timeout_seconds=120)
        )
        self.circuit_breakers["scrape_inbox"] = CircuitBreaker(
            "scrape_inbox",
            CircuitBreakerConfig(failure_threshold=3, timeout_seconds=120)
        )
        self.circuit_breakers["rawat_akun"] = CircuitBreaker(
            "rawat_akun",
            CircuitBreakerConfig(failure_threshold=2, timeout_seconds=180)
        )
        self.circuit_breakers["cookie_save"] = CircuitBreaker(
            "cookie_save",
            CircuitBreakerConfig(failure_threshold=3, timeout_seconds=60)
        )
    
    def get_circuit(self, name: str) -> CircuitBreaker:
        """Get or create circuit breaker."""
        if name not in self.circuit_breakers:
            self.circuit_breakers[name] = CircuitBreaker(name)
        return self.circuit_breakers[name]
    
    def execute_with_circuit(self, circuit_name: str, func: Callable, *args, **kwargs):
        """Execute function with circuit breaker protection."""
        circuit = self.get_circuit(circuit_name)
        
        if not circuit.can_execute():
            raise Exception(f"Circuit {circuit_name} is OPEN - rejecting call")
        
        try:
            result = func(*args, **kwargs)
            if asyncio.iscoroutine(result):
                return asyncio.wrap_future(asyncio.ensure_future(self._execute_async_with_circuit(circuit, result)))
            else:
                circuit.record_success()
                return result
        except Exception as e:
            circuit.record_failure()
            raise
    
    async def _execute_async_with_circuit(self, circuit: CircuitBreaker, coro):
        try:
            result = await coro
            circuit.record_success()
            return result
        except Exception as e:
            circuit.record_failure()
            raise
    
    async def execute_with_circuit_async(self, circuit_name: str, coro: Callable, *args, **kwargs):
        """Execute async function with circuit breaker protection."""
        circuit = self.get_circuit(circuit_name)
        
        if not circuit.can_execute():
            raise Exception(f"Circuit {circuit_name} is OPEN - rejecting call")
        
        try:
            result = await coro(*args, **kwargs)
            circuit.record_success()
            return result
        except Exception as e:
            circuit.record_failure()
            raise
    
    # ============================================================
    # Checkpoint/Resume System
    # ============================================================
    
    def create_checkpoint(self, task_id: str, task_type: str, account_id: int, 
                          step: int, total_steps: int, data: Dict) -> CheckpointData:
        """Create or update a checkpoint."""
        now = datetime.now().isoformat()
        
        checkpoint = CheckpointData(
            task_id=task_id,
            task_type=task_type,
            account_id=account_id,
            step=step,
            total_steps=total_steps,
            data=data,
            created_at=self.checkpoints.get(task_id, CheckpointData(
                task_id=task_id, task_type=task_type, account_id=account_id,
                step=0, total_steps=0, data={}, created_at=now, updated_at=now
            )).created_at if task_id in self.checkpoints else now,
            updated_at=now
        )
        
        self.checkpoints[task_id] = checkpoint
        self._save_checkpoint(checkpoint)
        return checkpoint
    
    def update_checkpoint(self, task_id: str, step: int, data: Dict) -> Optional[CheckpointData]:
        """Update existing checkpoint."""
        if task_id not in self.checkpoints:
            return None
        
        checkpoint = self.checkpoints[task_id]
        checkpoint.step = step
        checkpoint.data.update(data)
        checkpoint.updated_at = datetime.now().isoformat()
        self._save_checkpoint(checkpoint)
        return checkpoint
    
    def get_checkpoint(self, task_id: str) -> Optional[CheckpointData]:
        """Get checkpoint by task_id."""
        return self.checkpoints.get(task_id)
    
    def delete_checkpoint(self, task_id: str) -> bool:
        """Delete checkpoint."""
        if task_id in self.checkpoints:
            del self.checkpoints[task_id]
            self._delete_checkpoint_from_db(task_id)
            return True
        return False
    
    def _save_checkpoint(self, checkpoint: CheckpointData):
        """Persist checkpoint to database."""
        try:
            with get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("""
                    INSERT OR REPLACE INTO checkpoints 
                    (task_id, task_type, account_id, step, total_steps, data, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    checkpoint.task_id,
                    checkpoint.task_type,
                    checkpoint.account_id,
                    checkpoint.step,
                    checkpoint.total_steps,
                    json.dumps(checkpoint.data, ensure_ascii=False),
                    checkpoint.created_at,
                    checkpoint.updated_at
                ))
                conn.commit()
        except Exception as e:
            log_error("checkpoint", f"Failed to save checkpoint {checkpoint.task_id}: {e}", "save")
    
    def _delete_checkpoint_from_db(self, task_id: str):
        """Delete checkpoint from database."""
        try:
            with get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("DELETE FROM checkpoints WHERE task_id = ?", (task_id,))
                conn.commit()
        except Exception as e:
            log_error("checkpoint", f"Failed to delete checkpoint {task_id}: {e}", "delete")
    
    def _load_checkpoints(self):
        """Load checkpoints from database on startup."""
        try:
            with get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT * FROM checkpoints")
                rows = cursor.fetchall()
                
                for row in rows:
                    checkpoint = CheckpointData(
                        task_id=row["task_id"],
                        task_type=row["task_type"],
                        account_id=row["account_id"],
                        step=row["step"],
                        total_steps=row["total_steps"],
                        data=json.loads(row["data"]) if row["data"] else {},
                        created_at=row["created_at"],
                        updated_at=row["updated_at"]
                    )
                    self.checkpoints[checkpoint.task_id] = checkpoint
                
                log_info("checkpoint", f"Loaded {len(self.checkpoints)} checkpoints from DB", "load")
        except Exception as e:
            # Table might not exist yet
            log_warning("checkpoint", f"Could not load checkpoints: {e}", "load")
    
    # ============================================================
    # Crash Recovery
    # ============================================================
    
    async def recover_crashed_tasks(self):
        """Recover tasks that were interrupted by crash."""
        recovered = 0
        
        for task_id, checkpoint in self.checkpoints.items():
            if checkpoint.step >= checkpoint.total_steps:
                # Already completed
                continue
            
            log_info("recovery", f"Found incomplete task {task_id} at step {checkpoint.step}/{checkpoint.total_steps}", "recover")
            
            try:
                # Attempt recovery based on task type
                if checkpoint.task_type == "scrape_listings":
                    await self._recover_scrape_listings(checkpoint)
                elif checkpoint.task_type == "scrape_inbox":
                    await self._recover_scrape_inbox(checkpoint)
                elif checkpoint.task_type == "rawat_akun":
                    await self._recover_rawat_akun(checkpoint)
                elif checkpoint.task_type == "cookie_save":
                    await self._recover_cookie_save(checkpoint)
                
                recovered += 1
            except Exception as e:
                log_error("recovery", f"Failed to recover task {task_id}: {e}", "recover")
        
        return recovered
    
    async def _recover_scrape_listings(self, checkpoint: CheckpointData):
        """Resume listings scrape from checkpoint."""
        from app.services.listing_service import listing_service
        
        account_id = checkpoint.account_id
        config = checkpoint.data.get("config", {})
        
        # Resume from last completed page/section
        await listing_service.scrape_all_listings(account_id)
        
        # Mark as completed
        self.update_checkpoint(checkpoint.task_id, checkpoint.total_steps, {"recovered": True})
        self.delete_checkpoint(checkpoint.task_id)
    
    async def _recover_scrape_inbox(self, checkpoint: CheckpointData):
        """Resume inbox scrape from checkpoint."""
        from app.services.inbox_service import inbox_service
        
        account_id = checkpoint.account_id
        await inbox_service.scrape_inbox(account_id)
        
        self.update_checkpoint(checkpoint.task_id, checkpoint.total_steps, {"recovered": True})
        self.delete_checkpoint(checkpoint.task_id)
    
    async def _recover_rawat_akun(self, checkpoint: CheckpointData):
        """Resume rawat akun from checkpoint."""
        from app.services.rawat_akun_service import rawat_akun_service
        
        account_id = checkpoint.account_id
        config = checkpoint.data.get("humanization_config")
        
        # Resume with remaining steps
        # For simplicity, restart full session
        await rawat_akun_service.run_session(account_id, config)
        
        self.update_checkpoint(checkpoint.task_id, checkpoint.total_steps, {"recovered": True})
        self.delete_checkpoint(checkpoint.task_id)
    
    async def _recover_cookie_save(self, checkpoint: CheckpointData):
        """Resume cookie save from checkpoint."""
        from app.services.cookie_manager import cookie_manager
        
        account_id = checkpoint.account_id
        await cookie_manager.save_cookies_from_browser(account_id)
        
        self.update_checkpoint(checkpoint.task_id, checkpoint.total_steps, {"recovered": True})
        self.delete_checkpoint(checkpoint.task_id)
    
    # ============================================================
    # Health Monitoring
    # ============================================================
    
    def get_health_status(self) -> Dict:
        """Get overall health status."""
        circuits = {name: cb.get_status() for name, cb in self.circuit_breakers.items()}
        open_circuits = [name for name, cb in circuits.items() if cb["state"] == "open"]
        half_open_circuits = [name for name, cb in circuits.items() if cb["state"] == "half_open"]
        
        return {
            "healthy": len(open_circuits) == 0,
            "circuits": circuits,
            "open_circuits": open_circuits,
            "half_open_circuits": half_open_circuits,
            "active_checkpoints": len(self.checkpoints),
            "incomplete_checkpoints": len([c for c in self.checkpoints.values() if c.step < c.total_steps])
        }
    
    def get_all_circuits(self) -> Dict:
        return {name: cb.get_status() for name, cb in self.circuit_breakers.items()}
    
    def reset_circuit(self, name: str) -> bool:
        """Manually reset a circuit breaker."""
        if name in self.circuit_breakers:
            self.circuit_breakers[name].state = CircuitState.CLOSED
            self.circuit_breakers[name].failure_count = 0
            self.circuit_breakers[name].success_count = 0
            self.circuit_breakers[name].half_open_calls = 0
            self.circuit_breakers[name].last_failure_time = None
            log_info("circuit_breaker", f"Circuit {name} manually reset", "reset")
            return True
        return False


# Database initialization for checkpoints
def init_checkpoints_table():
    """Initialize checkpoints table in database."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS checkpoints (
                task_id TEXT PRIMARY KEY,
                task_type TEXT NOT NULL,
                account_id INTEGER NOT NULL,
                step INTEGER DEFAULT 0,
                total_steps INTEGER DEFAULT 1,
                data TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        conn.commit()


# Global instance
self_healing_service = SelfHealingService()