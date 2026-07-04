from fastapi import APIRouter, HTTPException, Query, Body
from typing import List, Optional
from pydantic import BaseModel
from datetime import datetime

from app.services.self_healing_service import self_healing_service, CircuitState

router = APIRouter(prefix="/api/self-healing", tags=["self-healing"])


class CircuitStatusResponse(BaseModel):
    name: str
    state: str
    failure_count: int
    success_count: int
    half_open_calls: int
    last_failure: Optional[str]


class HealthResponse(BaseModel):
    healthy: bool
    circuits: dict
    open_circuits: List[str]
    half_open_circuits: List[str]
    active_checkpoints: int
    incomplete_checkpoints: int


class CheckpointResponse(BaseModel):
    task_id: str
    task_type: str
    account_id: int
    step: int
    total_steps: int
    data: dict
    created_at: str
    updated_at: str


@router.get("/health", response_model=HealthResponse)
async def get_health():
    """Get overall self-healing health status."""
    return self_healing_service.get_health_status()


@router.get("/circuits", response_model=dict)
async def get_circuits():
    """Get all circuit breaker statuses."""
    return self_healing_service.get_all_circuits()


@router.get("/circuits/{name}", response_model=CircuitStatusResponse)
async def get_circuit(name: str):
    """Get specific circuit breaker status."""
    if name not in self_healing_service.circuit_breakers:
        raise HTTPException(status_code=404, detail=f"Circuit {name} not found")
    return self_healing_service.circuit_breakers[name].get_status()


@router.post("/circuits/{name}/reset")
async def reset_circuit(name: str):
    """Manually reset a circuit breaker."""
    success = self_healing_service.reset_circuit(name)
    if not success:
        raise HTTPException(status_code=404, detail=f"Circuit {name} not found")
    return {"success": True, "message": f"Circuit {name} reset"}


@router.get("/checkpoints", response_model=List[CheckpointResponse])
async def get_checkpoints(
    task_type: Optional[str] = None,
    account_id: Optional[int] = None,
    incomplete_only: bool = False
):
    """Get all checkpoints with optional filters."""
    checkpoints = list(self_healing_service.checkpoints.values())
    
    if task_type:
        checkpoints = [c for c in checkpoints if c.task_type == task_type]
    if account_id:
        checkpoints = [c for c in checkpoints if c.account_id == account_id]
    if incomplete_only:
        checkpoints = [c for c in checkpoints if c.step < c.total_steps]
    
    return checkpoints


@router.get("/checkpoints/{task_id}", response_model=CheckpointResponse)
async def get_checkpoint(task_id: str):
    """Get specific checkpoint."""
    checkpoint = self_healing_service.get_checkpoint(task_id)
    if not checkpoint:
        raise HTTPException(status_code=404, detail=f"Checkpoint {task_id} not found")
    return checkpoint


@router.delete("/checkpoints/{task_id}")
async def delete_checkpoint(task_id: str):
    """Delete a checkpoint."""
    success = self_healing_service.delete_checkpoint(task_id)
    if not success:
        raise HTTPException(status_code=404, detail=f"Checkpoint {task_id} not found")
    return {"success": True, "message": f"Checkpoint {task_id} deleted"}


@router.post("/recover")
async def trigger_recovery():
    """Manually trigger crash recovery for all incomplete checkpoints."""
    try:
        recovered = await self_healing_service.recover_crashed_tasks()
        return {
            "success": True,
            "message": f"Recovery completed: {recovered} tasks recovered",
            "recovered_count": recovered
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Recovery failed: {str(e)}")


@router.post("/test-crash-recovery")
async def test_crash_recovery():
    """Create a test checkpoint and trigger recovery (for testing)."""
    task_id = f"test_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    
    checkpoint = self_healing_service.create_checkpoint(
        task_id=task_id,
        task_type="test",
        account_id=1,
        step=1,
        total_steps=5,
        data={"test": True, "description": "Test checkpoint for crash recovery"}
    )
    
    return {
        "success": True,
        "message": "Test checkpoint created",
        "checkpoint": {
            "task_id": checkpoint.task_id,
            "task_type": checkpoint.task_type,
            "step": checkpoint.step,
            "total_steps": checkpoint.total_steps
        }
    }


@router.get("/circuits-summary")
async def get_circuits_summary():
    """Get summary suitable for dashboard display."""
    circuits = self_healing_service.get_all_circuits()
    
    summary = []
    for name, status in circuits.items():
        # Determine severity/color
        if status["state"] == "open":
            severity = "error"
            color = "red"
        elif status["state"] == "half_open":
            severity = "warning"
            color = "yellow"
        else:
            severity = "success"
            color = "green"
        
        summary.append({
            "name": name,
            "state": status["state"],
            "severity": severity,
            "color": color,
            "failure_count": status["failure_count"],
            "last_failure": status["last_failure"]
        })
    
    return {
        "circuits": summary,
        "total": len(summary),
        "open": len([s for s in summary if s["state"] == "open"]),
        "half_open": len([s for s in summary if s["state"] == "half_open"]),
        "closed": len([s for s in summary if s["state"] == "closed"]),
    }