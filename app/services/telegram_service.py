"""
Telegram Bot Service - Webhook + Polling dual mode.
Supports: notifications, commands (/scrape, /status, /leads, /photos, /help)
"""
import asyncio
import json
import os
import hmac
import hashlib
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Any, Callable
from dataclasses import dataclass, asdict, field
from enum import Enum

import httpx

from app.database import get_connection


class NotificationType(str, Enum):
    SCRAPE_COMPLETE = "scrape_complete"
    NEW_LEAD = "new_lead"
    PRICE_ALERT = "price_alert"
    CRON_ERROR = "cron_error"
    COOKIE_EXPIRY = "cookie_expiry"
    PHOTO_UPLOAD = "photo_upload"


class TelegramService:
    """Telegram Bot with webhook + polling support."""

    def __init__(self):
        self._settings = None
        self._client: Optional[httpx.AsyncClient] = None
        self._polling_task: Optional[asyncio.Task] = None
        self._running = False
        self._offset = 0

    def _load_settings(self) -> Dict[str, Any]:
        """Load Telegram settings from database."""
        defaults = {
            "bot_token": "",
            "webhook_url": "",
            "webhook_secret": "",
            "chat_id": 0,
            "enabled": False,
            "notifications": {
                "scrape_complete": True,
                "new_lead": True,
                "price_alert": False,
                "cron_error": True,
                "cookie_expiry": True,
                "photo_upload": False,
            },
            "per_account_notifications": {}
        }
        try:
            with get_connection() as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT key, value FROM settings WHERE key LIKE 'telegram_%'")
                rows = cursor.fetchall()
                settings_dict = {row['key']: row['value'] for row in rows}

                if settings_dict:
                    # Merge with defaults
                    for key, value in defaults.items():
                        db_key = f"telegram_{key}"
                        if db_key in settings_dict:
                            if key == "notifications" or key == "per_account_notifications":
                                try:
                                    defaults[key] = json.loads(settings_dict[db_key])
                                except:
                                    pass
                            elif key == "enabled":
                                defaults[key] = settings_dict[db_key].lower() == "true"
                            elif key == "chat_id":
                                defaults[key] = int(settings_dict[db_key])
                            else:
                                defaults[key] = settings_dict[db_key]
        except sqlite3.OperationalError as e:
            if "no such table" in str(e):
                # Table doesn't exist yet - return defaults
                pass
            else:
                raise
        except Exception as e:
            print(f"Load telegram settings error: {e}")
        return defaults

    @property
    def settings(self) -> Dict[str, Any]:
        """Lazy-load settings on first access."""
        if self._settings is None:
            self._settings = self._load_settings()
        return self._settings

    def save_settings(self, new_settings: Dict[str, Any]) -> bool:
        """Save Telegram settings to database."""
        try:
            with get_connection() as conn:
                cursor = conn.cursor()
                # Create table if not exists
                cursor.execute("""
                    CREATE TABLE IF NOT EXISTS settings (
                        key TEXT PRIMARY KEY,
                        value TEXT,
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                """)

                for key, value in new_settings.items():
                    if isinstance(value, (dict, list)):
                        value = json.dumps(value, ensure_ascii=False)
                    elif isinstance(value, bool):
                        value = str(value).lower()
                    cursor.execute(
                        "INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
                        (f"telegram_{key}", str(value), datetime.now().isoformat())
                    )
                conn.commit()

            self._settings = None  # Force reload
            return True
        except Exception as e:
            print(f"Save telegram settings error: {e}")
            return False

    def _get_client(self) -> httpx.AsyncClient:
        """Get or create HTTP client."""
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=30.0)
        return self._client

    async def close(self):
        """Close HTTP client and stop polling."""
        self._running = False
        if self._polling_task and not self._polling_task.done():
            self._polling_task.cancel()
            try:
                await self._polling_task
            except asyncio.CancelledError:
                pass
        if self._client and not self._client.is_closed:
            await self._client.aclose()
            self._client = None

    # ============================================================
    # CORE: TELEGRAM API CALLS
    # ============================================================
    def _get_api_url(self, method: str) -> str:
        """Build Telegram API URL."""
        if not self.settings.get("bot_token"):
            return ""
        return f"https://api.telegram.org/bot{self.settings['bot_token']}/{method}"

    async def _call_api(self, method: str, data: Dict = None, files: Dict = None) -> Dict:
        """Call Telegram Bot API."""
        url = self._get_api_url(method)
        if not url:
            return {"ok": False, "error": "Bot token not configured"}

        try:
            client = self._get_client()
            if files:
                resp = await client.post(url, data=data, files=files)
            else:
                resp = await client.post(url, json=data)
            resp.raise_for_status()
            return resp.json()
        except httpx.HTTPStatusError as e:
            return {"ok": False, "error": f"HTTP {e.response.status_code}: {e.response.text}"}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    async def send_message(
        self,
        chat_id: int = None,
        text: str = "",
        parse_mode: str = "HTML",
        reply_markup: Dict = None,
        disable_notification: bool = False
    ) -> Dict:
        """Send message to chat."""
        target_chat = chat_id or self.settings.get("chat_id", 0)
        if not target_chat:
            return {"ok": False, "error": "No chat_id configured"}

        data = {
            "chat_id": target_chat,
            "text": text,
            "parse_mode": parse_mode,
            "disable_notification": disable_notification,
        }
        if reply_markup:
            data["reply_markup"] = json.dumps(reply_markup)

        return await self._call_api("sendMessage", data)

    async def send_photo(
        self,
        chat_id: int = None,
        photo_path: str = "",
        caption: str = "",
        parse_mode: str = "HTML"
    ) -> Dict:
        """Send photo."""
        target_chat = chat_id or self.settings.get("chat_id", 0)
        if not target_chat or not photo_path:
            return {"ok": False, "error": "Missing chat_id or photo_path"}

        data = {"chat_id": target_chat, "caption": caption, "parse_mode": parse_mode}
        files = {"photo": (Path(photo_path).name, open(photo_path, "rb"), "image/jpeg")}

        try:
            result = await self._call_api("sendPhoto", data, files)
            files["photo"][1].close()
            return result
        except Exception as e:
            if files:
                files["photo"][1].close()
            return {"ok": False, "error": str(e)}

    async def set_webhook(self, url: str = None, secret_token: str = None) -> Dict:
        """Set webhook URL."""
        webhook_url = url or self.settings.get("webhook_url", "")
        if not webhook_url:
            return {"ok": False, "error": "No webhook URL configured"}

        data = {"url": webhook_url}
        if secret_token:
            data["secret_token"] = secret_token

        result = await self._call_api("setWebhook", data)

        if result.get("ok"):
            self.settings["webhook_url"] = webhook_url
            if secret_token:
                self.settings["webhook_secret"] = secret_token
            self.save_settings(self.settings)

        return result

    async def delete_webhook(self) -> Dict:
        """Delete webhook."""
        result = await self._call_api("deleteWebhook")
        if result.get("ok"):
            self.settings["webhook_url"] = ""
            self.settings["webhook_secret"] = ""
            self.save_settings(self.settings)
        return result

    async def get_me(self) -> Dict:
        """Get bot info."""
        return await self._call_api("getMe")

    async def get_webhook_info(self) -> Dict:
        """Get webhook info."""
        return await self._call_api("getWebhookInfo")

    # ============================================================
    # POLLING MODE
    # ============================================================
    async def start_polling(self):
        """Start long polling for updates."""
        if self._running:
            return

        self._running = True
        self._offset = 0
        self._polling_task = asyncio.create_task(self._polling_loop())

    async def stop_polling(self):
        """Stop long polling."""
        self._running = False
        if self._polling_task and not self._polling_task.done():
            self._polling_task.cancel()
            try:
                await self._polling_task
            except asyncio.CancelledError:
                pass

    async def _polling_loop(self):
        """Long polling loop."""
        while self._running:
            try:
                result = await self._call_api("getUpdates", {
                    "offset": self._offset,
                    "timeout": 30,
                    "allowed_updates": ["message", "callback_query"]
                })

                if result.get("ok") and result.get("result"):
                    for update in result["result"]:
                        self._offset = update["update_id"] + 1
                        await self._handle_update(update)

            except asyncio.CancelledError:
                break
            except Exception as e:
                print(f"Polling error: {e}")
                await asyncio.sleep(5)

    async def _handle_update(self, update: Dict):
        """Handle incoming update."""
        if "message" in update:
            await self._handle_message(update["message"])
        elif "callback_query" in update:
            await self._handle_callback_query(update["callback_query"])

    async def _handle_message(self, message: Dict):
        """Handle incoming message."""
        chat_id = message["chat"]["id"]
        text = message.get("text", "")

        # Verify chat_id (optional security)
        if self.settings.get("chat_id") and chat_id != self.settings["chat_id"]:
            print(f"Unauthorized chat_id: {chat_id}")
            return

        if text.startswith("/"):
            await self._handle_command(chat_id, text)

    async def _handle_command(self, chat_id: int, text: str):
        """Handle bot commands."""
        parts = text.split()
        cmd = parts[0].lower()
        args = parts[1:]

        if cmd == "/start":
            await self._cmd_start(chat_id)
        elif cmd == "/help":
            await self._cmd_help(chat_id)
        elif cmd == "/status":
            await self._cmd_status(chat_id)
        elif cmd == "/scrape":
            await self._cmd_scrape(chat_id, args)
        elif cmd == "/leads":
            await self._cmd_leads(chat_id, args)
        elif cmd == "/photos":
            await self._cmd_photos(chat_id, args)
        else:
            await self.send_message(chat_id, f"Unknown command: {cmd}\nUse /help for available commands.")

    async def _handle_callback_query(self, callback_query: Dict):
        """Handle inline keyboard callbacks."""
        query_id = callback_query["id"]
        data = callback_query["data"]
        chat_id = callback_query["message"]["chat"]["id"]
        message_id = callback_query["message"]["message_id"]

        # Answer callback query
        await self._call_api("answerCallbackQuery", {"callback_query_id": query_id})

        # Handle callback data
        if data.startswith("notify_"):
            parts = data.split("_")
            if len(parts) >= 3:
                notif_type = parts[1]
                enabled = parts[2] == "on"
                await self._toggle_notification(notif_type, enabled)
                await self._send_settings_panel(chat_id, message_id)

    async def _cmd_start(self, chat_id: int):
        """Handle /start command."""
        text = (
            "🤖 <b>FB Marketplace Bot</b>\n\n"
            "Selamat datang! Saya bisa membantu memantau toko FB Marketplace Anda.\n\n"
            "Gunakan /help untuk daftar perintah."
        )
        await self.send_message(chat_id, text)

    async def _cmd_help(self, chat_id: int):
        """Handle /help command."""
        text = (
            "📋 <b>Daftar Perintah:</b>\n\n"
            "/status — Status bot & sistem\n"
            "/scrape [akun_id] — Mulai scrape manual\n"
            "/leads [limit] — Lihat leads terbaru\n"
            "/photos [limit] — Lihat foto terbaru\n"
            "/help — Bantuan ini\n\n"
            "🔔 <b>Notifikasi Otomatis:</b>\n"
            "• Scrape selesai\n"
            "• Lead baru (Marketplace)\n"
            "• Error cron/sistem\n"
            "• Cookie expired"
        )
        await self.send_message(chat_id, text)

    async def _cmd_status(self, chat_id: int):
        """Handle /status command."""
        # Get system status
        from app.services.listing_service import listing_service
        from app.services.scheduler_service import scheduler_service

        listings_count = len(listing_service.get_all())
        jobs = scheduler_service.get_all_jobs()
        enabled_jobs = sum(1 for j in jobs if j.get("enabled", False))

        text = (
            f"📊 <b>System Status</b>\n\n"
            f"📦 Listings: {listings_count}\n"
            f"⏰ Scheduler: {enabled_jobs}/{len(jobs)} jobs aktif\n"
            f"🤖 Bot: {'🟢 Aktif' if self.settings.get('enabled') else '🔴 Nonaktif'}\n"
            f"📍 Chat ID: {self.settings.get('chat_id', 'Belum di-set')}\n"
            f"🔗 Webhook: {'✅ Set' if self.settings.get('webhook_url') else '❌ Belum di-set'}\n"
        )
        await self.send_message(chat_id, text)

    async def _cmd_scrape(self, chat_id: int, args: List[str]):
        """Handle /scrape command."""
        account_id = int(args[0]) if args else None

        # Trigger scrape via API
        try:
            async with httpx.AsyncClient() as client:
                resp = await client.post(
                    "http://127.0.0.1:8501/api/listings/scrape",
                    params={"account_id": account_id} if account_id else None,
                    timeout=10.0
                )
                if resp.status_code == 200:
                    await self.send_message(chat_id, "🔄 Scrape dimulai (SSE progress di dashboard)")
                else:
                    await self.send_message(chat_id, f"❌ Gagal memulai scrape: {resp.text}")
        except Exception as e:
            await self.send_message(chat_id, f"❌ Error: {e}")

    async def _cmd_leads(self, chat_id: int, args: List[str]):
        """Handle /leads command."""
        limit = int(args[0]) if args else 10

        try:
            async with httpx.AsyncClient() as client:
                resp = await client.get(
                    "http://127.0.0.1:8501/api/inbox/leads",
                    params={"limit": limit},
                    timeout=10.0
                )
                if resp.status_code == 200:
                    leads = resp.json()
                    if not leads:
                        text = "📭 Tidak ada leads"
                    else:
                        text = f"📋 <b>{len(leads)} Leads Terbaru:</b>\n\n"
                        for lead in leads[:limit]:
                            text += f"• <b>{lead.get('buyer_name', 'Unknown')}</b>\n"
                            text += f"  Listing: {lead.get('listing_title', 'N/A')}\n"
                            text += f"  Pesan: {lead.get('last_message', '')[:50]}...\n\n"
                    await self.send_message(chat_id, text)
                else:
                    await self.send_message(chat_id, f"❌ Gagal ambil leads: {resp.text}")
        except Exception as e:
            await self.send_message(chat_id, f"❌ Error: {e}")

    async def _cmd_photos(self, chat_id: int, args: List[str]):
        """Handle /photos command."""
        limit = int(args[0]) if args else 10

        try:
            async with httpx.AsyncClient() as client:
                resp = await client.get(
                    "http://127.0.0.1:8501/api/photos",
                    params={"limit": limit},
                    timeout=10.0
                )
                if resp.status_code == 200:
                    photos = resp.json()
                    if not photos:
                        text = "📸 Tidak ada foto"
                    else:
                        text = f"📸 <b>{len(photos)} Foto Terbaru:</b>\n\n"
                        for p in photos[:limit]:
                            text += f"• {p.get('original_filename', 'N/A')} ({p.get('variant', '')})\n"
                    await self.send_message(chat_id, text)
                else:
                    await self.send_message(chat_id, f"❌ Gagal ambil foto: {resp.text}")
        except Exception as e:
            await self.send_message(chat_id, f"❌ Error: {e}")

    # ============================================================
    # NOTIFICATION SYSTEM
    # ============================================================
    def _notification_enabled(self, notif_type: str, account_id: int = None) -> bool:
        """Check if notification type is enabled."""
        global_enabled = self.settings.get("notifications", {}).get(notif_type, False)

        if account_id:
            per_account = self.settings.get("per_account_notifications", {}).get(str(account_id), {})
            return per_account.get(notif_type, global_enabled)

        return global_enabled

    async def notify_scrape_complete(
        self,
        account_id: int,
        listings_found: int,
        new_listings: int,
        updated_listings: int,
        duration_seconds: float
    ):
        """Send scrape complete notification."""
        if not self._notification_enabled("scrape_complete", account_id):
            return

        text = (
            f"✅ <b>Scrape Selesai</b>\n\n"
            f"🏪 Akun: {account_id}\n"
            f"📦 Ditemukan: {listings_found} listings\n"
            f"➕ Baru: {new_listings}\n"
            f"🔄 Diupdate: {updated_listings}\n"
            f"⏱ Durasi: {duration_seconds:.1f}s"
        )
        await self.send_message(text=text)

    async def notify_new_lead(
        self,
        account_id: int,
        buyer_name: str,
        listing_title: str,
        message_preview: str,
        thread_id: str
    ):
        """Send new lead notification."""
        if not self._notification_enabled("new_lead", account_id):
            return

        text = (
            f"💬 <b>Lead Baru!</b>\n\n"
            f"👤 Pembeli: {buyer_name}\n"
            f"📦 Listing: {listing_title}\n"
            f"💬 Pesan: {message_preview[:100]}...\n\n"
            f"<a href='https://www.facebook.com/marketplace/thread/{thread_id}'>Buka di FB</a>"
        )

        # Inline keyboard
        keyboard = {
            "inline_keyboard": [[
                {"text": "💬 Balas", "callback_data": f"reply_{thread_id}"},
                {"text": "📦 Lihat Listing", "callback_data": f"view_listing_{thread_id}"}
            ]]
        }

        await self.send_message(text=text, reply_markup=keyboard)

    async def notify_price_alert(
        self,
        account_id: int,
        listing_title: str,
        current_price: int,
        suggested_min: int,
        suggested_max: int
    ):
        """Send price alert notification."""
        if not self._notification_enabled("price_alert", account_id):
            return

        text = (
            f"💰 <b>Price Alert</b>\n\n"
            f"📦 {listing_title}\n"
            f"Harga saat ini: Rp{current_price:,}\n"
            f"Rekomendasi: Rp{suggested_min:,} - Rp{suggested_max:,}"
        )
        await self.send_message(text=text)

    async def notify_cron_error(
        self,
        job_name: str,
        error: str,
        account_id: int = None
    ):
        """Send cron error notification."""
        if not self._notification_enabled("cron_error", account_id):
            return

        text = (
            f"❌ <b>Cron Error</b>\n\n"
            f"⏰ Job: {job_name}\n"
            f"💥 Error: {error[:200]}"
        )
        await self.send_message(text=text)

    async def notify_cookie_expiry(self, account_id: int, account_name: str):
        """Send cookie expiry notification."""
        if not self._notification_enabled("cookie_expiry", account_id):
            return

        text = (
            f"🍪 <b>Cookie Expired</b>\n\n"
            f"🏪 Akun: {account_name} (ID: {account_id})\n"
            f"Status: Butuh re-login manual\n\n"
            f"Silakan buka dashboard → Accounts → Login Manual"
        )

        keyboard = {
            "inline_keyboard": [[
                {"text": "🔑 Login Manual", "url": "http://127.0.0.1:8501/accounts"}
            ]]
        }

        await self.send_message(text=text, reply_markup=keyboard)

    async def notify_photo_upload(
        self,
        account_id: int,
        filename: str,
        listing_title: str = None
    ):
        """Send photo upload notification."""
        if not self._notification_enabled("photo_upload", account_id):
            return

        text = (
            f"📸 <b>Foto Baru</b>\n\n"
            f"📁 File: {filename}"
        )
        if listing_title:
            text += f"\n📦 Listing: {listing_title}"

        await self.send_message(text=text)

    # ============================================================
    # SETTINGS PANEL (for inline keyboards)
    # ============================================================
    async def _send_settings_panel(self, chat_id: int, message_id: int):
        """Send notification settings panel."""
        notifs = self.settings.get("notifications", {})

        text = "🔔 <b>Pengaturan Notifikasi</b>\n\nPilih untuk toggle:"

        keyboard = {"inline_keyboard": []}
        for notif_type, enabled in notifs.items():
            label = {
                "scrape_complete": "📦 Scrape Selesai",
                "new_lead": "💬 Lead Baru",
                "price_alert": "💰 Price Alert",
                "cron_error": "❌ Cron Error",
                "cookie_expiry": "🍪 Cookie Expired",
                "photo_upload": "📸 Foto Upload"
            }.get(notif_type, notif_type)

            status = "✅" if enabled else "❌"
            keyboard["inline_keyboard"].append([{
                "text": f"{label} {status}",
                "callback_data": f"notify_{notif_type}_{'off' if enabled else 'on'}"
            }])

        keyboard["inline_keyboard"].append([{
            "text": "🔙 Kembali", "callback_data": "notify_back"
        }])

        await self._call_api("editMessageText", {
            "chat_id": chat_id,
            "message_id": message_id,
            "text": text,
            "parse_mode": "HTML",
            "reply_markup": json.dumps(keyboard)
        })

    async def _toggle_notification(self, notif_type: str, enabled: bool):
        """Toggle notification setting."""
        if "notifications" not in self.settings:
            self.settings["notifications"] = {}
        self.settings["notifications"][notif_type] = enabled
        self.save_settings(self.settings)

    # ============================================================
    # WEBHOOK HANDLER
    # ============================================================
    async def handle_webhook(self, update: Dict, secret_token: str = None) -> Dict:
        """Handle incoming webhook update."""
        # Verify secret token if configured
        if self.settings.get("webhook_secret") and secret_token:
            expected = hmac.new(
                self.settings["webhook_secret"].encode(),
                json.dumps(update, sort_keys=True).encode(),
                hashlib.sha256
            ).hexdigest()
            if not hmac.compare_digest(expected, secret_token):
                return {"ok": False, "error": "Invalid secret token"}

        await self._handle_update(update)
        return {"ok": True}


def _get_telegram_service() -> TelegramService:
    """Lazy singleton for telegram service."""
    global _telegram_service_instance
    if _telegram_service_instance is None:
        _telegram_service_instance = TelegramService()
    return _telegram_service_instance


telegram_service = None  # Will be set by get_telegram_service()

def get_telegram_service() -> TelegramService:
    """Get or create the global telegram service instance."""
    global _telegram_service_instance
    if _telegram_service_instance is None:
        _telegram_service_instance = TelegramService()
    return _telegram_service_instance

# Backward compatibility - this will be None until first call to get_telegram_service()
_telegram_service_instance = None