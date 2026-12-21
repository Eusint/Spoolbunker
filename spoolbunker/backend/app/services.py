"""Bedrijfslogica, gedeeld door REST-API, MQTT-bridge en printerkoppeling."""
import threading
import time
from collections import deque
from datetime import timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session, object_session

from . import appsettings, colors, events, notify, pricing
from .config import settings
from .models import Filament, Location, Manufacturer, PrinterTray, Scale, Spool, UsageEvent, User, utcnow

ACTIVE_STATUSES = ("nieuw", "open")

MATERIAL_DENSITY = {
    "PLA": 1.24, "PLA Basic": 1.24, "PLA+": 1.24, "PLA Silk": 1.24, "PLA Matte": 1.24, "PETG": 1.27,
    "PETG HF": 1.27, "ABS": 1.04, "ASA": 1.07, "TPU": 1.21, "PA": 1.14, "PA-CF": 1.2, "PC": 1.2,
    "PETG-CF": 1.3, "PLA-CF": 1.3, "PVA": 1.23, "HIPS": 1.04, "Support": 1.24,
}
MATERIALS = list(MATERIAL_DENSITY.keys())


def almost_empty_g() -> float:
    return float(appsettings.get("almost_empty_g") or 150)


# ---------------------------------------------------------------- serialisatie
def _aware(dt):
    return dt if dt is None or dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _iso(dt):
    return _aware(dt).isoformat() if dt else None


def colors_of(f: Filament) -> list[str]:
    """Alle kleuren van een filament; minstens de hoofdkleur."""
    import json as _json
    try:
        lst = [c for c in _json.loads(f.color_hexes or "[]") if isinstance(c, str) and c.startswith("#")]
    except ValueError:
        lst = []
    if (f.color_mode or "single") == "single" or not lst:
        return [f.color_hex or "#888888"]
    return lst[:8]


def set_colors(f: Filament, mode: str | None, hexes: list | None) -> None:
    import json as _json
    import re as _re
    mode = mode if mode in ("single", "dual", "gradient", "multi") else "single"
    clean = []
    for h in hexes or []:
        h = str(h).strip()
        h = h if h.startswith("#") else "#" + h
        if _re.fullmatch(r"#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?", h):
            clean.append(h[:7].lower())
    if mode != "single" and len(clean) < 2:
        mode = "single"
    f.color_mode = mode
    f.color_hexes = _json.dumps(clean[:8] if mode != "single" else [])
    if clean:
        f.color_hex = clean[0]


def tare_for(spool: Spool) -> float:
    if spool.spool_weight is not None:
        return spool.spool_weight
    f = spool.filament
    if f.spool_weight is not None:
        return f.spool_weight
    if f.manufacturer and f.manufacturer.empty_spool_weight is not None:
        return f.manufacturer.empty_spool_weight
    return 0.0


def manufacturer_out(m: Manufacturer) -> dict:
    return {"id": m.id, "name": m.name, "empty_spool_weight": m.empty_spool_weight, "website": m.website}


def filament_out(f: Filament, stock: dict | None = None) -> dict:
    vat = float(appsettings.get("vat_rate"))
    d = {
        "id": f.id, "manufacturer_id": f.manufacturer_id,
        "manufacturer": f.manufacturer.name if f.manufacturer else None,
        "material": f.material, "name": f.name, "color_hex": f.color_hex, "diameter": f.diameter,
        "density": f.density, "net_weight": f.net_weight, "spool_weight": f.spool_weight,
        "nozzle_temp": f.nozzle_temp, "bed_temp": f.bed_temp,
        "price_excl": pricing.r2(f.price_excl), "price_incl": pricing.r2(pricing.incl(f.price_excl, vat)),
        "article_number": f.article_number, "bambu_info_idx": f.bambu_info_idx,
        "category_id": f.category_id, "category_manual": bool(f.category_manual),
        "rating": f.rating, "print_speed": f.print_speed, "print_notes": f.print_notes,
        "shop_url": f.shop_url, "shop_price": f.shop_price, "shop_compare_price": f.shop_compare_price,
        "min_stock": f.min_stock, "target_stock": f.target_stock or 0, "default_spool_kind": f.default_spool_kind, "min_stock_mode": f.min_stock_mode or "alle",
        "low_stock_alerted": f.low_stock_alerted, "notes": f.notes, "archived": f.archived,
        "label": f"{f.manufacturer.name if f.manufacturer else ''} {f.material} {f.name}".strip(),
        "color_mode": f.color_mode or "single", "color_hexes": colors_of(f),
        "image_url": f"media/filaments/{f.image}" if f.image else None,
        "image_source": f.image_source, "image_match": f.image_match,
    }
    if stock is not None:
        d.update(stock)
        cnt = stock.get("count_new", 0) + (stock.get("count_open", 0) if d["min_stock_mode"] == "alle" else 0)
        d["stock_count"] = cnt
        d["below_min"] = bool(f.min_stock and cnt < f.min_stock)
        d["to_target"] = max(0, max(f.target_stock or 0, f.min_stock or 0) - cnt) if f.min_stock else 0
    return d


def main_location(db: Session | None, loc: Location | None) -> Location | None:
    if not loc:
        return None
    if loc.parent_id:
        sess = db or object_session(loc)
        parent = sess.get(Location, loc.parent_id) if sess else None
        return parent or loc
    return loc


def location_out(loc: Location | None) -> dict | None:
    if not loc:
        return None
    sess = object_session(loc)
    main = main_location(sess, loc)
    owner_id = main.owner_user_id if main else None
    owner = sess.get(User, owner_id) if (sess and owner_id) else None
    path = f"{main.name} › {loc.name}" if main is not loc else loc.name
    return {"id": loc.id, "name": loc.name, "kind": loc.kind, "printer_id": loc.printer_id,
            "slot": loc.slot, "sort": loc.sort, "parent_id": loc.parent_id, "path": path,
            "main_id": main.id if main else loc.id, "owner_user_id": owner_id,
            "owner": (owner.display_name or owner.username) if owner else None}


def location_ids(db: Session, location_id: int) -> list[int]:
    """Locatie plus sublocaties."""
    return [location_id] + list(db.scalars(select(Location.id).where(Location.parent_id == location_id)))


def assert_owner(db: Session, p, location_id: int | None) -> None:
    """Voorraad in een hoofdlocatie met eigenaar mag alleen door die eigenaar of een beheerder worden gewijzigd."""
    if not location_id or p is None or getattr(p, "is_token", False) or p.role == "admin":
        return
    main = main_location(db, db.get(Location, location_id))
    if main and main.owner_user_id and main.owner_user_id != p.user_id:
        owner = db.get(User, main.owner_user_id)
        from fastapi import HTTPException
        raise HTTPException(403, f"{main.name} is van {(owner.display_name or owner.username) if owner else 'iemand anders'}; "
                                 "alleen de eigenaar of een beheerder kan hier iets wijzigen")


SPOOL_KINDS = {"refill": "Refill", "herbruikbaar": "Herbruikbare spoel", "vast": "Vaste spoel"}


def spool_out(s: Spool) -> dict:
    f = s.filament
    pct = round(100 * s.remaining_weight / s.initial_weight, 1) if s.initial_weight else 0
    vat = s.vat_rate if s.vat_rate is not None else float(appsettings.get("vat_rate"))
    kg = (s.initial_weight or 1000) / 1000
    pe = s.price_excl
    frac = (s.remaining_weight / s.initial_weight) if s.initial_weight else 0
    return {
        "id": s.id, "filament_id": s.filament_id, "filament": filament_out(f),
        "location_id": s.location_id, "location": location_out(s.location),
        "previous_location_id": s.previous_location_id,
        "status": s.status, "initial_weight": s.initial_weight,
        "remaining_weight": round(s.remaining_weight, 1), "remaining_pct": pct,
        "spool_weight": s.spool_weight, "tare": tare_for(s),
        "spool_kind": s.spool_kind, "spool_kind_nl": SPOOL_KINDS.get(s.spool_kind or ""),
        "gross_weight": round(s.remaining_weight + tare_for(s), 1),
        "lot_nr": s.lot_nr, "external_id": s.external_id, "notes": s.notes,
        "article_number": s.article_number, "article_code": s.article_number or f.article_number,
        "price_excl": pricing.r2(pe), "price_incl": pricing.r2(pricing.incl(pe, vat)), "vat_rate": vat,
        "list_price_excl": pricing.r2(s.list_price_excl), "discount_excl": pricing.r2(s.discount_excl),
        "shipping_excl": pricing.r2(s.shipping_excl),
        "per_kg_excl": pricing.r2(pe / kg) if pe is not None and kg else None,
        "per_kg_incl": pricing.r2(pricing.incl(pe, vat) / kg) if pe is not None and kg else None,
        "value_excl": pricing.r2(pe * frac) if pe is not None else None,
        "value_incl": pricing.r2(pricing.incl(pe, vat) * frac) if pe is not None else None,
        "supplier": s.supplier, "order_ref": s.order_ref, "purchased_at": _iso(s.purchased_at),
        "created_at": _iso(s.created_at), "opened_at": _iso(s.opened_at),
        "last_used_at": _iso(s.last_used_at), "emptied_at": _iso(s.emptied_at),
        "almost_empty": s.status in ACTIVE_STATUSES and s.remaining_weight < almost_empty_g(),
        "open_days": (utcnow() - _aware(s.opened_at)).days if s.opened_at and s.status == "open" else None,
        **_spool_links(s),
    }


def _spool_links(s: Spool) -> dict:
    """Reserveringen en uitlenen bij een rol."""
    sess = object_session(s)
    if not sess:
        return {"reservations": [], "loan": None}
    from .models import Loan, Reservation
    res = [{"id": r.id, "project": r.project, "grams": r.grams, "by": r.reserved_by, "until": _iso(r.until)}
           for r in sess.scalars(select(Reservation).where(Reservation.spool_id == s.id))]
    ln = sess.scalar(select(Loan).where(Loan.spool_id == s.id, Loan.returned_at.is_(None)).limit(1))
    loan = {"id": ln.id, "direction": ln.direction, "person": ln.person, "due_at": _iso(ln.due_at)} if ln else None
    return {"reservations": res, "loan": loan}


def usage_out(e: UsageEvent) -> dict:
    return {"id": e.id, "spool_id": e.spool_id, "delta": round(e.delta, 1),
            "weight_after": round(e.weight_after, 1), "source": e.source, "actor": e.actor,
            "note": e.note, "created_at": _iso(e.created_at)}


def scale_out(s: Scale) -> dict:
    from .scalelink import hub
    connected = hub.connected(s.id)
    online = connected or bool(s.last_seen_at and (utcnow() - _aware(s.last_seen_at)).total_seconds() < 90)
    return {"id": s.id, "key": s.key, "name": s.name or s.key, "kind": s.kind or "esp",
            "paired": bool(s.token_id), "connected": connected, "online": online,
            "device_id": s.device_id, "firmware": s.firmware, "model": s.model, "ip": s.ip, "rssi": s.rssi,
            "notify_on_scale": s.notify_on_scale, "paired_at": _iso(s.paired_at),
            "last_weight": s.last_weight, "last_stable": s.last_stable, "last_seen_at": _iso(s.last_seen_at),
            "active_spool_id": s.active_spool_id, "armed_at": _iso(s.armed_at), "last_result": s.last_result}


def spool_label(s: Spool) -> str:
    return f"#{s.id} {s.filament.manufacturer.name} {s.filament.material} {s.filament.name}"


# ---------------------------------------------------------------- meldingen voorraad
def filament_count(db: Session, f: Filament) -> int:
    statuses = ("nieuw",) if f.min_stock_mode == "nieuw" else ACTIVE_STATUSES
    return db.scalar(select(func.count(Spool.id)).where(Spool.filament_id == f.id, Spool.status.in_(statuses))) or 0


def check_filament(db: Session, filament_id: int | None) -> None:
    f = db.get(Filament, filament_id) if filament_id else None
    if not f:
        return
    if not f.min_stock or f.archived:
        if f.low_stock_alerted:
            f.low_stock_alerted = False
            db.commit()
        return
    cnt = filament_count(db, f)
    label = f"{f.manufacturer.name} {f.material} {f.name}"
    target = max(f.target_stock or 0, f.min_stock)
    data = {"filament_id": f.id, "label": label, "color_hex": f.color_hex, "count": cnt, "min_stock": f.min_stock,
            "target_stock": target, "order_min": max(0, f.min_stock - cnt), "order_target": max(0, target - cnt)}
    if cnt < f.min_stock and not f.low_stock_alerted:
        f.low_stock_alerted = True
        db.commit()
        soort = "nieuwe rollen" if f.min_stock_mode == "nieuw" else "rollen"
        advies = f"Bestel minimaal {f.min_stock - cnt}"
        if target > f.min_stock:
            advies += f", om op je streefvoorraad van {target} te komen {target - cnt}"
        notify.send(db, "low_stock", f"{label} bijna op",
                    f"Nog {cnt} {soort} op voorraad, je minimum is {f.min_stock}. {advies}. Staat op de bestellijst.",
                    data=data, level="warn",
                    actions=[{"id": "open", "label": "Bekijken", "url": f"#/filamenten?f={f.id}"}])
    elif cnt >= f.min_stock and f.low_stock_alerted:
        f.low_stock_alerted = False
        db.commit()
        events.publish_event("low_stock_resolved", **data)


def check_spool(db: Session, s: Spool) -> None:
    thr = almost_empty_g()
    if s.status in ACTIVE_STATUSES and 0 < s.remaining_weight < thr and not s.almost_empty_alerted:
        s.almost_empty_alerted = True
        db.commit()
        notify.send(db, "almost_empty", f"Rol {spool_label(s)} bijna leeg",
                    f"Nog {s.remaining_weight:.0f} g over.",
                    data={"spool_id": s.id, "filament_id": s.filament_id, "remaining_weight": s.remaining_weight,
                          "color_hex": s.filament.color_hex}, level="warn",
                    actions=[{"id": "open", "label": "Bekijken", "url": f"#/voorraad?spool={s.id}"}])
    elif s.remaining_weight >= thr and s.almost_empty_alerted:
        s.almost_empty_alerted = False
        db.commit()


def after_spool_change(db: Session, s: Spool, old_filament_id: int | None = None) -> None:
    check_spool(db, s)
    check_filament(db, s.filament_id)
    if old_filament_id and old_filament_id != s.filament_id:
        check_filament(db, old_filament_id)


# ---------------------------------------------------------------- gewichtslogica
def _update_status(s: Spool) -> None:
    if s.status == "archief":
        return
    if s.remaining_weight <= 0.5:
        s.remaining_weight = 0
        if s.status != "leeg":
            s.status = "leeg"
            s.emptied_at = utcnow()
    elif s.remaining_weight < s.initial_weight - 0.5:
        if s.status != "open":
            s.status = "open"
            s.opened_at = s.opened_at or utcnow()
    elif s.status == "leeg":
        s.status = "open"


def set_remaining(db: Session, s: Spool, new_remaining: float, source: str, actor: str | None,
                  note: str | None = None) -> UsageEvent:
    new_remaining = max(0.0, round(new_remaining, 1))
    delta = new_remaining - s.remaining_weight
    was = s.status
    s.remaining_weight = new_remaining
    if delta < 0:
        s.last_used_at = utcnow()
    _update_status(s)
    ev = UsageEvent(spool_id=s.id, delta=delta, weight_after=new_remaining, source=source, actor=actor, note=note)
    db.add(ev)
    db.commit()
    events.spool_changed(s.id)
    events.publish_event("spool_weighed" if source in ("weegschaal", "correctie") else "spool_used",
                         spool_id=s.id, label=spool_label(s), delta=round(delta, 1),
                         remaining_weight=new_remaining, source=source)
    if s.status == "leeg" and was != "leeg":
        events.publish_event("spool_emptied", spool_id=s.id, label=spool_label(s))
    after_spool_change(db, s)
    return ev


def use_grams(db: Session, s: Spool, grams: float, source: str, actor: str | None, note=None):
    return set_remaining(db, s, s.remaining_weight - grams, source, actor, note)


def apply_gross_weight(db: Session, s: Spool, gross: float, source: str, actor: str | None, note=None):
    return set_remaining(db, s, gross - tare_for(s), source, actor, note or f"gewogen {gross:.0f} g bruto")


def move_spool(db: Session, s: Spool, location_id: int | None, actor: str | None = None) -> None:
    old = s.location_id
    if old == location_id:
        return
    loc_new = db.get(Location, location_id) if location_id else None
    loc_old = db.get(Location, old) if old else None
    # onthoud de opslaglocatie als de rol in een printer gaat
    if loc_new and loc_new.kind in ("ams", "printer") and (not loc_old or loc_old.kind not in ("ams", "printer")):
        s.previous_location_id = old
    s.location_id = location_id
    # handmatig uit een printerslot gehaald: koppeling losmaken
    if loc_old and loc_old.kind in ("ams", "printer"):
        for t in db.scalars(select(PrinterTray).where(PrinterTray.spool_id == s.id)):
            t.spool_id = None
    db.commit()
    db.refresh(s)   # relatie 'location' bijwerken
    events.spool_changed(s.id)
    events.publish_event("spool_moved", spool_id=s.id, label=spool_label(s),
                         from_location=loc_old.name if loc_old else None, to_location=loc_new.name if loc_new else None)


# ---------------------------------------------------------------- snel toevoegen
def get_or_create_manufacturer(db: Session, name: str, empty_spool_weight: float | None = None) -> Manufacturer:
    name = name.strip()
    m = db.scalar(select(Manufacturer).where(func.lower(Manufacturer.name) == name.lower()))
    if not m:
        m = Manufacturer(name=name, empty_spool_weight=empty_spool_weight)
        db.add(m)
        db.flush()
    elif empty_spool_weight is not None and m.empty_spool_weight is None:
        m.empty_spool_weight = empty_spool_weight
    return m


def find_or_create_filament(db: Session, data: dict) -> Filament:
    if data.get("filament_id"):
        f = db.get(Filament, data["filament_id"])
        if not f:
            raise ValueError("Filament niet gevonden")
        return f
    from . import bambu_colors
    bambu_colors.fill(data)   # alleen een Bambu-kleurcode ingevuld? Dan kleur, naam en materiaal daaruit
    if not data.get("manufacturer") or not data.get("material") or not data.get("color_name"):
        raise ValueError("Merk, materiaal en kleur zijn verplicht")
    m = get_or_create_manufacturer(db, data["manufacturer"], data.get("empty_spool_weight"))
    material = data["material"].strip()
    name = data["color_name"].strip()
    f = db.scalar(select(Filament).where(
        Filament.manufacturer_id == m.id,
        func.lower(Filament.material) == material.lower(),
        func.lower(Filament.name) == name.lower(),
        Filament.diameter == (data.get("diameter") or 1.75),
    ))
    if not f:
        f = Filament(
            manufacturer_id=m.id, material=material, name=name,
            color_hex=data.get("color_hex") or "#888888", diameter=data.get("diameter") or 1.75,
            density=data.get("density") or MATERIAL_DENSITY.get(material),
            net_weight=data.get("net_weight") or 1000, spool_weight=data.get("spool_weight"),
            nozzle_temp=data.get("nozzle_temp"), bed_temp=data.get("bed_temp"),
            article_number=data.get("article_number"), min_stock=data.get("min_stock") or 0,
            min_stock_mode=data.get("min_stock_mode") or "alle", bambu_info_idx=data.get("bambu_info_idx"),
        )
        if data.get("color_hexes") and data.get("color_mode") not in (None, "single"):
            set_colors(f, data.get("color_mode"), data["color_hexes"])
        db.add(f)
        db.flush()
    elif data.get("min_stock") is not None:
        f.min_stock = data["min_stock"]
    f.archived = False
    return f


def quick_add(db: Session, data: dict, actor: str | None) -> list[Spool]:
    """Eén stap: merk/filament worden hergebruikt of aangemaakt, daarna N rollen met prijsberekening."""
    f = find_or_create_filament(db, data)
    qty = max(1, min(int(data.get("quantity") or 1), 50))
    net = data.get("net_weight") or f.net_weight
    vat = data.get("vat_rate")
    vat = float(appsettings.get("vat_rate")) if vat is None else float(vat)
    incl_vat = data.get("prices_include_vat")
    incl_vat = bool(appsettings.get("prices_include_vat")) if incl_vat is None else bool(incl_vat)

    if data.get("price") is not None:
        p = pricing.compute(data["price"], amounts_include_vat=incl_vat, vat_rate=vat, quantity=qty,
                            shipping_total=data.get("shipping_total"), discount_pct=data.get("discount_pct"),
                            discount_total=data.get("discount_total"), net_weight_g=net)
        f.price_excl = round(p["list_price_excl"] - p["discount_excl"], 4)  # standaardprijs voor volgende keer
    elif f.price_excl is not None:
        p = pricing.compute(f.price_excl, amounts_include_vat=False, vat_rate=vat, quantity=qty, net_weight_g=net)
    else:
        p = pricing.compute(None, vat_rate=vat)

    purchased = data.get("purchased_at")
    if data.get("spool_kind") in SPOOL_KINDS:
        f.default_spool_kind = data["spool_kind"]   # volgende keer voorgeselecteerd
    spools = []
    for _ in range(qty):
        s = Spool(filament_id=f.id, location_id=data.get("location_id"), initial_weight=net,
                  remaining_weight=net, status="nieuw", lot_nr=data.get("lot_nr"), notes=data.get("notes"),
                  article_number=(data.get("spool_article_number") or "").strip() or None,
                  spool_weight=data.get("spool_tare_override"), external_id=data.get("external_id"),
                  spool_kind=data.get("spool_kind") or f.default_spool_kind,
                  price_excl=p["price_excl"], vat_rate=vat, list_price_excl=p["list_price_excl"],
                  discount_excl=p["discount_excl"], shipping_excl=p["shipping_excl"],
                  supplier=data.get("supplier"), order_ref=data.get("order_ref"),
                  purchased_at=purchased or utcnow())
        db.add(s)
        spools.append(s)
    db.flush()
    for s in spools:
        db.refresh(s)
        if data.get("gross_weight"):
            s.remaining_weight = max(0.0, data["gross_weight"] - tare_for(s))
        elif data.get("remaining_weight") is not None:
            s.remaining_weight = max(0.0, float(data["remaining_weight"]))
        _update_status(s)
        db.add(UsageEvent(spool_id=s.id, delta=s.remaining_weight, weight_after=s.remaining_weight,
                          source="correctie", actor=actor, note="rol toegevoegd"))
    db.commit()
    for s in spools:
        events.spool_changed(s.id)
    events.publish_event("spool_added", spool_ids=[s.id for s in spools], filament_id=f.id,
                         label=f"{f.manufacturer.name} {f.material} {f.name}", quantity=len(spools),
                         price_excl=p["price_excl"], actor=actor)
    for s in spools:
        check_spool(db, s)
    check_filament(db, f.id)
    if not f.image:
        from . import stockimages
        stockimages.worker.add(f.id)
    return spools


# ---------------------------------------------------------------- overzicht
def filament_stock(db: Session) -> dict[int, dict]:
    rows = db.execute(
        select(Spool.filament_id, Spool.status, func.count(Spool.id), func.sum(Spool.remaining_weight))
        .where(Spool.status.in_(ACTIVE_STATUSES)).group_by(Spool.filament_id, Spool.status)
    ).all()
    out: dict[int, dict] = {}
    for fid, status, cnt, grams in rows:
        d = out.setdefault(fid, {"count_new": 0, "count_open": 0, "remaining_g": 0.0})
        d["count_new" if status == "nieuw" else "count_open"] += cnt
        d["remaining_g"] += grams or 0
    return out


def low_stock(db: Session) -> list[dict]:
    stock = filament_stock(db)
    empty = {"count_new": 0, "count_open": 0, "remaining_g": 0.0}
    res = []
    for f in db.scalars(select(Filament).where(Filament.min_stock > 0, Filament.archived.is_(False))).unique():
        d = filament_out(f, stock.get(f.id, empty))
        if d["below_min"]:
            d["shortage"] = f.min_stock - d["stock_count"]
            res.append(d)
    return res


def summary(db: Session) -> dict:
    active = db.scalars(select(Spool).where(Spool.status.in_(ACTIVE_STATUSES))).unique().all()
    per_material: dict[str, dict] = {}
    value_excl = value_incl = 0.0
    kg_priced = cost_priced = 0.0
    for s in active:
        m = per_material.setdefault(s.filament.material, {"material": s.filament.material, "spools": 0, "grams": 0.0})
        m["spools"] += 1
        m["grams"] += s.remaining_weight
        if s.price_excl is not None and s.initial_weight:
            vat = s.vat_rate if s.vat_rate is not None else float(appsettings.get("vat_rate"))
            frac = s.remaining_weight / s.initial_weight
            value_excl += s.price_excl * frac
            value_incl += pricing.incl(s.price_excl, vat) * frac
            kg_priced += s.initial_weight / 1000
            cost_priced += s.price_excl
    low = low_stock(db)
    from .categories import cat_labels, item_out
    from .models import Item
    labels = cat_labels(db)
    low_items = [item_out(i, labels) for i in db.scalars(select(Item).where(
        Item.archived.is_(False), Item.min_stock > 0, Item.quantity < Item.min_stock)).unique()]
    thr = almost_empty_g()
    almost = [spool_out(s) for s in active if s.remaining_weight < thr]
    vat_default = float(appsettings.get("vat_rate"))
    avg_kg_excl = cost_priced / kg_priced if kg_priced else None
    return {
        "spools_total": len(active),
        "spools_new": sum(1 for s in active if s.status == "nieuw"),
        "spools_open": sum(1 for s in active if s.status == "open"),
        "remaining_kg": round(sum(s.remaining_weight for s in active) / 1000, 2),
        "value_excl": round(value_excl, 2), "value_incl": round(value_incl, 2),
        "value_eur": round(value_incl, 2),
        "avg_per_kg_excl": pricing.r2(avg_kg_excl),
        "avg_per_kg_incl": pricing.r2(pricing.incl(avg_kg_excl, vat_default)) if avg_kg_excl else None,
        "per_material": sorted(per_material.values(), key=lambda x: -x["grams"]),
        "low_stock": low, "low_stock_items": low_items, "low_stock_count": len(low) + len(low_items),
        "almost_empty": almost, "almost_empty_count": len(almost),
    }


# ---------------------------------------------------------------- weegschaal
_history: dict[str, deque] = {}
_lock = threading.Lock()


def _is_stable(key: str, weight: float) -> bool:
    now = time.monotonic()
    with _lock:
        h = _history.setdefault(key, deque(maxlen=50))
        h.append((now, weight))
        window = [w for t, w in h if now - t <= settings.scale_stable_seconds + 0.5]
        span = now - h[0][0] if h else 0
        if len(window) < 3 or span < settings.scale_stable_seconds:
            return False
        return max(window) - min(window) <= settings.scale_tolerance_g


def get_or_create_scale(db: Session, key: str) -> Scale:
    sc = db.scalar(select(Scale).where(Scale.key == key))
    if not sc:
        sc = Scale(key=key, name=key)
        db.add(sc)
        db.flush()
    return sc


def default_scale_key(db: Session) -> str:
    key = appsettings.get("default_scale")
    if key:
        return key
    from .scalelink import hub
    scales = db.scalars(select(Scale).order_by(Scale.last_seen_at.desc())).all()
    for sc in scales:                      # een verbonden FV Scale heeft voorrang
        if sc.kind == "fvscale" and hub.connected(sc.id):
            return sc.key
    return scales[0].key if scales else "weegschaal1"


def scale_reading(db: Session, key: str, weight: float, stable: bool | None = None) -> dict:
    sc = get_or_create_scale(db, key)
    weight = round(float(weight), 1)
    is_stable = stable if stable is not None else _is_stable(key, weight)
    sc.last_weight = weight
    sc.last_stable = bool(is_stable)
    sc.last_seen_at = utcnow()
    applied = None
    if sc.active_spool_id and is_stable and weight >= settings.scale_min_weight_g:
        spool = db.get(Spool, sc.active_spool_id)
        sc.active_spool_id = None
        sc.armed_at = None
        if spool:
            apply_gross_weight(db, spool, weight, "weegschaal", f"weegschaal:{sc.name or key}")
            applied = spool_out(spool)
            sc.last_result = f"Rol #{spool.id} gewogen: {applied['remaining_weight']:.0f} g over"
            notify.send(db, "scale_weighed", f"{spool_label(spool)} gewogen",
                        f"{applied['remaining_weight']:.0f} g filament over (bruto {weight:.0f} g).",
                        data={"spool_id": spool.id, "remaining_weight": applied["remaining_weight"], "scale": key})
    db.commit()
    events.scale_changed(key)
    return {"scale": scale_out(sc), "applied": applied}


def arm_scale(db: Session, key: str, spool_id: int | None) -> Scale:
    sc = get_or_create_scale(db, key)
    sc.active_spool_id = spool_id
    sc.armed_at = utcnow() if spool_id else None
    sc.last_result = None
    with _lock:
        _history.pop(key, None)
    db.commit()
    events.scale_changed(key)
    if sc.kind == "fvscale":
        from . import scalelink
        if spool_id:
            spool = db.get(Spool, spool_id)
            if spool:
                scalelink.request_weigh(db, sc, spool, None, "verzoek uit de app")
        else:
            scalelink.enqueue(db, sc.id, "cancel_weigh", {})
    if spool_id:
        events.publish_event("scale_armed", scale=key, spool_id=spool_id)
    return sc


def color_name(hex_color: str | None) -> str:
    return colors.name_for(hex_color)
