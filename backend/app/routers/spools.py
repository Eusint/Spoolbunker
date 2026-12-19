"""Rollen: overzicht, snel toevoegen, verbruik, wegen, verplaatsen."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import desc, func, or_, select
from sqlalchemy.orm import Session

from .. import events, services
from ..auth import Principal, require
from ..db import get_db
from ..models import Filament, Location, Manufacturer, Scale, Spool, UsageEvent
from ..schemas import MoveIn, QuickAddIn, SpoolUpdateIn, UseIn, WeighIn

router = APIRouter(prefix="/api", tags=["rollen"])
viewer, editor, admin = require("viewer"), require("editor"), require("admin")


def _spool(db: Session, sid: int) -> Spool:
    s = db.get(Spool, sid)
    if not s:
        raise HTTPException(404, "Rol niet gevonden")
    return s


@router.get("/spools")
def list_spools(
    q: str | None = None, status: str | None = "actief", material: str | None = None,
    location_id: int | None = None, filament_id: int | None = None, sort: str = "kleur",
    category_id: int | None = None,
    _: Principal = Depends(viewer), db: Session = Depends(get_db),
):
    stmt = select(Spool).join(Filament).join(Manufacturer)
    if category_id:
        from .. import categories
        categories.assign_filaments(db)
        cat = db.get(categories.Category, category_id)
        if cat and cat.parent_id is not None:
            stmt = stmt.where(Filament.category_id == category_id)
    if status == "actief":
        stmt = stmt.where(Spool.status.in_(services.ACTIVE_STATUSES))
    elif status and status != "alle":
        stmt = stmt.where(Spool.status == status)
    if material:
        stmt = stmt.where(Filament.material == material)
    if location_id is not None:
        # location_id=0 betekent: zonder locatie
        stmt = stmt.where(Spool.location_id.in_(services.location_ids(db, location_id))) if location_id > 0 else stmt.where(Spool.location_id.is_(None))
    if filament_id:
        stmt = stmt.where(Spool.filament_id == filament_id)
    if q:
        like = f"%{q.strip()}%"
        conds = [Filament.name.ilike(like), Filament.material.ilike(like), Manufacturer.name.ilike(like),
                 Spool.lot_nr.ilike(like), Spool.notes.ilike(like),
                 Spool.article_number.ilike(like), Filament.article_number.ilike(like)]
        loc_ids = list(db.scalars(select(Location.id).where(Location.name.ilike(like))))
        if loc_ids:
            sub = list(db.scalars(select(Location.id).where(Location.parent_id.in_(loc_ids))))
            conds.append(Spool.location_id.in_(loc_ids + sub))
        if q.strip().lstrip("#").isdigit():
            conds.append(Spool.id == int(q.strip().lstrip("#")))
        stmt = stmt.where(or_(*conds))
    order = {
        "kleur": (Filament.material, Filament.name),
        "rest": (Spool.remaining_weight,),
        "recent": (desc(func.coalesce(Spool.last_used_at, Spool.created_at)),),
        "merk": (func.lower(Manufacturer.name), Filament.name),
        "id": (Spool.id,),
    }.get(sort, (Filament.material, Filament.name))
    return [services.spool_out(s) for s in db.scalars(stmt.order_by(*order)).unique()]


@router.get("/spools/{sid}")
def get_spool(sid: int, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    return services.spool_out(_spool(db, sid))


@router.get("/spools/{sid}/history")
def spool_history(sid: int, limit: int = 100, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    _spool(db, sid)
    evs = db.scalars(select(UsageEvent).where(UsageEvent.spool_id == sid)
                     .order_by(desc(UsageEvent.created_at)).limit(limit))
    return [services.usage_out(e) for e in evs]


@router.get("/spools/{sid}/timeline")
def spool_timeline(sid: int, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    """Gewicht door de tijd + de prints waarin deze rol is gebruikt (met kosten)."""
    import json as _json
    from ..models import Printer, PrintJob
    s = _spool(db, sid)
    pts = [{"at": services._aware(s.created_at).isoformat(), "weight": round(s.initial_weight, 1)}]
    for e in db.scalars(select(UsageEvent).where(UsageEvent.spool_id == sid).order_by(UsageEvent.created_at)):
        pts.append({"at": services._aware(e.created_at).isoformat(), "weight": round(e.weight_after, 1), "delta": e.delta, "source": e.source})
    jobs = []
    names = {p.id: p.name for p in db.scalars(select(Printer))}
    for j in db.scalars(select(PrintJob).where(PrintJob.usage.like(f'%"spool_id": {sid},%')).order_by(desc(PrintJob.started_at)).limit(100)):
        u = next((x for x in _json.loads(j.usage or "[]") if x.get("spool_id") == sid), None)
        if u:
            jobs.append({"id": j.id, "printer": names.get(j.printer_id), "file": j.file, "status": j.status,
                         "started_at": services._aware(j.started_at).isoformat(), "grams": u.get("grams"), "cost": u.get("cost"),
                         "minutes": round((j.seconds or 0) / 60)})
    return {"points": pts, "prints": jobs, "used_in_prints_g": round(sum(j["grams"] or 0 for j in jobs), 1),
            "cost_in_prints": round(sum(j["cost"] or 0 for j in jobs), 2)}


@router.get("/forecast")
def get_forecast(_: Principal = Depends(viewer), db: Session = Depends(get_db)):
    from .. import appsettings, forecast
    return {"days": appsettings.get("forecast_days"), "auto_order": appsettings.get("forecast_auto_order"), "items": forecast.compute(db)}


@router.post("/spools/quick")
def quick_add(body: QuickAddIn, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    services.assert_owner(db, p, body.location_id)
    try:
        spools = services.quick_add(db, body.model_dump(), p.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return [services.spool_out(s) for s in spools]


@router.patch("/spools/{sid}")
def update_spool(sid: int, body: SpoolUpdateIn, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    s = _spool(db, sid)
    data = body.model_dump(exclude_unset=True)
    services.assert_owner(db, p, s.location_id)
    if data.get("location_id"):
        services.assert_owner(db, p, data["location_id"])
    if "location_id" in data and data["location_id"] and not db.get(Location, data["location_id"]):
        raise HTTPException(400, "Locatie bestaat niet")
    if "filament_id" in data and not db.get(Filament, data["filament_id"]):
        raise HTTPException(400, "Filament bestaat niet")
    if data.get("initial_weight") is None:
        data.pop("initial_weight", None)
    old_fid = s.filament_id
    new_loc = data.pop("location_id", s.location_id)
    for k, v in data.items():
        setattr(s, k, v)
    if data.get("status") == "leeg":
        s.remaining_weight = 0
        s.emptied_at = services.utcnow()
    db.commit()
    if new_loc != s.location_id:
        services.move_spool(db, s, new_loc, p.name)
    db.refresh(s)
    events.spool_changed(s.id)
    events.publish_event("spool_updated", spool_id=s.id, label=services.spool_label(s), fields=list(data))
    services.after_spool_change(db, s, old_fid)
    return services.spool_out(s)


@router.delete("/spools/{sid}")
def delete_spool(sid: int, _: Principal = Depends(admin), db: Session = Depends(get_db)):
    s = _spool(db, sid)
    services.assert_owner(db, _, s.location_id)
    fid, label = s.filament_id, services.spool_label(s)
    from .. import audit
    t = audit.trash(db, "spool", s, _.name)
    db.delete(s)
    db.commit()
    events.spool_deleted(sid)
    events.publish_event("spool_deleted", spool_id=sid, label=label)
    services.check_filament(db, fid)
    return {"ok": True, "trash_id": t.id}


@router.post("/spools/{sid}/use")
def use(sid: int, body: UseIn, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    s = _spool(db, sid)
    services.assert_owner(db, p, s.location_id)
    src = "homeassistant" if p.is_token else "handmatig"
    services.use_grams(db, s, body.grams, src, p.name, body.note)
    return services.spool_out(s)


@router.post("/spools/{sid}/weigh")
def weigh(sid: int, body: WeighIn, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    s = _spool(db, sid)
    services.assert_owner(db, p, s.location_id)
    if body.scale:
        sc = db.scalar(select(Scale).where(Scale.key == body.scale))
        if not sc or sc.last_weight is None:
            raise HTTPException(400, "Geen meting van deze weegschaal")
        services.apply_gross_weight(db, s, sc.last_weight, "weegschaal", p.name, body.note)
    elif body.gross_weight is not None:
        services.apply_gross_weight(db, s, body.gross_weight, "handmatig", p.name, body.note)
    elif body.remaining_weight is not None:
        services.set_remaining(db, s, body.remaining_weight, "correctie", p.name, body.note or "restgewicht ingevoerd")
    else:
        raise HTTPException(400, "Geef gross_weight, remaining_weight of scale op")
    return services.spool_out(s)


@router.post("/spools/{sid}/move")
def move(sid: int, body: MoveIn, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    s = _spool(db, sid)
    services.assert_owner(db, _, s.location_id)
    services.assert_owner(db, _, body.location_id)
    if body.location_id and not db.get(Location, body.location_id):
        raise HTTPException(400, "Locatie bestaat niet")
    services.move_spool(db, s, body.location_id, _.name)
    db.refresh(s)
    return services.spool_out(s)


@router.post("/spools/{sid}/duplicate")
def duplicate(sid: int, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    """Nog een nieuwe rol van hetzelfde filament."""
    s = _spool(db, sid)
    loc = s.location_id
    if s.location and s.location.kind in ("ams", "printer"):
        loc = s.previous_location_id   # nieuwe rol niet "in" de printer zetten
    data = {"filament_id": s.filament_id, "location_id": loc, "net_weight": s.initial_weight,
            "supplier": s.supplier}
    if s.list_price_excl is not None:
        data.update(price=s.list_price_excl, prices_include_vat=False, vat_rate=s.vat_rate)
    spools = services.quick_add(db, data, p.name)
    return services.spool_out(spools[0])


@router.get("/usage")
def recent_usage(limit: int = 30, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    rows = db.scalars(select(UsageEvent).where(UsageEvent.delta < 0)
                      .order_by(desc(UsageEvent.created_at)).limit(limit)).all()
    out = []
    for e in rows:
        d = services.usage_out(e)
        s = db.get(Spool, e.spool_id)
        if s:
            d["filament"] = services.filament_out(s.filament)
        out.append(d)
    return out


@router.get("/summary")
def summary(_: Principal = Depends(viewer), db: Session = Depends(get_db)):
    return services.summary(db)
