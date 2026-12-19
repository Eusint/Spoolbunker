"""Vrienden koppelen en hun voorraad bekijken (zie federation.py)."""
import json
from concurrent.futures import ThreadPoolExecutor

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import appsettings, events, trade
from .. import federation as fed
from ..auth import Principal, require, token_from_headers
from ..db import SessionLocal, get_db
from ..models import Friend, FriendInvite, utcnow

router = APIRouter(tags=["vrienden"])
viewer, editor, admin = require("viewer"), require("editor"), require("admin")


class ScopeIn(BaseModel):
    all: bool = True
    categories: list[int] = []


class InviteIn(BaseModel):
    scope: ScopeIn = ScopeIn()
    label: str | None = Field(default=None, max_length=120)


class LinkIn(BaseModel):
    url: str
    code: str
    scope: ScopeIn = ScopeIn()


class FriendUpdateIn(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    scope: ScopeIn | None = None
    enabled: bool | None = None


class MessageIn(BaseModel):
    kind: str = "message"                       # request | message
    uid: str | None = Field(default=None, max_length=32)
    ref: dict | None = None                     # bv. {"type": "filament", "id": 12}
    label: str | None = Field(default=None, max_length=200)
    quantity: float | None = None
    message: str | None = Field(default=None, max_length=1000)
    contact: str | None = Field(default=None, max_length=200)
    from_user: str | None = Field(default=None, max_length=120)


def _friend(db: Session, fid: int) -> Friend:
    f = db.get(Friend, fid)
    if not f:
        raise HTTPException(404, "Vriend niet gevonden")
    return f


def _err(e: Exception):
    raise HTTPException(502, str(e))


# ====================================================================== API voor vrienden (server-naar-server)
def _peer(request: Request, db: Session = Depends(get_db)) -> Friend:
    f = fed.friend_by_token(db, token_from_headers(request.headers))
    if not f:
        raise HTTPException(401, "Onbekende of ontkoppelde vriend")
    return f


@router.get(f"{fed.API}/info")
def fed_info(db: Session = Depends(get_db)):
    """Openbaar: is hier een Filamentvoorraad die kan koppelen?"""
    return {"app": "filamentvoorraad", "federation": 1, "name": fed.my_name(db)}


@router.get(f"{fed.API}/invite-check")
def fed_invite_check(c: str, request: Request, db: Session = Depends(get_db)):
    try:
        return fed.check_invite(db, c, request.client.host if request.client else "?")
    except fed.FriendError as e:
        raise HTTPException(429, str(e))


@router.post(f"{fed.API}/accept")
def fed_accept(body: dict, request: Request, db: Session = Depends(get_db)):
    try:
        return fed.accept_incoming(db, body, request.client.host if request.client else "?")
    except fed.FriendError as e:
        raise HTTPException(400, str(e))


@router.get(f"{fed.API}/hello")
def fed_hello(f: Friend = Depends(_peer), db: Session = Depends(get_db)):
    return {"name": fed.my_name(db), "you": f.name, "scope": fed.scope_label(db, fed.scope_of(f))}


@router.get(f"{fed.API}/stock")
def fed_stock(q: str | None = None, f: Friend = Depends(_peer), db: Session = Depends(get_db)):
    return fed.shared_stock(db, f, q)


@router.post(f"{fed.API}/message")
def fed_message(body: MessageIn, f: Friend = Depends(_peer), db: Session = Depends(get_db)):
    fed.receive_message(db, f, body.model_dump())
    return {"ok": True}


@router.get(f"{fed.API}/barcode/{{code:path}}")
def fed_barcode(code: str, f: Friend = Depends(_peer), db: Session = Depends(get_db)):
    """Vriend scant een doos die hij niet kent: wat weten wij erover (alleen het product, geen voorraad)."""
    from .. import barcode_catalog as bc
    p = bc.local_product(db, code.strip())
    return {"found": bool(p), "product": p}


@router.get(f"{fed.API}/group-orders")
def fed_groups(f: Friend = Depends(_peer), db: Session = Depends(get_db)):
    from ..models import GroupOrder
    from .crew import group_out
    return [group_out(db, g, for_friend=True) for g in db.scalars(
        select(GroupOrder).where(GroupOrder.shared.is_(True), GroupOrder.status == "open").order_by(GroupOrder.id.desc()))]


class JoinIn(BaseModel):
    person: str = Field(max_length=120)
    description: str = Field(max_length=300)
    quantity: float = 1
    unit_price_incl: float = 0
    url: str | None = None


@router.post(f"{fed.API}/group-orders/{{uid}}/lines")
def fed_group_join(uid: str, body: JoinIn, f: Friend = Depends(_peer), db: Session = Depends(get_db)):
    from ..models import GroupOrder, GroupOrderLine
    g = db.scalar(select(GroupOrder).where(GroupOrder.uid == uid, GroupOrder.shared.is_(True)))
    if not g or g.status != "open":
        raise HTTPException(404, "Groepsbestelling niet (meer) open")
    person = f"{body.person} ({f.name})" if body.person and body.person != f.name else f.name
    db.add(GroupOrderLine(group_id=g.id, person=person[:120], friend_id=f.id, description=body.description,
                          quantity=body.quantity, unit_price_incl=body.unit_price_incl or 0, url=body.url))
    db.commit()
    from .. import notify
    notify.send(db, "group_order", f"{person} doet mee met '{g.title}'",
                f"{body.quantity:g}× {body.description}", data={"group_id": g.id, "friend_id": f.id},
                actions=[{"id": "open", "label": "Bekijken", "url": f"#/inkoop?tab=groep&group={g.id}"}])
    return {"ok": True}


@router.post(f"{fed.API}/unlink")
def fed_unlink(f: Friend = Depends(_peer), db: Session = Depends(get_db)):
    name = f.name
    db.delete(f)
    db.commit()
    from .. import notify
    notify.send(db, "friend_request", f"{name} heeft de koppeling verbroken", "", event_type="friend_unlinked")
    return {"ok": True}


# ====================================================================== eigen gebruikers
@router.get("/api/friends")
def list_friends(_: Principal = Depends(viewer), db: Session = Depends(get_db)):
    return {"me": {"name": fed.my_name(db), "url": fed.my_url(), "instance_name": appsettings.get("instance_name"),
                   "public_url": appsettings.get("public_url")},
            "friends": [fed.friend_out(db, f) for f in db.scalars(select(Friend).order_by(Friend.name))]}


@router.put("/api/friends/me")
def set_me(body: dict, _: Principal = Depends(admin)):
    changes = {}
    if "instance_name" in body:
        changes["instance_name"] = str(body["instance_name"] or "").strip()[:80]
    if "public_url" in body:
        try:
            changes["public_url"] = fed.norm_url(body["public_url"]) if body["public_url"] else ""
        except fed.FriendError as e:
            raise HTTPException(400, str(e))
    appsettings.update(changes)
    return {"ok": True}


@router.post("/api/friends/invite")
def invite(body: InviteIn, p: Principal = Depends(admin), db: Session = Depends(get_db)):
    if not fed.my_url():
        raise HTTPException(400, "Vul eerst 'Jouw adres voor vrienden' in, anders kan je vriend je niet bereiken")
    return fed.create_invite(db, body.scope.model_dump(), body.label, p.name)


@router.get("/api/friends/invites")
def invites(_: Principal = Depends(admin), db: Session = Depends(get_db)):
    from ..services import _aware
    now = utcnow()
    return [{"id": i.id, "label": i.label, "expires_at": _aware(i.expires_at).isoformat(), "by": i.created_by}
            for i in db.scalars(select(FriendInvite).where(FriendInvite.used_at.is_(None)))
            if _aware(i.expires_at) > now]


@router.delete("/api/friends/invites/{iid}")
def delete_invite(iid: int, _: Principal = Depends(admin), db: Session = Depends(get_db)):
    i = db.get(FriendInvite, iid)
    if i:
        db.delete(i)
        db.commit()
    return {"ok": True}


@router.post("/api/friends/link")
async def link(body: LinkIn, _: Principal = Depends(admin)):
    def work():
        with SessionLocal() as db:
            f = fed.link_outgoing(db, body.url, body.code, body.scope.model_dump())
            return fed.friend_out(db, f)
    try:
        return await run_in_threadpool(work)
    except fed.FriendError as e:
        raise HTTPException(400, str(e))


@router.put("/api/friends/{fid}")
def update_friend(fid: int, body: FriendUpdateIn, _: Principal = Depends(admin), db: Session = Depends(get_db)):
    f = _friend(db, fid)
    if body.name:
        f.name = body.name.strip()
    if body.scope is not None:
        f.scope = json.dumps(fed.clean_scope(body.scope.model_dump()))
    if body.enabled is not None:
        f.enabled = body.enabled
    db.commit()
    return fed.friend_out(db, f)


@router.delete("/api/friends/{fid}")
async def unlink(fid: int, _: Principal = Depends(admin)):
    def work():
        with SessionLocal() as db:
            f = _friend(db, fid)
            try:
                fed.call(db, f, "POST", "/unlink", {}, timeout=6)
            except fed.FriendError:
                pass   # vriend offline: hier toch verwijderen
            name = f.name
            db.delete(f)
            db.commit()
            events.publish_event("friend_unlinked", friend_id=fid, name=name)
    await run_in_threadpool(work)
    return {"ok": True}


@router.get("/api/friends/{fid}/test")
async def test(fid: int, _: Principal = Depends(viewer)):
    def work():
        with SessionLocal() as db:
            return fed.call(db, _friend(db, fid), "GET", "/hello", timeout=8)
    try:
        return await run_in_threadpool(work)
    except fed.FriendError as e:
        _err(e)


@router.get("/api/friends/{fid}/stock")
async def friend_stock(fid: int, q: str | None = None, fresh: bool = False, _: Principal = Depends(viewer)):
    def work():
        with SessionLocal() as db:
            return fed.fetch_stock(db, _friend(db, fid), q, max_age=0 if fresh else 45)
    try:
        return await run_in_threadpool(work)
    except fed.FriendError as e:
        _err(e)


@router.get("/api/friends-search")
async def search_all(q: str, _: Principal = Depends(viewer)):
    """Zoeken bij alle vrienden tegelijk."""
    with SessionLocal() as db:
        ids = [f.id for f in db.scalars(select(Friend).where(Friend.enabled.is_(True)))]

    def one(fid: int):
        with SessionLocal() as db:
            f = db.get(Friend, fid)
            try:
                data = fed.fetch_stock(db, f, q)
                return {"friend_id": fid, "friend": f.name, "ok": True, "filaments": data.get("filaments", []),
                        "items": data.get("items", [])}
            except fed.FriendError as e:
                return {"friend_id": fid, "friend": f.name, "ok": False, "error": str(e)}

    def work():
        if not ids:
            return []
        with ThreadPoolExecutor(max_workers=min(8, len(ids))) as ex:
            return list(ex.map(one, ids))
    return await run_in_threadpool(work)


@router.get("/api/friends-stock")
async def friends_stock(fresh: bool = False, _: Principal = Depends(viewer)):
    """Voorraad van alle gekoppelde vrienden samen (wat zij met jou delen), met een overzicht per categorie."""
    with SessionLocal() as db:
        ids = [f.id for f in db.scalars(select(Friend).where(Friend.enabled.is_(True)))]

    def one(fid: int):
        with SessionLocal() as db:
            f = db.get(Friend, fid)
            try:
                data = fed.fetch_stock(db, f, None, max_age=0 if fresh else 120)
                return {"friend_id": fid, "friend": f.name, "ok": True, "filaments": data.get("filaments", []),
                        "items": data.get("items", []), "generated": data.get("generated")}
            except fed.FriendError as e:
                return {"friend_id": fid, "friend": f.name, "ok": False, "error": str(e), "filaments": [], "items": []}

    def work():
        if not ids:
            return []
        with ThreadPoolExecutor(max_workers=min(8, len(ids))) as ex:
            return list(ex.map(one, ids))
    res = await run_in_threadpool(work)
    mats: dict[str, int] = {}
    cats: dict[str, dict] = {}
    rolls = 0
    for fr in res:
        for x in fr["filaments"]:
            n = int(x.get("count") or 0) - int(x.get("lent") or 0)
            rolls += max(n, 0)
            m = x.get("material") or "Overig"
            mats[m] = mats.get(m, 0) + max(n, 0)
        for it in fr["items"]:
            path = (it.get("category") or "Overig").split(" › ")
            c = cats.setdefault(path[0], {"name": path[0], "icon": it.get("icon"), "count": 0, "children": {}})
            q = float(it.get("quantity") or 0)
            c["count"] += q
            if len(path) > 1:
                c["children"][path[1]] = c["children"].get(path[1], 0) + q
    tree = {"rolls": rolls, "materials": [{"name": k, "count": v} for k, v in sorted(mats.items(), key=lambda kv: (-kv[1], kv[0]))],
            "categories": [{"name": c["name"], "icon": c["icon"], "count": round(c["count"], 2),
                            "children": [{"name": k, "count": round(v, 2)} for k, v in sorted(c["children"].items())]}
                           for c in sorted(cats.values(), key=lambda c: c["name"].lower())]}
    return {"friends": res, "tree": tree}


@router.get("/api/friends/{fid}/group-orders")
async def friend_groups(fid: int, _: Principal = Depends(viewer)):
    def work():
        with SessionLocal() as db:
            return fed.call(db, _friend(db, fid), "GET", "/group-orders", timeout=10)
    try:
        return await run_in_threadpool(work)
    except fed.FriendError as e:
        _err(e)


@router.post("/api/friends/{fid}/group-orders/{uid}/join")
async def friend_group_join(fid: int, uid: str, body: JoinIn, p: Principal = Depends(editor)):
    data = body.model_dump()
    data["person"] = data.get("person") or p.name

    def work():
        with SessionLocal() as db:
            return fed.call(db, _friend(db, fid), "POST", f"/group-orders/{uid}/lines", data)
    try:
        return await run_in_threadpool(work)
    except fed.FriendError as e:
        _err(e)


@router.post("/api/friends/{fid}/message")
async def message(fid: int, body: MessageIn, p: Principal = Depends(viewer)):
    data = body.model_dump()
    data["from_user"] = p.name

    def work():
        with SessionLocal() as db:
            f = _friend(db, fid)
            if data.get("kind") == "request" and (data.get("ref") or {}).get("type") == "filament":
                data["uid"] = trade.remember_outgoing(db, f, data, p.name)
            return fed.send_message(db, f, data)
    try:
        await run_in_threadpool(work)
    except fed.FriendError as e:
        _err(e)
    return {"ok": True}



# ====================================================================== verzoeken, uitlenen en verkopen tussen vrienden
@router.post(f"{fed.API}/requests/{{uid}}/decision")
def fed_decision(uid: str, body: dict, f: Friend = Depends(_peer), db: Session = Depends(get_db)):
    trade.receive_decision(db, f, uid, body)
    return {"ok": True}


@router.post(f"{fed.API}/loans")
def fed_loan(body: dict, f: Friend = Depends(_peer), db: Session = Depends(get_db)):
    trade.receive_loan(db, f, body)
    return {"ok": True}


@router.post(f"{fed.API}/loans/{{uid}}/returned")
def fed_loan_returned(uid: str, body: dict, f: Friend = Depends(_peer), db: Session = Depends(get_db)):
    trade.receive_return(db, f, uid, body)
    return {"ok": True}


@router.post(f"{fed.API}/sales/{{uid}}/paid")
def fed_sale_paid(uid: str, body: dict, f: Friend = Depends(_peer), db: Session = Depends(get_db)):
    trade.receive_paid(db, f, uid, body)
    return {"ok": True}


@router.get("/api/friend-requests")
def list_requests(status: str | None = None, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    from ..models import FriendRequest
    q = select(FriendRequest).order_by(FriendRequest.status != "open", FriendRequest.id.desc())
    if status:
        q = q.where(FriendRequest.status == status)
    return [trade.request_out(db, r) for r in db.scalars(q.limit(100))]


@router.get("/api/friend-requests/{rid}")
def get_request(rid: int, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    from ..models import FriendRequest
    r = db.get(FriendRequest, rid)
    if not r:
        raise HTTPException(404, "Verzoek niet gevonden")
    return trade.request_out(db, r)


class DecideIn(BaseModel):
    decision: str                     # loan | sale | reject
    spool_ids: list[int] = []
    price_incl: float | None = None
    due_at: str | None = None
    message: str | None = Field(default=None, max_length=1000)


@router.post("/api/friend-requests/{rid}/decide")
async def decide_request(rid: int, body: DecideIn, p: Principal = Depends(require("editor"))):
    if body.decision not in ("loan", "sale", "reject"):
        raise HTTPException(400, "Kies uitlenen, verkopen of afwijzen")

    def work():
        from ..models import FriendRequest
        with SessionLocal() as db:
            r = db.get(FriendRequest, rid)
            if not r:
                raise HTTPException(404, "Verzoek niet gevonden")
            return trade.decide(db, r, body.decision, p.name, body.spool_ids, body.price_incl, body.due_at, body.message)
    try:
        return await run_in_threadpool(work)
    except trade.TradeError as e:
        raise HTTPException(400, str(e))
    except fed.FriendError as e:
        raise HTTPException(502, f"Je vriend is niet bereikbaar, er is niets veranderd. ({e})")


@router.get("/api/sales")
def list_sales(open_only: bool = True, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    from ..models import Sale
    q = select(Sale).order_by(Sale.paid, Sale.id.desc())
    if open_only:
        q = q.where(Sale.paid.is_(False))
    return [trade.sale_out(db, s) for s in db.scalars(q.limit(200))]


class PaidIn(BaseModel):
    paid: bool = True


@router.post("/api/sales/{sid}/paid")
async def sale_paid(sid: int, body: PaidIn, p: Principal = Depends(require("editor"))):
    def work():
        from ..models import Sale
        with SessionLocal() as db:
            s = db.get(Sale, sid)
            if not s:
                raise HTTPException(404, "Verkoop niet gevonden")
            return trade.mark_paid(db, s, body.paid, p.name)
    return await run_in_threadpool(work)
