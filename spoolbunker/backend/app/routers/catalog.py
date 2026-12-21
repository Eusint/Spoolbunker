"""Fabrikanten, filamenten (catalogus), locaties en metadata."""
from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import appsettings, events, pricing, services
from ..auth import Principal, require
from ..db import get_db
from ..models import Filament, Location, Manufacturer, Spool
from ..schemas import FilamentIn, LocationIn, ManufacturerIn, PriceCalcIn
from ..config import settings as cfg
from ..version import __version__

router = APIRouter(prefix="/api", tags=["catalogus"])
viewer, editor, admin = require("viewer"), require("editor"), require("admin")


def _404():
    raise HTTPException(404, "Niet gevonden")


@router.get("/meta")
def meta(_: Principal = Depends(viewer), db: Session = Depends(get_db)):
    from ..models import Monitor, Printer
    from .. import license as lic
    ls = lic.status()
    return {"version": __version__, "printer_count": db.scalar(select(func.count(Printer.id))) or 0,
            "monitor_count": db.scalar(select(func.count(Monitor.id))) or 0,
            "license": {"valid": ls["valid"], "reason": ls["reason"], "expiring": ls.get("expiring", False),
                        "days_left": ls.get("days_left"), "message": ls.get("message")}, "materials": services.MATERIALS, "densities": services.MATERIAL_DENSITY,
            "statuses": ["nieuw", "open", "leeg", "archief"],
            "location_kinds": ["opslag", "droogbox", "printer", "ams"],
            "weights": [250, 500, 750, 1000, 2000, 3000],
            "almost_empty_g": services.almost_empty_g(),
            "vat_rate": appsettings.get("vat_rate"), "currency": appsettings.get("currency"),
            "prices_include_vat": appsettings.get("prices_include_vat"),
            "filament_display": appsettings.get("filament_display"),
            "notify_types": appsettings.NOTIFY_TYPES,
            "open_warn_days": appsettings.get("open_warn_days"), "loan_default_days": appsettings.get("loan_default_days"),
            "public_url": appsettings.get("public_url"), "error_reports": bool(appsettings.get("error_reports")),
            "features_off": appsettings.get("features_off") or [], "leftover_g": appsettings.get("leftover_g"),
            "install_mode": cfg.install_mode}


@router.post("/pricing/calc")
def price_calc(body: PriceCalcIn, _: Principal = Depends(viewer)):
    vat = body.vat_rate if body.vat_rate is not None else float(appsettings.get("vat_rate"))
    return pricing.compute(body.price, amounts_include_vat=body.prices_include_vat, vat_rate=vat,
                           quantity=body.quantity, shipping_total=body.shipping_total,
                           discount_pct=body.discount_pct, discount_total=body.discount_total,
                           net_weight_g=body.net_weight)


# ---------------- fabrikanten
@router.get("/manufacturers")
def list_manufacturers(_: Principal = Depends(viewer), db: Session = Depends(get_db)):
    return [services.manufacturer_out(m) for m in db.scalars(select(Manufacturer).order_by(func.lower(Manufacturer.name)))]


@router.post("/manufacturers")
def create_manufacturer(body: ManufacturerIn, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    m = services.get_or_create_manufacturer(db, body.name, body.empty_spool_weight)
    m.website = body.website
    db.commit()
    return services.manufacturer_out(m)


@router.put("/manufacturers/{mid}")
def update_manufacturer(mid: int, body: ManufacturerIn, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    m = db.get(Manufacturer, mid) or _404()
    m.name, m.empty_spool_weight, m.website = body.name.strip(), body.empty_spool_weight, body.website
    db.commit()
    events.catalog_changed()
    return services.manufacturer_out(m)


@router.delete("/manufacturers/{mid}")
def delete_manufacturer(mid: int, _: Principal = Depends(admin), db: Session = Depends(get_db)):
    m = db.get(Manufacturer, mid) or _404()
    if db.scalar(select(func.count(Filament.id)).where(Filament.manufacturer_id == mid)):
        raise HTTPException(400, "Fabrikant heeft nog filamenten")
    db.delete(m)
    db.commit()
    return {"ok": True}


# ---------------- filamenten
@router.get("/filaments")
def list_filaments(include_archived: bool = False, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    from .. import categories
    categories.assign_filaments(db)
    q = select(Filament).join(Manufacturer)
    if not include_archived:
        q = q.where(Filament.archived.is_(False))
    q = q.order_by(func.lower(Manufacturer.name), Filament.material, Filament.name)
    stock = services.filament_stock(db)
    empty = {"count_new": 0, "count_open": 0, "remaining_g": 0.0}
    codes: dict[int, set] = {}
    for fid, code in db.execute(select(Spool.filament_id, Spool.article_number)
                                .where(Spool.article_number.is_not(None), Spool.status != "archief")):
        codes.setdefault(fid, set()).add(code)
    out = []
    for f in db.scalars(q).unique():
        d = services.filament_out(f, stock.get(f.id, empty))
        d["spool_article_numbers"] = sorted(codes.get(f.id, ()))
        out.append(d)
    return out


@router.get("/filaments/recent")
def recent_filaments(limit: int = 8, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    rows = db.execute(select(Spool.filament_id).group_by(Spool.filament_id)
                      .order_by(func.max(Spool.created_at).desc()).limit(limit)).all()
    stock = services.filament_stock(db)
    empty = {"count_new": 0, "count_open": 0, "remaining_g": 0.0}
    out = []
    for (fid,) in rows:
        f = db.get(Filament, fid)
        if f and not f.archived:
            out.append(services.filament_out(f, stock.get(f.id, empty)))
    return out


def _apply_filament(db: Session, f: Filament, body: FilamentIn):
    if body.manufacturer_id:
        f.manufacturer_id = body.manufacturer_id
    elif body.manufacturer:
        f.manufacturer_id = services.get_or_create_manufacturer(db, body.manufacturer).id
    else:
        raise HTTPException(400, "Fabrikant verplicht")
    data = body.model_dump(exclude={"manufacturer_id", "manufacturer", "color_mode", "color_hexes", "category_id"})
    for k in ("rating", "print_speed", "print_notes", "shop_url", "target_stock"):   # alleen wijzigen als ze meegestuurd zijn
        if k not in body.model_fields_set:
            data.pop(k, None)
    if data.get("rating") is not None:
        data["rating"] = max(1, min(5, int(data["rating"]))) if data["rating"] else None
    if "shop_url" in data:
        data["shop_url"] = (data["shop_url"] or "").strip() or None
    if data.get("density") is None:
        data["density"] = services.MATERIAL_DENSITY.get(body.material)
    for k, v in data.items():
        setattr(f, k, v)
    services.set_colors(f, body.color_mode, body.color_hexes if body.color_mode != "single" else [body.color_hex])
    from .. import categories
    if body.category_id:
        f.category_id, f.category_manual = body.category_id, True
    else:
        c = categories.subcategory_for_material(db, f.material)
        f.category_id, f.category_manual = (c.id if c else None), False


@router.get("/bambu-colors")
def bambu_color_table(_: Principal = Depends(viewer)):
    """Alle Bambu Lab-kleurcodes, voor automatisch invullen in de app."""
    from fastapi.responses import JSONResponse
    from .. import bambu_colors
    return JSONResponse(bambu_colors.table(), headers={"Cache-Control": "private, max-age=86400"})


@router.post("/filaments")
def create_filament(body: FilamentIn, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    f = Filament()
    _apply_filament(db, f, body)
    db.add(f)
    db.commit()
    db.refresh(f)
    events.catalog_changed()
    services.check_filament(db, f.id)
    from .. import stockimages
    stockimages.worker.add(f.id)
    return services.filament_out(f)


class LevelIn(BaseModel):
    id: int
    min_stock: int | None = None
    target_stock: int | None = None
    min_stock_mode: str | None = None


@router.put("/filaments/levels")
def set_levels(body: list[LevelIn], _: Principal = Depends(editor), db: Session = Depends(get_db)):
    """Minimum- en streefvoorraad voor meerdere filamenten tegelijk."""
    changed = []
    for lv in body:
        f = db.get(Filament, lv.id)
        if not f:
            continue
        if lv.min_stock is not None:
            f.min_stock = max(0, lv.min_stock)
        if lv.target_stock is not None:
            f.target_stock = max(0, lv.target_stock)
        if lv.min_stock_mode in ("alle", "nieuw"):
            f.min_stock_mode = lv.min_stock_mode
        changed.append(f.id)
    db.commit()
    for fid in changed:
        services.check_filament(db, fid)
    events.catalog_changed()
    return {"ok": True, "changed": len(changed)}


@router.put("/filaments/{fid}")
def update_filament(fid: int, body: FilamentIn, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    f = db.get(Filament, fid) or _404()
    _apply_filament(db, f, body)
    db.commit()
    db.refresh(f)
    for s in f.spools:
        events.spool_changed(s.id)
    events.catalog_changed()
    services.check_filament(db, f.id)   # minimumvoorraad gewijzigd -> direct controleren
    if f.image_source not in ("upload", "url"):
        from .. import stockimages
        stockimages.worker.add(f.id, force=True)
    return services.filament_out(f)


@router.delete("/filaments/{fid}")
def delete_filament(fid: int, _: Principal = Depends(admin), db: Session = Depends(get_db)):
    f = db.get(Filament, fid) or _404()
    if db.scalar(select(func.count(Spool.id)).where(Spool.filament_id == fid)):
        f.archived = True
        db.commit()
        return {"ok": True, "archived": True}
    from .. import audit
    t = audit.trash(db, "filament", f, _.name)
    db.delete(f)
    db.commit()
    events.catalog_changed()
    return {"ok": True, "trash_id": t.id}


# ---------------- locaties
@router.get("/locations")
def list_locations(_: Principal = Depends(viewer), db: Session = Depends(get_db)):
    from ..models import Item
    counts = dict(db.execute(select(Spool.location_id, func.count(Spool.id))
                             .where(Spool.status.in_(services.ACTIVE_STATUSES)).group_by(Spool.location_id)).all())
    icounts = dict(db.execute(select(Item.location_id, func.count(Item.id))
                              .where(Item.archived.is_(False)).group_by(Item.location_id)).all())
    locs = db.scalars(select(Location).order_by(Location.sort, Location.name)).all()
    out = []
    for l in locs:
        kids = [c.id for c in locs if c.parent_id == l.id]
        out.append({**services.location_out(l), "spool_count": counts.get(l.id, 0),
                    "item_count": icounts.get(l.id, 0), "children": kids,
                    "total_spools": counts.get(l.id, 0) + sum(counts.get(k, 0) for k in kids),
                    "total_items": icounts.get(l.id, 0) + sum(icounts.get(k, 0) for k in kids)})
    return out


def _check_parent(db: Session, body: LocationIn, lid: int | None = None) -> None:
    if body.parent_id:
        parent = db.get(Location, body.parent_id)
        if not parent or parent.parent_id or parent.kind in ("ams", "printer") or parent.id == lid:
            raise HTTPException(400, "Kies een hoofdlocatie (er zijn twee niveaus)")
        if lid and db.scalar(select(func.count(Location.id)).where(Location.parent_id == lid)):
            raise HTTPException(400, "Deze locatie heeft zelf sublocaties en kan geen sublocatie worden")
        body.owner_user_id = None      # eigenaar staat op de hoofdlocatie


@router.post("/locations")
def create_location(body: LocationIn, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    _check_parent(db, body)
    services.assert_owner(db, p, body.parent_id)
    loc = Location(**body.model_dump())
    db.add(loc)
    db.commit()
    return services.location_out(loc)


@router.put("/locations/{lid}")
def update_location(lid: int, body: LocationIn, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    loc = db.get(Location, lid) or _404()
    services.assert_owner(db, p, lid)
    _check_parent(db, body, lid)
    services.assert_owner(db, p, body.parent_id)
    for k, v in body.model_dump().items():
        setattr(loc, k, v)
    db.commit()
    return services.location_out(loc)


class SensorIn(BaseModel):
    humidity_entity: str | None = None
    temp_entity: str | None = None
    humidity_max: float | None = None


def _drybox_out(loc) -> dict:
    return {"id": loc.id, "name": loc.name, "kind": loc.kind, "humidity_entity": loc.humidity_entity, "temp_entity": loc.temp_entity,
            "humidity_max": loc.humidity_max, "humidity": loc.humidity, "temperature": loc.temperature,
            "sensor_at": services._aware(loc.sensor_at).isoformat() if loc.sensor_at else None,
            "too_humid": bool(loc.humidity_max and loc.humidity is not None and loc.humidity > loc.humidity_max)}


@router.get("/drybox")
def dryboxes(_: Principal = Depends(viewer), db: Session = Depends(get_db)):
    from sqlalchemy import or_
    locs = db.scalars(select(Location).where(or_(Location.humidity_entity.is_not(None), Location.temp_entity.is_not(None)))
                      .order_by(Location.sort, Location.name))
    return [_drybox_out(x) for x in locs]


@router.put("/locations/{lid}/sensors")
async def set_sensors(lid: int, body: SensorIn, p: Principal = Depends(editor)):
    from .. import ha_api
    from ..db import SessionLocal
    with SessionLocal() as db:
        loc = db.get(Location, lid) or _404()
        loc.humidity_entity = (body.humidity_entity or "").strip() or None
        loc.temp_entity = (body.temp_entity or "").strip() or None
        loc.humidity_max = body.humidity_max if body.humidity_max else None
        loc.humid_alerted = False
        db.commit()
    await run_in_threadpool(ha_api.poll_dryboxes)
    with SessionLocal() as db:
        return _drybox_out(db.get(Location, lid))


@router.get("/ha/sensors")
async def ha_sensors(_: Principal = Depends(editor)):
    from .. import ha_api
    if not ha_api.configured():
        return {"configured": False, "sensors": []}
    try:
        return {"configured": True, "sensors": await run_in_threadpool(ha_api.sensors)}
    except ha_api.HAError as e:
        raise HTTPException(502, str(e))


@router.post("/ha/test")
async def ha_test(_: Principal = Depends(admin)):
    from .. import ha_api
    try:
        return await run_in_threadpool(ha_api.test)
    except ha_api.HAError as e:
        return {"ok": False, "message": str(e)}


@router.delete("/locations/{lid}")
def delete_location(lid: int, p: Principal = Depends(admin), db: Session = Depends(get_db)):
    loc = db.get(Location, lid) or _404()
    from .. import audit
    t = audit.trash(db, "location", loc, p.name)
    for child in db.scalars(select(Location).where(Location.parent_id == lid)):
        child.parent_id = None        # sublocaties worden zelfstandige locaties
    db.delete(loc)
    db.commit()
    return {"ok": True, "trash_id": t.id}


# ---------------- productafbeelding per filament (upload of link, bv. uit de Bambu Lab-webshop)
import ipaddress  # noqa: E402
import secrets  # noqa: E402
import socket  # noqa: E402
import urllib.parse  # noqa: E402
import urllib.request  # noqa: E402

from fastapi import File, UploadFile  # noqa: E402
from fastapi.concurrency import run_in_threadpool  # noqa: E402

from ..config import settings as _cfg  # noqa: E402

MEDIA_DIR = _cfg.data_dir / "media" / "filaments"
MAX_IMAGE = 8 * 1024 * 1024


def _image_ext(data: bytes) -> str | None:
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    return None


def _store_image(db: Session, f: Filament, data: bytes, source: str = "upload") -> dict:
    ext = _image_ext(data)
    if not ext:
        raise HTTPException(400, "Geen geldige afbeelding (jpg, png, webp of gif)")
    if len(data) > MAX_IMAGE:
        raise HTTPException(413, "Afbeelding is groter dan 8 MB")
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    name = f"{f.id}-{secrets.token_hex(6)}.{ext}"
    (MEDIA_DIR / name).write_bytes(data)
    if f.image and (MEDIA_DIR / f.image).exists():
        (MEDIA_DIR / f.image).unlink()
    f.image = name
    f.image_source = source
    f.image_match = None
    db.commit()
    for s in f.spools:
        events.spool_changed(s.id)
    return services.filament_out(f)


def _download(url: str) -> bytes:
    u = urllib.parse.urlparse(url.strip())
    if u.scheme not in ("http", "https") or not u.hostname:
        raise HTTPException(400, "Alleen http(s)-links")
    try:
        for info in socket.getaddrinfo(u.hostname, None):
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
                raise HTTPException(400, "Links naar het eigen netwerk zijn niet toegestaan")
    except socket.gaierror:
        raise HTTPException(400, "Website niet gevonden")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 Filamentvoorraad", "Accept": "image/*"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            data = r.read(MAX_IMAGE + 1)
    except Exception as e:
        raise HTTPException(400, f"Downloaden mislukt: {e}")
    return data


@router.post("/filaments/{fid}/image")
async def upload_image(fid: int, file: UploadFile = File(...), _: Principal = Depends(editor),
                       db: Session = Depends(get_db)):
    f = db.get(Filament, fid) or _404()
    data = await file.read(MAX_IMAGE + 1)
    return _store_image(db, f, data)


@router.post("/filaments/{fid}/image-url")
async def image_from_url(fid: int, body: dict, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    f = db.get(Filament, fid) or _404()
    data = await run_in_threadpool(_download, str(body.get("url") or ""))
    return _store_image(db, f, data, "url")


@router.delete("/filaments/{fid}/image")
def delete_image(fid: int, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    f = db.get(Filament, fid) or _404()
    if f.image and (MEDIA_DIR / f.image).exists():
        (MEDIA_DIR / f.image).unlink()
    f.image = None
    f.image_source = None
    f.image_match = None
    f.image_checked_at = None
    db.commit()
    return services.filament_out(f)


@router.post("/filaments/{fid}/image-auto")
async def image_auto(fid: int, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    """Productfoto opnieuw automatisch zoeken in de Bambu Lab-webshop (vervangt een handmatige foto)."""
    from .. import stockimages
    f = db.get(Filament, fid) or _404()
    if not stockimages.is_bambu(f):
        raise HTTPException(400, "Automatisch zoeken kan alleen voor Bambu Lab-filament")
    if f.image_source in ("upload", "url"):
        f.image_source = None
        db.commit()
    try:
        result = await run_in_threadpool(stockimages.process, fid, True)
    except Exception as e:
        raise HTTPException(502, f"Webshop niet bereikbaar: {e}")
    db.expire_all()
    return {"result": result, "filament": services.filament_out(db.get(Filament, fid))}


@router.get("/images/status")
def images_status(_: Principal = Depends(viewer)):
    from .. import stockimages
    return {**stockimages.worker.status, "store": stockimages.store_url()}


@router.post("/images/refresh")
def images_refresh(body: dict | None = None, _: Principal = Depends(editor)):
    from .. import appsettings as _as, stockimages
    if _as.get("filament_display") != "image":
        raise HTTPException(400, "Zet eerst Weergave op 'Productafbeelding'")
    n = stockimages.worker.add_all(force=bool((body or {}).get("force")))
    return {"queued": n}
