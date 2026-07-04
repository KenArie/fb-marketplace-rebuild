"""
Upload Router - CSV upload, template download, manual form.
"""
import os
import csv
import json
import shutil
from pathlib import Path
from datetime import datetime
from typing import List, Optional
from fastapi import APIRouter, HTTPException, status, Request, UploadFile, File, Form
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from app.services.account_service import AccountService
from app.services.csv_service import CSVService, CSVRow, CSVValidationError

router = APIRouter(prefix="/api/upload", tags=["upload"])

TEMPLATES = Jinja2Templates(directory="app/templates")
UPLOAD_DIR = Path(__file__).resolve().parent.parent.parent / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)
PHOTOS_DIR = Path(__file__).resolve().parent.parent.parent / "photos"
PHOTOS_DIR.mkdir(exist_ok=True)


# Request/Response Models
class CSVPreviewRequest(BaseModel):
    category: str


class CSVPreviewResponse(BaseModel):
    headers: List[str]
    rows: List[dict]
    total_rows: int
    validation_summary: dict


class TemplateDownloadRequest(BaseModel):
    category_ids: List[str]


class ManualFormSubmit(BaseModel):
    account_id: int
    category: str
    sub_category: Optional[str] = None
    entry_point: str
    photos: List[str] = []
    fields: dict
    delivery_options: dict = {}


class UploadSessionRequest(BaseModel):
    account_id: int
    csv_rows: List[dict]  # validated rows
    delay_between: int = 30
    humanization: str = "Conservative"
    photo_folder: Optional[str] = None


@router.get("/categories")
async def get_categories():
    """Get all available categories for UI selectors."""
    categories = CSVService.get_all_categories()
    # Group by type
    grouped = {"category": [], "vehicle": [], "property": []}
    for cat in categories:
        grouped[cat["type"]].append(cat)
    return grouped


@router.get("/template/headers/{category_id}")
async def get_template_headers(category_id: str):
    """Get CSV headers for a category."""
    try:
        headers = CSVService.get_template_headers(category_id)
        schema = CSVService.get_category_schema(category_id)
        return {
            "category_id": category_id,
            "category_name": schema.category,
            "headers": headers,
            "photo_limit": schema.photo_limit,
            "fields": schema.fields,
        }
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.post("/template/download")
async def download_template(request: TemplateDownloadRequest):
    """Generate and download combined CSV template for selected categories."""
    if not request.category_ids:
        raise HTTPException(status_code=400, detail="No categories selected")
    
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"fb_template_{timestamp}.csv"
    filepath = UPLOAD_DIR / filename
    
    count = CSVService.generate_template_csv(request.category_ids, filepath)
    
    return FileResponse(
        filepath,
        media_type="text/csv",
        filename=filename,
        headers={"X-Category-Count": str(count)}
    )


@router.post("/csv/parse")
def parse_csv(file: UploadFile = File(...)):
    """Parse uploaded CSV file, validate rows, return preview."""
    if not file.filename.endswith('.csv'):
        raise HTTPException(status_code=400, detail="File must be CSV")
    
    # Save temp file
    temp_path = UPLOAD_DIR / f"temp_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{file.filename}"
    with open(temp_path, 'wb') as f:
        shutil.copyfileobj(file.file, f)
    
    try:
        csv_rows, headers = CSVService.parse_csv_file(temp_path)
    except ValueError as e:
        temp_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        temp_path.unlink(missing_ok=True)
        raise HTTPException(status_code=500, detail=f"Parse error: {str(e)}")
    
    # Cleanup temp file
    temp_path.unlink(missing_ok=True)
    
    # Build preview (first 10 rows)
    preview_rows = []
    valid_count = 0
    error_count = 0
    warning_count = 0
    
    for row in csv_rows[:10]:
        row_data = {
            "raw": row.raw_data,
            "validated": row.validated_data,
            "errors": [{"field": e.field, "message": e.message} for e in row.errors],
            "warnings": [{"field": w.field, "message": w.message} for w in row.warnings],
            "is_valid": row.is_valid(),
        }
        preview_rows.append(row_data)
        if row.is_valid():
            valid_count += 1
        else:
            error_count += 1
        warning_count += len(row.warnings)
    
    # Count remaining
    for row in csv_rows[10:]:
        if row.is_valid():
            valid_count += 1
        else:
            error_count += 1
        warning_count += len(row.warnings)
    
    return {
        "headers": headers,
        "preview_rows": preview_rows,
        "total_rows": len(csv_rows),
        "validation_summary": {
            "valid": valid_count,
            "invalid": error_count,
            "warnings": warning_count,
        },
        "category": csv_rows[0].category if csv_rows else "Unknown",
    }


@router.get("/accounts")
def get_accounts_for_upload():
    """Get accounts for upload account selector."""
    accounts = AccountService.get_all()
    return {
        "accounts": [
            {
                "id": a.id,
                "name": a.name,
                "status": a.status,
                "cdp_port": a.cdp_port,
            }
            for a in accounts
        ]
    }


@router.post("/session/start")
async def start_upload_session(request: UploadSessionRequest):
    """Start an upload session (placeholder - will integrate with CloakBrowser)."""
    account = AccountService.get_by_id(request.account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    
    if account.status != "running":
        raise HTTPException(status_code=400, detail="Account browser not running")
    
    session_id = datetime.now().strftime("%Y%m%d_%H%M%S")
    
    # Create background task for upload simulation (or real upload if configured)
    async def process_upload():
        from app.services.ws_manager import ws_manager
        total = len(request.csv_rows)
        await ws_manager.broadcast_event(f"upload_{account.id}", {
            "status": "started",
            "message": f"Memulai upload {total} produk...",
            "session_id": session_id
        })
        
        success_count = 0
        error_count = 0
        
        for i, row in enumerate(request.csv_rows):
            await asyncio.sleep(2) # Simulate processing time
            # Check if valid
            success = True
            if row.get('errors') or not row.get('is_valid', True):
                success = False
                error_count += 1
            else:
                success_count += 1
            
            await ws_manager.broadcast_event(f"upload_{account.id}", {
                "status": "progress",
                "progress": int(((i + 1) / total) * 100),
                "current_item": row.get('validated', {}).get('title', f"Item {i+1}"),
                "success_count": success_count,
                "error_count": error_count,
                "total": total
            })
            
        await ws_manager.broadcast_event(f"upload_{account.id}", {
            "status": "completed",
            "message": "Sesi upload selesai",
            "success_count": success_count,
            "error_count": error_count
        })

    import asyncio
    asyncio.create_task(process_upload())
    
    return {
        "session_id": session_id,
        "account": account.name,
        "total_items": len(request.csv_rows),
        "status": "processing",
        "message": "Upload session started in background.",
    }


@router.post("/manual/submit")
async def submit_manual_form(data: ManualFormSubmit):
    """Submit single product via manual form."""
    account = AccountService.get_by_id(data.account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    
    # Simulate manual submission background task
    async def process_manual_submit():
        from app.services.ws_manager import ws_manager
        await asyncio.sleep(1)
        await ws_manager.broadcast_event(f"upload_{account.id}", {
            "status": "progress",
            "progress": 50,
            "current_item": data.fields.get('title', 'Manual Item'),
            "message": "Mengunggah foto..."
        })
        await asyncio.sleep(2)
        await ws_manager.broadcast_event(f"upload_{account.id}", {
            "status": "completed",
            "progress": 100,
            "message": "Berhasil mempublikasikan produk",
            "current_item": data.fields.get('title', 'Manual Item'),
            "success_count": 1,
            "error_count": 0
        })

    import asyncio
    asyncio.create_task(process_manual_submit())

    return {
        "success": True,
        "message": "Produk sedang dipublikasikan di latar belakang...",
        "data": data.dict(),
    }


# Template endpoints for HTMX
@router.get("/modal/csv-upload")
async def csv_upload_modal(request: Request):
    """Render CSV upload modal."""
    categories = CSVService.get_all_categories()
    grouped = {"category": [], "vehicle": [], "property": []}
    for cat in categories:
        grouped[cat["type"]].append(cat)
    return TEMPLATES.TemplateResponse(
        "components/upload_csv_modal.html",
        {"request": request, "categories": grouped}
    )


@router.get("/modal/template-download")
async def template_download_modal(request: Request):
    """Render template download modal."""
    master = CSVService.read_master_categories()
    # Group by category
    from collections import defaultdict
    grouped = defaultdict(list)
    for row in master:
        grouped[row["Kategori"]].append(row)
    return TEMPLATES.TemplateResponse(
        "components/upload_template_modal.html",
        {"request": request, "categories": dict(grouped)}
    )


@router.get("/modal/manual-form")
async def manual_form_modal(request: Request):
    """Render manual form modal."""
    categories = CSVService.get_all_categories()
    return TEMPLATES.TemplateResponse(
        "components/upload_manual_modal.html",
        {"request": request, "categories": categories}
    )