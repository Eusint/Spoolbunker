"""Statistieken over een instelbare periode (week t/m 2 jaar), met vergelijking met de vorige periode."""
from collections import defaultdict
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import services
from .models import Filament, Location, Printer, PrintJob, Spool, UsageEvent, utcnow

PERIODS = {"7d": (7, "dag"), "14d": (14, "dag"), "30d": (30, "dag"), "3m": (91, "week"),
           "6m": (182, "maand"), "12m": (365, "maand"), "24m": (730, "maand")}
MONTHS_NL = ["jan", "feb", "mrt", "apr", "mei", "jun", "jul", "aug", "sep", "okt", "nov", "dec"]
DAYS_NL = ["ma", "di", "wo", "do", "vr", "za", "zo"]
SOURCE_NL = {"handmatig": "Handmatig", "weegschaal": "Weegschaal", "printer": "Printer (RFID)",
             "homeassistant": "Home Assistant", "correctie": "Correctie", "api": "API", "fvscale": "Weegschaal"}


def _local(dt: datetime) -> datetime:
    return services._aware(dt).astimezone()


def _bucket(d: date, unit: str) -> str:
    if unit == "dag":
        return d.isoformat()
    if unit == "week":
        return (d - timedelta(days=d.weekday())).isoformat()
    return f"{d.year}-{d.month:02d}"


def _buckets(start: date, end: date, unit: str) -> list[dict]:
    out, seen, d = [], set(), start
    while d <= end:
        k = _bucket(d, unit)
        if k not in seen:
            seen.add(k)
            if unit == "dag":
                label = f"{DAYS_NL[d.weekday()]} {d.day}" if (end - start).days <= 14 else f"{d.day}/{d.month}"
            elif unit == "week":
                ws = date.fromisoformat(k)
                label = f"{ws.day} {MONTHS_NL[ws.month - 1]}"
            else:
                label = MONTHS_NL[d.month - 1] + (f" '{str(d.year)[2:]}" if d.month == 1 else "")
            out.append({"key": k, "label": label})
        d += timedelta(days=1)
    return out


def _flab(f: Filament | None, fid: int) -> dict:
    return {"filament_id": fid, "label": f"{f.manufacturer.name} {f.material} {f.name}" if f else f"#{fid}",
            "color_hex": f.color_hex if f else None, "color_hexes": services.colors_of(f) if f else [],
            "color_mode": f.color_mode if f else "single"}


def _usage_rows(db: Session, start: datetime, end: datetime):
    q = (select(UsageEvent.delta, UsageEvent.created_at, UsageEvent.source, Spool.filament_id, Spool.price_excl,
                Spool.vat_rate, Spool.initial_weight)
         .join(Spool, Spool.id == UsageEvent.spool_id)
         .where(UsageEvent.created_at >= start, UsageEvent.created_at < end, UsageEvent.delta < 0))
    for delta, at, source, fid, price, vat, initw in db.execute(q).all():
        if source == "correctie" and delta < -2000:   # rol leeggezet / afgeboekt in één keer
            continue
        g = -delta
        cost = g / initw * price * (1 + (vat or 0) / 100) if price and initw else 0.0
        yield g, cost, at, source, fid


def compute(db: Session, period: str = "30d") -> dict:
    days, unit = PERIODS.get(period, PERIODS["30d"])
    now = utcnow()
    end_d = now.astimezone().date()
    start_d = end_d - timedelta(days=days - 1)
    if unit == "maand":   # hele maanden: 6, 12 of 24 staven
        n = round(days / 30.4)
        y, m = end_d.year, end_d.month - (n - 1)
        while m < 1:
            y, m = y - 1, m + 12
        start_d = date(y, m, 1)
        days = (end_d - start_d).days + 1
    elif unit == "week":  # beginnen op maandag
        start_d -= timedelta(days=start_d.weekday())
        days = (end_d - start_d).days + 1
    start = datetime.combine(start_d, datetime.min.time()).astimezone()
    prev_start = start - timedelta(days=days)
    buckets = _buckets(start_d, end_d, unit)
    keys = [b["key"] for b in buckets]
    usage, cost, spend, prints_b, hours_b = ({k: 0.0 for k in keys} for _ in range(5))
    by_fil, by_mat, by_man, by_src = (defaultdict(float) for _ in range(4))
    by_wd = [0.0] * 7
    fil_cache: dict[int, Filament | None] = {}

    def fil(fid):
        if fid not in fil_cache:
            fil_cache[fid] = db.get(Filament, fid)
        return fil_cache[fid]

    total_cost = 0.0
    for g, c, at, source, fid in _usage_rows(db, start, now + timedelta(minutes=1)):
        loc = _local(at)
        k = _bucket(loc.date(), unit)
        if k in usage:
            usage[k] += g
            cost[k] += c
        total_cost += c
        by_fil[fid] += g
        f = fil(fid)
        by_mat[f.material if f else "?"] += g
        by_man[f.manufacturer.name if f and f.manufacturer else "?"] += g
        by_src[SOURCE_NL.get(source, (source or "?").capitalize())] += g
        by_wd[loc.weekday()] += g
    prev_g = sum(g for g, *_ in _usage_rows(db, prev_start, start))

    # inkoop
    added = emptied = 0
    life_days: list[float] = []
    kg_bought = money = 0.0
    for s in db.scalars(select(Spool).where(Spool.created_at >= prev_start)).unique():
        when = _local(s.purchased_at or s.created_at)
        if when < start:
            continue
        added += 1
        if s.price_excl:
            p = s.price_excl * (1 + (s.vat_rate or 0) / 100)
            k = _bucket(when.date(), unit)
            if k in spend:
                spend[k] += p
            money += p
            kg_bought += (s.initial_weight or 0) / 1000
    for s in db.scalars(select(Spool).where(Spool.emptied_at >= start)).unique():
        emptied += 1
        begin = s.opened_at or s.created_at
        if begin:
            life_days.append((services._aware(s.emptied_at) - services._aware(begin)).total_seconds() / 86400)

    # printers
    printers = []
    tot = {"hours": 0.0, "prints": 0, "ok": 0, "failed": 0, "cancelled": 0, "grams": 0.0}
    for p in db.scalars(select(Printer).order_by(Printer.sort, Printer.name)):
        r = {"id": p.id, "name": p.name, "model": p.model, "hours": 0.0, "prints": 0, "ok": 0, "failed": 0,
             "cancelled": 0, "grams": 0.0, "longest_min": 0}
        for j in db.scalars(select(PrintJob).where(PrintJob.printer_id == p.id, PrintJob.started_at >= start)):
            h = (j.seconds or 0) / 3600
            r["hours"] += h
            k = _bucket(_local(j.started_at).date(), unit)
            if k in hours_b:
                hours_b[k] += h
            if j.status in ("klaar", "mislukt", "geannuleerd"):
                r["prints"] += 1
                if k in prints_b:
                    prints_b[k] += 1
                r[{"klaar": "ok", "mislukt": "failed", "geannuleerd": "cancelled"}[j.status]] += 1
            r["grams"] += j.grams or 0
            r["longest_min"] = max(r["longest_min"], round((j.seconds or 0) / 60))
        r["hours"] = round(r["hours"], 1)
        r["grams"] = round(r["grams"])
        r["success_pct"] = round(100 * r["ok"] / r["prints"]) if r["prints"] else None
        for k2 in tot:
            tot[k2] += r[k2]
        printers.append(r)
    tot["hours"] = round(tot["hours"], 1)
    tot["success_pct"] = round(100 * tot["ok"] / tot["prints"]) if tot["prints"] else None

    # voorraad nu
    stock = services.filament_stock(db)
    per_loc: dict[str, float] = defaultdict(float)
    value = 0.0
    for s in db.scalars(select(Spool).where(Spool.status.in_(services.ACTIVE_STATUSES))).unique():
        main = services.main_location(db, s.location) if s.location else None
        per_loc[main.name if main else "Zonder locatie"] += s.remaining_weight
        if s.price_excl and s.initial_weight:
            value += s.price_excl * (1 + (s.vat_rate or 0) / 100) * s.remaining_weight / s.initial_weight

    # voorspelling (laatste 60 dagen verbruik)
    recent: dict[int, float] = defaultdict(float)
    for g, _c, _at, _src, fid in _usage_rows(db, now - timedelta(days=60), now + timedelta(minutes=1)):
        recent[fid] += g
    forecast = []
    for fid, g60 in recent.items():
        per_day = g60 / 60
        left = (stock.get(fid) or {}).get("remaining_g", 0)
        if per_day > 0.5:
            d = left / per_day
            forecast.append({**_flab(fil(fid), fid), "per_day": round(per_day, 1), "left_g": round(left),
                             "days_left": round(d), "empty_on": (now + timedelta(days=d)).date().isoformat()})
    forecast.sort(key=lambda x: x["days_left"])

    # kleuren: per filament (kleur) samengevoegd op kleurcode
    colors: dict[str, dict] = {}
    for fid, g in by_fil.items():
        f = fil(fid)
        hx = (f.color_hex if f else "#888888") or "#888888"
        c = colors.setdefault(hx.lower(), {"color_hex": hx, "name": f.name if f else "?", "grams": 0.0})
        c["grams"] += g
    total_g = sum(usage.values())
    active_days = len({k for k, v in usage.items() if v > 0}) if unit == "dag" else None
    srt = lambda d: sorted(d.items(), key=lambda x: -x[1])  # noqa: E731
    return {
        "period": period, "unit": unit, "days": days, "start": start_d.isoformat(), "end": end_d.isoformat(),
        "buckets": buckets,
        "usage_g": [round(usage[k]) for k in keys], "usage_cost": [round(cost[k], 2) for k in keys],
        "spend": [round(spend[k], 2) for k in keys],
        "print_hours": [round(hours_b[k], 1) for k in keys], "prints": [int(prints_b[k]) for k in keys],
        "total_usage_g": round(total_g), "prev_usage_g": round(prev_g),
        "change_pct": round(100 * (total_g - prev_g) / prev_g) if prev_g else None,
        "avg_per_day_g": round(total_g / days, 1), "active_days": active_days,
        "total_cost": round(total_cost, 2), "cost_per_day": round(total_cost / days, 2),
        "total_spend": round(money, 2), "avg_price_kg": round(money / kg_bought, 2) if kg_bought else None,
        "spools_added": added, "spools_emptied": emptied,
        "avg_spool_days": round(sum(life_days) / len(life_days)) if life_days else None,
        "top_filaments": [{**_flab(fil(fid), fid), "grams": round(g)} for fid, g in srt(by_fil)[:10]],
        "by_material": [{"name": k, "grams": round(v)} for k, v in srt(by_mat)],
        "by_manufacturer": [{"name": k, "grams": round(v)} for k, v in srt(by_man)],
        "by_source": [{"name": k, "grams": round(v)} for k, v in srt(by_src)],
        "by_color": sorted(({**c, "grams": round(c["grams"])} for c in colors.values()), key=lambda x: -x["grams"])[:12],
        "by_weekday": [{"name": DAYS_NL[i], "grams": round(v)} for i, v in enumerate(by_wd)],
        "printers": printers, "printer_totals": tot,
        "forecast": forecast[:12],
        "stock": {"spools": sum(d["count_new"] + d["count_open"] for d in stock.values()),
                  "grams": round(sum(d["remaining_g"] for d in stock.values())), "value": round(value, 2),
                  "per_location": [{"name": k, "grams": round(v)} for k, v in srt(per_loc)]},
        # oude veldnamen (v3.0) voor compatibiliteit
        "months": keys,
    }
