"""
Listing Service (Refactored for Full Mirroring Architecture).
Only handles local database CRUD operations for historical trends and metrics.
All live scraping and DOM operations have been moved to app/services/mirror/
"""
from typing import List, Optional
from datetime import datetime
from app.database import get_connection
from app.models.listing import Listing, ListingStatus


class ListingService:
    def _save_listings(self, account_id: int, listings: List[Listing]):
        """Save listings to database (upsert by fb_listing_id)."""
        with get_connection() as conn:
            cursor = conn.cursor()
            for listing in listings:
                if listing.fb_listing_id:
                    cursor.execute("""
                        INSERT OR REPLACE INTO listings (
                            account_id, fb_listing_id, title, price, category, status,
                            date_posted, location, insights_clicks, insights_saves,
                            insights_shares, groups_count, views, messages_count,
                            leads_count, clicks_7d, clicks_14d, clicks_30d,
                            trend_7d, trend_14d, trend_30d, customId, fb_tip, thumbnail_path,
                            scraped_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        listing.account_id, listing.fb_listing_id, listing.title, listing.price,
                        listing.category, listing.status.value, listing.date_posted,
                        listing.location, listing.insights_clicks, listing.insights_saves,
                        listing.insights_shares, listing.groups_count, listing.views,
                        listing.messages_count, listing.leads_count, listing.clicks_7d,
                        listing.clicks_14d, listing.clicks_30d, listing.trend_7d,
                        listing.trend_14d, listing.trend_30d, listing.customId, listing.fb_tip, listing.thumbnail_path,
                        listing.scraped_at
                    ))
                else:
                    cursor.execute("""
                        INSERT INTO listings (
                            account_id, title, price, category, status,
                            date_posted, location, insights_clicks, insights_saves,
                            insights_shares, groups_count, views, messages_count,
                            leads_count, clicks_7d, clicks_14d, clicks_30d,
                            trend_7d, trend_14d, trend_30d, customId, fb_tip, thumbnail_path,
                            scraped_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        listing.account_id, listing.title, listing.price,
                        listing.category, listing.status.value, listing.date_posted,
                        listing.location, listing.insights_clicks, listing.insights_saves,
                        listing.insights_shares, listing.groups_count, listing.views,
                        listing.messages_count, listing.leads_count, listing.clicks_7d,
                        listing.clicks_14d, listing.clicks_30d, listing.trend_7d,
                        listing.trend_14d, listing.trend_30d, listing.customId, listing.fb_tip, listing.thumbnail_path,
                        listing.scraped_at
                    ))
            conn.commit()

    def get_listings(self, account_id: Optional[int] = None, status: Optional[ListingStatus] = None, sort_by: str = None, sort_order: str = "desc", search: str = None) -> List[Listing]:
        """Get all listings, optionally filtered by account, status, search, with sorting."""
        with get_connection() as conn:
            cursor = conn.cursor()
            query = "SELECT * FROM listings WHERE 1=1"
            params = []
            if account_id:
                query += " AND account_id = ?"
                params.append(account_id)
            if status:
                query += " AND status = ?"
                params.append(status.value)
            if search:
                query += " AND (title LIKE ? OR category LIKE ?)"
                like = "%%%s%%" % search
                params.extend([like, like])

            valid_sort = {"scraped_at", "date_posted", "title", "price", "insights_clicks", "leads_count", "created_at"}
            sort_col = sort_by if sort_by in valid_sort else "scraped_at"
            order = "ASC" if sort_order and sort_order.upper() == "ASC" else "DESC"
            query += f" ORDER BY {sort_col} {order}"

            cursor.execute(query, params)
            return [Listing.from_row(dict(row)) for row in cursor.fetchall()]

    def get_listing(self, listing_id: int) -> Optional[Listing]:
        """Get single listing by ID."""
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM listings WHERE id = ?", (listing_id,))
            row = cursor.fetchone()
            return Listing.from_row(dict(row)) if row else None

    def get_listing_by_fb_id(self, fb_listing_id: str) -> Optional[Listing]:
        """Get listing by Facebook listing ID."""
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM listings WHERE fb_listing_id = ?", (fb_listing_id,))
            row = cursor.fetchone()
            return Listing.from_row(dict(row)) if row else None

    def update_listing(self, listing_id: int, **kwargs) -> bool:
        """Update listing fields."""
        allowed_fields = {"title", "price", "category", "status", "date_posted", "location",
                          "insights_clicks", "insights_saves", "insights_shares", "groups_count",
                          "views", "messages_count", "leads_count", "clicks_7d", "clicks_14d",
                          "clicks_30d", "trend_7d", "trend_14d", "trend_30d", "thumbnail_path"}
        fields = {k: v for k, v in kwargs.items() if k in allowed_fields}
        if not fields:
            return False
        fields["updated_at"] = datetime.now()
        set_clause = ", ".join(f"{k} = ?" for k in fields)
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(f"UPDATE listings SET {set_clause} WHERE id = ?",
                           list(fields.values()) + [listing_id])
            conn.commit()
            return cursor.rowcount > 0

    def delete_listing(self, listing_id: int) -> bool:
        """Delete listing."""
        with get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM listings WHERE id = ?", (listing_id,))
            conn.commit()
            return cursor.rowcount > 0


listing_service = ListingService()
