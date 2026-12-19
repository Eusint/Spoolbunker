"""Prullenbak, logboek, automatische back-up en pushmeldingen."""
from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import appsettings, audit, backup, webpush
from ..auth import Principal, get_principal, require
from ..db import get_db
from ..models import utcnow, AuditEvent, PushSubscription, TrashItem

router = APIRouter(prefix="/api", tags=["veiligheid"])
viewer, editor, admin = require("viewer"), require("editor"), require("admin")


# ---------------------------------------------------------------- prullenbak
@router.get("/trash")
def list_trash(_: Principal = Depends(editor), db: Session = Depends(get_db)):
    from datetime import timedelta
    out = []
    for t in db.scalars(select(TrashItem).order_by(TrashItem.deleted_at.desc())):
        exp = t.deleted_at + timedelta(days=audit.KEEP_DAYS)
        out.append({"id": t.id, "kind": t.kind, "ref_id": t.ref_id, "label": t.label, "deleted_by": t.deleted_by,
                    "deleted_at": t.deleted_at.isoformat(), "expires_at": exp.isoformat()})
    return out


@router.post("/trash/{tid}/restore")
def restore(tid: int, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    try:
        t = audit.restore(db, tid, p.name)
    except audit.RestoreError as e:
        raise HTTPException(409, str(e))
    from .. import events
    events.catalog_changed()
    return {"ok": True, "kind": t.kind, "ref_id": t.ref_id, "label": t.label}


@router.delete("/trash/{tid}")
def purge_one(tid: int, _: Principal = Depends(admin), db: Session = Depends(get_db)):
    t = db.get(TrashItem, tid)
    if t:
        db.delete(t)
        db.commit()
    return {"ok": True}


# ---------------------------------------------------------------- logboek
@router.get("/audit")
def audit_log(limit: int = 200, kind: str | None = None, _: Principal = Depends(admin), db: Session = Depends(get_db)):
    q = select(AuditEvent).order_by(AuditEvent.id.desc()).limit(min(limit, 1000))
    if kind:
        q = q.where(AuditEvent.kind == kind)
    return [{"id": e.id, "time": e.created_at.isoformat(), "actor": e.actor, "action": e.action, "kind": e.kind,
             "ref_id": e.ref_id, "label": audit.describe(db, e), "detail": e.detail} for e in db.scalars(q)]


# ---------------------------------------------------------------- back-up
@router.get("/backup/status")
def backup_status(_: Principal = Depends(admin)):
    return {"last": appsettings.get("backup_last") or {}, "enabled": appsettings.get("backup_enabled"),
            "time": appsettings.get("backup_time"), "keep": appsettings.get("backup_keep")}


@router.post("/backup/test")
async def backup_test(_: Principal = Depends(admin)):
    try:
        return await run_in_threadpool(backup.test_connection)
    except backup.BackupError as e:
        raise HTTPException(400, str(e))


@router.post("/backup/run")
async def backup_run(p: Principal = Depends(admin)):
    res = await run_in_threadpool(backup.run, f"handmatig door {p.name}")
    if not res["ok"]:
        raise HTTPException(400, res["error"])
    return res


# ---------------------------------------------------------------- pushmeldingen
class SubIn(BaseModel):
    endpoint: str
    keys: dict
    device: str | None = None


@router.get("/push/key")
def push_key(_: Principal = Depends(get_principal)):
    if not webpush.available():
        raise HTTPException(501, "Pushmeldingen niet beschikbaar (pakket cryptography ontbreekt)")
    return {"key": webpush.vapid_keys()[1]}


@router.post("/push/subscribe")
def push_subscribe(body: SubIn, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    if not p.user_id:
        raise HTTPException(400, "Alleen voor gebruikers")
    if not body.endpoint.startswith("https://") or not body.keys.get("p256dh") or not body.keys.get("auth"):
        raise HTTPException(400, "Ongeldig abonnement")
    sub = db.scalar(select(PushSubscription).where(PushSubscription.endpoint == body.endpoint))
    if not sub:
        sub = PushSubscription(endpoint=body.endpoint, user_id=p.user_id, p256dh="", auth="")
        db.add(sub)
    sub.user_id, sub.p256dh, sub.auth = p.user_id, body.keys["p256dh"], body.keys["auth"]
    sub.device = (body.device or "")[:160]
    db.commit()
    return {"ok": True}


@router.post("/push/unsubscribe")
def push_unsubscribe(body: dict, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    sub = db.scalar(select(PushSubscription).where(PushSubscription.endpoint == body.get("endpoint", "")))
    if sub and sub.user_id == p.user_id:
        db.delete(sub)
        db.commit()
    return {"ok": True}


@router.get("/push/devices")
def push_devices(p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    return [{"id": s.id, "device": s.device, "created_at": s.created_at.isoformat(),
             "last_ok": s.last_ok.isoformat() if s.last_ok else None}
            for s in db.scalars(select(PushSubscription).where(PushSubscription.user_id == p.user_id))]


@router.post("/push/test")
async def push_test(p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    subs = db.scalars(select(PushSubscription).where(PushSubscription.user_id == p.user_id)).all()
    if not subs:
        raise HTTPException(400, "Dit toestel heeft nog geen pushmeldingen aangezet")
    results = []
    for s in subs:
        code, reason = await run_in_threadpool(webpush.send_detail, s, {"title": "SpoolBunker", "body": "Testmelding: het werkt!",
                                                                         "url": "#/meldingen", "tag": "test"})
        if 200 <= code < 300:
            s.last_ok = utcnow()
        results.append({"device": s.device, "service": webpush.service_name(s.endpoint), "code": code,
                        "ok": 200 <= code < 300, "message": webpush.explain(code, reason, s.endpoint)})
    db.commit()
    return {"sent": len(results), "ok": sum(1 for r in results if r["ok"]), "codes": [r["code"] for r in results], "results": results}
