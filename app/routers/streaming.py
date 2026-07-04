from fastapi import APIRouter, HTTPException, Query, Request, Body, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse, Response
from typing import List, Optional, Dict
from pydantic import BaseModel
from datetime import datetime

from app.services.enhanced_streaming import (
    enhanced_streaming_service, 
    StreamConfig, 
    StreamQuality,
    StreamSession
)
from app.services.account_service import AccountService

router = APIRouter(prefix="/api/stream", tags=["streaming"])


# Pydantic Models
class StreamConfigRequest(BaseModel):
    quality: StreamQuality = StreamQuality.MEDIUM
    fps: int = 30
    bitrate_kbps: int = 1500
    width: int = 1280
    height: int = 720
    format: str = "vp9"


class StreamCreateRequest(BaseModel):
    account_id: int
    config: Optional[StreamConfigRequest] = None


class StreamStartRequest(BaseModel):
    config: Optional[StreamConfigRequest] = None


class StreamUpdateRequest(BaseModel):
    quality: Optional[StreamQuality] = None
    fps: Optional[int] = None
    bitrate_kbps: Optional[int] = None


class StreamResponse(BaseModel):
    stream_id: str
    account_id: int
    status: str
    config: dict
    created_at: str
    stats: dict
    uptime_seconds: float
    viewers: int


# ============================================================
# Quality Presets (must be before {stream_id} routes)
# ============================================================

@router.get("/quality-presets")
async def get_quality_presets():
    """Get available quality presets."""
    return {
        "low": {"width": 640, "height": 480, "bitrate_kbps": 500, "fps": 30, "label": "Rendah (640x480)"},
        "medium": {"width": 1280, "height": 720, "bitrate_kbps": 1500, "fps": 30, "label": "Sedang (1280x720)"},
        "high": {"width": 1920, "height": 1080, "bitrate_kbps": 3000, "fps": 30, "label": "Tinggi (1920x1080)"},
        "auto": {"width": 1280, "height": 720, "bitrate_kbps": 1500, "fps": 30, "label": "Otomatis (Adaptif)"}
    }


# ============================================================
# Grid Endpoints (must be before {stream_id} routes)
# ============================================================

@router.get("/grid/page")
async def get_grid_page():
    """Get data for multi-stream grid page."""
    streams = enhanced_streaming_service.get_all_streams()
    
    # Group by status
    running = [s for s in streams if s.status == "running"]
    starting = [s for s in streams if s.status == "starting"]
    stopped = [s for s in streams if s.status == "stopped"]
    error = [s for s in streams if s.status == "error"]
    
    return {
        "summary": {
            "total": len(streams),
            "running": len(running),
            "starting": len(starting),
            "stopped": len(stopped),
            "error": len(error)
        },
        "streams": {
            "running": [
                {
                    "stream_id": s.stream_id,
                    "account_id": s.account_id,
                    "config": asdict(s.config),
                    "stats": s.stats,
                    "created_at": s.created_at
                } for s in running
            ],
            "stopped": [
                {
                    "stream_id": s.stream_id,
                    "account_id": s.account_id,
                    "created_at": s.created_at
                } for s in stopped
            ]
        }
    }


@router.get("/grid/running")
async def get_running_streams_grid():
    """Get all running streams for grid view."""
    streams = enhanced_streaming_service.get_all_streams()
    running = [s for s in streams if s.status == "running"]
    
    grid = []
    for stream in running:
        grid.append({
            "stream_id": stream.stream_id,
            "account_id": stream.account_id,
            "config": asdict(stream.config),
            "stats": stream.stats,
            "uptime_seconds": (datetime.now() - datetime.fromisoformat(stream.created_at)).total_seconds(),
        })
    
    return {"streams": grid, "count": len(grid)}


# ============================================================
# Core Stream Endpoints
# ============================================================

@router.post("", response_model=StreamResponse, status_code=201)
async def create_stream(data: StreamCreateRequest):
    """Create a new stream for an account."""
    account = AccountService.get_by_id(data.account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    
    config = None
    if data.config:
        config = StreamConfig(
            quality=data.config.quality,
            fps=data.config.fps,
            bitrate_kbps=data.config.bitrate_kbps,
            width=data.config.width,
            height=data.config.height,
            format=data.config.format
        )
    
    stream = await enhanced_streaming_service.create_stream(data.account_id, config)
    return StreamResponse(
        stream_id=stream.stream_id,
        account_id=stream.account_id,
        status=stream.status,
        config=asdict(stream.config),
        created_at=stream.created_at,
        stats=stream.stats,
        uptime_seconds=0,
        viewers=stream.viewers
    )


@router.get("")
async def list_streams(
    account_id: Optional[int] = None,
    status: Optional[str] = None
):
    """List all streams with optional filters."""
    streams = enhanced_streaming_service.get_all_streams()
    
    if account_id:
        streams = [s for s in streams if s.account_id == account_id]
    if status:
        streams = [s for s in streams if s.status == status]
    
    return [
        StreamResponse(
            stream_id=s.stream_id,
            account_id=s.account_id,
            status=s.status,
            config=asdict(s.config),
            created_at=s.created_at,
            stats=s.stats,
            uptime_seconds=(datetime.now() - datetime.fromisoformat(s.created_at)).total_seconds(),
            viewers=s.viewers
        )
        for s in streams
    ]


@router.post("/{stream_id}/start")
async def start_stream(stream_id: str, config: Optional[StreamConfigRequest] = None):
    """Start a stream (launch browser if needed)."""
    stream = enhanced_streaming_service.get_stream(stream_id)
    if not stream:
        raise HTTPException(status_code=404, detail="Stream not found")
    
    # Update config if provided
    if config:
        for key, value in config.dict(exclude_unset=True).items():
            if hasattr(stream.config, key):
                setattr(stream.config, key, value)
    
    result = await enhanced_streaming_service.start_stream(stream_id)
    if not result.get("success"):
        raise HTTPException(status_code=500, detail=result.get("error", "Failed to start stream"))
    
    return result


@router.post("/{stream_id}/stop")
async def stop_stream(stream_id: str):
    """Stop a stream."""
    result = await enhanced_streaming_service.stop_stream(stream_id)
    if not result.get("success"):
        raise HTTPException(status_code=404, detail="Stream not found")
    return result


@router.get("/{stream_id}", response_model=StreamResponse)
async def get_stream(stream_id: str):
    """Get stream details."""
    stream = enhanced_streaming_service.get_stream(stream_id)
    if not stream:
        raise HTTPException(status_code=404, detail="Stream not found")
    
    return StreamResponse(
        stream_id=stream.stream_id,
        account_id=stream.account_id,
        status=stream.status,
        config=asdict(stream.config),
        created_at=stream.created_at,
        stats=stream.stats,
        uptime_seconds=(datetime.now() - datetime.fromisoformat(stream.created_at)).total_seconds(),
        viewers=stream.viewers
    )


@router.get("/{stream_id}/stats")
async def get_stream_stats(stream_id: str):
    """Get stream statistics."""
    stats = enhanced_streaming_service.get_stream_stats(stream_id)
    if not stats:
        raise HTTPException(status_code=404, detail="Stream not found")
    return stats


@router.patch("/{stream_id}/config")
async def update_stream_config(stream_id: str, config: StreamUpdateRequest):
    """Update stream configuration."""
    stream = enhanced_streaming_service.get_stream(stream_id)
    if not stream:
        raise HTTPException(status_code=404, detail="Stream not found")
    
    updates = config.dict(exclude_unset=True)
    result = enhanced_streaming_service.update_stream_config(stream_id, updates)
    return result


@router.delete("/{stream_id}")
async def delete_stream(stream_id: str):
    """Delete a stream."""
    stream = enhanced_streaming_service.get_stream(stream_id)
    if not stream:
        raise HTTPException(status_code=404, detail="Stream not found")
    
    # Stop if running
    if stream.status == "running":
        await enhanced_streaming_service.stop_stream(stream_id)
    
    return {"success": True, "message": "Stream deleted"}


@router.get("/{stream_id}/screenshot")
async def get_stream_screenshot(stream_id: str, format: str = "png", quality: int = 80):
    """Get single screenshot from stream (polling fallback)."""
    stream = enhanced_streaming_service.get_stream(stream_id)
    if not stream:
        raise HTTPException(status_code=404, detail="Stream not found")
    
    if stream.status != "running":
        raise HTTPException(status_code=400, detail=f"Stream not running (status: {stream.status})")
    
    screenshot = await enhanced_streaming_service._capture_screenshot(stream.account_id, stream.config)
    if not screenshot:
        raise HTTPException(status_code=500, detail="Failed to capture screenshot")
    
    return Response(
        content=screenshot,
        media_type=f"image/{format}",
        headers={"Cache-Control": "no-cache"}
    )


# ============================================================
# WebSocket for Real-time Streaming
# ============================================================

@router.websocket("/{stream_id}/ws")
async def stream_websocket(websocket: WebSocket, stream_id: str):
    """WebSocket for real-time stream frames."""
    stream = enhanced_streaming_service.get_stream(stream_id)
    if not stream:
        await websocket.close(code=4004, reason="Stream not found")
        return
    
    if stream.status != "running":
        await websocket.close(code=4000, reason=f"Stream not running (status: {stream.status})")
        return
    
    await websocket.accept()
    stream.viewers += 1
    
    try:
        # Send initial config
        await websocket.send_json({
            "type": "config",
            "config": asdict(stream.config),
            "stream_id": stream.stream_id
        })
        
        # Send frames periodically
        while stream.status == "running":
            # Capture frame
            screenshot = await enhanced_streaming_service._capture_screenshot(
                stream.account_id, stream.config
            )
            
            if screenshot:
                # Encode as base64
                frame_data = base64.b64encode(screenshot).decode('utf-8')
                
                await websocket.send_json({
                    "type": "frame",
                    "data": frame_data,
                    "timestamp": datetime.now().isoformat(),
                    "format": "png"
                })
            
            # Wait for next frame
            interval = 1.0 / stream.config.fps
            await asyncio.sleep(interval)
            
    except WebSocketDisconnect:
        pass
    except Exception as e:
        print(f"WebSocket error: {e}")
    finally:
        stream.viewers = max(0, stream.viewers - 1)


# Helper imports
import base64
from dataclasses import asdict
from datetime import datetime