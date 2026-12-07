from datetime import datetime, time, timedelta

from django.db.models import Avg, Count, Max, Q
from django.db.models.functions import TruncDate
from django.utils import timezone

from .models import QueryLog

FAILED = Q(status_code__gte=QueryLog.FAILURE_STATUS)
SERVER_ERROR = Q(status_code__gte=500)


def _rate(part, total):
    return round(part / total * 100, 1) if total else 0.0


def window(days):
    """Logs from the start of the day `days - 1` days ago (local time) until now."""
    start_date = timezone.localdate() - timedelta(days=days - 1)
    start = timezone.make_aware(datetime.combine(start_date, time.min))
    return QueryLog.objects.filter(timestamp__gte=start), start_date


def summarize(logs):
    stats = logs.aggregate(
        total=Count("id"),
        failed=Count("id", filter=FAILED),
        server_errors=Count("id", filter=SERVER_ERROR),
        avg_ms=Avg("response_time_ms"),
        max_ms=Max("response_time_ms"),
        avg_success_ms=Avg("response_time_ms", filter=~FAILED),
    )
    stats["succeeded"] = stats["total"] - stats["failed"]
    stats["client_errors"] = stats["failed"] - stats["server_errors"]
    stats["failure_rate"] = _rate(stats["failed"], stats["total"])
    for key in ("avg_ms", "max_ms", "avg_success_ms"):
        stats[key] = round(stats[key], 1) if stats[key] is not None else None
    return stats


def daily_history(logs, start_date):
    """One row per day from start_date to today, including days with no traffic."""
    rows = {
        row["day"]: row
        for row in logs.annotate(day=TruncDate("timestamp", tzinfo=timezone.get_current_timezone()))
        .values("day")
        .annotate(
            total=Count("id"),
            failed=Count("id", filter=FAILED),
            avg_ms=Avg("response_time_ms"),
            max_ms=Max("response_time_ms"),
        )
    }
    today = timezone.localdate()
    history = []
    day = start_date
    while day <= today:
        row = rows.get(day, {"total": 0, "failed": 0, "avg_ms": None, "max_ms": None})
        history.append({
            "day": day,
            "total": row["total"],
            "failed": row["failed"],
            "failure_rate": _rate(row["failed"], row["total"]),
            "avg_ms": round(row["avg_ms"], 1) if row["avg_ms"] is not None else None,
            "max_ms": round(row["max_ms"], 1) if row["max_ms"] is not None else None,
        })
        day += timedelta(days=1)

    slowest = max((r["avg_ms"] or 0 for r in history), default=0)
    for r in history:
        r["latency_pct"] = round((r["avg_ms"] or 0) / slowest * 100) if slowest else 0
    return list(reversed(history))


def failure_breakdown(logs):
    return list(
        logs.filter(FAILED)
        .values("status_code", "error_type")
        .annotate(count=Count("id"))
        .order_by("-count", "status_code")
    )
