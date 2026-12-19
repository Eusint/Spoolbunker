"""Printers (Bambu Lab): beheer, live status, AMS-slots koppelen."""
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import actions, services
from ..auth import Principal, require
from ..db import get_db
from ..integrations.printers.bambulab import test_connection
from ..integrations.printers.hub import hub, slot_label
from ..integrations.printers.manager import manager
from ..models import Printer, PrintJob, PrinterTray, Spool, utcnow
from .. import costs
from ..schemas import PrinterIn, PrinterTestIn, TrayLinkIn

router = APIRouter(prefix="/api", tags=["printers"])
viewer, editor, admin = require("viewer"), require("editor"), require("admin")

MODELS = ["X1C", "X1E", "X1", "P1S", "P1P", "P2S", "A1", "A1 mini", "H2D", "H2S", "Overig"]


def tray_out(db: Session, row: PrinterTray) -> dict:
    spool = db.get(Spool, row.spool_id) if row.spool_id else None
    return {"slot": row.slot, "label": slot_label(row.slot), "unit": row.unit, "unit_type": row.unit_type,
            "position": row.position, "empty": row.empty, "material": row.material, "sub_brand": row.sub_brand,
            "color_hex": row.color_hex, "rfid": bool(row.tray_uuid), "tray_info_idx": row.tray_info_idx,
            "remain": row.remain, "humidity": row.humidity,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            "spool": services.spool_out(spool) if spool else None}


def printer_out(db: Session, p: Printer) -> dict:
    rows = db.scalars(select(PrinterTray).where(PrinterTray.printer_id == p.id)).all()
    order = {"AMS": 0, "HT": 1, "EX": 2}
    rows = sorted(rows, key=lambda r: (order.get(r.slot[:3] if r.slot.startswith("AMS") else r.slot[:2], 3), r.unit, r.position))
    units: dict[str, dict] = {}
    for r in rows:
        u = units.setdefault(r.unit, {"unit": r.unit, "type": r.unit_type, "humidity": r.humidity, "trays": []})
        u["trays"].append(tray_out(db, r))
    live = {k: v for k, v in hub.live.get(p.id, {}).items() if k != "updated"}
    if live.get("gcode_state") in ("RUNNING", "PAUSE", "PREPARE") and live.get("remaining_min") is not None:
        live["eta"] = (utcnow() + timedelta(minutes=live["remaining_min"])).isoformat()
        job = db.scalar(select(PrintJob).where(PrintJob.printer_id == p.id, PrintJob.status == "bezig")
                        .order_by(PrintJob.id.desc()))
        if job:
            live["started_at"] = services._aware(job.started_at).isoformat()
    from ..integrations.printers import camera
    ck = camera.kind_for(p.model)
    return {"counters": counters(db, p), "camera": ck if ck in ("jpeg", "rtsp") else ("niet_ondersteund" if ck else None),
            "id": p.id, "name": p.name, "vendor": p.vendor, "model": p.model, "serial": p.serial, "host": p.host,
            "has_access_code": bool(p.access_code), "enabled": p.enabled, "status": p.status, "sort": p.sort,
            "power_w": p.power_w, "project_id": p.project_id, "power_default": costs.DEFAULT_POWER.get(p.model or "", 100),
            "last_seen_at": p.last_seen_at.isoformat() if p.last_seen_at else None,
            "online": bool(live.get("online")), "live": live, "units": list(units.values())}


def counters(db: Session, p: Printer) -> dict:
    acc = hub._acc.get(p.id, {})
    on_s = (p.online_seconds or 0) + acc.get("on", 0)
    pr_s = (p.print_seconds or 0) + acc.get("print", 0)
    rows = dict(db.execute(select(PrintJob.status, func.count(PrintJob.id)).where(PrintJob.printer_id == p.id)
                           .group_by(PrintJob.status)).all())
    done = db.execute(select(func.count(PrintJob.id), func.sum(PrintJob.seconds), func.sum(PrintJob.grams))
                      .where(PrintJob.printer_id == p.id, PrintJob.status == "klaar")).one()
    ok, failed, cancelled = rows.get("klaar", 0), rows.get("mislukt", 0), rows.get("geannuleerd", 0)
    finished = ok + failed + cancelled
    grams = db.scalar(select(func.sum(PrintJob.grams)).where(PrintJob.printer_id == p.id)) or 0
    return {"online_hours": round(on_s / 3600, 1), "print_hours_tracked": round(pr_s / 3600, 1),
            "base_print_hours": p.base_print_hours or 0,
            "print_hours": round((p.base_print_hours or 0) + pr_s / 3600, 1),
            "utilisation_pct": round(100 * pr_s / on_s) if on_s > 600 else None,
            "since": services._aware(p.stats_since).isoformat() if p.stats_since else None,
            "prints": finished, "ok": ok, "failed": failed, "cancelled": cancelled,
            "success_pct": round(100 * ok / finished) if finished else None,
            "avg_print_min": round(done[1] / done[0] / 60) if done[0] and done[1] else None,
            "grams": round(grams)}


def job_out(j: PrintJob) -> dict:
    cf, ce = j.cost_filament, j.cost_energy
    return {"id": j.id, "file": j.file, "status": j.status, "started_at": services._aware(j.started_at).isoformat(),
            "ended_at": services._aware(j.ended_at).isoformat() if j.ended_at else None,
            "minutes": round((j.seconds or 0) / 60), "grams": j.grams, "error": j.error,
            "total_layers": j.total_layers, "usage": costs.job_usage(j), "project_id": j.project_id, "cost_filament": cf, "cost_energy": ce,
            "cost_total": round((cf or 0) + (ce or 0), 2) if cf is not None or ce is not None else None}


def _printer(db: Session, pid: int) -> Printer:
    p = db.get(Printer, pid)
    if not p:
        raise HTTPException(404, "Printer niet gevonden")
    return p


@router.get("/printers")
def list_printers(_: Principal = Depends(viewer), db: Session = Depends(get_db)):
    return [printer_out(db, p) for p in db.scalars(select(Printer).order_by(Printer.sort, Printer.name))]


@router.get("/printers/models")
def models(_: Principal = Depends(viewer)):
    return MODELS


@router.get("/printers/{pid}")
def get_printer(pid: int, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    return printer_out(db, _printer(db, pid))


@router.post("/printers")
def create_printer(body: PrinterIn, _: Principal = Depends(admin), db: Session = Depends(get_db)):
    p = Printer(**body.model_dump())
    db.add(p)
    db.commit()
    hub.ensure_slot_location(db, p, "EXT")
    db.commit()
    manager.restart(p.id)
    return printer_out(db, p)


@router.put("/printers/{pid}")
def update_printer(pid: int, body: PrinterIn, _: Principal = Depends(admin), db: Session = Depends(get_db)):
    p = _printer(db, pid)
    data = body.model_dump()
    if not data.get("access_code"):
        data.pop("access_code")
    for k, v in data.items():
        setattr(p, k, v)
    db.commit()
    manager.restart(p.id)
    return printer_out(db, p)


@router.delete("/printers/{pid}")
def delete_printer(pid: int, _: Principal = Depends(admin), db: Session = Depends(get_db)):
    p = _printer(db, pid)
    manager.stop(pid)
    # rollen in deze printer terugzetten naar hun vorige locatie
    for row in db.scalars(select(PrinterTray).where(PrinterTray.printer_id == pid, PrinterTray.spool_id.is_not(None))):
        s = db.get(Spool, row.spool_id)
        if s:
            s.location_id = s.previous_location_id
            s.previous_location_id = None
    db.delete(p)
    db.commit()
    return {"ok": True}


@router.post("/printers/test")
async def test_printer(body: PrinterTestIn, _: Principal = Depends(admin), db: Session = Depends(get_db)):
    code = body.access_code
    if not code and body.printer_id:
        p = db.get(Printer, body.printer_id)
        code = p.access_code if p else None
    if not code:
        raise HTTPException(400, "Access code nodig")
    return await run_in_threadpool(test_connection, body.host, body.serial, code)


@router.post("/printers/{pid}/refresh")
def refresh(pid: int, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    _printer(db, pid)
    if not manager.refresh(pid):
        manager.restart(pid)
    return {"ok": True}


@router.get("/printers/{pid}/trays/{slot}/candidates")
def candidates(pid: int, slot: str, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    row = db.scalar(select(PrinterTray).where(PrinterTray.printer_id == pid, PrinterTray.slot == slot))
    if not row:
        raise HTTPException(404, "Slot niet gevonden")
    return [{**services.spool_out(s), "color_distance": round(d)} for s, d in hub.candidates(db, row, limit=12)]


@router.put("/printers/{pid}/trays/{slot}")
def link_tray(pid: int, slot: str, body: TrayLinkIn, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    try:
        msg = actions.execute(db, "link_tray", {"printer_id": pid, "slot": slot, "spool_id": body.spool_id}, p.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "message": msg, "printer": printer_out(db, _printer(db, pid))}


@router.post("/printers/{pid}/trays/{slot}/create-spool")
def create_from_tray(pid: int, slot: str, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    try:
        msg = actions.execute(db, "create_from_tray", {"printer_id": pid, "slot": slot}, p.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "message": msg, "printer": printer_out(db, _printer(db, pid))}


@router.get("/printers/{pid}/jobs")
def printer_jobs(pid: int, limit: int = 30, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    _printer(db, pid)
    return [job_out(j) for j in db.scalars(select(PrintJob).where(PrintJob.printer_id == pid)
                                            .order_by(PrintJob.id.desc()).limit(max(1, min(limit, 500))))]


@router.get("/printers/{pid}/stats")
def printer_stats(pid: int, days: int = 30, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    """Printuren en aantal prints per dag (uit de printjobs)."""
    p = _printer(db, pid)
    days = max(7, min(days, 365))
    today = utcnow().astimezone().date()
    keys = [(today - timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1)]
    hours = dict.fromkeys(keys, 0.0)
    prints = dict.fromkeys(keys, 0)
    fails = dict.fromkeys(keys, 0)
    since = utcnow() - timedelta(days=days + 1)
    for j in db.scalars(select(PrintJob).where(PrintJob.printer_id == pid, PrintJob.started_at >= since)):
        k = services._aware(j.started_at).astimezone().date().isoformat()
        if k in hours:
            hours[k] += (j.seconds or 0) / 3600
            if j.status in ("klaar", "mislukt", "geannuleerd"):
                prints[k] += 1
            if j.status == "mislukt":
                fails[k] += 1
    return {"days": keys, "hours": [round(hours[k], 2) for k in keys], "prints": [prints[k] for k in keys],
            "failed": [fails[k] for k in keys], "counters": counters(db, p)}


class CountersIn(BaseModel):
    base_print_hours: float | None = None
    reset: bool = False


@router.put("/printers/{pid}/counters")
def set_counters(pid: int, body: CountersIn, _: Principal = Depends(admin), db: Session = Depends(get_db)):
    p = _printer(db, pid)
    if body.base_print_hours is not None:
        # beginstand = stand op het printerscherm min wat de app zelf al heeft geteld
        p.base_print_hours = max(0.0, round(body.base_print_hours - (p.print_seconds or 0) / 3600, 2))
    if body.reset:
        p.online_seconds = p.print_seconds = 0
        p.base_print_hours = 0
        p.stats_since = utcnow()
    db.commit()
    return counters(db, p)


@router.get("/printers/{pid}/camera.jpg")
async def camera_snapshot(pid: int, after: int = 0, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    """Nieuwste camerabeeld. Met ?after=<volgnummer> wacht hij (max 8 s) op een nieuwer beeld."""
    from fastapi.concurrency import run_in_threadpool
    from fastapi.responses import Response
    from ..integrations.printers import camera
    p = _printer(db, pid)
    if camera.kind_for(p.model) is None:
        raise HTTPException(404, "Deze printer heeft geen ondersteunde camera")
    st = camera.get(p.id, p.host or "", p.access_code or "", p.model)
    if not st:
        raise HTTPException(400, "IP-adres of toegangscode ontbreekt")
    jpg = await run_in_threadpool(st.wait_frame, after, 8)
    if not jpg:
        raise HTTPException(503, st.error or "Nog geen camerabeeld (de camera start op)")
    return Response(jpg, media_type="image/jpeg", headers={
        "Cache-Control": "no-store", "X-Frame-Seq": str(st.seq),
        "X-Frame-Age": f"{max(0.0, __import__('time').time() - st.frame_at):.1f}"})
