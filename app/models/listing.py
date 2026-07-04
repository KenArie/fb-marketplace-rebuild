from dataclasses import dataclass
from datetime import datetime
from typing import Optional
from enum import Enum


class ListingStatus(str, Enum):
    ACTIVE = "active"
    SOLD = "sold"
    PENDING = "pending"
    DRAFT = "draft"
    NEEDS_UPDATE = "needs_update"
    NEEDS_RELIST = "needs_relist"
    ARCHIVED = "archived"


class ListingPeriod(str, Enum):
    DAYS_7 = "7d"
    DAYS_14 = "14d"
    DAYS_30 = "30d"


@dataclass
class Listing:
    id: Optional[int] = None
    account_id: int = 0
    fb_listing_id: Optional[str] = None
    title: str = ""
    price: int = 0
    category: Optional[str] = None
    status: ListingStatus = ListingStatus.ACTIVE
    date_posted: Optional[str] = None
    location: Optional[str] = None
    insights_clicks: int = 0
    insights_saves: int = 0
    insights_shares: int = 0
    groups_count: int = 0
    views: int = 0
    messages_count: int = 0
    leads_count: int = 0  # Computed from inbox matching
    scraped_at: Optional[datetime] = None
    custom_id: Optional[str] = None  # Store injected option ID for browser interactions
    created_at: Optional[datetime] = None
    published_at: Optional[datetime] = None
    customId: Optional[str] = None

    # Trend fields (Tier 2 - cron data)
    clicks_7d: int = 0
    clicks_14d: int = 0
    clicks_30d: int = 0
    trend_7d: float = 0.0
    trend_14d: float = 0.0
    trend_30d: float = 0.0

    thumbnail_path: Optional[str] = None
    fb_tip: Optional[str] = None  # FB tips like "Perbarui untuk meningkatkan jangkauan"

    def to_dict(self, include_trends: bool = False) -> dict:
        """Convert to dictionary for JSON serialization."""
        data = {
            "id": self.id,
            "account_id": self.account_id,
            "fb_listing_id": self.fb_listing_id,
            "title": self.title,
            "price": self.price,
            "category": self.category,
            "status": self.status.value,
            "date_posted": self.date_posted,
            "location": self.location,
            "insights_clicks": self.insights_clicks,
            "insights_saves": self.insights_saves,
            "insights_shares": self.insights_shares,
            "groups_count": self.groups_count,
            "views": self.views,
            "messages_count": self.messages_count,
            "leads_count": self.leads_count,
            "scraped_at": self.scraped_at.isoformat() if self.scraped_at else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "published_at": self.published_at.isoformat() if self.published_at else None,
            "thumbnail_path": self.thumbnail_path,
            "fb_tip": self.fb_tip,
        }
        if include_trends:
            data.update({
                "clicks_7d": self.clicks_7d,
                "clicks_14d": self.clicks_14d,
                "clicks_30d": self.clicks_30d,
                "trend_7d": self.trend_7d,
                "trend_14d": self.trend_14d,
                "trend_30d": self.trend_30d,
            })
        return data

    @classmethod
    def from_row(cls, row: dict) -> "Listing":
        """Create Listing from database row."""
        status = row.get("status", "active")
        if isinstance(status, str):
            try:
                status = ListingStatus(status)
            except ValueError:
                status = ListingStatus.ACTIVE

        scraped_at = row.get("scraped_at")
        if scraped_at and isinstance(scraped_at, str):
            scraped_at = datetime.fromisoformat(scraped_at)

        created_at = row.get("created_at")
        if created_at and isinstance(created_at, str):
            created_at = datetime.fromisoformat(created_at)

        published_at = row.get("published_at")
        if published_at and isinstance(published_at, str):
            published_at = datetime.fromisoformat(published_at)

        return cls(
            id=row.get("id"),
            account_id=row.get("account_id", 0),
            fb_listing_id=row.get("fb_listing_id"),
            title=row.get("title", ""),
            price=row.get("price", 0),
            category=row.get("category"),
            status=status,
            date_posted=row.get("date_posted"),
            location=row.get("location"),
            insights_clicks=row.get("insights_clicks", 0),
            insights_saves=row.get("insights_saves", 0),
            insights_shares=row.get("insights_shares", 0),
            groups_count=row.get("groups_count", 0),
            views=row.get("views", 0),
            messages_count=row.get("messages_count", 0),
            leads_count=row.get("leads_count", 0),
            scraped_at=scraped_at,
            created_at=created_at,
            published_at=published_at,
            clicks_7d=row.get("clicks_7d", 0),
            clicks_14d=row.get("clicks_14d", 0),
            clicks_30d=row.get("clicks_30d", 0),
            trend_7d=row.get("trend_7d", 0.0),
            trend_14d=row.get("trend_14d", 0.0),
            trend_30d=row.get("trend_30d", 0.0),
            thumbnail_path=row.get("thumbnail_path"),
            fb_tip=row.get("fb_tip"),
        )

    def calculate_trends(self, previous_clicks_7d: int = 0, previous_clicks_14d: int = 0, previous_clicks_30d: int = 0) -> None:
        """Calculate trend percentages vs previous period."""
        self.clicks_7d = self.insights_clicks  # Simplified - in reality from CSV
        self.clicks_14d = self.insights_clicks  # Simplified
        self.clicks_30d = self.insights_clicks  # Simplified

        # Trend formula: ((current - previous) / (previous + 1)) * 100
        self.trend_7d = ((self.clicks_7d - previous_clicks_7d) / (previous_clicks_7d + 1)) * 100
        self.trend_14d = ((self.clicks_14d - previous_clicks_14d) / (previous_clicks_14d + 1)) * 100
        self.trend_30d = ((self.clicks_30d - previous_clicks_30d) / (previous_clicks_30d + 1)) * 100

    def get_status_badge_class(self) -> str:
        """Return CSS class for status badge."""
        status_classes = {
            ListingStatus.ACTIVE: "bg-green-100 text-green-800",
            ListingStatus.SOLD: "bg-gray-100 text-gray-800",
            ListingStatus.PENDING: "bg-yellow-100 text-yellow-800",
            ListingStatus.DRAFT: "bg-blue-100 text-blue-800",
            ListingStatus.NEEDS_UPDATE: "bg-orange-100 text-orange-800",
            ListingStatus.NEEDS_RELIST: "bg-red-100 text-red-800",
            ListingStatus.ARCHIVED: "bg-gray-100 text-gray-600",
        }
        return status_classes.get(self.status, "bg-gray-100 text-gray-800")

    def get_trend_class(self, period: ListingPeriod) -> str:
        """Return CSS class for trend indicator."""
        trend = getattr(self, f"trend_{period.value}")
        if trend > 5:
            return "text-green-600"
        elif trend < -5:
            return "text-red-600"
        return "text-gray-600"

    def get_trend_symbol(self, period: ListingPeriod) -> str:
        """Return trend symbol (▲/▼/—)."""
        trend = getattr(self, f"trend_{period.value}")
        if trend > 1:
            return "▲"
        elif trend < -1:
            return "▼"
        return "—"