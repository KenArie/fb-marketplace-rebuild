import csv
import os
from datetime import date, datetime
from pathlib import Path
from typing import List, Dict, Any, Optional

from app.models.listing import Listing

VALIDATED_DATA_DIR = Path(__file__).parent.parent.parent / "data" / "validated"
METRICS_DIR = VALIDATED_DATA_DIR / "metrics"
METRICS_DIR.mkdir(parents=True, exist_ok=True)


class MetricsService:
    """Handle CSV metrics storage (Tier 2 - cron data)."""

    @staticmethod
    def get_month_file() -> Path:
        """Get current month CSV file path."""
        return METRICS_DIR / f"{date.today().strftime('%Y-%m')}.csv"

    @staticmethod
    def get_header() -> List[str]:
        """CSV header: lid,title,price,status,01c,01l,01s,...,31c,31l,31s"""
        header = ["lid", "title", "price", "status"]
        for day in range(1, 32):
            header.extend([f"{day:02d}c", f"{day:02d}l", f"{day:02d}s"])
        return header

    @classmethod
    def ensure_month_file(cls) -> Path:
        """Create month file with header if not exists."""
        f = cls.get_month_file()
        if not f.exists():
            with open(f, "w", newline="") as csvfile:
                writer = csv.writer(csvfile)
                writer.writerow(cls.get_header())
        return f

    @classmethod
    def append_daily_metrics(cls, listings: List[Listing]) -> int:
        """
        Append today's metrics for all listings.
        Returns number of rows written.
        """
        f = cls.ensure_month_file()
        today = date.today().day
        day_str = f"{today:02d}"

        # Read existing data
        existing = {}
        with open(f, "r") as csvfile:
            reader = csv.DictReader(csvfile)
            for row in reader:
                existing[row["lid"]] = row

        # Update with today's data
        for listing in listings:
            lid = listing.fb_listing_id or f"local_{listing.id}"
            if lid not in existing:
                existing[lid] = {
                    "lid": lid,
                    "title": listing.title,
                    "price": str(listing.price),
                    "status": listing.status.value,
                }
                # Initialize all day columns to 0
                for d in range(1, 32):
                    existing[lid][f"{d:02d}c"] = "0"
                    existing[lid][f"{d:02d}l"] = "0"
                    existing[lid][f"{d:02d}s"] = "0"

            # Update today's columns
            existing[lid][f"{day_str}c"] = str(listing.insights_clicks)
            existing[lid][f"{day_str}l"] = str(listing.leads_count)
            existing[lid][f"{day_str}s"] = str(listing.insights_saves)
            existing[lid]["status"] = listing.status.value
            existing[lid]["title"] = listing.title
            existing[lid]["price"] = str(listing.price)

        # Write back all rows
        header = cls.get_header()
        with open(f, "w", newline="") as csvfile:
            writer = csv.DictWriter(csvfile, fieldnames=header)
            writer.writeheader()
            for row in existing.values():
                writer.writerow(row)

        return len(existing)

    @classmethod
    def load_month(cls, year_month: str) -> List[Dict[str, Any]]:
        """Load metrics for a specific month (YYYY-MM)."""
        f = METRICS_DIR / f"{year_month}.csv"
        if not f.exists():
            return []
        with open(f, "r") as csvfile:
            return list(csv.DictReader(csvfile))

    @classmethod
    def calculate_trends(cls, year_month: str, period_days: int) -> Dict[str, Dict]:
        """
        Calculate trend for each listing.
        Compares sum of last N days vs previous N days.
        Returns {lid: {"clicks": int, "trend": float, "symbol": str}}
        """
        data = cls.load_month(year_month)
        if not data:
            return {}

        today = date.today().day
        current_start = max(1, today - period_days + 1)
        current_end = today
        prev_start = max(1, current_start - period_days)
        prev_end = current_start - 1

        results = {}
        for row in data:
            lid = row["lid"]
            current_clicks = sum(int(row.get(f"{d:02d}c", 0)) for d in range(current_start, current_end + 1))
            prev_clicks = sum(int(row.get(f"{d:02d}c", 0)) for d in range(prev_start, prev_end + 1))

            if prev_clicks > 0:
                trend = ((current_clicks - prev_clicks) / (prev_clicks + 1)) * 100
            else:
                trend = 0.0 if current_clicks == 0 else 100.0

            symbol = "▲" if trend > 1 else ("▼" if trend < -1 else "—")
            results[lid] = {
                "clicks": current_clicks,
                "trend": round(trend, 1),
                "symbol": symbol,
            }
        return results


class PhotoService:
    """Handle thumbnail download and resize."""

    THUMB_DIR = VALIDATED_DATA_DIR / "thumbnails"
    THUMB_DIR.mkdir(exist_ok=True)

    @classmethod
    async def download_thumbnail(cls, listing: Listing, page) -> Optional[str]:
        """Download listing thumbnail from Facebook page, resize to 160x160 WebP."""
        if not listing.fb_listing_id:
            return None

        thumb_path = cls.THUMB_DIR / f"{listing.fb_listing_id}.webp"
        if thumb_path.exists():
            return f"thumbnails/{listing.fb_listing_id}.webp"

        try:
            # Find image on page
            img = page.locator(f"[role='button'][text*='{listing.title}'] img").first
            if await img.count() == 0:
                return None

            src = await img.get_attribute("src")
            if not src:
                return None

            import httpx
            from PIL import Image
            import io

            async with httpx.AsyncClient() as client:
                resp = await client.get(src, timeout=10.0)
                if resp.status_code != 200:
                    return None

                img_obj = Image.open(io.BytesIO(resp.content))
                img_obj = img_obj.resize((160, 160), Image.Resampling.LANCZOS)
                img_obj.save(thumb_path, "WEBP", quality=80)

            return f"thumbnails/{listing.fb_listing_id}.webp"
        except Exception as e:
            print(f"Error downloading thumbnail for {listing.title}: {e}")
            return None


class CacheService:
    """Persistent cache for Tier 1 (on-demand) data."""

    CACHE_DIR = VALIDATED_DATA_DIR / "cache"
    CACHE_DIR.mkdir(exist_ok=True)
    CACHE_FILE = CACHE_DIR / "listings_latest.json"

    @classmethod
    def save(cls, account_id: int, listings: List[Listing], cron_active: bool = False):
        """Save listings to cache (REPLACE, not append)."""
        import json
        data = {
            "last_scraped": datetime.now().isoformat(),
            "account_id": account_id,
            "cron_active": cron_active,
            "listings": [l.to_dict(include_trends=True) for l in listings],
        }
        with open(cls.CACHE_FILE, "w") as f:
            json.dump(data, f, indent=2)

    @classmethod
    def load(cls) -> Optional[Dict]:
        """Load cache if exists."""
        import json
        if cls.CACHE_FILE.exists():
            with open(cls.CACHE_FILE, "r") as f:
                return json.load(f)
        return None

    @classmethod
    def clear(cls):
        """Clear cache (called on manual refresh)."""
        if cls.CACHE_FILE.exists():
            cls.CACHE_FILE.unlink()

    @classmethod
    def has_cache(cls) -> bool:
        return cls.CACHE_FILE.exists()