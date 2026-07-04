from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response
from typing import List, Optional
import csv
import io
from datetime import datetime, date

from app.models.listing import Listing, ListingStatus, ListingPeriod
from app.services.listing_service import listing_service
from app.services.metrics_photo_cache import MetricsService, CacheService
from app.database import get_connection

router = APIRouter(prefix="/api/listings", tags=["listings"])

@router.get("", response_model=List[dict])
def get_listings(
    account_id: Optional[int] = Query(None),
    status: Optional[ListingStatus] = Query(None),
    period: Optional[ListingPeriod] = Query(None),
    sort_by: Optional[str] = Query(None),
    sort_order: Optional[str] = Query("desc"),
    search: Optional[str] = Query(None),
    cron_active: bool = Query(False)
):
    """
    Get all historical listings from DB with optional sorting and search.
    """
    if cron_active:
        year_month = date.today().strftime("%Y-%m")
        trends = MetricsService.calculate_trends(year_month, 7)
        listings = listing_service.get_listings(account_id=account_id, status=status, sort_by=sort_by, sort_order=sort_order, search=search)
        result = []
        for l in listings:
            d = l.to_dict(include_trends=True)
            if l.fb_listing_id in trends:
                t = trends[l.fb_listing_id]
                d["clicks_7d"] = t["clicks"]
                d["trend_7d"] = t["trend"]
                d["trend_symbol"] = t["symbol"]
            result.append(d)
        return result

    listings = listing_service.get_listings(account_id=account_id, status=status, sort_by=sort_by, sort_order=sort_order, search=search)
    return [l.to_dict(include_trends=bool(period)) for l in listings]


@router.get("/metrics/{year_month}")
def get_metrics(year_month: str):
    """Get metrics CSV for a specific month (YYYY-MM)."""
    from pathlib import Path

    VALIDATED_DATA_DIR = Path(__file__).parent.parent.parent / "data" / "validated"
    csv_file = VALIDATED_DATA_DIR / "metrics" / f"{year_month}.csv"

    if not csv_file.exists():
        raise HTTPException(status_code=404, detail="Metrics not found for this month")

    with open(csv_file, "r") as f:
        reader = csv.DictReader(f)
        rows = list(reader)

    return {"year_month": year_month, "data": rows}


@router.get("/trend")
def get_trend(period: ListingPeriod = Query(...), account_id: Optional[int] = Query(None)):
    """Get trend data for historical listings (7d, 14d, 30d)."""
    listings = listing_service.get_listings(account_id=account_id)
    period_key = period.value.replace("d", "")

    trend_data = []
    for listing in listings:
        trend_data.append({
            "id": listing.id,
            "fb_listing_id": listing.fb_listing_id,
            "title": listing.title,
            "clicks": getattr(listing, f"clicks_{period_key}d", 0),
            "trend": getattr(listing, f"trend_{period_key}d", 0),
            "symbol": listing.get_trend_symbol(period),
        })

    return {"period": period.value, "data": trend_data}


@router.get("/reports/listings")
def get_listings_report(
    period: Optional[ListingPeriod] = Query(None),
    cron_active: bool = Query(False)
):
    """Get listings report data."""
    if cron_active and period:
        year_month = date.today().strftime("%Y-%m")
        days = int(period.value.replace("d", ""))
        trends = MetricsService.calculate_trends(year_month, days)
        listings = listing_service.get_listings()
        result = []
        for l in listings:
            if l.fb_listing_id in trends:
                t = trends[l.fb_listing_id]
                result.append({
                    "title": l.title,
                    "leads": l.leads_count,
                    "clicks": t["clicks"],
                    "trend": t["trend"],
                    "symbol": t["symbol"],
                })
        return {"data": result, "source": "csv", "cron_active": True}
    else:
        cache = CacheService.load()
        if cache:
            return {"data": cache["listings"], "source": "cache", "cron_active": False}
        listings = listing_service.get_listings()
        return {"data": [l.to_dict() for l in listings], "source": "database", "cron_active": False}


@router.get("/reports/export/csv")
def export_report_csv(
    period: Optional[ListingPeriod] = Query(None),
    cron_active: bool = Query(False)
):
    """Export report as CSV."""
    output = io.StringIO()
    writer = csv.writer(output)

    if cron_active and period:
        year_month = date.today().strftime("%Y-%m")
        days = int(period.value.replace("d", ""))
        trends = MetricsService.calculate_trends(year_month, days)
        listings = listing_service.get_listings()
        writer.writerow(["Title", "Leads", "Clicks", "Trend"])
        for l in listings:
            if l.fb_listing_id in trends:
                t = trends[l.fb_listing_id]
                writer.writerow([l.title, l.leads_count, t["clicks"], f"{t['trend']:.1f}%"])
    else:
        cache = CacheService.load()
        if cache:
            data = cache["listings"]
        else:
            listings = listing_service.get_listings()
            data = [l.to_dict() for l in listings]
        writer.writerow(["Title", "Leads", "Clicks", "Status"])
        for item in data:
            writer.writerow([item["title"], item["leads_count"], item["insights_clicks"], item["status"]])

    csv_content = output.getvalue()
    return Response(
        content=csv_content,
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=listings_report.csv"}
    )


@router.get("/reports/export/chart")
def export_chart(period: ListingPeriod = Query(ListingPeriod.DAYS_30)):
    """Export chart as PNG."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    listings = listing_service.get_listings()
    sorted_listings = sorted(listings, key=lambda x: x.insights_clicks, reverse=True)[:10]
    names = [l.title[:15] + "..." if len(l.title) > 15 else l.title for l in sorted_listings]
    clicks = [l.insights_clicks for l in sorted_listings]

    fig, ax = plt.subplots(figsize=(10, 6))
    ax.bar(names, clicks, color='skyblue')
    ax.set_ylabel('Clicks')
    ax.set_title(f'Top 10 Listings by Clicks ({period.value})')
    plt.xticks(rotation=45, ha='right')
    plt.tight_layout()

    output = io.BytesIO()
    plt.savefig(output, format='png', dpi=100)
    plt.close(fig)

    return Response(content=output.getvalue(), media_type="image/png", headers={"Content-Disposition": "attachment; filename=chart.png"})


@router.get("/{listing_id}")
def get_listing(listing_id: int):
    """Get single historical listing by ID."""
    listing = listing_service.get_listing(listing_id)
    if not listing:
        raise HTTPException(status_code=404, detail="Listing not found")
    return listing.to_dict(include_trends=True)


@router.get("/by-fb-id/{fb_listing_id}")
def get_listing_by_fb_id(fb_listing_id: str):
    """Get historical listing by Facebook listing ID."""
    listing = listing_service.get_listing_by_fb_id(fb_listing_id)
    if not listing:
        raise HTTPException(status_code=404, detail="Listing not found")
    return listing.to_dict(include_trends=True)
