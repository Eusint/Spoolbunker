"""Projecten: prints groeperen ("Cosplay helm") met totale grammen, kosten en printuren."""
import json

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from .. import services
from ..auth import Principal, require

viewer = require("viewer")
editor = require("editor")
from ..db import get_db
from ..models import Printer, PrintJob, Project, Spool, utcnow

router = APIRouter(prefix="/api", tags=["projecten"])


def _totals(db: Session, pid: int) -> dict:
    jobs = db.scalars(select(PrintJob).where(PrintJob.project_id == pid)).all()
    g = sum(j.grams or 0 for j in jobs)
    cf = sum(j.cost_filament or 0 for j in jobs)
    ce = sum(j.cost_energy or 0 for j in jobs)
    return {"prints": len(jobs), "ok": sum(1 for j in jobs if j.status == "klaar"), "failed": sum(1 for j in jobs if j.status in ("mislukt", "geannuleerd")),
            "grams": round(g, 1), "hours": round(sum(j.seconds or 0 for j in jobs) / 3600, 1),
            "cost_filament": round(cf, 2), "cost_energy": round(ce, 2), "cost_total": round(cf + ce, 2)}


def project_out(db: Session, p: Project, full: bool = False) -> dict:
    d = {"id": p.id, "name": p.name, "note": p.note, "color": p.color, "status": p.status,
         "created_at": services._aware(p.created_at).isoformat(),
         "finished_at": services._aware(p.finished_at).isoformat() if p.finished_at else None,
         "printers": [x.name for x in db.scalars(select(Printer).where(Printer.project_id == p.id))], **_totals(db, p.id)}
    if full:
        from .printers import job_out
        names = {x.id: x.name for x in db.scalars(select(Printer))}
        jobs = db.scalars(select(PrintJob).where(PrintJob.project_id == p.id).order_by(desc(PrintJob.started_at))).all()
        d["jobs"] = [{**job_out(j), "printer": names.get(j.printer_id)} for j in jobs]
        used: dict[int, float] = {}
        for j in jobs:
            for u in json.loads(j.usage or "[]"):
                used[u["spool_id"]] = used.get(u["spool_id"], 0) + (u.get("grams") or 0)
        d["spools"] = []
        for sid, gram in sorted(used.items(), key=lambda kv: -kv[1]):
            s = db.get(Spool, sid)
            if s:
                f = s.filament
                d["spools"].append({"id": s.id, "grams": round(gram, 1), "name": f.name, "material": f.material,
                                    "manufacturer": f.manufacturer.name if f.manufacturer else "", "color_hex": f.color_hex,
                                    "color_hexes": f.color_hexes, "color_mode": f.color_mode})
    return d


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    note: str | None = None
    color: str | None = None
    status: str = "actief"


@router.get("/projects")
def list_projects(_: Principal = Depends(viewer), db: Session = Depends(get_db)):
    ps = db.scalars(select(Project).order_by(Project.status, desc(Project.created_at))).all()
    return [project_out(db, p) for p in ps]


@router.get("/projects/{pid}")
def get_project(pid: int, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    p = db.get(Project, pid) or _404()
    return project_out(db, p, full=True)


def _404():
    raise HTTPException(404, "Project niet gevonden")


@router.post("/projects")
def add_project(body: ProjectIn, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    p = Project(name=body.name.strip(), note=body.note, color=body.color)
    db.add(p)
    db.commit()
    return project_out(db, p)


@router.put("/projects/{pid}")
def edit_project(pid: int, body: ProjectIn, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    p = db.get(Project, pid) or _404()
    p.name, p.note, p.color = body.name.strip(), body.note, body.color
    if body.status in ("actief", "klaar") and body.status != p.status:
        p.status = body.status
        p.finished_at = utcnow() if body.status == "klaar" else None
        if body.status == "klaar":   # printers niet meer automatisch hieraan koppelen
            for pr in db.scalars(select(Printer).where(Printer.project_id == pid)):
                pr.project_id = None
    db.commit()
    return project_out(db, p)


@router.delete("/projects/{pid}")
def delete_project(pid: int, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    p = db.get(Project, pid) or _404()
    for j in db.scalars(select(PrintJob).where(PrintJob.project_id == pid)):
        j.project_id = None
    for pr in db.scalars(select(Printer).where(Printer.project_id == pid)):
        pr.project_id = None
    db.delete(p)
    db.commit()
    return {"ok": True}


class AssignIn(BaseModel):
    project_id: int | None = None


@router.put("/printjobs/{jid}/project")
def assign_job(jid: int, body: AssignIn, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    j = db.get(PrintJob, jid)
    if not j:
        raise HTTPException(404, "Print niet gevonden")
    if body.project_id and not db.get(Project, body.project_id):
        _404()
    j.project_id = body.project_id
    db.commit()
    return {"ok": True}


@router.put("/printers/{prid}/project")
def printer_project(prid: int, body: AssignIn, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    """Nieuwe prints van deze printer automatisch bij dit project zetten (leeg = niet)."""
    pr = db.get(Printer, prid)
    if not pr:
        raise HTTPException(404, "Printer niet gevonden")
    if body.project_id and not db.get(Project, body.project_id):
        _404()
    pr.project_id = body.project_id
    # lopende print ook meenemen
    j = db.scalar(select(PrintJob).where(PrintJob.printer_id == prid, PrintJob.status == "bezig").order_by(desc(PrintJob.id)))
    if j and body.project_id:
        j.project_id = body.project_id
    db.commit()
    return {"ok": True}


@router.get("/leftovers")
def leftovers(grams: float | None = None, filament_id: int | None = None, material: str | None = None,
              _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    """Restjes (rollen met weinig filament) en 'past dit nog?': welke rollen hebben genoeg voor een print van X gram.
    Kleinste rol die genoeg heeft eerst, zodat restjes opgebruikt worden."""
    from .. import appsettings
    limit = float(appsettings.get("leftover_g") or 250)
    q = select(Spool).where(Spool.status.in_(("nieuw", "open")), Spool.remaining_weight > 0)
    if filament_id:
        q = q.where(Spool.filament_id == filament_id)
    spools = db.scalars(q).all()
    if material:
        spools = [s for s in spools if (s.filament.material or "").lower() == material.lower()]
    out = [services.spool_out(s) for s in spools]
    if grams:
        margin = grams * 1.05 + 5   # 5% + 5 g marge voor purge en eerste laag
        fits = sorted([s for s in out if s["remaining_weight"] >= margin], key=lambda s: s["remaining_weight"])
        short = sorted([s for s in out if s["remaining_weight"] < margin], key=lambda s: -s["remaining_weight"])[:10]
        return {"limit": limit, "grams": grams, "needed": round(margin), "fits": fits[:30], "short": short}
    small = sorted([s for s in out if s["remaining_weight"] <= limit], key=lambda s: s["remaining_weight"])
    return {"limit": limit, "leftovers": small, "total_g": round(sum(s["remaining_weight"] for s in small))}


@router.get("/report/month")
def month_report(_: Principal = Depends(viewer), db: Session = Depends(get_db)):
    """Voorbeeld van het maandoverzicht (vorige maand)."""
    from .. import report
    r = report.build(db)
    return {**r, "text": report.text(r)}


@router.post("/report/month/send")
def month_report_send(_: Principal = Depends(require("admin")), db: Session = Depends(get_db)):
    from .. import report
    return report.send(db)
