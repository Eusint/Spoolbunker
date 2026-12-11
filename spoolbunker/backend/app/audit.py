"""Logboek (wie wat wanneer) en prullenbak (verwijderde records 30 dagen terug te zetten)."""
import json
import logging
from datetime import date, datetime, timedelta

from sqlalchemy import DateTime, delete, inspect, select
from sqlalchemy.orm import Session

from .db import Base
from .models import (AuditEvent, Barcode, Filament, Item, ItemEvent, Location, PricePoint, Reservation, Spool,
                     TrashItem, UsageEvent, utcnow)

logger = logging.getLogger("audit")
KEEP_DAYS = 30


def log_event(db: Session, actor: str | None, action: str, kind: str, ref_id: int | None = None,
              label: str | None = None, detail: str | None = None, commit: bool = True) -> None:
    try:
        db.add(AuditEvent(actor=actor, action=action, kind=kind, ref_id=ref_id, label=(label or "")[:200],
                          detail=detail))
        if commit:
            db.commit()
    except Exception as e:  # noqa: BLE001 - logboek mag nooit iets breken
        logger.warning("Logboek schrijven mislukt: %s", e)
        db.rollback()


def log(db, actor, action, kind, ref_id=None, label=None, detail=None, commit=True):
    log_event(db, actor, action, kind, ref_id, label, detail, commit)


# ---------------------------------------------------------------- prullenbak
def _row(obj) -> dict:
    out = {}
    for col in inspect(obj).mapper.column_attrs:
        v = getattr(obj, col.key)
        out[col.columns[0].name] = v.isoformat() if isinstance(v, (datetime, date)) else v
    return out


def _rows(objs) -> list[dict]:
    return [_row(o) for o in objs]


def spool_label(s: Spool) -> str:
    f = s.filament
    return f"#{s.id} {f.manufacturer.name} {f.material} {f.name}" if f else f"Rol #{s.id}"


def _spool_bundle(db: Session, s: Spool) -> dict:
    return {"spools": [_row(s)],
            "usage_events": _rows(db.scalars(select(UsageEvent).where(UsageEvent.spool_id == s.id))),
            "reservations": _rows(db.scalars(select(Reservation).where(Reservation.spool_id == s.id)))}


def trash(db: Session, kind: str, obj, actor: str | None) -> TrashItem:
    """Legt een kopie in de prullenbak. Het verwijderen zelf doet de aanroeper."""
    if kind == "spool":
        label, data = spool_label(obj), _spool_bundle(db, obj)
    elif kind == "item":
        label = obj.name
        data = {"items": [_row(obj)],
                "item_events": _rows(db.scalars(select(ItemEvent).where(ItemEvent.item_id == obj.id))),
                "barcodes": _rows(db.scalars(select(Barcode).where(Barcode.item_id == obj.id)))}
    elif kind == "filament":
        label = f"{obj.manufacturer.name} {obj.material} {obj.name}"
        data = {"filaments": [_row(obj)], "spools": [], "usage_events": [], "reservations": [],
                "barcodes": _rows(db.scalars(select(Barcode).where(Barcode.filament_id == obj.id))),
                "price_history": _rows(db.scalars(select(PricePoint).where(PricePoint.filament_id == obj.id)))}
        for s in db.scalars(select(Spool).where(Spool.filament_id == obj.id)).unique():
            b = _spool_bundle(db, s)
            for k in ("spools", "usage_events", "reservations"):
                data[k] += b[k]
    elif kind == "location":
        label = obj.name
        data = {"locations": [_row(obj)],
                "_relink": {"spools": list(db.scalars(select(Spool.id).where(Spool.location_id == obj.id))),
                            "items": list(db.scalars(select(Item.id).where(Item.location_id == obj.id))),
                            "children": list(db.scalars(select(Location.id).where(Location.parent_id == obj.id)))}}
    else:
        raise ValueError(kind)
    t = TrashItem(kind=kind, ref_id=obj.id, label=label[:200], data=json.dumps(data, default=str), deleted_by=actor)
    db.add(t)
    db.add(AuditEvent(actor=actor, action="verwijderd", kind=kind, ref_id=obj.id, label=label[:200]))
    db.flush()
    return t


ORDER = ["filaments", "locations", "spools", "items", "usage_events", "item_events", "reservations",
         "barcodes", "price_history"]


def _coerce(table, row: dict) -> dict:
    out = {}
    for k, v in row.items():
        col = table.columns.get(k)
        if col is None:
            continue
        if isinstance(col.type, DateTime) and isinstance(v, str):
            try:
                v = datetime.fromisoformat(v)
            except ValueError:
                v = None
        out[k] = v
    return out


class RestoreError(Exception):
    pass


def restore(db: Session, trash_id: int, actor: str | None) -> TrashItem:
    t = db.get(TrashItem, trash_id)
    if not t:
        raise RestoreError("Niet (meer) in de prullenbak")
    data = json.loads(t.data)
    tables = Base.metadata.tables
    try:
        for name in ORDER:
            rows = data.get(name) or []
            if not rows:
                continue
            table = tables[name]
            for r in rows:
                vals = _coerce(table, r)
                if name == "spools" and vals.get("location_id") and not db.get(Location, vals["location_id"]):
                    vals["location_id"] = None
                if name in ("spools", "items", "locations", "filaments") and \
                        db.execute(select(table.c.id).where(table.c.id == vals["id"])).first():
                    raise RestoreError(f"Kan niet terugzetten: nummer {vals['id']} is al in gebruik")
                db.execute(table.insert().values(**vals))
        relink = data.get("_relink") or {}
        if relink:
            for sid in relink.get("spools", []):
                s = db.get(Spool, sid)
                if s and s.location_id is None:
                    s.location_id = t.ref_id
            for iid in relink.get("items", []):
                i = db.get(Item, iid)
                if i and i.location_id is None:
                    i.location_id = t.ref_id
            for lid in relink.get("children", []):
                c = db.get(Location, lid)
                if c and c.parent_id is None:
                    c.parent_id = t.ref_id
        db.add(AuditEvent(actor=actor, action="teruggezet", kind=t.kind, ref_id=t.ref_id, label=t.label))
        db.delete(t)
        db.commit()
    except RestoreError:
        db.rollback()
        raise
    except Exception as e:  # noqa: BLE001
        db.rollback()
        raise RestoreError(f"Terugzetten mislukt: {e}")
    return t


def purge(db: Session) -> int:
    cutoff = utcnow() - timedelta(days=KEEP_DAYS)
    n = db.execute(delete(TrashItem).where(TrashItem.deleted_at < cutoff)).rowcount or 0
    db.execute(delete(AuditEvent).where(AuditEvent.created_at < utcnow() - timedelta(days=365)))
    db.commit()
    return n


# ---------------------------------------------------------------- automatisch logboek van wijzigingen
import re  # noqa: E402

RULES = [  # (methode, pad-regex, soort, actie)
    ("POST", r"^/api/spools/quick$", "spool", "toegevoegd"),
    ("PATCH", r"^/api/spools/(\d+)$", "spool", "gewijzigd"),
    ("POST", r"^/api/spools/(\d+)/use$", "spool", "verbruik geboekt"),
    ("POST", r"^/api/spools/(\d+)/weigh$", "spool", "gewogen"),
    ("POST", r"^/api/spools/(\d+)/move$", "spool", "verplaatst"),
    ("POST", r"^/api/filaments$", "filament", "aangemaakt"),
    ("PUT", r"^/api/filaments/(\d+)$", "filament", "gewijzigd"),
    ("POST", r"^/api/items$", "item", "aangemaakt"),
    ("PUT", r"^/api/items/(\d+)$", "item", "gewijzigd"),
    ("POST", r"^/api/items/(\d+)/adjust$", "item", "aantal aangepast"),
    ("POST", r"^/api/locations$", "location", "aangemaakt"),
    ("PUT", r"^/api/locations/(\d+)$", "location", "gewijzigd"),
    ("POST", r"^/api/users$", "user", "aangemaakt"),
    ("PUT", r"^/api/users/(\d+)$", "user", "gewijzigd"),
    ("DELETE", r"^/api/users/(\d+)$", "user", "verwijderd"),
    ("PUT", r"^/api/settings$", "settings", "instellingen gewijzigd"),
    ("POST", r"^/api/system/update$", "system", "update geüpload"),
    ("POST", r"^/api/orders(/.*)?$", "order", "bestelling"),
    ("POST", r"^/api/trash/(\d+)/restore$", None, None),   # logt zichzelf
]
_compiled = [(m, re.compile(r), k, a) for m, r, k, a in RULES]


def from_request(method: str, path: str, principal, status: int) -> None:
    if status >= 400 or principal is None:
        return
    for m, rx, kind, action in _compiled:
        if m == method:
            mt = rx.match(path)
            if mt:
                if not kind:
                    return
                ref = int(mt.group(1)) if mt.groups() and mt.group(1) and mt.group(1).isdigit() else None
                from .db import SessionLocal
                with SessionLocal() as db:
                    log_event(db, principal.name, action, kind, ref)
                return


def describe(db: Session, e: AuditEvent) -> str:
    if e.label:
        return e.label
    try:
        if e.kind == "spool" and e.ref_id:
            s = db.get(Spool, e.ref_id)
            return spool_label(s) if s else f"Rol #{e.ref_id}"
        if e.kind == "filament" and e.ref_id:
            f = db.get(Filament, e.ref_id)
            return f"{f.manufacturer.name} {f.material} {f.name}" if f else f"Filament #{e.ref_id}"
        if e.kind == "item" and e.ref_id:
            i = db.get(Item, e.ref_id)
            return i.name if i else f"Artikel #{e.ref_id}"
        if e.kind == "location" and e.ref_id:
            loc = db.get(Location, e.ref_id)
            return loc.name if loc else f"Locatie #{e.ref_id}"
    except Exception:  # noqa: BLE001
        pass
    return f"{e.kind} #{e.ref_id}" if e.ref_id else e.kind
