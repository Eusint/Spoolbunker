"""Maandoverzicht: op de 1e van de maand een melding (en push) met verbruik, kosten en wat aandacht nodig heeft."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import appsettings, forecast
from .models import Loan, PrintJob, Spool, UsageEvent

MONTHS = ["januari", "februari", "maart", "april", "mei", "juni", "juli", "augustus", "september", "oktober", "november", "december"]


def month_bounds(today=None):
    today = today or datetime.now(timezone.utc)
    first_this = today.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    last_month_end = first_this
    first_last = (first_this - timedelta(days=1)).replace(day=1)
    return first_last, last_month_end


def build(db: Session, today=None) -> dict:
    start, end = month_bounds(today)
    used = -(db.scalar(select(func.sum(UsageEvent.delta)).where(UsageEvent.delta < 0, UsageEvent.created_at >= start,
                                                              UsageEvent.created_at < end, UsageEvent.source != "leeg")) or 0)
    jobs = db.scalars(select(PrintJob).where(PrintJob.started_at >= start, PrintJob.started_at < end)).all()
    cost = sum((j.cost_filament or 0) + (j.cost_energy or 0) for j in jobs)
    hours = sum(j.seconds or 0 for j in jobs) / 3600
    emptied = db.scalar(select(func.count(Spool.id)).where(Spool.status == "leeg", Spool.updated_at >= start, Spool.updated_at < end)) \
        if hasattr(Spool, "updated_at") else None
    limit = float(appsettings.get("forecast_days") or 14)
    soon = [f for f in forecast.compute(db) if f["days_left"] is not None and f["days_left"] <= limit]
    lent = db.scalar(select(func.count(Loan.id)).where(Loan.direction == "out", Loan.returned_at.is_(None))) or 0
    borrowed = db.scalar(select(func.count(Loan.id)).where(Loan.direction == "in", Loan.returned_at.is_(None))) or 0
    return {"month": f"{MONTHS[start.month - 1]} {start.year}", "grams": round(used), "prints": len(jobs),
            "ok": sum(1 for j in jobs if j.status == "klaar"), "hours": round(hours, 1), "cost": round(cost, 2), "emptied": emptied,
            "soon": [f"{f['name']} {f['material']}" for f in soon[:5]], "soon_count": len(soon), "lent": lent, "borrowed": borrowed}


def text(r: dict) -> str:
    kg = f"{r['grams'] / 1000:.1f} kg".replace(".", ",") if r["grams"] >= 1000 else f"{r['grams']} g"
    lines = [f"{kg} filament verbruikt"]
    if r["prints"]:
        lines.append(f"{r['prints']} prints ({r['ok']} gelukt) · {str(r['hours']).replace('.', ',')} uur"
                     + (f" · € {r['cost']:.2f}".replace(".", ",") if r["cost"] else ""))
    if r["soon_count"]:
        lines.append(f"Binnenkort op: {', '.join(r['soon'])}" + (f" en {r['soon_count'] - len(r['soon'])} meer" if r["soon_count"] > len(r["soon"]) else ""))
    if r["lent"]:
        lines.append(f"{r['lent']} uitgeleend nog niet terug")
    if r["borrowed"]:
        lines.append(f"{r['borrowed']} geleend nog terugbrengen")
    return "\n".join(lines)


def send(db: Session, today=None) -> dict:
    from . import notify
    r = build(db, today)
    notify.send(db, "report", f"Je maand in SpoolBunker: {r['month']}", text(r),
                actions=[{"id": "open", "label": "Statistieken", "url": "#/statistieken"}], event_type="monthly_report")
    return r
