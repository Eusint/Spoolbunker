"""Meldingen in de app (per gebruiker gelezen/ongelezen, uit te zetten in Instellingen)."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from .. import actions, notify
from ..auth import Principal, get_principal, require
from ..db import get_db
from ..models import Notification, NotificationRead, User

router = APIRouter(prefix="/api/notifications", tags=["meldingen"])


def _user(db: Session, p: Principal) -> User | None:
    return db.get(User, p.user_id) if p.user_id else None


@router.get("")
def list_notifications(limit: int = 50, unread_only: bool = False, p: Principal = Depends(get_principal),
                       db: Session = Depends(get_db)):
    u = _user(db, p)
    if u and not u.notify_inapp:
        return {"enabled": False, "items": [], "unread": 0}
    q = notify.visible_query(u).order_by(desc(Notification.created_at)).limit(min(limit, 200))
    items = db.scalars(q).all()
    read = notify.read_ids(db, u.id, [n.id for n in items]) if u else set()
    out = [notify.out(n, n.id in read) for n in items]
    if unread_only:
        out = [x for x in out if not x["read"]]
    return {"enabled": True, "items": out, "unread": _unread(db, u)}


def _unread(db: Session, u: User | None) -> int:
    if not u or not u.notify_inapp:
        return 0
    sub = select(NotificationRead.notification_id).where(NotificationRead.user_id == u.id)
    q = notify.visible_query(u).where(Notification.id.not_in(sub)).with_only_columns(func.count(Notification.id))
    return db.scalar(q) or 0


@router.get("/count")
def count(p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    return {"unread": _unread(db, _user(db, p))}


@router.post("/{nid}/read")
def mark_read(nid: int, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    if p.user_id and not db.scalar(select(NotificationRead).where(
            NotificationRead.user_id == p.user_id, NotificationRead.notification_id == nid)):
        db.add(NotificationRead(user_id=p.user_id, notification_id=nid))
        db.commit()
    return {"ok": True}


@router.post("/read-all")
def mark_all_read(p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    u = _user(db, p)
    if not u:
        return {"ok": True}
    sub = select(NotificationRead.notification_id).where(NotificationRead.user_id == u.id)
    for nid in db.scalars(select(Notification.id).where(Notification.id.not_in(sub))):
        db.add(NotificationRead(user_id=u.id, notification_id=nid))
    db.commit()
    return {"ok": True}


@router.post("/{nid}/actions/{action_id}")
def run_action(nid: int, action_id: str, p: Principal = Depends(require("editor")), db: Session = Depends(get_db)):
    try:
        msg = actions.run_notification_action(db, nid, action_id, p.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if p.user_id and not db.scalar(select(NotificationRead).where(
            NotificationRead.user_id == p.user_id, NotificationRead.notification_id == nid)):
        db.add(NotificationRead(user_id=p.user_id, notification_id=nid))
        db.commit()
    return {"ok": True, "message": msg}


@router.delete("")
def clear_all(_: Principal = Depends(require("admin")), db: Session = Depends(get_db)):
    db.query(Notification).delete()
    db.commit()
    return {"ok": True}
