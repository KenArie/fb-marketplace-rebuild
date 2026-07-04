from fastapi import APIRouter, HTTPException, Query, Request, UploadFile, File, Form
from fastapi.responses import StreamingResponse, JSONResponse, Response
from typing import List, Optional
import json

from app.services.photo_service import photo_service
from app.templates_config import templates


router = APIRouter(prefix="/api/photos", tags=["photos"])


# HTMX Fragments - MUST come before /{photo_id}
@router.get("/fragment")
def photos_fragment(
    request: Request,
    account_id: Optional[int] = Query(None),
    listing_id: Optional[int] = Query(None)
):
    """HTMX fragment for photos grid."""
    photos = photo_service.get_all(account_id=account_id, listing_id=listing_id)
    return templates.TemplateResponse(
        "partials/photos_grid.html",
        {"request": request, "photos": photos}
    )


@router.get("/upload/fragment")
async def upload_fragment(request: Request, listing_id: Optional[int] = None):
    """HTMX fragment for photo upload form."""
    return templates.TemplateResponse(
        "partials/photo_upload.html",
        {"request": request, "listing_id": listing_id}
    )


# Main endpoints
@router.get("")
def get_photos(
    account_id: Optional[int] = Query(None),
    listing_id: Optional[int] = Query(None)
):
    """Get all photos, optionally filtered by account or listing."""
    photos = photo_service.get_all(account_id=account_id, listing_id=listing_id)
    return photos


@router.get("/listing/{listing_id}")
async def get_listing_photos(listing_id: int):
    """Get all photos for a specific listing."""
    photos = photo_service.get_listing_photos(listing_id)
    return {"listing_id": listing_id, "photos": photos, "count": len(photos)}


@router.get("/scan/duplicates")
async def scan_duplicates(threshold: int = Query(5)):
    """Scan for duplicate photos using perceptual hash."""
    duplicates = photo_service.scan_duplicates(threshold=threshold)
    return {"duplicates": duplicates, "count": len(duplicates)}


@router.post("/dedup/remove")
async def remove_duplicates(
    threshold: int = Form(5),
    keep_first: bool = Form(True)
):
    """Remove duplicate photos (keeps first by default)."""
    duplicates = photo_service.scan_duplicates(threshold=threshold)
    removed = 0
    
    for dup in duplicates:
        # Determine which to remove
        if keep_first:
            remove_id = dup['photo2']['id']
        else:
            remove_id = dup['photo1']['id']
        
        photo_service.delete_photo(remove_id)
        removed += 1
    
    return {"removed": removed, "total_duplicates": len(duplicates)}


@router.get("/{photo_id}")
async def get_photo(photo_id: int):
    """Get single photo by ID."""
    photo = photo_service.get_by_id(photo_id)
    if not photo:
        raise HTTPException(status_code=404, detail="Photo not found")
    return photo


@router.post("/upload")
async def upload_photo(
    file: UploadFile = File(...),
    listing_id: Optional[int] = Form(None),
    account_id: Optional[int] = Form(None)
):
    """Upload a photo (drag-drop or form)."""
    file_bytes = await file.read()
    result = photo_service.upload_photo(
        file_bytes=file_bytes,
        listing_id=listing_id,
        account_id=account_id,
        original_filename=file.filename or "photo.jpg"
    )
    
    if not result.get("success"):
        if result.get("duplicate"):
            raise HTTPException(status_code=409, detail=result)
        raise HTTPException(status_code=400, detail=result.get("error", "Upload failed"))
    
    return result


@router.post("/upload-multiple")
async def upload_multiple_photos(
    files: List[UploadFile] = File(...),
    listing_id: Optional[int] = Form(None),
    account_id: Optional[int] = Form(None)
):
    """Upload multiple photos at once."""
    results = []
    for file in files:
        file_bytes = await file.read()
        result = photo_service.upload_photo(
            file_bytes=file_bytes,
            listing_id=listing_id,
            account_id=account_id,
            original_filename=file.filename or "photo.jpg"
        )
        results.append(result)
    
    return {"results": results, "count": len(results)}


@router.post("/attach-to-listing")
async def attach_photos_to_listing(
    listing_id: int = Form(...),
    photo_ids: str = Form(...)  # JSON array of photo IDs
):
    """Attach uploaded photos to a listing."""
    import json
    try:
        ids = json.loads(photo_ids)
    except:
        raise HTTPException(status_code=400, detail="Invalid photo_ids JSON")
    
    count = photo_service.add_photos_to_listing(listing_id, ids)
    return {"attached": count, "listing_id": listing_id}


@router.get("/listing/{listing_id}")
async def get_listing_photos(listing_id: int):
    """Get all photos for a specific listing."""
    photos = photo_service.get_listing_photos(listing_id)
    return {"listing_id": listing_id, "photos": photos, "count": len(photos)}


@router.delete("/{photo_id}")
async def delete_photo(photo_id: int):
    """Delete a photo."""
    success = photo_service.delete_photo(photo_id)
    if not success:
        raise HTTPException(status_code=404, detail="Photo not found")
    return {"success": True, "photo_id": photo_id}


@router.post("/dedup/remove")
async def remove_duplicates(
    threshold: int = Form(5),
    keep_first: bool = Form(True)
):
    """Remove duplicate photos (keeps first by default)."""
    duplicates = photo_service.scan_duplicates(threshold=threshold)
    removed = 0
    
    for dup in duplicates:
        # Determine which to remove
        if keep_first:
            remove_id = dup['photo2']['id']
        else:
            remove_id = dup['photo1']['id']
        
        photo_service.delete_photo(remove_id)
        removed += 1
    
    return {"removed": removed, "total_duplicates": len(duplicates)}