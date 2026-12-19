"""Meldingen: opslaan voor de app én altijd als event naar Home Assistant."""
import json
from datetime import timedelta

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from . import appsettings, events
from .models import Notification, NotificationRead, User, utcnow


def send(db: Session, ntype: str, title: str, message: str = "", *, data: dict | None = None,
         actions: list | None = None, level: str = "info", event_type: str | None = None) -> Notification:
    """Sla een melding op en stuur hem als gebeurtenis naar Home Assistant.

    ntype bepaalt de meldingssoort (in de app per gebruiker uit te zetten),
    event_type de naam van de gebeurtenis in HA (standaard gelijk aan ntype)."""
    n = Notification(type=ntype, level=level, title=title[:200], message=message,
                     data=json.dumps(data or {}, default=str), actions=json.dumps(actions or []))
    db.add(n)
    db.commit()
    events.publish_event(event_type or ntype, notification_type=ntype, notification_id=n.id, title=n.title, message=message, level=level,
                         actions=[{k: a[k] for k in ("id", "label") if k in a} for a in (actions or [])],
                         **(data or {}))
    try:
        from . import webpush
        url = next((a.get("url") for a in (actions or []) if a.get("url")), None) or "#/meldingen"
        webpush.notify_users(ntype, {"title": n.title, "body": message[:300], "url": url, "level": level,
                                     "tag": f"{ntype}-{n.id}", "id": n.id})
    except Exception:  # noqa: BLE001 - push is extra, nooit blokkerend
        pass
    return n


def out(n: Notification, read: bool | None = None) -> dict:
    return {"id": n.id, "type": n.type, "level": n.level, "title": n.title, "message": n.message,
            "data": json.loads(n.data or "{}"), "actions": json.loads(n.actions or "[]"),
            "created_at": n.created_at.isoformat() if n.created_at else None,
            "resolved_at": n.resolved_at.isoformat() if n.resolved_at else None,
            "resolved_by": n.resolved_by, "read": read}


def muted_for(user: User | None) -> set[str]:
    if not user:
        return set()
    try:
        return set(json.loads(user.notify_muted or "[]"))
    except ValueError:
        return set()


def visible_query(user: User | None):
    q = select(Notification)
    muted = muted_for(user)
    if muted:
        q = q.where(Notification.type.not_in(muted))
    return q


def read_ids(db: Session, user_id: int, ids: list[int]) -> set[int]:
    if not ids:
        return set()
    return set(db.scalars(select(NotificationRead.notification_id).where(
        NotificationRead.user_id == user_id, NotificationRead.notification_id.in_(ids))))


def cleanup(db: Session) -> None:
    days = int(appsettings.get("notification_retention_days") or 90)
    db.execute(delete(Notification).where(Notification.created_at < utcnow() - timedelta(days=days)))
    db.commit()
