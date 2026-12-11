"""Voorraadcategorieën (twee niveaus) en artikelen.

- Hoofdcategorie 'Filament' (kind=filament) bestaat altijd. Subcategorieën ontstaan automatisch per
  materiaal: 'PLA Basic', 'PLA Matte' en 'PLA-CF' komen onder 'PLA'. Een subcategorie heeft een
  lijst materialen, zodat je kunt samenvoegen of een materiaal ergens anders kunt indelen.
- Overige hoofdcategorieën (Platen, Nozzles, Onderdelen ...) bevatten artikelen met een aantal.
"""
import json
import re

from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import Session

from . import events, notify
from .models import Category, Filament, Item, ItemEvent, Spool, utcnow

PRINTER_MODELS = ["A1 mini", "A1", "P1P", "P1S", "P2S", "X1C", "X1E", "H2D", "H2S"]

DEFAULTS = [
    {"name": "Filament", "kind": "filament", "icon": "spool"},
    {"name": "Platen", "icon": "plate", "fields": [
        {"key": "formaat", "label": "Formaat", "type": "select", "options": ["180×180", "256×256", "350×320"]},
        {"key": "oppervlak", "label": "Oppervlak", "type": "select",
         "options": ["Textured PEI", "Smooth PEI", "Cool Plate", "Engineering", "High Temp"]}]},
    {"name": "Nozzles & hotends", "icon": "nozzle", "fields": [
        {"key": "diameter", "label": "Diameter", "type": "select", "options": ["0.2", "0.4", "0.6", "0.8"], "unit": "mm"},
        {"key": "materiaal", "label": "Materiaal", "type": "select", "options": ["RVS", "Gehard staal"]}]},
    {"name": "Onderdelen", "icon": "gear"},
]

FIELD_TYPES = ("text", "number", "select", "bool")


def _j(s, default):
    try:
        v = json.loads(s or "")
        return v if isinstance(v, type(default)) else default
    except ValueError:
        return default


def materials_of(c: Category) -> list[str]:
    return [str(m) for m in _j(c.materials, [])]


def fields_of(c: Category | None) -> list[dict]:
    return [f for f in _j(c.fields, []) if isinstance(f, dict) and f.get("key")] if c else []


def slug(label: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
    return s[:40] or "veld"


def clean_fields(fields: list) -> list[dict]:
    out, seen = [], set()
    for f in fields or []:
        if not isinstance(f, dict) or not str(f.get("label") or "").strip():
            continue
        label = str(f["label"]).strip()[:60]
        key = slug(str(f.get("key") or label))
        while key in seen:
            key += "_2"
        seen.add(key)
        typ = f.get("type") if f.get("type") in FIELD_TYPES else "text"
        d = {"key": key, "label": label, "type": typ}
        if typ == "select":
            opts = f.get("options") or []
            if isinstance(opts, str):
                opts = opts.split(",")
            d["options"] = [str(o).strip() for o in opts if str(o).strip()][:50]
        if f.get("unit"):
            d["unit"] = str(f["unit"]).strip()[:12]
        out.append(d)
    return out


# ---------------------------------------------------------------- basis
def filament_root(db: Session) -> Category:
    c = db.scalar(select(Category).where(Category.kind == "filament", Category.parent_id.is_(None)))
    if not c:
        c = Category(name="Filament", kind="filament", icon="spool", sort=0)
        db.add(c)
        db.commit()
    return c


def ensure_defaults(db: Session) -> None:
    if db.scalar(select(func.count(Category.id))):
        filament_root(db)
        return
    for i, d in enumerate(DEFAULTS):
        db.add(Category(name=d["name"], kind=d.get("kind", "items"), icon=d.get("icon", ""), sort=i * 10,
                        fields=json.dumps(d.get("fields", []))))
    db.commit()
    assign_filaments(db)


def base_material(material: str) -> str:
    m = (material or "").strip()
    token = re.split(r"[\s\-_/+]+", m)[0] if m else ""
    return (token or m or "Overig").upper()[:40]


def subcategory_for_material(db: Session, material: str, create: bool = True) -> Category | None:
    root = filament_root(db)
    subs = db.scalars(select(Category).where(Category.parent_id == root.id)).all()
    low = (material or "").strip().lower()
    for c in subs:
        if low in (m.lower() for m in materials_of(c)):
            return c
    base = base_material(material)
    for c in subs:
        if c.name.lower() == base.lower():
            c.materials = json.dumps(sorted(set(materials_of(c)) | {material.strip()}))
            return c
    if not create:
        return None
    c = Category(parent_id=root.id, name=base, kind="filament", sort=len(subs) * 10,
                 materials=json.dumps([material.strip()] if material.strip() else []))
    db.add(c)
    db.flush()
    return c


def assign_filaments(db: Session, only_missing: bool = True) -> int:
    """Filamenten zonder (of met automatische) subcategorie indelen op materiaal."""
    q = select(Filament)
    if only_missing:
        q = q.where(Filament.category_id.is_(None))
    else:
        q = q.where(Filament.category_manual.is_(False))
    n = 0
    for f in db.scalars(q).unique().all():
        c = subcategory_for_material(db, f.material)
        if c and f.category_id != c.id:
            f.category_id = c.id
            n += 1
    if n:
        db.commit()
    return n


def set_materials(db: Session, c: Category, materials: list[str]) -> None:
    """Materialen van een filament-subcategorie vastleggen. Een materiaal hoort bij één subcategorie;
    automatisch ingedeelde filamenten verhuizen mee."""
    mats = sorted({m.strip() for m in materials if m and m.strip()})
    low = {m.lower() for m in mats}
    for other in db.scalars(select(Category).where(Category.parent_id == c.parent_id, Category.id != c.id)):
        other.materials = json.dumps([m for m in materials_of(other) if m.lower() not in low])
    c.materials = json.dumps(mats)
    db.flush()
    for f in db.scalars(select(Filament).where(Filament.category_manual.is_(False))).unique():
        if f.material.strip().lower() in low:
            f.category_id = c.id
        elif f.category_id == c.id:
            f.category_id = None
    db.commit()
    assign_filaments(db)


def descendants(db: Session, cid: int) -> list[int]:
    return [cid] + list(db.scalars(select(Category.id).where(Category.parent_id == cid)))


# ---------------------------------------------------------------- weergave
def category_out(c: Category, stats: dict | None = None) -> dict:
    d = {"id": c.id, "parent_id": c.parent_id, "name": c.name, "kind": c.kind, "icon": c.icon, "sort": c.sort,
         "hidden": c.hidden, "materials": materials_of(c), "fields": fields_of(c)}
    if stats is not None:
        d.update(stats)
    return d


def tree(db: Session, include_hidden: bool = True) -> list[dict]:
    ensure_defaults(db)
    assign_filaments(db)
    cats = db.scalars(select(Category).order_by(Category.sort, Category.name)).all()
    # rollen per subcategorie
    spool_rows = db.execute(
        select(Filament.category_id, func.count(Spool.id), func.coalesce(func.sum(Spool.remaining_weight), 0))
        .join(Spool, Spool.filament_id == Filament.id).where(Spool.status.in_(("nieuw", "open")))
        .group_by(Filament.category_id)).all()
    spools = {cid: (n, w) for cid, n, w in spool_rows}
    low_f = dict(db.execute(select(Filament.category_id, func.count(Filament.id))
                            .where(Filament.low_stock_alerted.is_(True), Filament.archived.is_(False))
                            .group_by(Filament.category_id)).all())
    item_rows = db.execute(select(Item.category_id, func.count(Item.id),
                                  func.sum(case((and_(Item.min_stock > 0, Item.quantity < Item.min_stock), 1), else_=0)))
                           .where(Item.archived.is_(False)).group_by(Item.category_id)).all()
    items = {cid: (n, low or 0) for cid, n, low in item_rows}

    def stats(c: Category) -> dict:
        if c.kind == "filament":
            n, w = spools.get(c.id, (0, 0))
            return {"count": n, "weight_g": round(w), "low": low_f.get(c.id, 0)}
        n, low = items.get(c.id, (0, 0))
        return {"count": n, "low": low}

    out = []
    for top in (c for c in cats if c.parent_id is None):
        if top.hidden and not include_hidden:
            continue
        children = [category_out(c, stats(c)) for c in cats if c.parent_id == top.id and (include_hidden or not c.hidden)]
        own = stats(top)
        all_children = [stats(c) for c in cats if c.parent_id == top.id]
        total = {"count": own["count"] + sum(s["count"] for s in all_children),
                 "low": own["low"] + sum(s["low"] for s in all_children)}
        if top.kind == "filament":
            total["weight_g"] = own.get("weight_g", 0) + sum(s.get("weight_g", 0) for s in all_children)
        d = category_out(top, total)
        d["children"] = children
        out.append(d)
    return out


def _loc_path(loc) -> str | None:
    if not loc:
        return None
    from .services import location_out
    return location_out(loc)["path"]


def item_out(i: Item, cats: dict | None = None) -> dict:
    vat = i.vat_rate
    return {
        "id": i.id, "category_id": i.category_id,
        "category": cats.get(i.category_id) if cats else None,
        "name": i.name, "article_number": i.article_number, "quantity": i.quantity, "unit": i.unit,
        "min_stock": i.min_stock, "below_min": bool(i.min_stock and i.quantity < i.min_stock),
        "location_id": i.location_id, "location": _loc_path(i.location),
        "price_excl": i.price_excl, "vat_rate": vat,
        "price_incl": round(i.price_excl * (1 + (vat or 0) / 100), 2) if i.price_excl is not None else None,
        "supplier": i.supplier, "printers": _j(i.printers, []), "extra": _j(i.extra, {}),
        "image_url": f"media/items/{i.image}" if i.image else None, "notes": i.notes, "archived": i.archived,
        "created_at": i.created_at.isoformat() if i.created_at else None,
        "updated_at": i.updated_at.isoformat() if i.updated_at else None,
    }


def cat_labels(db: Session) -> dict:
    cats = {c.id: c for c in db.scalars(select(Category)).all()}
    out = {}
    for c in cats.values():
        parent = cats.get(c.parent_id) if c.parent_id else None
        out[c.id] = {"id": c.id, "name": c.name, "icon": c.icon or (parent.icon if parent else ""),
                     "path": f"{parent.name} › {c.name}" if parent else c.name, "top_id": parent.id if parent else c.id}
    return out


# ---------------------------------------------------------------- voorraad aanpassen + meldingen
def check_item(db: Session, i: Item) -> None:
    if not i.min_stock or i.archived:
        if i.low_stock_alerted:
            i.low_stock_alerted = False
            db.commit()
        return
    data = {"item_id": i.id, "label": i.name, "quantity": i.quantity, "min_stock": i.min_stock,
            "article_number": i.article_number}
    if i.quantity < i.min_stock and not i.low_stock_alerted:
        i.low_stock_alerted = True
        db.commit()
        notify.send(db, "low_stock", f"{i.name} bijna op",
                    f"Nog {i.quantity:g} {i.unit} op voorraad, je minimum is {i.min_stock:g}. Tijd om bij te bestellen.",
                    data=data, level="warn",
                    actions=[{"id": "open", "label": "Bekijken", "url": f"#/voorraad?cat={i.category_id}&item={i.id}"}])
    elif i.quantity >= i.min_stock and i.low_stock_alerted:
        i.low_stock_alerted = False
        db.commit()
        events.publish_event("low_stock_resolved", **data)


def adjust(db: Session, i: Item, delta: float, actor: str | None, note: str | None = None) -> Item:
    i.quantity = max(0.0, round((i.quantity or 0) + delta, 3))
    i.updated_at = utcnow()
    db.add(ItemEvent(item_id=i.id, delta=delta, quantity_after=i.quantity, actor=actor, note=note))
    db.commit()
    events.publish_event("item_adjusted", item_id=i.id, name=i.name, delta=delta, quantity=i.quantity,
                         article_number=i.article_number, by=actor)
    events.catalog_changed()
    check_item(db, i)
    return i
