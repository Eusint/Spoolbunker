"""Weegschaal-API v1 (/api/v1/...) voor de FV Scale.

De FV Scale is onze aangepaste versie van de open-source SpoolmanScale-firmware (ESP32-S3 + NFC +
weegcel) die rechtstreeks met Filamentvoorraad praat. De API volgt de opbouw die die firmware
verwacht, zodat de firmware zelf zo weinig mogelijk aangepast hoeft te worden.
Inloggen met een API-token van Filamentvoorraad (X-API-Key of Bearer).

Koppeling met de rest van de app:
- extra.tag (NFC-UID of Bambu tray-UUID) <-> Spool.external_id, dus dezelfde rol wordt ook in de AMS herkend
- PUT /spool/{id}/measure en PATCH remaining_weight -> normaal gewichtsverloop, meldingen, Home Assistant
- 'archived' <-> status archief; 'location' (naam) <-> locaties
"""
import json
import re

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import appsettings, colors, events, notify, services
from ..auth import Principal, require
from ..db import get_db
from ..models import ExtraField, Filament, Location, Manufacturer, Scale, Spool, utcnow
from ..version import __version__

router = APIRouter(prefix="/api/v1", tags=["weegschaal-api"])
viewer, editor = require("viewer"), require("editor")
SPOOLMAN_VERSION = "0.23.0"


# ------------------------------------------------------------------ hulpfuncties
def _iso(dt):
    return services._iso(dt)


def _hex_out(h: str | None) -> str | None:
    return (h or "").lstrip("#").upper() or None


def _hex_in(h: str | None) -> str | None:
    if not h:
        return None
    h = h.strip().lstrip("#")
    return f"#{h[:6].lower()}" if re.fullmatch(r"[0-9a-fA-F]{6}([0-9a-fA-F]{2})?", h) else None


def _extra(obj) -> dict:
    try:
        d = json.loads(obj.extra or "{}")
        return d if isinstance(d, dict) else {}
    except (ValueError, TypeError):
        return {}


def _unquote(v) -> str:
    """Extra-velden zijn JSON-tekst: '"abc"' -> 'abc'."""
    if v is None:
        return ""
    try:
        x = json.loads(v)
        return x if isinstance(x, str) else str(x)
    except (ValueError, TypeError):
        return str(v)


def _match(value: str | None, term: str) -> bool:
    """Spoolman-filter: deelmatch zonder hoofdletters; "tussen aanhalingstekens" = exact; komma = OF."""
    value = (value or "").lower()
    for t in term.split(","):
        t = t.strip()
        if len(t) >= 2 and t[0] == t[-1] == '"':
            if value == t[1:-1].lower():
                return True
        elif t.lower() in value:
            return True
    return False


def _is_scale(ua: str) -> bool:
    ua = (ua or "").lower()
    return "fvscale" in ua or "spoolmanscale" in ua


def _actor(p: Principal, request: Request) -> tuple[str, str]:
    ua = request.headers.get("user-agent", "")
    is_scale = _is_scale(ua)
    return (f"{p.name} ({ua.split(' ')[0]})" if is_scale else p.name), ("weegschaal" if is_scale else "spoolman-api")


def _touch_scale(db: Session, p: Principal, request: Request, gross: float | None = None) -> Scale | None:
    """Laat een FV Scale zien op de pagina Weegschalen (online, laatste gewicht)."""
    ua = request.headers.get("user-agent", "")
    if not _is_scale(ua):
        return None
    key = "fvscale-" + re.sub(r"[^a-z0-9]+", "-", p.name.replace("token:", "").lower()).strip("-")
    sc = services.get_or_create_scale(db, key[:64])
    if not sc.name or sc.name == sc.key:
        sc.name = f"FV Scale ({p.name.replace('token:', '')})"
    sc.last_seen_at = utcnow()
    if gross is not None:
        sc.last_weight = round(gross, 1)
        sc.last_stable = True
    db.commit()
    events.scale_changed(sc.key)
    return sc


def _resolve_armed(db: Session, spool: Spool) -> None:
    """Stond deze rol klaar om gewogen te worden (bv. na een AMS-wissel)? Dan is dat nu gebeurd."""
    from .. import scalelink
    scalelink.weighed(db, spool)


# ------------------------------------------------------------------ serialisatie (Spoolman-schema)
def vendor_json(m: Manufacturer) -> dict:
    return {"id": m.id, "registered": _iso(m.created_at) or "2025-01-01T00:00:00+00:00", "name": m.name,
            "empty_spool_weight": m.empty_spool_weight, "external_id": None, "comment": m.website, "extra": _extra(m)}


def filament_json(f: Filament) -> dict:
    vat = float(appsettings.get("vat_rate"))
    price = services.pricing.incl(f.price_excl, vat)
    return {
        "id": f.id, "registered": _iso(f.created_at), "name": f.name, "vendor": vendor_json(f.manufacturer),
        "material": f.material, "price": round(price, 2) if price is not None else None,
        "density": f.density or services.MATERIAL_DENSITY.get(f.material, 1.24), "diameter": f.diameter,
        "weight": f.net_weight, "spool_weight": f.spool_weight, "article_number": f.article_number,
        "comment": f.notes, "settings_extruder_temp": f.nozzle_temp, "settings_bed_temp": f.bed_temp,
        "color_hex": _hex_out(f.color_hex),
        "multi_color_hexes": ",".join(_hex_out(c) for c in services.colors_of(f)) if (f.color_mode or "single") != "single" else None,
        "multi_color_direction": ("coaxial" if f.color_mode == "dual" else "longitudinal") if (f.color_mode or "single") != "single" else None,
        "external_id": f.bambu_info_idx, "extra": _extra(f),
    }


def _length_mm(grams: float, f: Filament) -> float:
    d = f.diameter or 1.75
    rho = f.density or 1.24
    area = 3.14159265 * (d / 2) ** 2
    return round((grams / rho) * 1000 / area, 1) if area else 0.0


def spool_json(s: Spool) -> dict:
    f = s.filament
    extra = _extra(s)
    if s.external_id and "tag" not in extra:
        extra["tag"] = json.dumps(s.external_id)
    used = max(0.0, (s.initial_weight or 0) - (s.remaining_weight or 0))
    vat = s.vat_rate if s.vat_rate is not None else float(appsettings.get("vat_rate"))
    price = services.pricing.incl(s.price_excl, vat)
    return {
        "id": s.id, "registered": _iso(s.created_at), "first_used": _iso(s.opened_at), "last_used": _iso(s.last_used_at),
        "filament": filament_json(f), "price": round(price, 2) if price is not None else None,
        "remaining_weight": round(s.remaining_weight, 1), "initial_weight": s.initial_weight,
        "spool_weight": services.tare_for(s), "used_weight": round(used, 1),
        "remaining_length": _length_mm(s.remaining_weight, f), "used_length": _length_mm(used, f),
        "location": s.location.name if s.location else None, "lot_nr": s.lot_nr, "comment": s.notes,
        "archived": s.status == "archief", "extra": extra,
    }


def field_json(x: ExtraField) -> dict:
    return {"name": x.name, "key": x.key, "entity_type": x.entity_type, "field_type": x.field_type,
            "default_value": x.default_value, "order": x.order, "unit": x.unit, "choices": None, "multi_choice": None}


def _list(resp: Response, items: list, request: Request) -> list:
    """Sorteren, pagineren en X-Total-Count zoals Spoolman."""
    q = request.query_params
    sort = q.get("sort")
    if sort:
        for part in reversed(sort.split(",")):
            k, _, d = part.partition(":")
            def key(x, k=k):
                v = x
                for seg in k.split("."):
                    v = v.get(seg) if isinstance(v, dict) else None
                return (v is None, v if not isinstance(v, dict) else 0)
            items.sort(key=key, reverse=(d.lower() == "desc"))
    resp.headers["X-Total-Count"] = str(len(items))
    offset = int(q.get("offset") or 0)
    limit = q.get("limit")
    items = items[offset:]
    if limit not in (None, "", "-1"):
        items = items[: int(limit)]
    return items


# ------------------------------------------------------------------ systeem
@router.get("/health")
def health():
    return {"status": "healthy"}


@router.get("/info")
def info():
    return {"version": SPOOLMAN_VERSION, "debug_mode": False, "automatic_backups": True, "data_dir": "",
            "logs_dir": "", "backups_dir": "", "db_type": "sqlite", "git_commit": None, "build_date": None,
            "server": {"name": "Filamentvoorraad", "version": __version__}}


@router.get("/setting/{key}")
def setting(key: str, _: Principal = Depends(viewer)):
    values = {"currency": appsettings.get("currency") or "EUR", "base_url": ""}
    return {"value": json.dumps(values.get(key, "")), "is_set": key in values, "type": "string"}


@router.get("/external/{kind}")
@router.get("/external/{kind}/search")
def external(kind: str, _: Principal = Depends(viewer)):
    return []   # geen externe filamentdatabase; de weegschaal valt dan terug op handmatige keuze


# ------------------------------------------------------------------ velden
@router.get("/field/{entity}")
def fields(entity: str, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    return [field_json(x) for x in db.scalars(select(ExtraField).where(ExtraField.entity_type == entity)
                                               .order_by(ExtraField.order, ExtraField.key))]


@router.post("/field/{entity}/{key}")
def create_field(entity: str, key: str, body: dict = Body(default={}), _: Principal = Depends(editor),
                 db: Session = Depends(get_db)):
    if entity not in ("spool", "filament", "vendor"):
        raise HTTPException(400, "Onbekend type")
    x = db.scalar(select(ExtraField).where(ExtraField.entity_type == entity, ExtraField.key == key))
    if not x:
        x = ExtraField(entity_type=entity, key=key)
        db.add(x)
    x.name = body.get("name") or key
    x.field_type = body.get("field_type") or "text"
    x.default_value = body.get("default_value")
    x.unit = body.get("unit")
    x.order = int(body.get("order") or 0)
    db.commit()
    return [field_json(y) for y in db.scalars(select(ExtraField).where(ExtraField.entity_type == entity))]


@router.delete("/field/{entity}/{key}")
def delete_field(entity: str, key: str, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    x = db.scalar(select(ExtraField).where(ExtraField.entity_type == entity, ExtraField.key == key))
    if x:
        db.delete(x)
        db.commit()
    return []


# ------------------------------------------------------------------ locaties
@router.get("/location")
def locations(_: Principal = Depends(viewer), db: Session = Depends(get_db)):
    return [l.name for l in db.scalars(select(Location).where(Location.kind.in_(("opslag", "droogbox")))
                                        .order_by(Location.sort, Location.name))]


def _location_id(db: Session, name: str | None) -> int | None:
    if not name:
        return None
    loc = db.scalar(select(Location).where(func.lower(Location.name) == name.strip().lower()))
    if not loc:
        loc = Location(name=name.strip(), kind="opslag", sort=50)
        db.add(loc)
        db.flush()
    return loc.id


# ------------------------------------------------------------------ fabrikanten (vendor)
@router.get("/vendor")
def vendors(request: Request, response: Response, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    q = request.query_params
    items = [vendor_json(m) for m in db.scalars(select(Manufacturer).order_by(Manufacturer.name))]
    if q.get("name"):
        items = [v for v in items if _match(v["name"], q["name"])]
    return _list(response, items, request)


@router.get("/vendor/{vid}")
def vendor(vid: int, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    m = db.get(Manufacturer, vid)
    if not m:
        raise HTTPException(404, "Vendor not found")
    return vendor_json(m)


@router.post("/vendor")
def create_vendor(body: dict = Body(...), _: Principal = Depends(editor), db: Session = Depends(get_db)):
    m = services.get_or_create_manufacturer(db, body.get("name") or "Onbekend", body.get("empty_spool_weight"))
    if body.get("extra"):
        m.extra = json.dumps({**_extra(m), **body["extra"]})
    db.commit()
    return vendor_json(m)


@router.patch("/vendor/{vid}")
def patch_vendor(vid: int, body: dict = Body(...), _: Principal = Depends(editor), db: Session = Depends(get_db)):
    m = db.get(Manufacturer, vid)
    if not m:
        raise HTTPException(404, "Vendor not found")
    if "name" in body and body["name"]:
        m.name = body["name"]
    if "empty_spool_weight" in body:
        m.empty_spool_weight = body["empty_spool_weight"]
    if isinstance(body.get("extra"), dict):
        m.extra = json.dumps({**_extra(m), **body["extra"]})
    db.commit()
    events.catalog_changed()
    return vendor_json(m)


# ------------------------------------------------------------------ filamenten
@router.get("/filament")
def filaments(request: Request, response: Response, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    q = request.query_params
    out = []
    thr = q.get("color_similarity_threshold")
    want_hex = _hex_in(q.get("color_hex"))
    for f in db.scalars(select(Filament).where(Filament.archived.is_(False))).unique():
        if q.get("name") and not _match(f.name, q["name"]):
            continue
        if q.get("material") and not _match(f.material, q["material"]):
            continue
        if q.get("vendor.name") and not _match(f.manufacturer.name, q["vendor.name"]):
            continue
        if q.get("vendor.id") and str(f.manufacturer_id) not in q["vendor.id"].split(","):
            continue
        if q.get("article_number") and not _match(f.article_number, q["article_number"]):
            continue
        if q.get("external_id") and not _match(f.bambu_info_idx, q["external_id"]):
            continue
        if want_hex:
            limit = float(thr) * 4 if thr not in (None, "") else 80
            if colors.distance(want_hex, f.color_hex) > max(limit, 1):
                continue
        out.append(filament_json(f))
    return _list(response, out, request)


@router.get("/filament/{fid}")
def filament(fid: int, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    f = db.get(Filament, fid)
    if not f:
        raise HTTPException(404, "Filament not found")
    return filament_json(f)


def _apply_filament(db: Session, f: Filament, body: dict) -> None:
    if "vendor_id" in body and body["vendor_id"]:
        f.manufacturer_id = int(body["vendor_id"])
    mapping = {"name": "name", "material": "material", "density": "density", "diameter": "diameter",
               "weight": "net_weight", "spool_weight": "spool_weight", "article_number": "article_number",
               "comment": "notes", "settings_extruder_temp": "nozzle_temp", "settings_bed_temp": "bed_temp",
               "external_id": "bambu_info_idx"}
    for k, attr in mapping.items():
        if k in body:
            setattr(f, attr, body[k])
    if "color_hex" in body:
        f.color_hex = _hex_in(body["color_hex"]) or f.color_hex or "#888888"
    if body.get("multi_color_hexes"):
        hexes = [_hex_in(x) for x in str(body["multi_color_hexes"]).split(",")]
        mode = "dual" if body.get("multi_color_direction") == "coaxial" else "multi"
        services.set_colors(f, mode, [h for h in hexes if h])
    if "price" in body and body["price"] is not None:
        f.price_excl = round(float(body["price"]) / (1 + float(appsettings.get("vat_rate")) / 100), 4)
    if isinstance(body.get("extra"), dict):
        f.extra = json.dumps({**_extra(f), **body["extra"]})


@router.post("/filament")
def create_filament(body: dict = Body(...), _: Principal = Depends(editor), db: Session = Depends(get_db)):
    if not body.get("vendor_id"):
        body["vendor_id"] = services.get_or_create_manufacturer(db, "Onbekend").id
    f = Filament(material=body.get("material") or "PLA", name=body.get("name") or "Onbekend", color_hex="#888888",
                 manufacturer_id=int(body["vendor_id"]), net_weight=body.get("weight") or 1000)
    db.add(f)
    _apply_filament(db, f, body)
    if not f.density:
        f.density = services.MATERIAL_DENSITY.get(f.material)
    db.commit()
    db.refresh(f)
    events.catalog_changed()
    return filament_json(f)


@router.patch("/filament/{fid}")
def patch_filament(fid: int, body: dict = Body(...), _: Principal = Depends(editor), db: Session = Depends(get_db)):
    f = db.get(Filament, fid)
    if not f:
        raise HTTPException(404, "Filament not found")
    _apply_filament(db, f, body)
    db.commit()
    db.refresh(f)
    for s in f.spools:
        events.spool_changed(s.id)
    events.catalog_changed()
    return filament_json(f)


# ------------------------------------------------------------------ rollen
def _spool(db: Session, sid: int) -> Spool:
    s = db.get(Spool, sid)
    if not s:
        raise HTTPException(404, "Spool not found")
    return s


@router.get("/spool")
def spools(request: Request, response: Response, p: Principal = Depends(viewer), db: Session = Depends(get_db)):
    q = request.query_params
    _touch_scale(db, p, request)
    allow_archived = str(q.get("allow_archived", "false")).lower() == "true"
    stmt = select(Spool)
    if not allow_archived:
        stmt = stmt.where(Spool.status != "archief")
    extra_filters = {k[6:]: v for k, v in q.items() if k.startswith("extra.") and v}
    out = []
    for s in db.scalars(stmt.order_by(Spool.id)).unique():
        f = s.filament
        if q.get("filament.id") and str(f.id) not in q["filament.id"].split(","):
            continue
        if q.get("filament_id") and str(f.id) not in q["filament_id"].split(","):
            continue
        if q.get("filament.name") and not _match(f.name, q["filament.name"]):
            continue
        if q.get("filament.material") and not _match(f.material, q["filament.material"]):
            continue
        if q.get("filament.vendor.name") and not _match(f.manufacturer.name, q["filament.vendor.name"]):
            continue
        if q.get("location") and not _match(s.location.name if s.location else "", q["location"]):
            continue
        if q.get("lot_nr") and not _match(s.lot_nr, q["lot_nr"]):
            continue
        j = spool_json(s)
        if extra_filters and not all(_match(_unquote(j["extra"].get(k)), v) for k, v in extra_filters.items()):
            continue
        out.append(j)
    return _list(response, out, request)


@router.get("/spool/{sid}")
def spool(sid: int, request: Request, p: Principal = Depends(viewer), db: Session = Depends(get_db)):
    _touch_scale(db, p, request)
    return spool_json(_spool(db, sid))


def _apply_extra(s: Spool, extra: dict) -> None:
    cur = _extra(s)
    cur.update(extra)
    if "tag" in extra:   # NFC-UID / Bambu tray-UUID: zelfde sleutel als de AMS-koppeling
        tag = _unquote(extra["tag"]).strip()
        s.external_id = tag or None
        if not tag:
            cur.pop("tag", None)
    s.extra = json.dumps(cur)


@router.post("/spool")
def create_spool(request: Request, body: dict = Body(...), p: Principal = Depends(editor),
                 db: Session = Depends(get_db)):
    actor, _src = _actor(p, request)
    fid = body.get("filament_id")
    f = db.get(Filament, int(fid)) if fid else None
    if not f:
        raise HTTPException(400, "filament_id ontbreekt of bestaat niet")
    initial = body.get("initial_weight") or f.net_weight
    remaining = body.get("remaining_weight")
    if remaining is None and body.get("used_weight") is not None:
        remaining = initial - float(body["used_weight"])
    data = {"filament_id": f.id, "net_weight": initial, "remaining_weight": remaining,
            "spool_tare_override": body.get("spool_weight"), "location_id": _location_id(db, body.get("location")),
            "lot_nr": body.get("lot_nr"), "notes": body.get("comment")}
    if body.get("price") is not None:
        data.update(price=body["price"], prices_include_vat=True)
    s = services.quick_add(db, data, actor)[0]
    if isinstance(body.get("extra"), dict):
        _apply_extra(s, body["extra"])
        db.commit()
    _touch_scale(db, p, request)
    return spool_json(s)


@router.patch("/spool/{sid}")
def patch_spool(sid: int, request: Request, body: dict = Body(...), p: Principal = Depends(editor),
                db: Session = Depends(get_db)):
    s = _spool(db, sid)
    actor, src = _actor(p, request)
    old_fid = s.filament_id
    # eerst de 'stille' velden
    if "initial_weight" in body and body["initial_weight"]:
        s.initial_weight = float(body["initial_weight"])
    if "spool_weight" in body:
        s.spool_weight = body["spool_weight"]
    if "filament_id" in body and body["filament_id"] and db.get(Filament, int(body["filament_id"])):
        s.filament_id = int(body["filament_id"])
    if "lot_nr" in body:
        s.lot_nr = body["lot_nr"]
    if "comment" in body:
        s.notes = body["comment"]
    if "price" in body and body["price"] is not None:
        vat = s.vat_rate if s.vat_rate is not None else float(appsettings.get("vat_rate"))
        s.price_excl = round(float(body["price"]) / (1 + vat / 100), 4)
        s.vat_rate = vat
    if isinstance(body.get("extra"), dict):
        _apply_extra(s, body["extra"])
    db.commit()
    if "location" in body:
        services.move_spool(db, s, _location_id(db, body["location"]), actor)
    # gewicht
    new_remaining = None
    if body.get("remaining_weight") is not None:
        new_remaining = float(body["remaining_weight"])
    elif body.get("used_weight") is not None:
        new_remaining = s.initial_weight - float(body["used_weight"])
    if new_remaining is not None and abs(new_remaining - s.remaining_weight) >= 0.05:
        services.set_remaining(db, s, new_remaining, src, actor,
                               "via FV Scale" if src == "weegschaal" else "via weegschaal-API")
        _resolve_armed(db, s)
    # archiveren
    if "archived" in body:
        if body["archived"] and s.status != "archief":
            s.status = "archief"
        elif not body["archived"] and s.status == "archief":
            s.status = "leeg" if s.remaining_weight <= 0.5 else ("open" if s.remaining_weight < s.initial_weight - 0.5 else "nieuw")
        db.commit()
    db.refresh(s)
    events.spool_changed(s.id)
    services.after_spool_change(db, s, old_fid)
    _touch_scale(db, p, request)
    return spool_json(s)


@router.put("/spool/{sid}/measure")
def measure(sid: int, request: Request, body: dict = Body(...), p: Principal = Depends(editor),
            db: Session = Depends(get_db)):
    """Bruto gewicht (rol + spoel) -> restgewicht. Zoals Spoolman's measure-endpoint."""
    s = _spool(db, sid)
    if body.get("weight") is None:
        raise HTTPException(422, "weight ontbreekt")
    gross = float(body["weight"])
    actor, src = _actor(p, request)
    services.apply_gross_weight(db, s, gross, src, actor)
    sc = _touch_scale(db, p, request, gross)
    _resolve_armed(db, s)
    if sc:
        sc.last_result = f"Rol #{s.id} gewogen: {s.remaining_weight:.0f} g over"
        db.commit()
        notify.send(db, "scale_weighed", f"{services.spool_label(s)} gewogen",
                    f"{s.remaining_weight:.0f} g filament over (bruto {gross:.0f} g).",
                    data={"spool_id": s.id, "remaining_weight": s.remaining_weight, "scale": sc.key})
    return spool_json(s)


@router.post("/spool/{sid}/use")
@router.put("/spool/{sid}/use")
def use(sid: int, request: Request, body: dict = Body(...), p: Principal = Depends(editor),
        db: Session = Depends(get_db)):
    s = _spool(db, sid)
    actor, src = _actor(p, request)
    grams = body.get("use_weight")
    if grams is None and body.get("use_length") is not None:
        f = s.filament
        area = 3.14159265 * ((f.diameter or 1.75) / 2) ** 2
        grams = float(body["use_length"]) * area / 1000 * (f.density or 1.24)
    if grams is None:
        raise HTTPException(422, "use_weight of use_length nodig")
    services.use_grams(db, s, float(grams), src, actor)
    return spool_json(s)
