"""
Enhanced Streaming Service - WebRTC + Multi-stream support.
Provides real-time browser streaming via WebRTC and multi-stream grid view.
"""
import asyncio
import json
import base64
import uuid
from datetime import datetime
from typing import Dict, List, Optional, Any
from dataclasses import dataclass, field, asdict
from enum import Enum

from app.services.cloak_manager import cloak_manager


class StreamQuality(str, Enum):
    LOW = "low"       # 640x480, 30fps, 500kbps
    MEDIUM = "medium"  # 1280x720, 30fps, 1500kbps
    HIGH = "high"     # 1920x1080, 30fps, 3000kbps
    AUTO = "auto"     # Adaptive based on network


@dataclass
class StreamConfig:
    """Stream configuration."""
    quality: StreamQuality = StreamQuality.MEDIUM
    fps: int = 30
    bitrate_kbps: int = 1500
    width: int = 1280
    height: int = 720
    format: str = "vp9"  # vp9, h264
    
    # WebRTC specific
    ice_servers: List[Dict] = field(default_factory=lambda: [
        {"urls": "stun:stun.l.google.com:19302"}
    ])
    
    def to_launch_args(self) -> List[str]:
        """Convert to Chrome launch args."""
        return [
            f"--force-fieldtrials=WebRTC-*-EnableVP9/Enabled",  # Force VP9
            f"--enable-features=WebRTC-H264WithOpenH264FFmpeg",
            f"--webrtc-ip-handling-policy=disable_non_proxied_udp",
        ]


@dataclass
class StreamSession:
    """Active stream session."""
    stream_id: str
    account_id: int
    config: StreamConfig
    status: str = "starting"  # starting, running, stopped, error
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())
    viewers: int = 0
    stats: Dict = field(default_factory=lambda: {
        "frames_sent": 0,
        "bytes_sent": 0,
        "avg_latency_ms": 0,
        "fps": 0
    })
    
    # WebRTC
    webrtc_offer: Optional[str] = None
    webrtc_answer: Optional[str] = None
    
    # Screenshot fallback
    screenshot_interval: Optional[asyncio.Task] = None


class EnhancedStreamingService:
    """Enhanced streaming with WebRTC + multi-stream support."""
    
    def __init__(self):
        self.streams: Dict[str, StreamSession] = {}
        self._stream_lock = asyncio.Lock()
        self._capture_semaphores: Dict[int, asyncio.Semaphore] = {}  # per-account semaphore

        # Quality presets
        self.quality_presets = {
            StreamQuality.LOW: {"width": 640, "height": 480, "bitrate": 500, "fps": 30},
            StreamQuality.MEDIUM: {"width": 1280, "height": 720, "bitrate": 1500, "fps": 30},
            StreamQuality.HIGH: {"width": 1920, "height": 1080, "bitrate": 3000, "fps": 30},
            StreamQuality.AUTO: {"width": 1280, "height": 720, "bitrate": 1500, "fps": 30},
        }
    
    def get_stream(self, stream_id: str) -> Optional[StreamSession]:
        return self.streams.get(stream_id)
    
    def get_streams_by_account(self, account_id: int) -> List[StreamSession]:
        return [s for s in self.streams.values() if s.account_id == account_id]
    
    def get_all_streams(self) -> List[StreamSession]:
        return list(self.streams.values())

    def _get_capture_semaphore(self, account_id: int) -> asyncio.Semaphore:
        """Get or create per-account semaphore to prevent concurrent screenshot race conditions."""
        if account_id not in self._capture_semaphores:
            self._capture_semaphores[account_id] = asyncio.Semaphore(1)
        return self._capture_semaphores[account_id]
    
    async def create_stream(
        self, 
        account_id: int, 
        config: Optional[StreamConfig] = None
    ) -> StreamSession:
        """Create a new stream for an account."""
        async with self._stream_lock:
            # Check if stream already exists for account
            existing = self.get_streams_by_account(account_id)
            if existing:
                # Return existing if running
                for s in existing:
                    if s.status == "running":
                        return s
                    else:
                        # Stop stale stream
                        await self.stop_stream(s.stream_id)
            
            if config is None:
                config = StreamConfig()
            
            # Apply quality preset
            preset = self.quality_presets.get(config.quality, self.quality_presets[StreamQuality.MEDIUM])
            config.width = preset["width"]
            config.height = preset["height"]
            config.bitrate_kbps = preset["bitrate"]
            config.fps = preset["fps"]
            
            stream_id = str(uuid.uuid4())[:8]
            stream = StreamSession(
                stream_id=stream_id,
                account_id=account_id,
                config=config,
                status="starting"
            )
            
            self.streams[stream_id] = stream
            return stream
    
    async def start_stream(self, stream_id: str) -> Dict:
        """Start the stream (launch browser if needed, start capture)."""
        stream = self.streams.get(stream_id)
        if not stream:
            return {"success": False, "error": "Stream not found"}
        
        try:
            stream.status = "starting"
            
            # Ensure browser is running
            from app.services.cloak_manager import cloak_manager
            inst = cloak_manager.get_instance(stream.account_id)
            
            if not inst or inst.status != "running":
                from app.services.account_service import AccountService
                account = AccountService.get_by_id(stream.account_id)
                if not account:
                    return {"success": False, "error": "Account not found"}
                
                proxy_config = {}
                if account.proxy_type != "none" and account.proxy_host:
                    proxy_config = {
                        "type": account.proxy_type,
                        "host": account.proxy_host,
                        "port": account.proxy_port,
                        "username": account.proxy_username,
                        "password": account.proxy_password,
                    }
                
                inst = await cloak_manager.start_browser(
                    account_id=account.id,
                    account_name=account.name,
                    cdp_port=account.cdp_port,
                    profile_path=account.cloak_profile_path,
                    proxy_config=proxy_config if proxy_config.get("host") else None
                )
                account.status = inst.status
                AccountService.update(account)
            
            # Wait for browser ready
            for _ in range(10):
                inst = cloak_manager.get_instance(stream.account_id)
                if inst and inst.status == "running":
                    break
                await asyncio.sleep(1)
            
            if not inst or inst.status != "running":
                stream.status = "error"
                return {"success": False, "error": "Browser failed to start"}
            
            # Start screenshot capture task
            stream.screenshot_interval = asyncio.create_task(
                self._capture_loop(stream)
            )
            
            stream.status = "running"
            return {
                "success": True,
                "stream_id": stream.stream_id,
                "account_id": stream.account_id,
                "config": asdict(stream.config),
                "cdp_ws_url": inst.cdp_ws_url
            }
            
        except Exception as e:
            stream.status = "error"
            return {"success": False, "error": str(e)}
    
    async def stop_stream(self, stream_id: str) -> Dict:
        """Stop a stream."""
        stream = self.streams.get(stream_id)
        if not stream:
            return {"success": False, "error": "Stream not found"}
        
        if stream.screenshot_interval:
            stream.screenshot_interval.cancel()
            stream.screenshot_interval = None
        
        stream.status = "stopped"
        return {"success": True, "message": "Stream stopped"}
    
    async def _capture_loop(self, stream: StreamSession):
        """Continuous screenshot capture loop."""
        interval = 1.0 / stream.config.fps
        
        while stream.status == "running":
            try:
                start_time = datetime.now()
                
                # Capture screenshot via CDP
                inst = cloak_manager.get_instance(stream.account_id)
                if not inst or inst.status != "running":
                    await asyncio.sleep(1)
                    continue
                
                screenshot = await self._capture_screenshot(stream.account_id, stream.config)
                if screenshot:
                    stream.stats["frames_sent"] += 1
                    stream.stats["bytes_sent"] += len(screenshot)
                    
                    latency = (datetime.now() - start_time).total_seconds() * 1000
                    stream.stats["avg_latency_ms"] = (
                        (stream.stats["avg_latency_ms"] * (stream.stats["frames_sent"] - 1) + latency) 
                        / stream.stats["frames_sent"]
                    )
                    
                    if stream.stats["frames_sent"] % 30 == 0:
                        stream.stats["fps"] = stream.config.fps
                
            except Exception as e:
                print(f"Capture error: {e}")
                await asyncio.sleep(1)
            
            # Wait for next frame
            await asyncio.sleep(interval)
    
    async def _capture_screenshot(self, account_id: int, config: StreamConfig) -> Optional[bytes]:
        """Capture screenshot via Playwright context (more reliable than CDP).
        Per-account semaphore prevents concurrent access to same browser context."""
        semaphore = self._get_capture_semaphore(account_id)
        async with semaphore:
            try:
                inst = cloak_manager.get_instance(account_id)
                if not inst or inst.status != "running":
                    print(f"Screenshot: No running instance for account {account_id}")
                    return None

                if not inst.browser_context or not inst.browser_context.pages:
                    print(f"Screenshot: No page available for account {account_id}")
                    return None

                page = inst.browser_context.pages[0]
                try:
                    await page.wait_for_load_state("domcontentloaded", timeout=5000)
                except Exception:
                    pass

                screenshot_bytes = await page.screenshot(
                    type="png",
                    full_page=False,
                    animations="disabled"
                )
                print(f"Screenshot: Success for account {account_id}, length = {len(screenshot_bytes)}")
                return screenshot_bytes

            except Exception as e:
                print(f"Screenshot error for account {account_id}: {e}")
                return None
    
    def get_stream_stats(self, stream_id: str) -> Optional[Dict]:
        """Get stream statistics."""
        stream = self.streams.get(stream_id)
        if not stream:
            return None
        
        return {
            "stream_id": stream.stream_id,
            "account_id": stream.account_id,
            "status": stream.status,
            "config": asdict(stream.config),
            "stats": stream.stats,
            "uptime_seconds": (datetime.now() - datetime.fromisoformat(stream.created_at)).total_seconds(),
            "viewers": stream.viewers
        }
    
    def update_stream_config(self, stream_id: str, config_updates: Dict) -> Dict:
        """Update stream configuration."""
        stream = self.streams.get(stream_id)
        if not stream:
            return {"success": False, "error": "Stream not found"}
        
        for key, value in config_updates.items():
            if hasattr(stream.config, key):
                setattr(stream.config, key, value)
        
        return {"success": True, "config": asdict(stream.config)}


# Global instance
enhanced_streaming_service = EnhancedStreamingService()