"""Voorraadcategorieën en artikelen (platen, nozzles, onderdelen ...)."""
import json
import secrets

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from .. import categories as cats
from .. import events, services
from ..auth import Principal, require
from ..config import settings
from ..db import get_db
from ..models import Category, Filament, Item, ItemEvent, Location, Spool, utcnow
from .catalog import MAX_IMAGE, _image_ext

router = APIRouter(prefix="/api", tags=["voorraad"])
viewer, editor, admin = require("viewer"), require("editor"), require("admin")
ITEM_MEDIA = settings.data_dir / "media" / "items"


class CategoryIn(BaseModel):
    name: str | None = Field(default=None, max_length=80)
    parent_id: int | None = None
    icon: str | None = Field(default=None, max_length=16)
    hidden: bool | None = None
    sort: int | None = None
    materials: list[str] | None = None
    fields: list[dict] | None = None


class ItemIn(BaseModel):
    category_id: int | None = None
    name: str | None = Field(default=None, max_length=160)
    article_number: str | None = None
    quantity: float | None = None
    unit: str | None = Field(default=None, max_length=16)
    min_stock: float | None = None
    location_id: int | None = None
    price_excl: float | None = None
    vat_rate: float | None = None
    supplier: str | None = None
    printers: list[str] | None = None
    extra: dict | None = None
    notes: str | None = None
    archived: bool | None = None


class AdjustIn(BaseModel):
    delta: float
    note: str | None = Field(default=None, max_length=200)


def _404(what="Niet gevonden"):
    raise HTTPException(404, what)


# ---------------------------------------------------------------- categorieën
@router.get("/categories")
def list_categories(_: Principal = Depends(viewer), db: Session = Depends(get_db)):
    return {"tree": cats.tree(db), "printer_models": cats.PRINTER_MODELS}


@router.post("/categories")
def create_category(body: CategoryIn, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    if not (body.name or "").strip():
        raise HTTPException(400, "Naam is verplicht")
    kind = "items"
    if body.parent_id:
        parent = db.get(Category, body.parent_id) or _404("Hoofdcategorie niet gevonden")
        if parent.parent_id is not None:
            raise HTTPException(400, "Er zijn maximaal twee niveaus")
        kind = parent.kind
    n = db.scalar(select(func.count(Category.id)).where(Category.parent_id == body.parent_id)) or 0
    c = Category(name=body.name.strip(), parent_id=body.parent_id, kind=kind, icon=(body.icon or "").strip(),
                 sort=(n + 1) * 10, fields=json.dumps(cats.clean_fields(body.fields or [])))
    db.add(c)
    db.commit()
    if kind == "filament" and c.parent_id:
        cats.set_materials(db, c, body.materials or [])
    events.catalog_changed()
    return cats.category_out(c)


@router.put("/categories/{cid}")
def update_category(cid: int, body: CategoryIn, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    c = db.get(Category, cid) or _404()
    if body.name is not None and body.name.strip():
        c.name = body.name.strip()
    if body.icon is not None:
        c.icon = body.icon.strip()
    if body.hidden is not None:
        c.hidden = body.hidden
    if body.sort is not None:
        c.sort = body.sort
    if body.fields is not None:
        c.fields = json.dumps(cats.clean_fields(body.fields))
    if body.materials is not None and c.kind == "filament" and c.parent_id:
        cats.set_materials(db, c, body.materials)
    db.commit()
    events.catalog_changed()
    return cats.category_out(c)


@router.post("/categories/reorder")
def reorder(body: dict, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    for i, cid in enumerate(body.get("ids") or []):
        c = db.get(Category, int(cid))
        if c:
            c.sort = (i + 1) * 10
    db.commit()
    return {"ok": True}


@router.delete("/categories/{cid}")
def delete_category(cid: int, move_to: int | None = None, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    c = db.get(Category, cid) or _404()
    if c.kind == "filament" and c.parent_id is None:
        raise HTTPException(400, "De hoofdcategorie Filament kan niet weg (wel verbergen)")
    target = db.get(Category, move_to) if move_to else None
    if move_to and (not target or target.kind != c.kind or target.id == c.id):
        raise HTTPException(400, "Ongeldige doelcategorie")
    ids = cats.descendants(db, c.id)
    n_items = db.scalar(select(func.count(Item.id)).where(Item.category_id.in_(ids))) or 0
    if c.kind == "filament":
        if not target:
            target = cats.filament_root(db)
        mats = set(cats.materials_of(target)) | set(cats.materials_of(c))
        if target.parent_id:
            target.materials = json.dumps(sorted(mats))
        for f in db.scalars(select(Filament).where(Filament.category_id == c.id)).unique():
            f.category_id, f.category_manual = target.id, target.parent_id is not None and f.category_manual
    elif n_items:
        if not target:
            raise HTTPException(409, f"Er staan nog {n_items} artikelen in. Kies waar ze heen moeten.")
        for i in db.scalars(select(Item).where(Item.category_id.in_(ids))).unique():
            i.category_id = target.id
    db.delete(c)
    db.commit()
    events.catalog_changed()
    return {"ok": True}


# ---------------------------------------------------------------- artikelen
@router.get("/items")
def list_items(category_id: int | None = None, q: str | None = None, low: bool = False, archived: bool = False,
               _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    stmt = select(Item).where(Item.archived.is_(archived))
    if category_id:
        stmt = stmt.where(Item.category_id.in_(cats.descendants(db, category_id)))
    if q and q.strip():
        like = f"%{q.strip()}%"
        stmt = stmt.outerjoin(Location, Item.location_id == Location.id).where(or_(
            Item.name.ilike(like), Item.article_number.ilike(like), Item.supplier.ilike(like),
            Item.notes.ilike(like), Item.extra.ilike(like), Item.printers.ilike(like), Location.name.ilike(like)))
    if low:
        stmt = stmt.where(Item.min_stock > 0, Item.quantity < Item.min_stock)
    labels = cats.cat_labels(db)
    return [cats.item_out(i, labels) for i in db.scalars(stmt.order_by(func.lower(Item.name))).unique()]


def _apply(db: Session, i: Item, body: ItemIn) -> None:
    data = body.model_dump(exclude_unset=True)
    if "category_id" in data:
        c = db.get(Category, data["category_id"] or 0)
        if not c or c.kind != "items":
            raise HTTPException(400, "Kies een categorie voor artikelen")
    for k in ("printers", "extra"):
        if k in data:
            data[k] = json.dumps(data[k] or ([] if k == "printers" else {}))
    if "name" in data and not (data["name"] or "").strip():
        raise HTTPException(400, "Naam is verplicht")
    for k, v in data.items():
        if k != "quantity":
            setattr(i, k, v.strip() if isinstance(v, str) else v)
    i.updated_at = utcnow()


@router.get("/items/{iid}")
def get_item(iid: int, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    i = db.get(Item, iid) or _404()
    out = cats.item_out(i, cats.cat_labels(db))
    out["history"] = [{"delta": e.delta, "quantity": e.quantity_after, "by": e.actor, "note": e.note,
                       "time": e.created_at.isoformat()}
                      for e in db.scalars(select(ItemEvent).where(ItemEvent.item_id == iid)
                                          .order_by(ItemEvent.id.desc()).limit(20))]
    return out


@router.post("/items")
def create_item(body: ItemIn, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    if not body.category_id or not (body.name or "").strip():
        raise HTTPException(400, "Naam en categorie zijn verplicht")
    services.assert_owner(db, p, body.location_id)
    i = Item(name="", quantity=0)
    _apply(db, i, body)
    db.add(i)
    db.commit()
    if body.quantity:
        cats.adjust(db, i, body.quantity, p.name, "aangemaakt")
    events.publish_event("item_added", item_id=i.id, name=i.name, quantity=i.quantity, by=p.name)
    cats.check_item(db, i)
    return cats.item_out(i, cats.cat_labels(db))


@router.put("/items/{iid}")
def update_item(iid: int, body: ItemIn, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    i = db.get(Item, iid) or _404()
    services.assert_owner(db, p, i.location_id)
    if body.location_id:
        services.assert_owner(db, p, body.location_id)
    _apply(db, i, body)
    db.commit()
    if body.quantity is not None and body.quantity != i.quantity:
        cats.adjust(db, i, body.quantity - i.quantity, p.name, "gecorrigeerd")
    else:
        cats.check_item(db, i)
    events.publish_event("item_updated", item_id=i.id, name=i.name, by=p.name)
    events.catalog_changed()
    return cats.item_out(i, cats.cat_labels(db))


@router.post("/items/{iid}/adjust")
def adjust_item(iid: int, body: AdjustIn, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    i = db.get(Item, iid) or _404()
    services.assert_owner(db, p, i.location_id)
    cats.adjust(db, i, body.delta, p.name, body.note)
    return cats.item_out(i, cats.cat_labels(db))


@router.delete("/items/{iid}")
def delete_item(iid: int, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    i = db.get(Item, iid) or _404()
    services.assert_owner(db, p, i.location_id)
    name = i.name
    from .. import audit
    t = audit.trash(db, "item", i, p.name)   # foto blijft staan zodat terugzetten kan
    db.delete(i)
    db.commit()
    events.publish_event("item_deleted", item_id=iid, name=name, by=p.name)
    events.catalog_changed()
    return {"ok": True, "trash_id": t.id}


@router.post("/items/{iid}/image")
async def item_image(iid: int, file: UploadFile = File(...), _: Principal = Depends(editor),
                     db: Session = Depends(get_db)):
    i = db.get(Item, iid) or _404()
    data = await file.read(MAX_IMAGE + 1)
    ext = _image_ext(data)
    if not ext:
        raise HTTPException(400, "Geen geldige afbeelding (jpg, png, webp of gif)")
    if len(data) > MAX_IMAGE:
        raise HTTPException(413, "Afbeelding is groter dan 8 MB")
    ITEM_MEDIA.mkdir(parents=True, exist_ok=True)
    name = f"{i.id}-{secrets.token_hex(6)}.{ext}"
    (ITEM_MEDIA / name).write_bytes(data)
    if i.image and (ITEM_MEDIA / i.image).exists():
        (ITEM_MEDIA / i.image).unlink()
    i.image = name
    db.commit()
    return cats.item_out(i, cats.cat_labels(db))


@router.delete("/items/{iid}/image")
def item_image_delete(iid: int, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    i = db.get(Item, iid) or _404()
    if i.image and (ITEM_MEDIA / i.image).exists():
        (ITEM_MEDIA / i.image).unlink()
    i.image = None
    db.commit()
    return cats.item_out(i, cats.cat_labels(db))


@router.get("/inventory/search")
def search(q: str, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    """Zoeken door alle categorieën (artikelen); rollen zoek je met /spools?q=."""
    return list_items(q=q, db=db)
