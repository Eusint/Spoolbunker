"""Voorspelling: wanneer is een filament op? Op basis van het verbruik van de afgelopen 60 dagen."""
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import appsettings
from .models import Filament, ShoppingItem, Spool, UsageEvent, utcnow

WINDOW_DAYS = 60


def compute(db: Session, window: int = WINDOW_DAYS) -> list[dict]:
    since = utcnow() - timedelta(days=window)
    used = dict(db.execute(select(Spool.filament_id, func.sum(UsageEvent.delta)).join(Spool, Spool.id == UsageEvent.spool_id)
                           .where(UsageEvent.delta < 0, UsageEvent.created_at >= since, UsageEvent.source != "leeg")
                           .group_by(Spool.filament_id)).all())
    first = dict(db.execute(select(Spool.filament_id, func.min(UsageEvent.created_at)).join(Spool, Spool.id == UsageEvent.spool_id)
                            .where(UsageEvent.delta < 0).group_by(Spool.filament_id)).all())
    stock = {fid: (g or 0, n) for fid, g, n in db.execute(
        select(Spool.filament_id, func.sum(Spool.remaining_weight), func.count(Spool.id))
        .where(Spool.status.in_(("nieuw", "open"))).group_by(Spool.filament_id)).all()}
    out = []
    now = utcnow()
    for fid, total in used.items():
        g_used = -(total or 0)
        if g_used <= 0:
            continue
        start = first.get(fid)
        if start is not None and start.tzinfo is None:
            from datetime import timezone
            start = start.replace(tzinfo=timezone.utc)
        days = max(7.0, min(float(window), (now - start).total_seconds() / 86400 if start else window))   # minstens een week
        per_day = g_used / days
        remaining, rolls = stock.get(fid, (0, 0))
        f = db.get(Filament, fid)
        if not f:
            continue
        out.append({"filament_id": fid, "name": f.name, "material": f.material, "manufacturer": f.manufacturer.name if f.manufacturer else "",
                    "color_hex": f.color_hex, "color_hexes": f.color_hexes, "color_mode": f.color_mode,
                    "per_day_g": round(per_day, 1), "per_week_g": round(per_day * 7), "remaining_g": round(remaining), "rolls": rolls,
                    "days_left": round(remaining / per_day, 1) if per_day else None,
                    "empty_on": (now + timedelta(days=remaining / per_day)).date().isoformat() if per_day else None})
    out.sort(key=lambda d: (d["days_left"] if d["days_left"] is not None else 1e9))
    return out


def auto_order(db: Session) -> int:
    """Filamenten die binnen 'forecast_days' op zijn automatisch op de bestellijst zetten (één keer)."""
    if not appsettings.get("forecast_auto_order"):
        return 0
    limit = float(appsettings.get("forecast_days") or 14)
    added = 0
    for d in compute(db):
        if d["days_left"] is None or d["days_left"] > limit:
            continue
        if db.scalar(select(ShoppingItem.id).where(ShoppingItem.filament_id == d["filament_id"])):
            continue
        db.add(ShoppingItem(label=f"{d['manufacturer']} {d['material']} {d['name']}".strip(), quantity=1, filament_id=d["filament_id"],
                            note=f"Voorspelling: op over ±{round(d['days_left'])} dagen ({d['per_week_g']} g/week)", created_by="voorspelling"))
        added += 1
    if added:
        db.commit()
        from . import notify
        notify.send(db, "low_stock", f"{added} filament(en) op de bestellijst gezet",
                    "Op basis van je verbruik zijn deze binnenkort op.", actions=[{"id": "open", "label": "Bestellijst", "url": "#/inkoop"}])
    return added
