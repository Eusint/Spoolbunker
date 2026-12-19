"""SpoolBunker Monitor: rond printerschermpje op afstand.

Voor de monitor zelf (mag vanaf elk netwerk, de monitor belt altijd zelf naar buiten):
  POST /api/monitor/v1/pair       {code, device_id, firmware}  -> eenmalig {token, name}
  GET  /api/monitor/v1/status     platte, kleine JSON met de status van de gekozen printer
  GET  /api/monitor/v1/all        idem, voor alle printers die deze monitor mag tonen
  GET  /api/monitor/v1/stock      rollen op voorraad (alleen met toestemming: 'show_stock')
  GET  /api/monitor/v1/printers   [{id, name}]
  POST /api/monitor/v1/printer    {printer_id | null}
  POST /api/monitor/v1/unpair
Het token (X-API-Key of Authorization: Bearer) heeft de rol 'monitor': die geeft nergens anders toegang.

Voor de app: /api/monitors ...
"""
import hashlib
import hmac
import json
import secrets
import time
from pathlib import Path
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .. import appsettings, events, license as lic, security, services
from ..auth import Principal, api_token_lookup, new_api_token, require, token_from_headers
from ..db import get_db
from ..integrations.printers.hub import hub
from ..models import ApiToken, Monitor, MonitorInvite, Printer, PrinterTray, Spool, utcnow

router = APIRouter(tags=["monitoren"])
viewer, editor, admin = require("viewer"), require("editor"), require("admin")

API = "/api/monitor/v1"
CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # zonder 0/O/1/I
CODE_MINUTES = 15
ONLINE_S = 90
BUSY = ("RUNNING", "PAUSE", "PREPARE")
STATE = {"RUNNING": "printing", "PAUSE": "paused", "PREPARE": "preparing", "SLICING": "preparing",
         "INIT": "preparing", "FINISH": "finish", "FAILED": "failed", "IDLE": "idle"}

# stg_cur van Bambu Lab -> sleutel (zelfde namen als de Home Assistant-integratie ha-bambulab)
STAGES = {
    1: "auto_bed_leveling", 2: "heatbed_preheating", 3: "sweeping_xy_mech_mode", 4: "changing_filament",
    5: "m400_pause", 6: "paused_filament_runout", 7: "heating_hotend", 8: "calibrating_extrusion",
    9: "scanning_bed_surface", 10: "inspecting_first_layer", 11: "identifying_build_plate_type",
    12: "calibrating_micro_lidar", 13: "homing_toolhead", 14: "cleaning_nozzle_tip",
    15: "checking_extruder_temperature", 16: "paused_user", 17: "paused_front_cover_falling",
    18: "calibrating_micro_lidar", 19: "calibrating_extrusion_flow", 20: "paused_nozzle_temperature_malfunction",
    21: "paused_heat_bed_temperature_malfunction", 22: "filament_unloading", 23: "paused_skipped_step",
    24: "filament_loading", 25: "calibrating_motor_noise", 26: "paused_ams_lost",
    27: "paused_low_fan_speed_heat_break", 28: "paused_chamber_temperature_control_error", 29: "cooling_chamber",
    30: "paused_user_gcode", 31: "motor_noise_showoff", 32: "paused_nozzle_filament_covered_detected",
    33: "paused_cutter_error", 34: "paused_first_layer_error", 35: "paused_nozzle_clog",
    39: "calibrate_nozzle_offset", 40: "bed_level_high_temperature", 47: "bed_level_phase_1",
    48: "bed_level_phase_2", 49: "heating_chamber", 51: "print_calibration_lines", 52: "check_material",
    54: "waiting_for_heatbed_temperature", 58: "thermal_preconditioning", 64: "preparing_hotend",
    69: "cooling_nozzle", 72: "hotend_type_detection", 73: "build_plate_alignment_detection",
    74: "heatbed_surface_foreign_object_detection", 75: "heatbed_underside_foreign_object_detection",
    76: "pre_extrusion_before_printing", 77: "preparing_ams",
}


def _norm(code: str | None) -> str:
    return "".join(c for c in (code or "").upper() if c.isalnum())


def _hash(code: str) -> str:
    return hashlib.sha256(("monitor:" + _norm(code)).encode()).hexdigest()


def _int(v):
    try:
        return int(round(float(v)))
    except (TypeError, ValueError):
        return None


# ====================================================================== status
def pick_printer(db: Session, m: Monitor) -> Printer | None:
    """Vaste printer, of automatisch: wie print > wie online is > de eerste."""
    if m.printer_id:
        return db.get(Printer, m.printer_id)
    rows = db.scalars(select(Printer).where(Printer.enabled.is_(True)).order_by(Printer.sort, Printer.name)).all()

    def rank(p: Printer) -> int:
        live = hub.live.get(p.id, {})
        if not live.get("online"):
            return 2
        return 0 if live.get("gcode_state") in BUSY else 1
    return min(rows, key=rank) if rows else None   # min() is stabiel: bij gelijke stand de eerste


def status_out(db: Session, m: Monitor) -> dict:
    p = pick_printer(db, m)
    base = {"name": m.name, "now": int(time.time())}
    return {**base, **printer_status(db, p)} if p else {**base, "printer": None, "state": "none", "poll": 15}


def printer_status(db: Session, p: Printer) -> dict:
    out = {"printer": p.name, "state": "none", "poll": 15}
    live = hub.live.get(p.id, {})
    if not live.get("online"):
        return {**out, "state": "offline"}
    gs = live.get("gcode_state")
    busy = gs in BUSY
    stage = STAGES.get(_int(live.get("stage"))) if busy else None
    out.update(state=STATE.get(gs, "idle"), stage=stage, poll=4 if busy else 10, progress=_int(live.get("progress")),
               nozzle=_int(live.get("nozzle_temp")), bed=_int(live.get("bed_temp")),
               layer=_int(live.get("layer")), layers=_int(live.get("total_layers")),
               nozzle_target=_int(live.get("nozzle_target")), bed_target=_int(live.get("bed_target")),
               chamber=_int(live.get("chamber_temp")), file=(live.get("file") or "")[:60] or None)
    rest = _int(live.get("remaining_min"))
    if busy and rest:
        out["end"] = (int(live.get("updated") or time.time()) + rest * 60) // 60 * 60
    slot = live.get("active_slot")
    tray = db.scalar(select(PrinterTray).where(PrinterTray.printer_id == p.id, PrinterTray.slot == slot)) if slot else None
    if tray and not tray.empty:
        s = db.get(Spool, tray.spool_id) if tray.spool_id else None
        if s:
            out.update(filament=f"{s.filament.material} {s.filament.name}"[:60], color=(s.filament.color_hex or "")[:7],
                       spool=s.id, left=round(s.remaining_weight))
        else:
            out.update(filament=(tray.sub_brand or tray.material or "")[:60] or None, color=(tray.color_hex or "")[:7] or None)
    return out


# ====================================================================== API voor de monitor
def current_monitor(request: Request, db: Session = Depends(get_db)) -> Monitor:
    t = api_token_lookup(db, token_from_headers(request.headers))
    m = db.scalar(select(Monitor).where(Monitor.token_id == t.id)) if t else None
    if not m:
        raise HTTPException(401, "Deze monitor is niet (meer) gekoppeld")
    return m


class PairIn(BaseModel):
    code: str = Field(max_length=40)
    device_id: str = Field(min_length=6, max_length=64)
    firmware: str | None = Field(default=None, max_length=40)


@router.post(f"{API}/pair")
def pair(body: PairIn, request: Request, db: Session = Depends(get_db)):
    key = f"monitor-pair:{request.client.host if request.client else '?'}"
    if security.throttled(key, limit=10, per=600):
        raise HTTPException(429, "Te veel pogingen. Probeer het over 10 minuten opnieuw.")
    inv = db.scalar(select(MonitorInvite).where(MonitorInvite.code_hash == _hash(body.code)))
    ok = False
    if inv and services._aware(inv.expires_at) > utcnow():
        # in één stap verbruiken: twee apparaten kunnen nooit dezelfde code gebruiken
        ok = db.execute(update(MonitorInvite).where(MonitorInvite.id == inv.id, MonitorInvite.used_at.is_(None))
                        .values(used_at=utcnow())).rowcount == 1
    if not ok:
        db.rollback()
        security.fail(key)
        raise HTTPException(400, "Code onjuist, verlopen of al gebruikt. Maak in SpoolBunker een nieuwe code.")
    m = db.scalar(select(Monitor).where(Monitor.device_id == body.device_id))
    if m and m.token_id:   # opnieuw koppelen: oude sleutel intrekken
        old = db.get(ApiToken, m.token_id)
        m.token_id = None
        db.flush()
        if old:
            db.delete(old)
    if not m:
        m = Monitor(device_id=body.device_id)
        db.add(m)
    m.name = inv.name or m.name or "Monitor"
    m.printer_id, m.firmware, m.paired_by = inv.printer_id, body.firmware, inv.created_by
    m.show_stock = inv.show_stock
    m.paired_at = m.last_seen_at = utcnow()
    # Beheer op afstand: elke monitor krijgt een eigen geheime sleutel. Instellingen die SpoolBunker stuurt,
    # worden daarmee ondertekend; de monitor neemt alleen ondertekende instellingen over.
    m.secret = secrets.token_hex(32)
    m.license_id = (lic.status().get("id") or "")[:64] or None
    m.remote_ok, m.cfg_rev, m.cfg_applied, m.desired, m.reported, m.reported_at = None, 0, 0, None, None, None
    raw, h, prefix = new_api_token()
    t = ApiToken(name=f"Monitor {m.name}"[:120], role="monitor", token_hash=h, prefix=prefix)
    db.add(t)
    db.flush()
    m.token_id = t.id
    inv.monitor_id = m.id
    db.commit()
    events.publish_event("system", message=f"Monitor '{m.name}' gekoppeld", by=inv.created_by)
    return {"token": raw, "name": m.name, "secret": m.secret, "license": m.license_id or ""}


def _seen(db: Session, m: Monitor, rssi: int | None, fw: str | None) -> None:
    # niet bij elke aanvraag naar de database schrijven
    if not m.last_seen_at or utcnow() - services._aware(m.last_seen_at) > timedelta(seconds=30):
        m.last_seen_at = utcnow()
        m.rssi = rssi if rssi is not None else m.rssi
        m.firmware = (fw or m.firmware or "")[:40] or None
        db.commit()


def _allowed(db: Session, m: Monitor) -> list[Printer]:
    """Printers die deze monitor mag tonen: één vaste, of allemaal."""
    q = select(Printer).where(Printer.enabled.is_(True)).order_by(Printer.sort, Printer.name)
    return list(db.scalars(q.where(Printer.id == m.printer_id) if m.printer_id else q))


@router.get(f"{API}/status")
def status(rssi: int | None = None, fw: str | None = None, m: Monitor = Depends(current_monitor), db: Session = Depends(get_db)):
    _seen(db, m, rssi, fw)
    return status_out(db, m)


@router.get(f"{API}/all")
def status_all(rssi: int | None = None, fw: str | None = None, crev: int | None = None, rm: int | None = None,
               m: Monitor = Depends(current_monitor), db: Session = Depends(get_db)):
    _seen(db, m, rssi, fw)
    if m.secret and (crev is not None or rm is not None):
        changed = False
        if crev is not None and crev != m.cfg_applied:
            m.cfg_applied, changed = crev, True
        if rm is not None and bool(rm) != m.remote_ok:
            m.remote_ok, changed = bool(rm), True
        if changed:
            db.commit()
    rows = [{"id": p.id, **printer_status(db, p)} for p in _allowed(db, m)]
    out = {"name": m.name, "stock": bool(m.show_stock), "poll": min([r["poll"] for r in rows] or [15]), "printers": rows}
    if m.secret:
        out["cfg"] = m.cfg_rev or 0
    return out


@router.get(f"{API}/stock")
def stock(only: str = "all", material: str = "", limit: int = 40, m: Monitor = Depends(current_monitor),
          db: Session = Depends(get_db)):
    """Rollen op voorraad, compact. only: all | open | low. Totalen gaan over de hele voorraad."""
    if not m.show_stock:
        raise HTTPException(403, "Deze monitor mag de voorraad niet tonen. Zet dat aan in SpoolBunker bij Monitoren.")
    low = services.almost_empty_g()
    spools = list(db.scalars(select(Spool).where(Spool.status.in_(services.ACTIVE_STATUSES))).unique())
    rows = [s for s in spools if (only != "low" or s.remaining_weight < low) and (only != "open" or s.status == "open")
            and (not material or material.lower() in (s.filament.material or "").lower())]
    rows.sort(key=lambda s: (s.remaining_weight if only == "low" else 0, s.filament.material or "", s.filament.name or "", s.id))
    return {"count": len(spools), "kg": round(sum(s.remaining_weight for s in spools) / 1000, 1),
            "low": sum(1 for s in spools if s.remaining_weight < low),
            "items": [{"id": s.id, "name": (s.filament.name or "")[:40], "material": (s.filament.material or "")[:30],
                       "brand": (s.filament.manufacturer.name if s.filament.manufacturer else "")[:30],
                       "color": (s.filament.color_hex or "")[:7], "left": round(s.remaining_weight),
                       "pct": max(0, min(100, round(100 * s.remaining_weight / s.initial_weight))) if s.initial_weight else 0,
                       "location": (s.location.name if s.location else "")[:30]} for s in rows[:max(1, min(limit, 60))]]}


@router.get(f"{API}/printers")
def device_printers(m: Monitor = Depends(current_monitor), db: Session = Depends(get_db)):
    rows = _allowed(db, m)
    return {"selected": m.printer_id, "printers": [{"id": p.id, "name": p.name} for p in rows]}


class PrinterPick(BaseModel):
    printer_id: int | None = None


def _check_printer(db: Session, pid: int | None) -> int | None:
    if pid and not db.get(Printer, pid):
        raise HTTPException(404, "Printer niet gevonden")
    return pid or None


@router.post(f"{API}/printer")
def device_pick(body: PrinterPick, m: Monitor = Depends(current_monitor), db: Session = Depends(get_db)):
    m.printer_id = _check_printer(db, body.printer_id)
    db.commit()
    return {"ok": True}


def _remove(db: Session, m: Monitor) -> None:
    t = db.get(ApiToken, m.token_id) if m.token_id else None
    db.delete(m)
    db.flush()
    if t:
        db.delete(t)
    db.commit()


@router.post(f"{API}/unpair")
def device_unpair(m: Monitor = Depends(current_monitor), db: Session = Depends(get_db)):
    _remove(db, m)
    return {"ok": True}


# ====================================================================== beheer in de app
def monitor_out(db: Session, m: Monitor) -> dict:
    seen = services._aware(m.last_seen_at)
    shown = pick_printer(db, m)
    return {"id": m.id, "name": m.name, "printer_id": m.printer_id, "shows": shown.name if shown else None, "show_stock": bool(m.show_stock),
            "firmware": m.firmware, "rssi": m.rssi, "paired_by": m.paired_by, "paired_at": services._iso(m.paired_at),
            "last_seen_at": services._iso(m.last_seen_at), "has_key": bool(m.token_id),
            "online": bool(m.token_id and seen and (utcnow() - seen).total_seconds() < ONLINE_S), **remote_out(m)}


@router.get("/api/monitors")
def list_monitors(_: Principal = Depends(viewer), db: Session = Depends(get_db)):
    return {"public_url": appsettings.get("public_url") or "",
            "monitors": [monitor_out(db, m) for m in db.scalars(select(Monitor).order_by(Monitor.name))]}


class InviteIn(BaseModel):
    name: str = Field(default="", max_length=120)
    printer_id: int | None = None
    show_stock: bool = False


@router.post("/api/monitors/invite")
def invite(body: InviteIn, p: Principal = Depends(editor), db: Session = Depends(get_db)):
    """Maakt een eenmalige koppelcode. De code zelf is alleen nu zichtbaar."""
    for old in db.scalars(select(MonitorInvite).where(MonitorInvite.expires_at < utcnow() - timedelta(days=1))):
        db.delete(old)
    code = "".join(secrets.choice(CODE_CHARS) for _ in range(8))
    inv = MonitorInvite(code_hash=_hash(code), name=body.name.strip(), printer_id=_check_printer(db, body.printer_id),
                        show_stock=body.show_stock, created_by=p.name, expires_at=utcnow() + timedelta(minutes=CODE_MINUTES))
    db.add(inv)
    db.commit()
    return {"id": inv.id, "code": f"{code[:4]}-{code[4:]}", "minutes": CODE_MINUTES,
            "public_url": appsettings.get("public_url") or ""}


@router.get("/api/monitors/invite/{iid}")
def invite_status(iid: int, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    inv = db.get(MonitorInvite, iid)
    if not inv:
        raise HTTPException(404, "Code niet gevonden")
    m = db.get(Monitor, inv.monitor_id) if inv.monitor_id else None
    return {"used": bool(inv.used_at), "expired": services._aware(inv.expires_at) < utcnow(), "name": m.name if m else None}


class MonitorUpdateIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    printer_id: int | None = None
    show_stock: bool | None = None


@router.put("/api/monitors/{mid}")
def update_monitor(mid: int, body: MonitorUpdateIn, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    m = db.get(Monitor, mid)
    if not m:
        raise HTTPException(404, "Monitor niet gevonden")
    m.name, m.printer_id = body.name.strip() or m.name, _check_printer(db, body.printer_id)
    if body.show_stock is not None:
        m.show_stock = body.show_stock
    db.commit()
    return monitor_out(db, m)


@router.delete("/api/monitors/{mid}")
def delete_monitor(mid: int, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    m = db.get(Monitor, mid)
    if m:
        _remove(db, m)
    return {"ok": True}


# ====================================================================== beheer op afstand (firmware 2.1+)
# De monitor belt zelf naar buiten; SpoolBunker kan hem dus niet aanroepen. Wijzigingen worden hier bewaard met
# een oplopend versienummer (cfg_rev). De monitor ziet dat nummer bij zijn gewone statusvraag, haalt de nieuwe
# instellingen op en neemt ze alleen over als:
#   - ze van het SpoolBunker-adres komen waarmee hij gekoppeld is (hij praat met geen ander adres),
#   - hij met zijn eigen sleutel (token van de koppelcode) is ingelogd,
#   - de licentie-ID gelijk is aan die van het koppelen,
#   - de handtekening klopt met de geheime sleutel die alleen deze monitor en SpoolBunker kennen.
# Wifi, het wachtwoord van de monitor en de Home Assistant-token zijn nooit op afstand te wijzigen.
DATA = Path(__file__).resolve().parent.parent / "data" / "monitor"
MAX_LAYOUT = 16000
TZS = {"CET-1CEST,M3.5.0,M10.5.0/3", "GMT0BST,M3.5.0/1,M10.5.0", "EET-2EEST,M3.5.0/3,M10.5.0/4", "EST5EDT,M3.2.0,M11.1.0",
       "CST6CDT,M3.2.0,M11.1.0", "MST7MDT,M3.2.0,M11.1.0", "PST8PDT,M3.2.0,M11.1.0", "AEST-10AEDT,M10.1.0,M4.1.0/3", "UTC0"}


def _sign(secret: str, body: str) -> str:
    return hmac.new(secret.encode(), body.encode("utf-8"), hashlib.sha256).hexdigest()


def _jload(t: str | None) -> dict:
    try:
        return json.loads(t) if t else {}
    except ValueError:
        return {}


def _one_line(v, n: int) -> str:
    return "".join(c for c in str(v or "") if c not in "\r\n")[:n]


def default_layout() -> str:
    return (DATA / "default-layout.txt").read_text(encoding="utf-8")


def _check_layout(t: str) -> str:
    t = (t or "").replace("\r\n", "\n")
    if len(t.encode("utf-8")) > MAX_LAYOUT:
        raise HTTPException(400, "De opmaak is te groot. Verwijder een pagina of onderdelen.")
    if not t.startswith("V|2"):
        raise HTTPException(400, "De opmaak klopt niet. Ververs de pagina.")
    return t if t.endswith("\n") else t + "\n"


def current_cfg(m: Monitor) -> dict:
    """Instellingen zoals ze nu zijn of worden: gewenst (nog niet overgenomen) boven wat de monitor meldt."""
    rep, des = _jload(m.reported), _jload(m.desired)
    out = {"name": m.name, "tz": "CET-1CEST,M3.5.0,M10.5.0/3", "rot": 0, "layout": None}
    for src in (rep, des):
        for k in ("name", "tz", "rot", "layout"):
            if src.get(k) not in (None, ""):
                out[k] = src[k]
    if not out["layout"]:
        out["layout"] = default_layout()
    return out


def _want(db: Session, m: Monitor, **changes) -> None:
    """Nieuwe gewenste instellingen: volledige set, met een nieuw versienummer."""
    cur = current_cfg(m)
    cur.update({k: v for k, v in changes.items() if k != "cmd"})
    cur["cmd"] = changes.get("cmd", "")
    m.cfg_rev = (m.cfg_rev or 0) + 1
    m.desired = json.dumps(cur, ensure_ascii=False)
    db.commit()


@router.get(f"{API}/config", response_class=PlainTextResponse)
def device_config(m: Monitor = Depends(current_monitor), db: Session = Depends(get_db)):
    """Ondertekende instellingen voor de monitor. Eerste regel: sig=<HMAC-SHA256 van de rest>."""
    if not m.secret:
        raise HTTPException(403, "Koppel de monitor opnieuw om hem op afstand te beheren")
    if not _lic_ok(m):
        raise HTTPException(409, "De licentie van SpoolBunker is veranderd sinds het koppelen. Koppel de monitor opnieuw.")
    d = current_cfg(m)
    d["cmd"] = _jload(m.desired).get("cmd", "")
    body = (f"SBCFG|1\nrev={m.cfg_rev or 0}\nlic={m.license_id or ''}\ndev={m.device_id}\n"
            f"name={_one_line(d['name'], 40)}\ntz={_one_line(d['tz'], 60)}\nrot={int(d['rot'] or 0) & 3}\ncmd={_one_line(d['cmd'], 20)}\n---\n"
            + d["layout"])
    return PlainTextResponse(f"sig={_sign(m.secret, body)}\n{body}")


class ReportIn(BaseModel):
    data: str = Field(max_length=40000)
    sig: str = Field(max_length=80)
    local: bool = False


def _parse_report(t: str) -> dict:
    head, _, layout = t.partition("\n---\n")
    out = {"layout": layout if layout.startswith("V|2") else None}
    for line in head.split("\n"):
        k, _, v = line.partition("=")
        if k in ("name", "tz", "fw"):
            out[k] = v[:60]
        elif k in ("rot", "rm", "crev"):
            out[k] = int(v) if v.strip().lstrip("-").isdigit() else 0
    return out


@router.post(f"{API}/config/report")
def device_report(body: ReportIn, m: Monitor = Depends(current_monitor), db: Session = Depends(get_db)):
    """De monitor meldt zijn huidige instellingen (na het opstarten, na overnemen, of na een wijziging op de monitor zelf)."""
    if not m.secret:
        raise HTTPException(403, "Koppel de monitor opnieuw om hem op afstand te beheren")
    if not hmac.compare_digest(_sign(m.secret, body.data), body.sig.lower()):
        raise HTTPException(401, "Handtekening klopt niet")
    r = _parse_report(body.data)
    m.reported = json.dumps({k: r.get(k) for k in ("name", "tz", "rot", "layout", "fw")}, ensure_ascii=False)
    m.reported_at = utcnow()
    m.remote_ok = bool(r.get("rm", 1))
    if r.get("crev") is not None:
        m.cfg_applied = r["crev"]
    if body.local:
        # gewijzigd op de monitor zelf: dat wordt de nieuwe stand, ook als er hier nog iets klaarstond
        m.cfg_rev = (m.cfg_rev or 0) + 1
        m.cfg_applied = m.cfg_rev
        m.desired = None
    db.commit()
    return {"rev": m.cfg_rev or 0}


# ---------------------------------------------------------------------- de editor in de app
# De pagina is dezelfde als op de monitor zelf (zelfde tekenwerk en letters), maar praat met deze adressen.
def _mon(db: Session, mid: int) -> Monitor:
    m = db.get(Monitor, mid)
    if not m:
        raise HTTPException(404, "Monitor niet gevonden")
    return m


def _fw_ok(m: Monitor) -> bool:
    try:
        return tuple(int(x) for x in (m.firmware or "0").split(".")[:2]) >= (2, 1)
    except ValueError:
        return False


def _lic_ok(m: Monitor) -> bool:
    return (m.license_id or "") == (lic.status().get("id") or "")


def _need_remote(m: Monitor) -> None:
    if not _lic_ok(m) and m.secret:
        raise HTTPException(409, "De licentie van SpoolBunker is veranderd sinds het koppelen. Koppel de monitor opnieuw.")
    if not m.secret or not _fw_ok(m):
        raise HTTPException(409, "Deze monitor is gekoppeld met oudere firmware. Werk hem bij naar 2.1 en koppel opnieuw.")
    if m.remote_ok is False:
        raise HTTPException(409, "Beheer vanuit SpoolBunker staat uit op de monitor zelf (Bronnen → SpoolBunker).")


def remote_out(m: Monitor) -> dict:
    rep = _jload(m.reported)
    can = bool(m.secret) and _fw_ok(m)
    pending = bool(can and (m.cfg_rev or 0) > (m.cfg_applied or 0))
    return {"remote": can, "remote_ok": m.remote_ok is not False and can, "license_changed": bool(m.secret) and not _lic_ok(m),
            "remote_off": m.remote_ok is False, "pending": pending, "rev": m.cfg_rev or 0, "applied": m.cfg_applied or 0,
            "reported_at": services._iso(m.reported_at), "fw_reported": rep.get("fw")}


@router.get("/api/monitors/{mid}/remote/state")
def remote_state(mid: int, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    m = _mon(db, mid)
    cur = current_cfg(m)
    seen = services._aware(m.last_seen_at)
    online = bool(m.token_id and seen and (utcnow() - seen).total_seconds() < ONLINE_S)
    from .. import ha_api
    printers = []
    for line in cur["layout"].split("\n"):
        if line.startswith("R|"):
            a = line.split("|")
            st = 0
            if a[1] == "2":
                p = db.get(Printer, int(a[2] or 0)) if (a[2] or "0").isdigit() else None
                ps = printer_status(db, p) if p else {"state": "none"}
                st = {"none": 0, "offline": 1, "idle": 2, "preparing": 3, "printing": 4, "paused": 5, "finish": 6, "failed": 7}.get(ps["state"], 0)
                printers.append({"state": st, "pct": ps.get("progress")})
            else:
                printers.append({"state": 0, "pct": None})
    return {"fw": m.firmware or "?", "ap": False, "hasUser": True, "in": True, "remote": True, "name": cur["name"],
            "tz": cur["tz"], "rot": int(cur["rot"] or 0), "haOk": ha_api.configured(), "haUrl": "", "haIns": False,
            "sbOk": True, "sbUrl": appsettings.get("public_url") or "", "sbName": m.name, "sbIns": False,
            "link": [0, 1 if ha_api.configured() else 0, 1 if online else 2], "stock": 200 if m.show_stock else 403,
            "printers": printers, "online": online, **remote_out(m)}


@router.get("/api/monitors/{mid}/remote/layout", response_class=PlainTextResponse)
def remote_layout(mid: int, default: int = 0, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    return PlainTextResponse(default_layout() if default else current_cfg(_mon(db, mid))["layout"])


class LayoutIn(BaseModel):
    t: str = Field(max_length=40000)


@router.post("/api/monitors/{mid}/remote/layout")
def remote_layout_save(mid: int, body: LayoutIn, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    m = _mon(db, mid)
    _need_remote(m)
    _want(db, m, layout=_check_layout(body.t))
    return {"ok": True, **remote_out(m)}


class DisplayIn(BaseModel):
    name: str = Field(default="", max_length=40)
    tz: str = Field(max_length=60)
    rot: int = 0


@router.post("/api/monitors/{mid}/remote/display")
def remote_display(mid: int, body: DisplayIn, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    m = _mon(db, mid)
    _need_remote(m)
    if body.tz not in TZS:
        raise HTTPException(400, "Kies een tijdzone")
    name = _one_line(body.name, 40).strip() or current_cfg(m)["name"]
    _want(db, m, name=name, tz=body.tz, rot=body.rot & 3)
    return {"ok": True, **remote_out(m)}


@router.post("/api/monitors/{mid}/remote/restart")
def remote_restart(mid: int, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    m = _mon(db, mid)
    _need_remote(m)
    _want(db, m, cmd="restart")
    return {"ok": True, **remote_out(m)}


@router.post("/api/monitors/{mid}/remote/cancel")
def remote_cancel(mid: int, _: Principal = Depends(editor), db: Session = Depends(get_db)):
    """Nog niet overgenomen wijzigingen weggooien."""
    m = _mon(db, mid)
    if m.cfg_rev and (m.cfg_applied or 0) < m.cfg_rev:
        m.desired, m.cfg_rev = None, m.cfg_applied or 0
        db.commit()
    return {"ok": True, **remote_out(m)}


@router.post("/api/monitors/{mid}/remote/preview")
def remote_preview(mid: int, _: Principal = Depends(viewer)):
    return {"ok": True}   # meekijken op het schermpje kan alleen in hetzelfde netwerk, via de monitor zelf


@router.get("/api/monitors/{mid}/remote/font")
def remote_font(mid: int, s: int = 16, g: int | None = None, _: Principal = Depends(viewer)):
    s = s if s in (16, 20, 28, 48) else 16
    return Response((DATA / f"f{s}.{'g' if g is not None else 'd'}").read_bytes(), media_type="application/octet-stream",
                    headers={"Cache-Control": "max-age=86400"})


@router.get("/api/monitors/{mid}/remote/sb/printers")
def remote_printers(mid: int, _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    m = _mon(db, mid)
    return {"selected": m.printer_id, "printers": [{"id": p.id, "name": p.name} for p in _allowed(db, m)]}


class HaListIn(BaseModel):
    q: str | None = Field(default=None, max_length=60)


@router.post("/api/monitors/{mid}/remote/ha/list", response_class=PlainTextResponse)
def remote_ha_list(mid: int, body: HaListIn, _: Principal = Depends(editor)):
    """Entiteiten zoeken in de Home Assistant die aan SpoolBunker gekoppeld is."""
    from .. import ha_api
    if not ha_api.configured():
        raise HTTPException(400, "Home Assistant is niet gekoppeld in SpoolBunker (Instellingen → Home Assistant). "
                                 "Je kunt de entiteiten ook zelf intypen, of dit op de monitor zelf doen.")
    q = "".join(c for c in (body.q or "").lower() if c.isalnum() or c in "_. ")[:40].strip()
    try:
        states = ha_api._get("/states", timeout=10) or []
    except ha_api.HAError as e:
        raise HTTPException(502, str(e)) from None
    out = []
    for st in states:
        eid = st.get("entity_id", "")
        name = (st.get("attributes") or {}).get("friendly_name") or ""
        if body.q is not None:
            if q not in f"{eid} {name.lower()}":
                continue
        elif not eid.startswith("sensor.") or not any(k in eid for k in ("print_status", "printstatus", "druckstatus", "status_druku", "_")):
            continue
        unit = (st.get("attributes") or {}).get("unit_of_measurement") or ""
        out.append(f"{eid}|{name.replace('|', '/')}|{str(st.get('state', ''))[:24]} {unit}".rstrip())
        if len(out) >= (60 if body.q is not None else 600):
            break
    return PlainTextResponse("\n".join(out) + "\n")


# Veldwaarden zoals het schermpje ze toont (zelfde regels als fieldText in de firmware)
DAYS = ["zondag", "maandag", "dinsdag", "woensdag", "donderdag", "vrijdag", "zaterdag"]
MONTHS = ["jan", "feb", "mrt", "apr", "mei", "jun", "jul", "aug", "sep", "okt", "nov", "dec"]
IANA = {"CET-1CEST,M3.5.0,M10.5.0/3": "Europe/Amsterdam", "GMT0BST,M3.5.0/1,M10.5.0": "Europe/London",
        "EET-2EEST,M3.5.0/3,M10.5.0/4": "Europe/Helsinki", "EST5EDT,M3.2.0,M11.1.0": "America/New_York",
        "CST6CDT,M3.2.0,M11.1.0": "America/Chicago", "MST7MDT,M3.2.0,M11.1.0": "America/Denver",
        "PST8PDT,M3.2.0,M11.1.0": "America/Los_Angeles", "AEST-10AEDT,M10.1.0,M4.1.0/3": "Australia/Sydney", "UTC0": "UTC"}
STATE_NR = {"none": 0, "offline": 1, "idle": 2, "preparing": 3, "printing": 4, "paused": 5, "finish": 6, "failed": 7}
STATE_TXT = {4: "Printen", 3: "Voorbereiden", 5: "Gepauzeerd", 6: "Klaar", 7: "Mislukt", 2: "Gereed"}


def _fields(d: dict, sp: dict | None, stock: dict | None, tz: str) -> dict:
    from datetime import datetime
    from zoneinfo import ZoneInfo
    try:
        zone = ZoneInfo(IANA.get(tz, "Europe/Amsterdam"))
    except Exception:  # noqa: BLE001 - zonder tijdzonedatabase: UTC
        zone = None
    loc = lambda t: datetime.fromtimestamp(t, zone)   # noqa: E731
    now = int(time.time())
    lt = loc(now)
    w = lambda v: "" if v is None else str(int(round(v)))   # noqa: E731
    out = {}
    st = d.get("A", 0)
    out["prog"] = [f"{w(d.get('progress'))}%" if d.get("progress") is not None else "", d.get("progress")]
    out["state"] = [STATE_TXT.get(st, "Offline"), None]
    end = d.get("end") or 0
    out["end"] = [loc(end).strftime("%H:%M") if end > 1700000000 else "", None]
    if end > now:
        mins = (end - now + 59) // 60
        out["rem"] = [f"{mins // 60}u {mins % 60:02d}m" if mins >= 60 else f"{mins} min", None]
    else:
        out["rem"] = ["", None]
    for k, key in (("noz", "nozzle"), ("nozt", "nozzle_target"), ("bed", "bed"), ("bedt", "bed_target"), ("cham", "chamber")):
        v = d.get(key)
        out[k] = [f"{w(v)}°" if v is not None else "", v]
    out["lay"] = [w(d.get("layer")), d.get("layer")]
    out["lays"] = [w(d.get("layers")), d.get("layers")]
    if d.get("layer") is not None and d.get("layers"):
        out["layer"] = [f"{w(d['layer'])}/{w(d['layers'])}", 100 * d["layer"] / d["layers"]]
    else:
        out["layer"] = ["", None]
    out["fil"] = [d.get("filament") or "", None]
    out["left"] = [f"{w(d.get('left'))} g" if d.get("left") is not None else "", d.get("left")]
    wt = d.get("weight")
    out["wt"] = [f"{w(wt)} g" if wt else "", wt]
    out["name"] = [d.get("printer") or "", None]
    out["file"] = [d.get("file") or "", None]
    auto = [x for x in (("Klaar " + out["end"][0]) if out["end"][0] else "", ("Laag " + out["layer"][0]) if out["layer"][0] else "",
                        (out["left"][0] + " op rol") if out["left"][0] else out["wt"][0]) if x]
    out["auto"] = [auto[(now // 4) % len(auto)] if auto else "", None]
    out["clk"] = [lt.strftime("%H:%M"), None]
    out["date"] = [f"{DAYS[(lt.weekday() + 1) % 7]} {lt.day} {MONTHS[lt.month - 1]}", None]
    out["ip"] = ["192.168.1.42", None]
    for i in range(1, 9):
        out[f"s{i}"] = ["", None]
    sp = sp or {}
    out.update(sn=[sp.get("name", ""), None], sm=[sp.get("material", ""), None], sb=[sp.get("brand", ""), None],
               sl=[sp.get("location", ""), None], sid=[f"#{sp['id']}" if sp.get("id") else "", None],
               sg=[f"{sp['left']} g" if "left" in sp else "", sp.get("left")], sp=[f"{sp['pct']}%" if "pct" in sp else "", sp.get("pct")])
    if stock:
        out.update(st=[str(stock["count"]), stock["count"]], sa=[str(stock["low"]), stock["low"]], sk=[f"{stock['kg']} kg", None])
    else:
        out.update(st=["", None], sa=["", None], sk=["", None])
    out["A"], out["F"], out["SF"] = st, d.get("color") or "", sp.get("color") or ""
    return out


def _demo(when: str) -> tuple[dict, dict, dict]:
    idle = when == "i"
    now = int(time.time())
    d = {"A": 2 if idle else 4, "printer": "P1S werkplaats", "progress": 0 if idle else 64, "nozzle": 27 if idle else 220,
         "nozzle_target": 0 if idle else 220, "bed": 24 if idle else 55, "bed_target": 0 if idle else 55, "chamber": 31,
         "layer": 128, "layers": 200, "left": 412, "weight": 86, "filament": "PLA Basic rood", "color": "#C12E1F",
         "file": "Houder v3", "end": 0 if idle else now + 83 * 60}
    sp = {"id": 24, "left": 640, "pct": 64, "name": "Citroengeel", "material": "PLA Matte", "brand": "Bambu Lab",
          "color": "#F7D959", "location": "Kast 2"}
    return d, sp, {"count": 42, "low": 3, "kg": "31.4"}


@router.get("/api/monitors/{mid}/remote/values")
def remote_values(mid: int, pr: int = -1, when: str = "p", q: str = "", _: Principal = Depends(viewer), db: Session = Depends(get_db)):
    m = _mon(db, mid)
    cur = current_cfg(m)
    d, sp, stock = _demo(when)
    if pr >= 0:
        rows = [ln.split("|") for ln in cur["layout"].split("\n") if ln.startswith("R|")]
        if pr < len(rows) and rows[pr][1] == "2" and (rows[pr][2] or "").isdigit():
            p = db.get(Printer, int(rows[pr][2]))
            if p:
                ps = printer_status(db, p)
                d = {"A": STATE_NR.get(ps["state"], 0), "printer": rows[pr][5] or ps.get("printer"), **ps}
        if q and m.show_stock:
            from urllib.parse import parse_qs
            a = {k: v[0] for k, v in parse_qs(q).items()}
            res = stock_fn(only=a.get("only", "all"), material=a.get("material", ""), limit=1, m=m, db=db)
            if res["items"]:
                sp, stock = res["items"][0], {"count": res["count"], "low": res["low"], "kg": str(res["kg"])}
    return _fields(d, sp, stock, cur["tz"])


stock_fn = stock
