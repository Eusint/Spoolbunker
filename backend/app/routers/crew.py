"""Telronde, reserveren, uitlenen, groepsbestellingen en statistieken."""
import json
import secrets
from collections import defaultdict
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import appsettings, audit, events, notify, services
from .. import orders as ords
from ..auth import Principal, require
from ..db import get_db
from ..models import (Filament, GroupOrder, GroupOrderLine, Item, Loan, Location, Reservation, Spool, StockCount,
                      UsageEvent, utcnow)

router = APIRouter(prefix="/api", tags=["crew"])
viewer, editor, admin = require("viewer"), require("editor"), require("admin")


def _404(what="Niet gevonden"):
    raise HTTPException(404, what)


def _dt(s) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None


def _iso(dt):
    return services._iso(dt)


# ====================================================================== telronde (inventarisatie)
def _count_out(db: Session, c: StockCount) -> dict:
    expected = json.loads(c.expected or "[]")
    found = json.loads(c.found or "{}")
    rows = []
    for sid in sorted(set(expected) | {int(k) for k in found}):
        s = db.get(Spool, sid)
        f = found.get(str(sid))
        rows.append({"spool_id": sid, "label": services.spool_label(s) if s else f"Rol #{sid}",
                     "color_hex": s.filament.color_hex if s else None,
                     "location": services.location_out(s.location)["path"] if s and s.location else None,
                     "expected": sid in expected, "found": bool(f), "weight": (f or {}).get("weight"),
                     "remaining": s.remaining_weight if s else None})
    return {"id": c.id, "status": c.status, "location_id": c.location_id,
            "location": (db.get(Location, c.location_id).name if c.location_id and db.get(Location, c.location_id) else "Alle locaties"),
            "started_by": c.started_by, "created_at": _iso(c.created_at), "finished_at": _iso(c.finished_at),
            "rows": rows, "expected_count": len(expected), "found_count": sum(1 for r in rows if r["found"] and r["expected"]),
            "missing_count": sum(1 for r in rows if r["expected"] and not r["found"]),
            "extra_count": sum(1 for r in rows if r["found"] and not r["expected"]),
            "result": json.loads(c.result or "{}")}


@router.get("/counts")
def list_counts(_: Principal = Depends(viewer), db: Session = Depends(get_db)):
    return [{k: v for k, v in _count_out(db, c).items() if k != "rows"}
            for c in db.scalars(select(StockCount).order_by(StockCount.id.desc()).limit(30))]


@router.post("/counts")
def start_count(body: dict, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    if db.scalar(select(StockCount).where(StockCount.status == "bezig")):
        raise HTTPException(400, "Er loopt al een telronde; rond die eerst af")
    lid = body.get("location_id")
    q = select(Spool.id).where(Spool.status.in_(services.ACTIVE_STATUSES))
    if lid:
        q = q.where(Spool.location_id.in_(services.location_ids(db, int(lid))))
    c = StockCount(location_id=lid, expected=json.dumps(list(db.scalars(q))), started_by=p.name)
    db.add(c)
    db.commit()
    return _count_out(db, c)


@router.get("/counts/{cid}")
def get_count(cid: int, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    return _count_out(db, db.get(StockCount, cid) or _404())


@router.post("/counts/{cid}/scan")
def count_scan(cid: int, body: dict, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    c = db.get(StockCount, cid) or _404()
    if c.status != "bezig":
        raise HTTPException(400, "Deze telronde is al afgerond")
    sid = body.get("spool_id")
    if not sid and body.get("code"):
        r = ords.resolve_code(db, body["code"])
        if r["type"] != "spool":
            return {"ok": False, "message": "Dit is geen label van een rol" if r["type"] != "unknown" else "Onbekende code",
                    "resolved": r}
        sid = r["spool_id"]
    s = db.get(Spool, int(sid or 0)) or _404("Rol niet gevonden")
    found = json.loads(c.found or "{}")
    undo = body.get("undo")
    if undo:
        found.pop(str(s.id), None)
    else:
        found[str(s.id)] = {"weight": body.get("weight"), "at": utcnow().isoformat(), "by": p.name}
    c.found = json.dumps(found)
    db.commit()
    return {"ok": True, "spool_id": s.id, "label": services.spool_label(s),
            "expected": s.id in json.loads(c.expected or "[]"), "count": _count_out(db, c)}


@router.post("/counts/{cid}/finish")
def count_finish(cid: int, body: dict, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    """missing: 'keep' (niets doen) | 'archive' (als kwijt archiveren); move_extra: rollen naar deze locatie;
    apply_weights: ingevoerde gewichten overnemen."""
    c = db.get(StockCount, cid) or _404()
    if c.status != "bezig":
        raise HTTPException(400, "Al afgerond")
    expected = set(json.loads(c.expected or "[]"))
    found = json.loads(c.found or "{}")
    missing = [sid for sid in expected if str(sid) not in found]
    extra = [int(k) for k in found if int(k) not in expected]
    res = {"missing": missing, "extra": extra, "archived": [], "moved": [], "weighed": []}
    if body.get("missing") == "archive":
        for sid in missing:
            s = db.get(Spool, sid)
            if s:
                s.status, s.notes = "archief", ((s.notes or "") + f"\nNiet gevonden bij telronde {c.id}").strip()
                res["archived"].append(sid)
    if body.get("move_extra", True) and c.location_id:
        for sid in extra:
            s = db.get(Spool, sid)
            if s:
                services.move_spool(db, s, c.location_id, p.name)
                res["moved"].append(sid)
    if body.get("apply_weights", True):
        for k, v in found.items():
            if v.get("weight") not in (None, ""):
                s = db.get(Spool, int(k))
                if s:
                    services.apply_gross_weight(db, s, float(v["weight"]), "telronde", p.name, f"telronde {c.id}")
                    res["weighed"].append(int(k))
    c.status, c.finished_at, c.result = "afgerond", utcnow(), json.dumps(res)
    db.commit()
    audit.log(db, p.name, "telronde afgerond", "count", c.id,
              f"{len(expected) - len(missing)}/{len(expected)} gevonden, {len(extra)} extra")
    events.catalog_changed()
    return _count_out(db, c)


@router.delete("/counts/{cid}")
def count_cancel(cid: int, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    c = db.get(StockCount, cid)
    if c:
        db.delete(c)
        db.commit()
    return {"ok": True}


# ====================================================================== reserveren
class ReserveIn(BaseModel):
    project: str = Field(max_length=160)
    grams: float | None = None
    until: str | None = None


def reservation_out(r: Reservation) -> dict:
    return {"id": r.id, "spool_id": r.spool_id, "project": r.project, "grams": r.grams, "by": r.reserved_by,
            "until": _iso(r.until), "created_at": _iso(r.created_at)}


@router.get("/reservations")
def list_reservations(_: Principal = Depends(viewer), db: Session = Depends(get_db)):
    out = []
    for r in db.scalars(select(Reservation).order_by(Reservation.until.is_(None), Reservation.until)):
        s = db.get(Spool, r.spool_id)
        out.append({**reservation_out(r), "label": services.spool_label(s) if s else f"Rol #{r.spool_id}",
                    "color_hex": s.filament.color_hex if s else None})
    return out


@router.post("/spools/{sid}/reserve")
def reserve(sid: int, body: ReserveIn, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    s = db.get(Spool, sid) or _404("Rol niet gevonden")
    r = Reservation(spool_id=s.id, project=body.project.strip() or "Project", grams=body.grams,
                    reserved_by=p.name, until=_dt(body.until))
    db.add(r)
    db.commit()
    audit.log(db, p.name, "gereserveerd", "spool", s.id, detail=r.project)
    events.spool_changed(s.id)
    return reservation_out(r)


@router.delete("/reservations/{rid}")
def unreserve(rid: int, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    r = db.get(Reservation, rid)
    if r:
        sid = r.spool_id
        db.delete(r)
        db.commit()
        events.spool_changed(sid)
    return {"ok": True}


# ====================================================================== uitlenen / lenen
class LoanIn(BaseModel):
    direction: str = "out"
    spool_id: int | None = None
    item_id: int | None = None
    label: str | None = None
    person: str = Field(max_length=120)
    friend_id: int | None = None
    quantity: float = 1
    due_at: str | None = None
    note: str | None = None


def loan_out(db: Session, ln: Loan) -> dict:
    overdue = bool(ln.due_at and not ln.returned_at and services._aware(ln.due_at) < utcnow())
    return {"id": ln.id, "direction": ln.direction, "spool_id": ln.spool_id, "item_id": ln.item_id, "label": ln.label,
            "person": ln.person, "friend_id": ln.friend_id, "quantity": ln.quantity, "due_at": _iso(ln.due_at),
            "returned_at": _iso(ln.returned_at), "note": ln.note, "created_by": ln.created_by,
            "created_at": _iso(ln.created_at), "overdue": overdue, "remote": bool(ln.remote_uid), "synced": ln.synced,
            "color_hex": ln.color_hex or (db.get(Spool, ln.spool_id).filament.color_hex if ln.spool_id and db.get(Spool, ln.spool_id) else None)}


@router.get("/loans")
def list_loans(open_only: bool = True, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    q = select(Loan).order_by(Loan.returned_at.is_not(None), Loan.due_at.is_(None), Loan.due_at, Loan.id.desc())
    if open_only:
        q = q.where(Loan.returned_at.is_(None))
    return [loan_out(db, ln) for ln in db.scalars(q.limit(300))]


@router.post("/loans")
def add_loan(body: LoanIn, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    label = body.label
    if body.spool_id:
        s = db.get(Spool, body.spool_id) or _404("Rol niet gevonden")
        label = label or services.spool_label(s)
    elif body.item_id:
        it = db.get(Item, body.item_id) or _404("Artikel niet gevonden")
        label = label or it.name
    if not label:
        raise HTTPException(400, "Wat wordt er geleend?")
    due = _dt(body.due_at) or (utcnow() + timedelta(days=int(appsettings.get("loan_default_days") or 14))
                               if body.direction == "out" else None)
    ln = Loan(direction="in" if body.direction == "in" else "out", spool_id=body.spool_id, item_id=body.item_id,
              label=label[:200], person=body.person.strip(), friend_id=body.friend_id, quantity=body.quantity,
              due_at=due, note=body.note, created_by=p.name)
    if ln.friend_id and ln.spool_id:
        ln.color_hex = db.get(Spool, ln.spool_id).filament.color_hex
    db.add(ln)
    db.commit()
    audit.log(db, p.name, "uitgeleend" if ln.direction == "out" else "geleend", "loan", ln.id, f"{label} – {ln.person}")
    if ln.spool_id:
        events.spool_changed(ln.spool_id)
    out = loan_out(db, ln)
    if ln.friend_id and ln.direction == "out":
        from .. import trade
        out["synced"] = trade.push_loan(db, ln)   # bij de vriend als 'geleend van' zetten
    return out


@router.post("/loans/{lid}/return")
def return_loan(lid: int, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    ln = db.get(Loan, lid) or _404()
    ln.returned_at = utcnow()
    db.commit()
    audit.log(db, p.name, "teruggebracht", "loan", ln.id, f"{ln.label} – {ln.person}")
    if ln.spool_id:
        events.spool_changed(ln.spool_id)
    out = loan_out(db, ln)
    if ln.friend_id and ln.remote_uid:
        from .. import trade
        out["synced"] = trade.push_return(db, ln, p.name)
    return out


@router.delete("/loans/{lid}")
def delete_loan(lid: int, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    ln = db.get(Loan, lid)
    if ln:
        db.delete(ln)
        db.commit()
    return {"ok": True}


def remind_loans(db: Session) -> int:
    n = 0
    for ln in db.scalars(select(Loan).where(Loan.returned_at.is_(None), Loan.reminded.is_(False),
                                            Loan.due_at.is_not(None))):
        if services._aware(ln.due_at) < utcnow():
            ln.reminded = True
            n += 1
            notify.send(db, "loan_due", f"{ln.label} moet terug" if ln.direction == "out" else f"{ln.label} terugbrengen",
                        (f"{ln.person} heeft deze sinds {ln.created_at:%d-%m}." if ln.direction == "out"
                         else f"Je leende dit van {ln.person}."),
                        data={"loan_id": ln.id}, actions=[{"id": "open", "label": "Bekijken", "url": "#/vrienden?tab=lenen"}])
    db.commit()
    return n


# ====================================================================== groepsbestellingen
class GroupIn(BaseModel):
    title: str = Field(max_length=160)
    shop: str | None = None
    deadline: str | None = None
    shipping_incl: float = 0
    discount_incl: float = 0
    shared: bool = True
    status: str | None = None
    notes: str | None = None


class GroupLineIn(BaseModel):
    person: str = Field(max_length=120)
    description: str = Field(max_length=300)
    quantity: float = 1
    unit_price_incl: float = 0
    url: str | None = None
    paid: bool | None = None


def group_out(db: Session, g: GroupOrder, for_friend: bool = False) -> dict:
    lines = db.scalars(select(GroupOrderLine).where(GroupOrderLine.group_id == g.id).order_by(GroupOrderLine.id)).all()
    goods = sum(ln.quantity * ln.unit_price_incl for ln in lines)
    extra = (g.shipping_incl or 0) - (g.discount_incl or 0)
    per = defaultdict(lambda: {"goods": 0.0, "share": 0.0, "total": 0.0, "paid": True, "lines": 0})
    for ln in lines:
        v = ln.quantity * ln.unit_price_incl
        d = per[ln.person]
        d["goods"] += v
        d["lines"] += 1
        d["paid"] = d["paid"] and ln.paid
    for person, d in per.items():
        d["share"] = round(extra * (d["goods"] / goods), 2) if goods else round(extra / max(1, len(per)), 2)
        d["total"] = round(d["goods"] + d["share"], 2)
        d["goods"] = round(d["goods"], 2)
    return {"id": g.id, "uid": g.uid, "title": g.title, "shop": g.shop, "status": g.status,
            "deadline": _iso(g.deadline), "shipping_incl": g.shipping_incl, "discount_incl": g.discount_incl,
            "shared": g.shared, "notes": g.notes, "created_by": g.created_by, "created_at": _iso(g.created_at),
            "goods_total": round(goods, 2), "total": round(goods + extra, 2),
            "per_person": [{"person": k, **v} for k, v in sorted(per.items())],
            "lines": [{"id": ln.id, "person": ln.person, "friend_id": None if for_friend else ln.friend_id,
                       "description": ln.description, "quantity": ln.quantity, "unit_price_incl": ln.unit_price_incl,
                       "url": ln.url, "paid": ln.paid} for ln in lines]}


@router.get("/group-orders")
def list_groups(_: Principal = Depends(viewer), db: Session = Depends(get_db)):
    return [group_out(db, g) for g in db.scalars(select(GroupOrder).order_by(GroupOrder.status == "afgerond",
                                                                             GroupOrder.id.desc()).limit(100))]


@router.post("/group-orders")
def add_group(body: GroupIn, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    g = GroupOrder(uid=secrets.token_hex(8), title=body.title.strip(), shop=body.shop, deadline=_dt(body.deadline),
                   shipping_incl=body.shipping_incl or 0, discount_incl=body.discount_incl or 0, shared=body.shared,
                   notes=body.notes, created_by=p.name)
    db.add(g)
    db.commit()
    return group_out(db, g)


@router.put("/group-orders/{gid}")
def edit_group(gid: int, body: GroupIn, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    g = db.get(GroupOrder, gid) or _404()
    for k in ("title", "shop", "shipping_incl", "discount_incl", "shared", "notes"):
        setattr(g, k, getattr(body, k))
    g.deadline = _dt(body.deadline)
    if body.status in ("open", "besteld", "ontvangen", "afgerond"):
        g.status = body.status
    db.commit()
    return group_out(db, g)


@router.delete("/group-orders/{gid}")
def del_group(gid: int, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    g = db.get(GroupOrder, gid)
    if g:
        db.delete(g)
        db.commit()
    return {"ok": True}


@router.post("/group-orders/{gid}/lines")
def add_group_line(gid: int, body: GroupLineIn, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    g = db.get(GroupOrder, gid) or _404()
    db.add(GroupOrderLine(group_id=g.id, person=body.person.strip(), description=body.description.strip(),
                          quantity=body.quantity, unit_price_incl=body.unit_price_incl or 0, url=body.url,
                          paid=bool(body.paid)))
    db.commit()
    return group_out(db, g)


@router.put("/group-orders/{gid}/lines/{lid}")
def edit_group_line(gid: int, lid: int, body: GroupLineIn, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    ln = db.get(GroupOrderLine, lid)
    if not ln or ln.group_id != gid:
        _404()
    for k in ("person", "description", "quantity", "unit_price_incl", "url"):
        setattr(ln, k, getattr(body, k))
    if body.paid is not None:
        ln.paid = body.paid
    db.commit()
    return group_out(db, db.get(GroupOrder, gid))


@router.delete("/group-orders/{gid}/lines/{lid}")
def del_group_line(gid: int, lid: int, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    ln = db.get(GroupOrderLine, lid)
    if ln and ln.group_id == gid:
        db.delete(ln)
        db.commit()
    return group_out(db, db.get(GroupOrder, gid) or _404())


@router.post("/group-orders/{gid}/paid")
def mark_paid(gid: int, body: dict, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    for ln in db.scalars(select(GroupOrderLine).where(GroupOrderLine.group_id == gid,
                                                      GroupOrderLine.person == body.get("person"))):
        ln.paid = bool(body.get("paid", True))
    db.commit()
    return group_out(db, db.get(GroupOrder, gid) or _404())


# ====================================================================== statistieken
@router.get("/stats")
def stats(period: str | None = None, months: int | None = None, _: Principal = Depends(viewer),
          db: Session = Depends(get_db)):
    from .. import stats as st
    if not period:
        period = {3: "3m", 6: "6m", 24: "24m"}.get(months or 12, "12m")
    return st.compute(db, period)
