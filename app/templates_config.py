# Shared Jinja2Templates instance with custom filters
from fastapi.templating import Jinja2Templates
import json

templates = Jinja2Templates(directory="app/templates")

def format_price(value):
    """Format integer as Indonesian currency."""
    if value is None:
        return "-"
    try:
        return f"Rp{int(value):,}".replace(",", ".")
    except:
        return str(value)

def from_json(value):
    """Parse JSON string to dict/list."""
    if not value:
        return {}
    try:
        return json.loads(value)
    except:
        return {}

def to_datetime(value):
    """Convert ISO string to datetime object for comparison."""
    if not value:
        return None
    try:
        from datetime import datetime
        return datetime.fromisoformat(value)
    except:
        return None

def get_cron_description(expr):
    """Get human-readable description of cron expression."""
    if not expr:
        return '-'
    parts = expr.split(' ')
    if len(parts) != 5:
        return expr
    minute, hour, day, month, dow = parts
    if minute != '*' and hour != '*':
        return f"Setiap hari jam {hour.zfill(2)}:{minute.zfill(2)}"
    elif hour == '*/6':
        return 'Setiap 6 jam'
    elif hour == '*/12':
        return 'Setiap 12 jam'
    elif minute == '0' and hour == '0':
        return 'Harian jam 00:00'
    else:
        return expr

def format_next_run(iso_str):
    """Format next run time for display."""
    if not iso_str:
        return 'Belum dijadwalkan'
    try:
        from datetime import datetime
        d = datetime.fromisoformat(iso_str)
        now = datetime.now()
        diff = d - now
        if diff.total_seconds() <= 0:
            return 'Sekarang'
        mins = int(diff.total_seconds() / 60)
        hours = int(diff.total_seconds() / 3600)
        days = int(diff.total_seconds() / 86400)
        if days > 0:
            return f'{days} hari lagi ({d.strftime("%d/%m %H:%M")})'
        if hours > 0:
            return f'{hours} jam lagi ({d.strftime("%H:%M")})'
        if mins > 0:
            return f'{mins} menit lagi'
        return 'Segera'
    except:
        return iso_str

templates.env.filters["format_price"] = format_price
templates.env.filters["from_json"] = from_json
templates.env.filters["to_datetime"] = to_datetime
templates.env.filters["get_cron_description"] = get_cron_description
templates.env.filters["format_next_run"] = format_next_run