"""Verzoeken, uitlenen en verkopen tussen vrienden, aan beide kanten bijgehouden.

Een verzoek, uitlening of verkoop heeft aan beide kanten hetzelfde uid. Elke wijziging wordt naar de vriend
gestuurd; lukt dat niet, dan wordt het later opnieuw geprobeerd (synced=False) waar dat kan.
"""
import logging
import secrets
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import appsettings, audit, events, notify, services
from . import federation as fed
from .models import Filament, Friend, FriendRequest, Loan, Sale, Spool, utcnow

log = logging.getLogger("trade")


class TradeError(Exception):
    pass


def new_uid() -> str:
    return secrets.token_hex(12)


def _iso(d):
    return services._aware(d).isoformat() if d else None


def _dt(s):
    if not s:
        return None
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return d if d.tzinfo else d.astimezone()
    except ValueError:
        return None


def product(s: Spool) -> dict:
    f = s.filament
    return {"label": f"{f.manufacturer.name} {f.material} {f.name}", "manufacturer": f.manufacturer.name,
            "material": f.material, "color_name": f.name, "color_hex": f.color_hex, "color_hexes": services.colors_of(f),
            "color_mode": f.color_mode, "article_number": f.article_number, "net_weight": s.initial_weight,
            "remaining_weight": round(s.remaining_weight or 0), "spool_kind": s.spool_kind,
            "nozzle_temp": f.nozzle_temp, "bed_temp": f.bed_temp, "diameter": f.diameter}


def request_out(db: Session, r: FriendRequest) -> dict:
    fr = db.get(Friend, r.friend_id)
    f = db.get(Filament, r.filament_id) if r.filament_id and r.direction == "in" else None
    spools = []
    if f:
        spools = [{"id": s.id, "label": services.spool_label(s), "remaining_weight": round(s.remaining_weight or 0),
                   "status": s.status, "spool_kind": s.spool_kind, "location": s.location.name if s.location else None,
                   "price_incl": round(s.price_excl * (1 + (s.vat_rate or 0) / 100), 2) if s.price_excl else None,
                   "created_at": _iso(s.created_at)}
                  for s in sorted((x for x in f.spools if x.status in services.ACTIVE_STATUSES),
                                  key=lambda x: (x.status != "open", x.purchased_at or x.created_at))]
    return {"id": r.id, "uid": r.uid, "direction": r.direction, "friend_id": r.friend_id,
            "friend": fr.name if fr else "?", "filament_id": r.filament_id, "label": r.label, "color_hex": r.color_hex or (f.color_hex if f else None),
            "quantity": r.quantity, "message": r.message, "contact": r.contact, "from_user": r.from_user,
            "status": r.status, "answer": r.answer, "decided_by": r.decided_by,
            "created_at": _iso(r.created_at), "decided_at": _iso(r.decided_at), "spools": spools}


def sale_out(db: Session, s: Sale) -> dict:
    return {"id": s.id, "uid": s.uid, "direction": s.direction, "friend_id": s.friend_id, "person": s.person,
            "spool_id": s.spool_id, "label": s.label, "color_hex": s.color_hex, "price_incl": s.price_incl,
            "paid": s.paid, "paid_at": _iso(s.paid_at), "created_at": _iso(s.created_at)}


# ---------------------------------------------------------------- verzoek versturen / ontvangen
def remember_outgoing(db: Session, f: Friend, body: dict, actor: str) -> str:
    uid = new_uid()
    ref = body.get("ref") or {}
    db.add(FriendRequest(uid=uid, friend_id=f.id, direction="out", filament_id=ref.get("id") if ref.get("type") == "filament" else None,
                         label=str(body.get("label") or "")[:200], quantity=body.get("quantity") or 1,
                         message=body.get("message"), contact=body.get("contact"), from_user=actor,
                         color_hex=body.get("color_hex")))
    db.commit()
    return uid


def receive_request(db: Session, f: Friend, body: dict) -> FriendRequest | None:
    """Spoedverzoek binnen: bewaren zodat het geaccepteerd of afgewezen kan worden."""
    ref = body.get("ref") or {}
    if ref.get("type") != "filament" or not body.get("uid"):
        return None
    r = db.scalar(select(FriendRequest).where(FriendRequest.uid == body["uid"], FriendRequest.friend_id == f.id))
    if r:
        return r
    fil = db.get(Filament, ref.get("id"))
    r = FriendRequest(uid=str(body["uid"])[:32], friend_id=f.id, direction="in", filament_id=fil.id if fil else None,
                      label=str(body.get("label") or (f"{fil.manufacturer.name} {fil.material} {fil.name}" if fil else ""))[:200],
                      color_hex=fil.color_hex if fil else None, quantity=body.get("quantity") or 1,
                      message=(body.get("message") or None), contact=(body.get("contact") or None),
                      from_user=str(body.get("from_user") or f.name)[:120])
    db.add(r)
    db.commit()
    return r


# ---------------------------------------------------------------- beslissen (eigenaar)
def decide(db: Session, r: FriendRequest, decision: str, actor: str, spool_ids: list[int] | None = None,
           price_incl: float | None = None, due_at: str | None = None, message: str | None = None) -> dict:
    if r.direction != "in":
        raise TradeError("Alleen een verzoek aan jou kun je accepteren of afwijzen")
    if r.status != "open":
        raise TradeError("Dit verzoek is al afgehandeld")
    f = db.get(Friend, r.friend_id)
    if not f:
        raise TradeError("Deze vriend is niet meer gekoppeld")
    spools: list[Spool] = []
    if decision in ("loan", "sale"):
        for sid in spool_ids or []:
            s = db.get(Spool, sid)
            if not s or s.status not in services.ACTIVE_STATUSES:
                raise TradeError(f"Rol #{sid} is niet (meer) beschikbaar")
            if decision == "loan" and db.scalar(select(Loan).where(Loan.spool_id == s.id, Loan.returned_at.is_(None))):
                raise TradeError(f"Rol #{sid} is al uitgeleend")
            spools.append(s)
        if not spools:
            raise TradeError("Kies welke rol(len) je meegeeft")
    due = _dt(due_at) or (utcnow() + timedelta(days=int(appsettings.get("loan_default_days") or 14)))
    items, loans, sales = [], [], []
    for s in spools:
        uid = new_uid()
        it = {**product(s), "uid": uid}
        if decision == "sale":
            it["price_incl"] = price_incl
        items.append(it)
    payload = {"decision": decision, "message": (message or "").strip()[:1000] or None, "items": items,
               "due_at": _iso(due) if decision == "loan" else None, "by": actor}
    # eerst de vriend: lukt dat niet, dan verandert er hier niets
    fed.call(db, f, "POST", f"/requests/{r.uid}/decision", payload, timeout=12)
    for s, it in zip(spools, items):
        if decision == "loan":
            ln = Loan(direction="out", spool_id=s.id, label=services.spool_label(s), person=f.name, friend_id=f.id,
                      remote_uid=it["uid"], color_hex=s.filament.color_hex, quantity=1, due_at=due,
                      note=f"Op verzoek van {r.from_user}" if r.from_user else None, created_by=actor)
            db.add(ln)
            loans.append(ln)
        else:
            s.status = "verkocht"
            sale = Sale(uid=it["uid"], friend_id=f.id, person=f.name, direction="out", spool_id=s.id,
                        label=services.spool_label(s), color_hex=s.filament.color_hex, price_incl=price_incl,
                        request_uid=r.uid, created_by=actor)
            db.add(sale)
            sales.append(sale)
    r.status = {"loan": "uitgeleend", "sale": "verkocht"}.get(decision, "afgewezen")
    r.answer, r.decided_by, r.decided_at = payload["message"], actor, utcnow()
    db.commit()
    for s in spools:
        events.spool_changed(s.id)
        services.check_filament(db, s.filament_id)
    audit.log(db, actor, {"loan": "uitgeleend aan vriend", "sale": "verkocht aan vriend"}.get(decision, "verzoek afgewezen"),
              "friend_request", r.id, f"{r.label} – {f.name}")
    return request_out(db, r)


def receive_decision(db: Session, f: Friend, uid: str, body: dict) -> None:
    """Bij de vrager: antwoord op het verzoek verwerken."""
    r = db.scalar(select(FriendRequest).where(FriendRequest.uid == uid, FriendRequest.friend_id == f.id))
    dec = body.get("decision")
    by = str(body.get("by") or f.name)[:120]
    if r:
        r.status = {"loan": "uitgeleend", "sale": "verkocht"}.get(dec, "afgewezen")
        r.answer, r.decided_by, r.decided_at = body.get("message"), by, utcnow()
    items = body.get("items") or []
    added_spools = []
    for it in items:
        if dec == "loan":
            if not db.scalar(select(Loan).where(Loan.remote_uid == it["uid"], Loan.friend_id == f.id)):
                db.add(Loan(direction="in", label=str(it.get("label") or "")[:200], person=f.name, friend_id=f.id,
                            remote_uid=it["uid"], color_hex=it.get("color_hex"), quantity=1, due_at=_dt(body.get("due_at")),
                            note=f"{it.get('remaining_weight', '?')} g over bij uitlenen", created_by=by))
        elif dec == "sale":
            if db.scalar(select(Sale).where(Sale.uid == it["uid"], Sale.friend_id == f.id)):
                continue
            spool = services.quick_add(db, {
                "manufacturer": it.get("manufacturer") or "Onbekend", "material": it.get("material") or "PLA",
                "color_name": it.get("color_name") or "?", "color_hex": it.get("color_hex") or "#888888",
                "color_hexes": it.get("color_hexes"), "color_mode": it.get("color_mode"),
                "article_number": it.get("article_number"), "net_weight": it.get("net_weight"),
                "remaining_weight": it.get("remaining_weight"), "spool_kind": it.get("spool_kind"),
                "nozzle_temp": it.get("nozzle_temp"), "bed_temp": it.get("bed_temp"),
                "price": it.get("price_incl"), "prices_include_vat": True, "supplier": f.name,
                "order_ref": f"vriend:{it['uid'][:8]}", "quantity": 1}, actor=f"vriend {f.name}")[0]
            if (it.get("remaining_weight") or 0) < (it.get("net_weight") or 0) * 0.98:
                spool.status = "open"
            added_spools.append(spool)
            db.add(Sale(uid=it["uid"], friend_id=f.id, person=f.name, direction="in", spool_id=spool.id,
                        label=str(it.get("label") or "")[:200], color_hex=it.get("color_hex"),
                        price_incl=it.get("price_incl"), request_uid=uid, created_by=by))
    db.commit()
    n = len(items)
    label = (r.label if r else (items[0]["label"] if items else ""))
    msg = body.get("message") or ""
    if dec == "loan":
        notify.send(db, "friend_request", f"{f.name} leent je {n}× {label}",
                    f"Terug vóór {_dt(body.get('due_at')).strftime('%d-%m-%Y') if body.get('due_at') else '—'}."
                    + (f"\n“{msg}”" if msg else ""), actions=[{"id": "open", "label": "Bekijken", "url": "#/uitlenen"}],
                    event_type="friend_request_accepted")
    elif dec == "sale":
        price = items[0].get("price_incl") if items else None
        notify.send(db, "friend_request", f"{f.name} verkoopt je {n}× {label}",
                    (f"€ {price:.2f} per rol. " if price else "") + "De rol staat in je voorraad." + (f"\n“{msg}”" if msg else ""),
                    actions=[{"id": "open", "label": "Bekijken", "url": "#/uitlenen"}], event_type="friend_request_accepted")
        for s in added_spools:
            events.spool_changed(s.id)
    else:
        notify.send(db, "friend_request", f"{f.name} kan {label} niet missen",
                    msg or "Je verzoek is afgewezen.", level="info", event_type="friend_request_rejected")


# ---------------------------------------------------------------- uitlenen buiten een verzoek om
def push_loan(db: Session, ln: Loan) -> bool:
    """Handmatig uitgeleend aan een gekoppelde vriend: bij hem als 'geleend van' zetten."""
    f = db.get(Friend, ln.friend_id) if ln.friend_id else None
    if not f or ln.direction != "out":
        return False
    if not ln.remote_uid:
        ln.remote_uid = new_uid()
    s = db.get(Spool, ln.spool_id) if ln.spool_id else None
    body = {"uid": ln.remote_uid, "label": (product(s)["label"] if s else ln.label), "color_hex": ln.color_hex or (s.filament.color_hex if s else None),
            "due_at": _iso(ln.due_at), "quantity": ln.quantity, "note": ln.note, "by": ln.created_by,
            "remaining_weight": round(s.remaining_weight) if s else None}
    try:
        fed.call(db, f, "POST", "/loans", body, timeout=10)
        ln.synced = True
    except fed.FriendError as e:
        log.info("Uitlening naar %s doorgeven mislukt: %s", f.name, e)
        ln.synced = False
    db.commit()
    return ln.synced


def receive_loan(db: Session, f: Friend, body: dict) -> None:
    uid = str(body.get("uid") or "")[:32]
    if not uid or db.scalar(select(Loan).where(Loan.remote_uid == uid, Loan.friend_id == f.id)):
        return
    db.add(Loan(direction="in", label=str(body.get("label") or "")[:200], person=f.name, friend_id=f.id, remote_uid=uid,
                color_hex=body.get("color_hex"), quantity=body.get("quantity") or 1, due_at=_dt(body.get("due_at")),
                note=(f"{body['remaining_weight']} g over bij uitlenen" if body.get("remaining_weight") is not None else None),
                created_by=str(body.get("by") or f.name)[:120]))
    db.commit()
    notify.send(db, "friend_request", f"{f.name} heeft je {body.get('label')} uitgeleend",
                f"Terug vóór {_dt(body.get('due_at')).strftime('%d-%m-%Y')}." if body.get("due_at") else "",
                actions=[{"id": "open", "label": "Bekijken", "url": "#/uitlenen"}], event_type="friend_loan")


def push_return(db: Session, ln: Loan, actor: str) -> bool:
    f = db.get(Friend, ln.friend_id) if ln.friend_id else None
    if not f or not ln.remote_uid:
        return False
    try:
        fed.call(db, f, "POST", f"/loans/{ln.remote_uid}/returned", {"by": actor}, timeout=10)
        return True
    except fed.FriendError as e:
        log.info("Teruggave doorgeven aan %s mislukt: %s", f.name, e)
        return False


def receive_return(db: Session, f: Friend, uid: str, body: dict) -> None:
    ln = db.scalar(select(Loan).where(Loan.remote_uid == uid, Loan.friend_id == f.id))
    if not ln or ln.returned_at:
        return
    ln.returned_at = utcnow()
    db.commit()
    if ln.spool_id:
        events.spool_changed(ln.spool_id)
    who = body.get("by") or f.name
    if ln.direction == "out":
        notify.send(db, "loan_due", f"{f.name} heeft {ln.label} teruggegeven", f"Gemeld door {who}.",
                    actions=[{"id": "open", "label": "Bekijken", "url": "#/uitlenen"}], event_type="friend_loan_returned")
    else:
        notify.send(db, "loan_due", f"{f.name} heeft {ln.label} terug ontvangen", "", event_type="friend_loan_returned")


# ---------------------------------------------------------------- betalingen
def mark_paid(db: Session, sale: Sale, paid: bool, actor: str) -> dict:
    sale.paid = paid
    sale.paid_at = utcnow() if paid else None
    if sale.direction == "out" and sale.spool_id:
        s = db.get(Spool, sale.spool_id)
        if s and s.status in ("verkocht", "archief"):
            s.status = "archief" if paid else "verkocht"
    db.commit()
    f = db.get(Friend, sale.friend_id) if sale.friend_id else None
    synced = None
    if f:
        try:
            fed.call(db, f, "POST", f"/sales/{sale.uid}/paid", {"paid": paid, "by": actor}, timeout=10)
            synced = True
        except fed.FriendError:
            synced = False
    audit.log(db, actor, "verkoop voldaan" if paid else "verkoop weer open", "sale", sale.id, f"{sale.label} – {sale.person}")
    return {**sale_out(db, sale), "synced": synced}


def receive_paid(db: Session, f: Friend, uid: str, body: dict) -> None:
    sale = db.scalar(select(Sale).where(Sale.uid == uid, Sale.friend_id == f.id))
    if not sale:
        return
    sale.paid = bool(body.get("paid"))
    sale.paid_at = utcnow() if sale.paid else None
    db.commit()
    if sale.paid and sale.direction == "in":
        notify.send(db, "friend_request", f"{f.name}: betaling ontvangen", f"Voor {sale.label}. Bedankt!", level="info",
                    event_type="friend_sale_paid")
