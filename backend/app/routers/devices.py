"""Weegschalen (ESP)."""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import services
from ..auth import Principal, require
from ..db import get_db
from ..models import Scale, Spool
from ..schemas import ScaleArmIn, ScaleReadingIn, ScaleUpdateIn

router = APIRouter(prefix="/api", tags=["apparaten"])
viewer, editor, admin = require("viewer"), require("editor"), require("admin")


# ---------------- weegschalen
@router.get("/scales")
def list_scales(_: Principal = Depends(viewer), db: Session = Depends(get_db)):
    return [services.scale_out(s) for s in db.scalars(select(Scale).order_by(Scale.name))]


@router.post("/scales/{key}/reading")
def scale_reading(key: str, body: ScaleReadingIn, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    """HTTP-alternatief voor MQTT: ESP post hier zijn meting (met API-token)."""
    return services.scale_reading(db, key, body.weight, body.stable)


@router.post("/scales/{key}/arm")
def arm(key: str, body: ScaleArmIn, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    """Zet een rol klaar: de volgende stabiele meting wordt op deze rol toegepast."""
    if body.spool_id and not db.get(Spool, body.spool_id):
        raise HTTPException(404, "Rol niet gevonden")
    return services.scale_out(services.arm_scale(db, key, body.spool_id))


@router.put("/scales/{key}")
def rename_scale(key: str, body: ScaleUpdateIn, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    sc = services.get_or_create_scale(db, key)
    sc.name = body.name
    db.commit()
    return services.scale_out(sc)


@router.delete("/scales/{key}")
def delete_scale(key: str, _: Principal = Depends(admin), db: Session = Depends(get_db)):
    sc = db.scalar(select(Scale).where(Scale.key == key))
    if sc:
        from .. import scalelink
        scalelink.unpair(db, sc)   # trekt bij een FV Scale ook het token in
    return {"ok": True}


# ---------------- FV Scale: koppelen met code (alleen lokaal netwerk) en opdrachten
from .. import netcheck, scalelink  # noqa: E402
from ..models import ScaleCommand, ScalePairing  # noqa: E402


@router.get("/scales/pairing")
def pairing_requests(_: Principal = Depends(editor), db: Session = Depends(get_db)):
    scalelink.expire_old(db)
    rows = db.scalars(select(ScalePairing).where(ScalePairing.status == "pending")
                      .order_by(ScalePairing.created_at.desc())).all()
    return {"networks": netcheck.describe(), "requests": [scalelink.pairing_out(p) for p in rows]}


@router.post("/scales/pair")
def pair_scale(body: dict, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    """Code van het scherm van de weegschaal invoeren -> weegschaal wordt gekoppeld."""
    try:
        sc = scalelink.approve(db, body.get("code", ""), body.get("name"), p.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return services.scale_out(sc)


@router.delete("/scales/pairing/{pid}")
def reject_pairing(pid: int, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    pr = db.get(ScalePairing, pid)
    if pr and pr.status == "pending":
        pr.status = "rejected"
        db.commit()
    return {"ok": True}


@router.patch("/scales/{key}")
def update_scale(key: str, body: dict, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    sc = db.scalar(select(Scale).where(Scale.key == key))
    if not sc:
        raise HTTPException(404, "Weegschaal niet gevonden")
    if body.get("name"):
        sc.name = str(body["name"])[:120]
    if "notify_on_scale" in body:
        sc.notify_on_scale = bool(body["notify_on_scale"])
    db.commit()
    if sc.kind == "fvscale":
        scalelink.enqueue(db, sc.id, "config", {"name": sc.name, "notify_on_scale": sc.notify_on_scale})
    return services.scale_out(sc)


@router.post("/scales/{key}/unpair")
def unpair_scale(key: str, _: Principal = Depends(admin), db: Session = Depends(get_db)):
    sc = db.scalar(select(Scale).where(Scale.key == key))
    if sc:
        scalelink.unpair(db, sc)
    return {"ok": True}


@router.get("/scales/{key}/commands")
def list_commands(key: str, limit: int = 20, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    sc = db.scalar(select(Scale).where(Scale.key == key))
    if not sc:
        raise HTTPException(404, "Weegschaal niet gevonden")
    rows = db.scalars(select(ScaleCommand).where(ScaleCommand.scale_id == sc.id)
                      .order_by(ScaleCommand.id.desc()).limit(min(limit, 100)))
    return [scalelink.command_out(c) for c in rows]


@router.post("/scales/{key}/commands")
def send_command(key: str, body: dict, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    """Opdracht naar de weegschaal: identify, tare, refresh, show_message {title,text}, weigh_request {spool_id}."""
    sc = db.scalar(select(Scale).where(Scale.key == key))
    if not sc or sc.kind != "fvscale":
        raise HTTPException(400, "Alleen voor gekoppelde FV Scale-weegschalen")
    ctype = body.get("command")
    payload = body.get("payload") or {}
    if ctype == "weigh_request":
        spool = db.get(Spool, int(payload.get("spool_id", 0)))
        if not spool:
            raise HTTPException(404, "Rol niet gevonden")
        services.arm_scale(db, sc.key, spool.id)
        c = db.scalars(select(ScaleCommand).where(ScaleCommand.scale_id == sc.id)
                       .order_by(ScaleCommand.id.desc())).first()
    else:
        try:
            c = scalelink.enqueue(db, sc.id, ctype, payload, p.name)
        except ValueError as e:
            raise HTTPException(400, str(e))
    return {**scalelink.command_out(c), "connected": scalelink.hub.connected(sc.id)}
