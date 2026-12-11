"""Acties die vanuit een melding (app of Home Assistant) uitgevoerd kunnen worden."""
import json

from sqlalchemy.orm import Session

from . import events, services
from .integrations.printers.hub import hub
from .models import Notification, Spool, utcnow


def execute(db: Session, cmd: str, params: dict, actor: str) -> str:
    params = params or {}
    if cmd == "dismiss":
        return "Genegeerd"
    if cmd == "arm_scale":
        spool = db.get(Spool, int(params.get("spool_id", 0)))
        if not spool:
            raise ValueError("Rol niet gevonden")
        key = params.get("scale") or services.default_scale_key(db)
        sc = services.arm_scale(db, key, spool.id)
        return f"Leg rol #{spool.id} op weegschaal '{sc.name or key}'"
    if cmd == "link_tray":
        return hub.manual_link(db, int(params["printer_id"]), params["slot"], params.get("spool_id"), actor)
    if cmd == "create_from_tray":
        s = hub.manual_create(db, int(params["printer_id"]), params["slot"], actor)
        return f"Rol {services.spool_label(s)} aangemaakt en gekoppeld"
    raise ValueError(f"Onbekende actie {cmd}")


def run_notification_action(db: Session, notification_id: int, action_id: str, actor: str) -> str:
    n = db.get(Notification, notification_id)
    if not n:
        raise ValueError("Melding niet gevonden")
    acts = json.loads(n.actions or "[]")
    a = next((x for x in acts if x.get("id") == action_id), None)
    if not a:
        raise ValueError("Actie niet gevonden")
    if n.resolved_at and a.get("cmd") not in (None, "dismiss", "arm_scale"):
        return f"Al afgehandeld door {n.resolved_by}"
    msg = execute(db, a["cmd"], a.get("params") or {}, actor) if a.get("cmd") else ""
    n.resolved_at = utcnow()
    n.resolved_by = actor
    db.commit()
    events.publish_event("notification_action", notification_id=n.id, action=action_id, actor=actor, result=msg)
    return msg
