"""Inkoop: bestellijst, prijsalarm, bestellingen (uploaden/ontvangen), barcodes en labels."""
import json

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import labels as lbl
from .. import orders as ords
from .. import shopping
from ..auth import Principal, require
from ..db import SessionLocal, get_db
from ..models import Filament, LabelPrinter, Order, OrderLine, ShoppingItem

router = APIRouter(prefix="/api", tags=["inkoop"])
viewer, editor, admin = require("viewer"), require("editor"), require("admin")


def _404(what="Niet gevonden"):
    raise HTTPException(404, what)


# ---------------------------------------------------------------- bestellijst
class ShoppingIn(BaseModel):
    label: str = Field(max_length=200)
    quantity: float = 1
    filament_id: int | None = None
    item_id: int | None = None
    url: str | None = None
    note: str | None = None


@router.get("/shopping")
def get_shopping(_: Principal = Depends(viewer), db: Session = Depends(get_db)):
    return shopping.shopping_list(db)


@router.post("/shopping")
def add_shopping(body: ShoppingIn, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    m = ShoppingItem(**body.model_dump(), created_by=p.name)
    db.add(m)
    db.commit()
    return {"id": m.id}


@router.delete("/shopping/{mid}")
def del_shopping(mid: int, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    m = db.get(ShoppingItem, mid)
    if m:
        db.delete(m)
        db.commit()
    return {"ok": True}


class BoughtIn(BaseModel):
    lines: list[dict]                 # {filament_id|item_id|label, quantity, unit_price_incl, manual_id?}
    shop: str | None = None
    reference: str | None = None
    shipping_incl: float | None = None
    location_id: int | None = None


@router.post("/shopping/bought")
def bought(body: BoughtIn, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    """'Gekocht': maak er een bestelling 'onderweg' van; bij ontvangst scan je de dozen."""
    lines = [{"description": ln.get("label") or "Regel", "filament_id": ln.get("filament_id"),
              "item_id": ln.get("item_id"), "quantity": ln.get("quantity") or 1,
              "unit_price_incl": ln.get("unit_price_incl"), "code": ln.get("article_number")}
             for ln in body.lines if (ln.get("quantity") or 0) > 0]
    try:
        o = ords.create_order(db, {**body.model_dump(exclude={"lines"}), "lines": lines}, p.name)
    except ords.OrderError as e:
        raise HTTPException(400, str(e))
    for ln in body.lines:
        if ln.get("manual_id"):
            m = db.get(ShoppingItem, ln["manual_id"])
            if m:
                db.delete(m)
    db.commit()
    return ords.order_out(db, o)


# ---------------------------------------------------------------- prijzen
@router.post("/prices/check")
async def prices_check(_: Principal = Depends(editor)):
    def work():
        with SessionLocal() as db:
            return shopping.check_prices(db)
    return await run_in_threadpool(work)


@router.get("/filaments/{fid}/prices")
def prices(fid: int, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    f = db.get(Filament, fid) or _404()
    return {"shop_url": f.shop_url, "price": f.shop_price, "compare": f.shop_compare_price,
            "checked_at": f.shop_checked_at.isoformat() if f.shop_checked_at else None,
            "history": shopping.price_history(db, fid)}


# ---------------------------------------------------------------- bestellingen
@router.post("/orders/parse")
async def parse_order(file: UploadFile | None = File(None), text: str | None = None,
                      _: Principal = Depends(editor)):
    data = await file.read(15 * 1024 * 1024 + 1) if file else (text or "").encode()
    name = file.filename if file else "tekst.txt"

    def work():
        with SessionLocal() as db:
            return ords.parse_upload(db, name, data)
    try:
        return await run_in_threadpool(work)
    except ords.OrderError as e:
        raise HTTPException(400, str(e))


@router.post("/orders/parse-text")
async def parse_order_text(body: dict, _: Principal = Depends(editor)):
    def work():
        with SessionLocal() as db:
            return ords.parse_upload(db, "tekst.txt", str(body.get("text") or "").encode())
    try:
        return await run_in_threadpool(work)
    except ords.OrderError as e:
        raise HTTPException(400, str(e))


@router.post("/orders")
def create_order(body: dict, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    try:
        o = ords.create_order(db, body, p.name)
    except (ords.OrderError, ValueError) as e:
        raise HTTPException(400, str(e))
    return ords.order_out(db, o)


@router.get("/orders")
def list_orders(status: str | None = None, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    q = select(Order).order_by(Order.id.desc()).limit(200)
    if status:
        q = q.where(Order.status == status)
    return [ords.order_out(db, o) for o in db.scalars(q)]


@router.get("/orders/{oid}")
def get_order(oid: int, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    return ords.order_out(db, db.get(Order, oid) or _404())


@router.put("/orders/{oid}")
def update_order(oid: int, body: dict, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    o = db.get(Order, oid) or _404()
    for k in ("shop", "reference", "shipping_incl", "discount_incl", "location_id", "notes"):
        if k in body:
            setattr(o, k, body[k])
    db.commit()
    return ords.order_out(db, o)


@router.delete("/orders/{oid}")
def delete_order(oid: int, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    o = db.get(Order, oid) or _404()
    if any(json.loads(ln.spool_ids or "[]") for ln in db.scalars(select(OrderLine).where(OrderLine.order_id == oid))):
        raise HTTPException(400, "Er zijn al rollen van deze bestelling op voorraad gezet; rond hem af in plaats van verwijderen")
    db.delete(o)
    db.commit()
    return {"ok": True}


class ScanIn(BaseModel):
    code: str | None = None
    line_id: int | None = None
    quantity: int = 1
    learn: bool = True
    print_labels: bool | None = None


@router.post("/orders/{oid}/scan")
def scan_order(oid: int, body: ScanIn, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    """Doos scannen bij ontvangst. Met line_id: bevestig welke regel het is (en leer de barcode)."""
    o = db.get(Order, oid) or _404()
    lines = db.scalars(select(OrderLine).where(OrderLine.order_id == oid)).all()
    line = None
    if body.line_id:
        line = next((ln for ln in lines if ln.id == body.line_id), None) or _404("Regel niet gevonden")
        if body.code and body.learn:
            ords.learn(db, body.code, line.filament_id, line.item_id, line.spool_kind)
    elif body.code:
        r = ords.resolve_code(db, body.code)
        open_lines = [ln for ln in lines if ln.received < ln.quantity]
        if r["type"] == "filament":
            cands = [ln for ln in open_lines if ln.filament_id == r["filament_id"]]
            kinds = {ln.spool_kind for ln in cands}
            if r.get("spool_kind"):   # barcode weet of het een refill of een rol met spoel is
                same = [ln for ln in cands if ln.spool_kind == r["spool_kind"]]
                line = (same or [ln for ln in cands if not ln.spool_kind] or [None])[0]
            elif len(kinds) > 1:      # zelfde kleur als refill én met spoel besteld: vragen welke het is
                return {"matched": False, "code": body.code, "resolved": r, "line_ids": [ln.id for ln in cands],
                        "message": "Deze kleur staat als refill én met spoel in de bestelling. Kies welke het is; "
                                   "de app onthoudt het voor deze barcode."}
            else:
                line = cands[0] if cands else None
        elif r["type"] == "item":
            line = next((ln for ln in open_lines if ln.item_id == r["item_id"]), None)
        if not line:
            line = next((ln for ln in open_lines if ln.code and ln.code == body.code.strip()), None)
        if not line:
            return {"matched": False, "code": body.code, "resolved": r,
                    "message": "Deze barcode ken ik nog niet. Kies welke regel het is; de app onthoudt hem."
                    if r["type"] == "unknown" else "Dit hoort niet bij een openstaande regel van deze bestelling."}
    else:
        raise HTTPException(400, "Scan een code of kies een regel")
    try:
        created = ords.receive(db, o, line, p.name, max(1, body.quantity))
    except ords.OrderError as e:
        raise HTTPException(400, str(e))
    printed = 0
    if created and body.print_labels is not False:
        printed = lbl.auto_print_spools(db, created)
    db.refresh(o)
    return {"matched": True, "line_id": line.id, "spool_ids": created, "labels_printed": printed,
            "order": ords.order_out(db, o)}


@router.post("/orders/{oid}/complete")
def complete_order(oid: int, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    o = db.get(Order, oid) or _404()
    if o.status != "onderweg":
        raise HTTPException(400, "Al afgerond")
    ords.complete(db, o, p.name)
    return ords.order_out(db, o)


# ---------------------------------------------------------------- barcodes
@router.get("/barcode/{code:path}")
def lookup(code: str, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    from .. import barcode_catalog as bc
    r = ords.resolve_code(db, code)
    if r["type"] == "filament":
        r["last"] = bc.last_spool_info(db, r["filament_id"])
    elif r["type"] == "unknown":
        r = bc.suggest(db, r.get("code") or code.strip())
        if r.get("type") == "unknown" and len(code.strip()) <= 40:
            from .. import bambu_colors   # een Bambu-kleurcode (of tekst met zo'n code)
            info = bambu_colors.lookup(code)
            if info:
                r = {"type": "suggestion", "code": code.strip(), "source": "Bambu Lab-kleurcode",
                     "product": {**info, "article_number": info["code"], "net_weight": 1000}}
    return r


@router.post("/barcodes")
def learn(body: dict, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    if not body.get("code") or not (body.get("filament_id") or body.get("item_id")):
        raise HTTPException(400, "Code en filament of artikel zijn verplicht")
    ords.learn(db, body["code"], body.get("filament_id"), body.get("item_id"), body.get("spool_kind"))
    return {"ok": True}


# ---------------------------------------------------------------- labelprinters
class PrinterIn(BaseModel):
    name: str = Field(max_length=80)
    driver: str = "zpl"
    host: str | None = None
    port: int = 9100
    model: str | None = None
    width_mm: float = 62
    height_mm: float = 29
    dpi: int = 300
    is_default: bool = False
    auto_print: bool = False


@router.get("/label-printers")
def list_printers(_: Principal = Depends(viewer), db: Session = Depends(get_db)):
    return {"printers": [lbl.printer_out(p) for p in db.scalars(select(LabelPrinter).order_by(LabelPrinter.id))],
            "drivers": lbl.DRIVERS}


def _save_printer(db: Session, p: LabelPrinter, body: PrinterIn) -> LabelPrinter:
    if body.driver not in lbl.DRIVERS:
        raise HTTPException(400, "Onbekend printertype")
    if not (10 <= body.width_mm <= 150 and 10 <= body.height_mm <= 300 and 150 <= body.dpi <= 600):
        raise HTTPException(400, "Formaat buiten bereik (10-150 × 10-300 mm, 150-600 dpi)")
    for k, v in body.model_dump().items():
        setattr(p, k, v.strip() if isinstance(v, str) else v)
    if body.is_default:
        for other in db.scalars(select(LabelPrinter).where(LabelPrinter.id != (p.id or 0))):
            other.is_default = False
    db.add(p)
    db.commit()
    return p


@router.post("/label-printers")
def add_printer(body: PrinterIn, _: Principal = Depends(admin), db: Session = Depends(get_db)):
    first = not db.scalar(select(LabelPrinter.id).limit(1))
    if first:
        body.is_default = True
    return lbl.printer_out(_save_printer(db, LabelPrinter(), body))


@router.put("/label-printers/{pid}")
def edit_printer(pid: int, body: PrinterIn, _: Principal = Depends(admin), db: Session = Depends(get_db)):
    return lbl.printer_out(_save_printer(db, db.get(LabelPrinter, pid) or _404(), body))


@router.delete("/label-printers/{pid}")
def del_printer(pid: int, _: Principal = Depends(admin), db: Session = Depends(get_db)):
    p = db.get(LabelPrinter, pid)
    if p:
        db.delete(p)
        db.commit()
    return {"ok": True}


class PrintIn(BaseModel):
    printer_id: int | None = None
    spool_ids: list[int] = []
    item_ids: list[int] = []
    location_ids: list[int] = []
    copies: int = 1
    test: bool = False


def _contents(db: Session, body: PrintIn) -> list[dict]:
    if body.test:
        return [{"title": "SpoolBunker", "big": "Testlabel", "small": "Het werkt!", "id": "#0",
                 "date": __import__("datetime").datetime.now().strftime("%d-%m-%Y"), "qr": "https://spoolbunker.local", "color": None}]
    try:
        return ([lbl.content_for(db, "spool", i) for i in body.spool_ids] + [lbl.content_for(db, "item", i) for i in body.item_ids]
                + [lbl.content_for(db, "location", i) for i in body.location_ids])
    except lbl.LabelError as e:
        raise HTTPException(404, str(e))


@router.post("/labels/print")
async def print_labels(body: PrintIn, _: Principal = Depends(editor)):
    def work():
        with SessionLocal() as db:
            p = db.get(LabelPrinter, body.printer_id) if body.printer_id else lbl.default_printer(db)
            if not p:
                raise lbl.LabelError("Voeg eerst een labelprinter toe bij Instellingen > Labels")
            contents = _contents(db, body)
            if not contents:
                raise lbl.LabelError("Niets om te printen")
            return lbl.print_labels(db, p, contents, max(1, min(body.copies, 20)))
    try:
        return await run_in_threadpool(work)
    except lbl.LabelError as e:
        raise HTTPException(400, str(e))


@router.post("/labels/preview")
def preview(body: PrintIn, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    p = db.get(LabelPrinter, body.printer_id) if body.printer_id else lbl.default_printer(db)
    w, h, dpi = (p.width_mm, p.height_mm, p.dpi) if p else (62, 29, 300)
    contents = _contents(db, body)[:1]
    if not contents:
        raise HTTPException(400, "Niets om te tonen")
    return Response(lbl.png(lbl.render(contents[0], w, h, dpi)), media_type="image/png")
