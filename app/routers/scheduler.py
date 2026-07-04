from fastapi import APIRouter, HTTPException, Query, Request, Body
from typing import List, Optional
from pydantic import BaseModel
from datetime import datetime

from app.services.scheduler_service import (
    scheduler_service, 
    DEFAULT_CRON_JOBS, 
    JobType, 
    ScheduleType,
    CronJobConfig
)
from app.templates_config import templates


router = APIRouter(prefix="/api/scheduler", tags=["scheduler"])


# Pydantic Models
class JobCreateRequest(BaseModel):
    name: str
    type: str
    schedule_type: str  # "cron" or "interval"
    cron_expression: Optional[str] = None
    interval_minutes: Optional[int] = None
    timezone: str = "Asia/Jakarta"
    enabled: bool = True
    config_json: Optional[str] = None


class JobUpdateRequest(BaseModel):
    name: Optional[str] = None
    type: Optional[str] = None
    schedule_type: Optional[str] = None
    cron_expression: Optional[str] = None
    interval_minutes: Optional[int] = None
    timezone: Optional[str] = None
    enabled: Optional[bool] = None
    config_json: Optional[str] = None


class JobResponse(BaseModel):
    id: int
    name: str
    type: str
    schedule_type: str
    cron_expression: Optional[str]
    interval_minutes: Optional[int]
    timezone: str
    enabled: bool
    last_run: Optional[str]
    next_run: Optional[str]
    config_json: Optional[str]
    created_at: str
    updated_at: str


@router.get("", response_model=List[JobResponse])
async def get_jobs():
    """Get all cron jobs."""
    jobs = scheduler_service.get_all_jobs()
    return jobs


@router.get("/defaults")
async def get_defaults():
    """Get default cron job configurations."""
    return {
        "job_types": [jt.value for jt in JobType],
        "schedule_types": [st.value for st in ScheduleType],
        "defaults": DEFAULT_CRON_JOBS,
        "timezone": "Asia/Jakarta",
    }


@router.get("/fragment")
async def scheduler_fragment(request: Request):
    """HTMX fragment for scheduler job list."""
    from datetime import datetime, timedelta
    jobs = scheduler_service.get_all_jobs()
    return templates.TemplateResponse(
        "partials/scheduler_jobs.html",
        {"request": request, "jobs": jobs, "now": datetime.now(), "now_plus_1h": datetime.now() + timedelta(hours=1)}
    )


@router.get("/status")
async def scheduler_status():
    """Get scheduler status."""
    jobs = scheduler_service.get_all_jobs()
    enabled_count = sum(1 for j in jobs if j["enabled"])
    due_soon = []
    
    for job in jobs:
        if job["enabled"] and job["next_run"]:
            try:
                next_run = datetime.fromisoformat(job["next_run"])
                until = (next_run - datetime.now()).total_seconds()
                if 0 <= until <= 3600:  # Due within 1 hour
                    due_soon.append({
                        "id": job["id"],
                        "name": job["name"],
                        "next_run": job["next_run"],
                        "seconds_until": int(until)
                    })
            except:
                pass
    
    return {
        "running": True,
        "total_jobs": len(jobs),
        "enabled_jobs": enabled_count,
        "due_soon": due_soon,
    }


@router.get("/{job_id}", response_model=JobResponse)
async def get_job(job_id: int):
    """Get single cron job."""
    job = scheduler_service.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


@router.post("", response_model=JobResponse)
async def create_job(job: JobCreateRequest):
    """Create new cron job."""
    try:
        job_id = scheduler_service.create_job(job.dict())
        created = scheduler_service.get_job(job_id)
        return created
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.patch("/{job_id}", response_model=JobResponse)
async def update_job(job_id: int, job: JobUpdateRequest):
    """Update cron job."""
    updates = job.dict(exclude_unset=True)
    success = scheduler_service.update_job(job_id, updates)
    if not success:
        raise HTTPException(status_code=404, detail="Job not found or no changes")
    updated = scheduler_service.get_job(job_id)
    return updated


@router.delete("/{job_id}")
async def delete_job(job_id: int):
    """Delete cron job."""
    success = scheduler_service.delete_job(job_id)
    if not success:
        raise HTTPException(status_code=404, detail="Job not found")
    return {"success": True}


@router.post("/{job_id}/enable")
async def enable_job(job_id: int, enabled: bool = Query(True)):
    """Enable/disable cron job."""
    success = scheduler_service.enable_job(job_id, enabled)
    if not success:
        raise HTTPException(status_code=404, detail="Job not found")
    job = scheduler_service.get_job(job_id)
    return job


@router.post("/{job_id}/run")
async def run_job_now(job_id: int):
    """Manually trigger a job immediately."""
    job = scheduler_service.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    
    # Execute in background
    import asyncio
    from app.services.scheduler_service import CronJobConfig
    
    config = CronJobConfig.from_json(job.get("config_json") or "{}")
    
    # Find handler
    from app.services.scheduler_service import JobType
    job_type = JobType(job["type"])
    handler = scheduler_service._job_handlers.get(job_type)
    
    if not handler:
        raise HTTPException(status_code=400, detail=f"No handler for job type: {job['type']}")
    
    # Run in background
    asyncio.create_task(execute_job_async(job, config))
    
    return {"success": True, "message": "Job triggered"}


async def execute_job_async(job: dict, config):
    """Execute job asynchronously."""
    from app.services.scheduler_service import scheduler_service
    try:
        await scheduler_service._job_handlers[job["type"]](job, config)
        # Update last_run
        from app.database import get_connection
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE cron_jobs SET last_run = datetime('now') WHERE id = ?",
                (job["id"],)
            )
            conn.commit()
        scheduler_service._recalculate_next_run(job["id"])
    except Exception as e:
        from app.services.ws_manager import log_error
        log_error("scheduler", f"Manual job failed: {job['name']} - {e}", "manual")


@router.post("/initialize-defaults")
def initialize_defaults():
    """Initialize default cron jobs (only if none exist)."""
    with get_connection() as conn:
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) as count FROM cron_jobs")
        count = cursor.fetchone()["count"]
    
    if count > 0:
        return {"success": False, "message": f"Already have {count} jobs, not initializing defaults"}
    
    for job in DEFAULT_CRON_JOBS:
        scheduler_service._create_job(job)
    scheduler_service._recalculate_all_next_runs()
    
    return {"success": True, "message": f"Created {len(DEFAULT_CRON_JOBS)} default jobs"}


@router.get("/status")
async def scheduler_status():
    """Get scheduler status."""
    jobs = scheduler_service.get_all_jobs()
    enabled_count = sum(1 for j in jobs if j["enabled"])
    due_soon = []
    
    for job in jobs:
        if job["enabled"] and job["next_run"]:
            try:
                next_run = datetime.fromisoformat(job["next_run"])
                until = (next_run - datetime.now()).total_seconds()
                if 0 <= until <= 3600:  # Due within 1 hour
                    due_soon.append({
                        "id": job["id"],
                        "name": job["name"],
                        "next_run": job["next_run"],
                        "seconds_until": int(until)
                    })
            except:
                pass
    
    return {
        "running": True,  # Would be from actual scheduler state
        "total_jobs": len(jobs),
        "enabled_jobs": enabled_count,
        "due_soon": due_soon,
    }


# Import at the end to avoid circular import
from app.database import get_connection