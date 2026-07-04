"""
Unified WebSocket Manager - 1 connection for ALL real-time events.
Replaces 3+ SSE connections with a single multiplexed WebSocket.

Message format (server -> client):
  {"type": "log", "data": {...}}
  {"type": "notification", "data": {...}}
  {"type": "event", "channel": "upload_1", "data": {...}}

Message format (client -> server):
  {"type": "subscribe", "channel": "upload_1"}
  {"type": "ping"}
"""
import asyncio
import json
import time
from datetime import datetime
from typing import Dict, Set, Optional
from dataclasses import dataclass, field
from enum import Enum
import uuid


class LogLevel(str, Enum):
    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"
    SUCCESS = "success"


class NotificationType(str, Enum):
    INFO = "info"
    SUCCESS = "success"
    WARNING = "warning"
    ERROR = "error"


@dataclass
class LogEntry:
    id: str = field(default_factory=lambda: str(uuid.uuid4())[:8])
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat())
    level: LogLevel = LogLevel.INFO
    account: str = "-"
    message: str = ""
    source: str = "system"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "timestamp": self.timestamp,
            "level": self.level.value,
            "account": self.account,
            "message": self.message,
            "source": self.source,
        }


@dataclass
class Notification:
    id: str = field(default_factory=lambda: str(uuid.uuid4())[:8])
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat())
    title: str = ""
    message: str = ""
    type: NotificationType = NotificationType.INFO
    account: Optional[str] = None
    sound: bool = False
    read: bool = False

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "timestamp": self.timestamp,
            "title": self.title,
            "message": self.message,
            "type": self.type.value,
            "account": self.account,
            "sound": self.sound,
            "read": self.read,
        }


class WSManager:
    """
    WebSocket manager - replaces SSEManager for real-time transport.
    Keeps log/notification history + broadcast, but uses WebSocket instead of SSE.
    """

    def __init__(self):
        # Connected WebSocket clients: websocket -> set of channels
        self._clients: Dict = {}
        # Log history (for new connections to catch up)
        self._log_history: list = []
        self._max_history = 500
        # Notification history
        self._notification_history: list = []
        # Generic event channels: channel_name -> set of websockets
        self._event_channels: Dict[str, Set] = {}

    # ===== Connection Management =====

    def add_client(self, ws):
        self._clients[ws] = set()

    def remove_client(self, ws):
        channels = self._clients.pop(ws, set())
        # Remove from event channels
        for channel in channels:
            if channel in self._event_channels:
                self._event_channels[channel].discard(ws)
                if not self._event_channels[channel]:
                    del self._event_channels[channel]

    def subscribe_channel(self, ws, channel):
        if ws not in self._clients:
            return
        self._clients[ws].add(channel)
        if channel not in self._event_channels:
            self._event_channels[channel] = set()
        self._event_channels[channel].add(ws)

    # ===== Broadcast (non-blocking) =====

    async def _send(self, ws, message: dict):
        try:
            await ws.send_json(message)
        except Exception:
            pass

    async def broadcast_all(self, message: dict):
        """Send to all connected clients."""
        tasks = [self._send(ws, message) for ws in list(self._clients.keys())]
        await asyncio.gather(*tasks, return_exceptions=True)

    async def broadcast_channel(self, channel: str, data: dict):
        """Send to clients subscribed to a specific channel."""
        if channel not in self._event_channels:
            return
        message = {"type": "event", "channel": channel, "data": data}
        tasks = [self._send(ws, message) for ws in list(self._event_channels[channel])]
        await asyncio.gather(*tasks, return_exceptions=True)

    # ===== Logs =====

    def add_log(self, level: LogLevel, account: str, message: str, source: str = "system") -> LogEntry:
        entry = LogEntry(level=level, account=account, message=message, source=source)
        self._log_history.append(entry)
        if len(self._log_history) > self._max_history:
            self._log_history = self._log_history[-self._max_history:]
        # Store for broadcast - will be sent on next cycle
        return entry

    def log_info(self, account: str, message: str, source: str = "system"):
        return self.add_log(LogLevel.INFO, account, message, source)

    def log_warning(self, account: str, message: str, source: str = "system"):
        return self.add_log(LogLevel.WARNING, account, message, source)

    def log_error(self, account: str, message: str, source: str = "system"):
        return self.add_log(LogLevel.ERROR, account, message, source)

    def log_success(self, account: str, message: str, source: str = "system"):
        return self.add_log(LogLevel.SUCCESS, account, message, source)

    def log_debug(self, account: str, message: str, source: str = "system"):
        return self.add_log(LogLevel.DEBUG, account, message, source)

    def get_log_history(self, limit: int = 100) -> list:
        return self._log_history[-limit:]

    # ===== Notifications =====

    def add_notification(
        self,
        title: str,
        message: str,
        type: NotificationType = NotificationType.INFO,
        account=None,
        sound: bool = False,
    ) -> Notification:
        notif = Notification(title=title, message=message, type=type, account=account, sound=sound)
        self._notification_history.append(notif)
        if len(self._notification_history) > self._max_history:
            self._notification_history = self._notification_history[-self._max_history:]
        return notif

    def notify_info(self, title, message, account=None, sound=False):
        return self.add_notification(title, message, NotificationType.INFO, account, sound)

    def notify_success(self, title, message, account=None, sound=True):
        return self.add_notification(title, message, NotificationType.SUCCESS, account, sound)

    def notify_warning(self, title, message, account=None, sound=False):
        return self.add_notification(title, message, NotificationType.WARNING, account, sound)

    def notify_error(self, title, message, account=None, sound=True):
        return self.add_notification(title, message, NotificationType.ERROR, account, sound)

    def get_notifications(self, unread_only: bool = False, limit: int = 50) -> list:
        notifs = self._notification_history
        if unread_only:
            notifs = [n for n in notifs if not n.read]
        return notifs[-limit:]

    def mark_as_read(self, notification_id: str) -> bool:
        for n in self._notification_history:
            if n.id == notification_id:
                n.read = True
                return True
        return False

    def mark_all_read(self) -> int:
        count = 0
        for n in self._notification_history:
            if not n.read:
                n.read = True
                count += 1
        return count

    # ===== Heartbeat loop =====

    async def heartbeat_loop(self):
        """Periodic heartbeat + flush pending logs."""
        last_log_idx = 0
        while True:
            await asyncio.sleep(15)
            # Send heartbeat to all clients
            await self.broadcast_all({"type": "heartbeat"})
            # Flush new logs
            new_logs = self._log_history[last_log_idx:]
            if new_logs and self._clients:
                for entry in new_logs:
                    await self.broadcast_all({
                        "type": "log",
                        "data": entry.to_dict(),
                    })
                last_log_idx = len(self._log_history)

    # ===== New connection handshake =====

    async def send_history(self, ws):
        """Send recent logs + unread notifications to new client."""
        # Recent logs
        for entry in self.get_log_history(50):
            await self._send(ws, {"type": "log", "data": entry.to_dict()})
        # Unread notifications
        for notif in self.get_notifications(unread_only=True):
            await self._send(ws, {"type": "notification", "data": notif.to_dict()})

    # ===== Connection handler =====

    async def handle_connection(self, ws):
        """Main WebSocket handler - called once per connection."""
        self.add_client(ws)
        try:
            # Send history
            await self.send_history(ws)

            # Subscribe to global channels
            self.subscribe_channel(ws, "__logs__")
            self.subscribe_channel(ws, "__notifications__")

            # Message loop
            async for message in ws.iter_text():
                try:
                    data = json.loads(message)
                    msg_type = data.get("type")

                    if msg_type == "subscribe":
                        channel = data.get("channel")
                        if channel:
                            self.subscribe_channel(ws, channel)
                            await self._send(ws, {"type": "subscribed", "channel": channel})

                    elif msg_type == "unsubscribe":
                        channel = data.get("channel")
                        if channel and ws in self._clients:
                            self._clients[ws].discard(channel)
                            if channel in self._event_channels:
                                self._event_channels[channel].discard(ws)

                    elif msg_type == "ping":
                        await self._send(ws, {"type": "pong"})

                    elif msg_type == "mark_read":
                        notif_id = data.get("id")
                        if notif_id:
                            self.mark_as_read(notif_id)

                    elif msg_type == "mark_all_read":
                        self.mark_all_read()
                        await self._send(ws, {"type": "all_read"})

                    elif msg_type == "listing_action":
                        try:
                            account_id = int(data.get("account_id") or 0)
                            listing_id = int(data.get("listing_id") or 0)
                            action = str(data.get("action") or "").strip()
                            if account_id and listing_id and action:
                                asyncio.create_task(self._handle_listing_action(account_id, listing_id, action))
                        except Exception as exc:
                            print(f"WS listing_action error: {exc}")

                except json.JSONDecodeError:
                    pass
                except Exception as e:
                    print(f"WS error: {e}")

        finally:
            self.remove_client(ws)

    # ===== Convenience broadcast for event channels =====

    async def _handle_listing_action(self, account_id: int, listing_id: int, action: str) -> None:
        try:
            from app.services.listing_service import listing_service
            result = await listing_service.update_listing_on_facebook(account_id, listing_id, action)
            if result.get("queued"):
                await self.broadcast_all({
                    "type": "action_queued",
                    "data": {
                        "account_id": account_id,
                        "listing_id": listing_id,
                        "action": action,
                    }
                })
                return
            await self.broadcast_all({
                "type": "listing_updated",
                "data": {
                    "account_id": account_id,
                    "listing_id": listing_id,
                    "action": action,
                    "success": result.get("success", False),
                    "message": result.get("message") or result.get("error", ""),
                    "fallback_used": result.get("fallback_used", False),
                }
            })
        except Exception as exc:
            await self.broadcast_all({
                "type": "listing_updated",
                "data": {
                    "account_id": account_id,
                    "listing_id": listing_id,
                    "action": action,
                    "success": False,
                    "message": str(exc),
                }
            })

    async def broadcast_event(self, channel: str, data: dict):
        """Broadcast to a specific event channel (e.g., upload_1, listing_refresh)."""
        await self.broadcast_channel(channel, data)


# Global instance
ws_manager = WSManager()

# Convenience functions (drop-in replacement for SSE manager)
def log_info(account: str, message: str, source: str = "system"):
    ws_manager.log_info(account, message, source)

def log_warning(account: str, message: str, source: str = "system"):
    ws_manager.log_warning(account, message, source)

def log_error(account: str, message: str, source: str = "system"):
    ws_manager.log_error(account, message, source)

def log_success(account: str, message: str, source: str = "system"):
    ws_manager.log_success(account, message, source)

def notify_info(title, message, account=None, sound=False):
    ws_manager.notify_info(title, message, account, sound)

def notify_success(title, message, account=None, sound=True):
    ws_manager.notify_success(title, message, account, sound)

def notify_warning(title, message, account=None, sound=False):
    ws_manager.notify_warning(title, message, account, sound)

def notify_error(title, message, account=None, sound=True):
    ws_manager.notify_error(title, message, account, sound)
