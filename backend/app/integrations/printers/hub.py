"""Verbindt printer-statusberichten met de inventaris.

- houdt live status per printer bij (in geheugen)
- vergelijkt AMS-slots met de laatst bekende inhoud (tabel printer_trays) en detecteert wissels
- koppelt rollen: via RFID (Bambu) of via materiaal + kleur
- stuurt meldingen/events (bv. 'Rol 2 PLA Rood vervangen door PLA Geel, rood wegen?')
"""
import json
import logging
import threading
import time

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ... import appsettings, colors, events, notify, services
from ...db import SessionLocal
from datetime import timedelta

from ...models import Location, Printer, PrintJob, PrinterTray, Spool, UsageEvent, utcnow
from .bambulab import TrayInfo, parse_trays, summarize

log = logging.getLogger("printerhub")


def slot_label(slot: str) -> str:
    if slot.startswith("AMS"):
        unit, pos = slot[3:].split("-")
        return f"AMS {unit} slot {pos}"
    if slot.startswith("HT"):
        return f"AMS HT {slot[2:].split('-')[0]}"
    if slot == "EXT":
        return "externe spoel"
    if slot.startswith("EXT-"):
        return f"externe spoel {slot[4:]}"
    return slot


def family(material: str | None) -> str:
    """'PLA Basic' / 'PLA+' / 'PLA Matte' -> 'PLA', 'PETG HF' -> 'PETG', 'PLA-CF' -> 'PLA-CF'."""
    m = (material or "").upper().replace("+", " ").strip()
    if not m:
        return ""
    first = m.split()[0]
    return first


def tray_signature(row: PrinterTray | None) -> tuple | None:
    if row is None:
        return None
    if row.empty:
        return ("leeg",)
    return ((row.material or "").upper(), (row.color_hex or "").lower()[:7], row.tray_uuid or "")


def classify(old_sig: tuple | None, tray: TrayInfo) -> str:
    """Pure vergelijking (los testbaar): new_row | same | inserted | removed | changed."""
    new_sig = tray.signature()
    if old_sig is None:
        return "new_row"
    if old_sig == new_sig:
        return "same"
    if old_sig == ("leeg",):
        return "inserted"
    if tray.empty:
        return "removed"
    return "changed"


class PrinterHub:
    def __init__(self) -> None:
        self.live: dict[int, dict] = {}
        self._sig: dict[int, tuple] = {}
        self._last_emit: dict[int, float] = {}
        self._last_cols: dict[tuple, list] = {}
        self._lock = threading.RLock()
        self._acc: dict[int, dict] = {}        # urentellers die nog naar de database moeten
        self._job: dict[int, int | None] = {}   # printer -> open PrintJob-id
        self._job_checked: set[int] = set()

    # ------------------------------------------------------------------ urentellers en printjobs
    MAX_GAP = 900   # P1/A1 sturen soms 10 minuten niets; langer stil = niet meetellen

    def _tick(self, pid: int, flush: bool = False) -> None:
        """Telt de tijd sinds de vorige tik op bij 'aan' en 'printen', op basis van de vorige status."""
        now = time.time()
        with self._lock:
            a = self._acc.setdefault(pid, {"last": None, "on": 0.0, "print": 0.0, "job": 0.0, "flushed": now})
            live = self.live.get(pid, {})
            if a["last"] is not None:
                dt = now - a["last"]
                if 0 < dt <= self.MAX_GAP and a.get("was_online"):
                    a["on"] += dt
                    if a.get("was_printing"):
                        a["print"] += dt
                        a["job"] += dt
            a["last"] = now
            a["was_online"] = bool(live.get("online"))
            a["was_printing"] = live.get("gcode_state") == "RUNNING"
            due = flush or now - a["flushed"] > 60
            if not due or (a["on"] == 0 and a["job"] == 0):
                return
            on, pr, jb = a["on"], a["print"], a["job"]
            a["on"] = a["print"] = a["job"] = 0.0
            a["flushed"] = now
        try:
            with SessionLocal() as db:
                p = db.get(Printer, pid)
                if not p:
                    return
                p.online_seconds = (p.online_seconds or 0) + on
                p.print_seconds = (p.print_seconds or 0) + pr
                if not p.stats_since:
                    p.stats_since = utcnow()
                jid = self._job.get(pid)
                if jid and jb:
                    j = db.get(PrintJob, jid)
                    if j:
                        j.seconds = (j.seconds or 0) + jb
                db.commit()
        except Exception:
            log.exception("Urenteller printer %s opslaan mislukt", pid)

    def tick_all(self) -> None:
        for pid in list(self.live):
            self._tick(pid)

    def _ensure_job(self, pid: int, summary: dict) -> None:
        """Na een herstart midden in een print: open job zoeken of aanmaken."""
        if pid in self._job_checked:
            return
        self._job_checked.add(pid)
        with SessionLocal() as db:
            j = db.scalar(select(PrintJob).where(PrintJob.printer_id == pid, PrintJob.status == "bezig")
                          .order_by(PrintJob.id.desc()))
            if summary.get("gcode_state") in ("RUNNING", "PAUSE", "PREPARE"):
                if not j:
                    j = self._new_job(db, pid, summary)
                self._job[pid] = j.id
            elif j:   # app was uit toen de print eindigde
                j.status, j.ended_at = "onbekend", utcnow()
                db.commit()

    def _new_job(self, db: Session, pid: int, summary: dict) -> PrintJob:
        start = utcnow()
        prog, rest = summary.get("progress"), summary.get("remaining_min")
        if prog and rest and 0 < prog < 100:   # al bezig: begintijd schatten
            start -= timedelta(minutes=rest * prog / (100 - prog))
        pr = db.get(Printer, pid)
        j = PrintJob(printer_id=pid, file=(summary.get("file") or "")[:255] or None, started_at=start,
                     total_layers=summary.get("total_layers") or None, project_id=pr.project_id if pr else None)
        db.add(j)
        db.commit()
        return j

    def _close_job(self, pid: int, status: str, summary: dict) -> None:
        self._tick(pid, flush=True)
        jid = self._job.pop(pid, None)
        with SessionLocal() as db:
            j = db.get(PrintJob, jid) if jid else db.scalar(
                select(PrintJob).where(PrintJob.printer_id == pid, PrintJob.status == "bezig").order_by(PrintJob.id.desc()))
            if not j:
                return
            j.status, j.ended_at = status, utcnow()
            if summary.get("total_layers"):
                j.total_layers = summary["total_layers"]
            if status == "mislukt" and summary.get("print_error"):
                j.error = str(summary["print_error"])[:40]
            spool_ids = [s for s in db.scalars(select(PrinterTray.spool_id).where(
                PrinterTray.printer_id == pid, PrinterTray.spool_id.is_not(None)))]
            if spool_ids:
                rows = db.execute(select(UsageEvent.spool_id, func.sum(UsageEvent.delta)).where(
                    UsageEvent.spool_id.in_(spool_ids), UsageEvent.delta < 0,
                    UsageEvent.created_at >= j.started_at, UsageEvent.created_at <= j.ended_at + timedelta(minutes=5))
                    .group_by(UsageEvent.spool_id)).all()
                used = sum(-(d or 0) for _sid, d in rows)
                j.grams = round(used, 1) if used else None
                # kosten per print
                from ... import costs
                usage, total = [], 0.0
                for sid, d in rows:
                    gram = round(-(d or 0), 1)
                    sp = db.get(Spool, sid)
                    ppg = costs.price_per_gram(sp) if sp else None
                    c = round(gram * ppg, 2) if ppg is not None else None
                    usage.append({"spool_id": sid, "grams": gram, "cost": c})
                    total += c or 0
                j.usage = json.dumps(usage)
                j.cost_filament = round(total, 2) if any(u["cost"] is not None for u in usage) else None
            try:
                from ... import costs
                j.cost_energy = costs.energy_cost(j.seconds, db.get(Printer, pid))
            except Exception:  # noqa: BLE001
                pass
            db.commit()

    # ------------------------------------------------------------------ verbinding
    def on_connection(self, pid: int, online: bool, error: str | None = None) -> None:
        self._tick(pid, flush=not online)
        with self._lock:
            prev = self.live.get(pid, {}).get("online")
            self.live.setdefault(pid, {}).update(online=online, error=error, updated=time.time())
        self._tick(pid)
        with SessionLocal() as db:
            p = db.get(Printer, pid)
            if not p:
                return
            p.status = "online" if online else (error or "offline")[:255]
            if online:
                p.last_seen_at = utcnow()
            db.commit()
            if prev is not None and prev != online:
                notify.send(db, "printer_offline", f"{p.name} is {'weer online' if online else 'offline'}",
                            "" if online else (error or ""), data={"printer_id": pid, "printer": p.name, "online": online},
                            level="info" if online else "warn",
                            event_type="printer_online" if online else "printer_offline")
        events.printer_changed(pid)

    # ------------------------------------------------------------------ status
    def on_report(self, pid: int, state: dict) -> None:
        summary = summarize(state)
        self._tick(pid)
        with self._lock:
            old = self.live.get(pid, {})
            gs_old = old.get("gcode_state")
            self.live[pid] = {**old, **summary, "online": True, "error": None, "updated": time.time()}
        gs = summary["gcode_state"]
        self._tick(pid)   # nieuwe status vastleggen voor de volgende periode
        try:
            self._ensure_job(pid, summary)
            if gs_old and gs != gs_old:
                if gs in ("RUNNING", "PREPARE") and gs_old in ("IDLE", "FINISH", "FAILED", "UNKNOWN") and not self._job.get(pid):
                    with SessionLocal() as db:
                        self._job[pid] = self._new_job(db, pid, summary).id
                elif gs == "FINISH":
                    self._close_job(pid, "klaar", summary)
                elif gs == "FAILED":
                    self._close_job(pid, "mislukt", summary)
                elif gs == "IDLE" and gs_old in ("RUNNING", "PAUSE", "PREPARE"):
                    self._close_job(pid, "geannuleerd", summary)
        except Exception:
            log.exception("Printjob bijhouden mislukt (printer %s)", pid)
        if gs_old and gs != gs_old:
            self._print_transition(pid, gs_old, gs, summary)

        trays = parse_trays(state)
        sig = tuple((t.slot, t.signature(), t.remain) for t in trays)
        if trays and sig != self._sig.get(pid):
            self._sig[pid] = sig
            try:
                self.process_trays(pid, trays)
            except Exception:
                log.exception("AMS verwerken mislukt (printer %s)", pid)

        now = time.time()
        if gs != gs_old or now - self._last_emit.get(pid, 0) > 5:
            self._last_emit[pid] = now
            events.printer_changed(pid)

    def _print_transition(self, pid: int, old: str, new: str, summary: dict) -> None:
        with SessionLocal() as db:
            p = db.get(Printer, pid)
            name = p.name if p else f"Printer {pid}"
            data = {"printer_id": pid, "printer": name, "file": summary.get("file")}
            if new == "RUNNING" and old in ("IDLE", "FINISH", "FAILED", "PREPARE", "UNKNOWN"):
                events.publish_event("print_started", **data)
            elif new == "FINISH":
                notify.send(db, "print_finished", f"{name}: print klaar", summary.get("file") or "", data=data)
            elif new == "FAILED":
                notify.send(db, "print_finished", f"{name}: print mislukt", summary.get("file") or "",
                            data={**data, "error": summary.get("print_error")}, level="warn", event_type="print_failed")

    # ------------------------------------------------------------------ AMS
    def ensure_slot_location(self, db: Session, p: Printer, slot: str) -> Location:
        loc = db.scalar(select(Location).where(Location.printer_id == p.id, Location.slot == slot))
        if not loc:
            loc = Location(name=f"{p.name} · {slot_label(slot)}", kind="printer" if slot.startswith("EXT") else "ams",
                           printer_id=p.id, slot=slot, sort=100 + p.id * 20)
            db.add(loc)
            db.flush()
        return loc

    def process_trays(self, pid: int, trays: list[TrayInfo]) -> None:
        with SessionLocal() as db:
            p = db.get(Printer, pid)
            if not p:
                return
            rows = {r.slot: r for r in db.scalars(select(PrinterTray).where(PrinterTray.printer_id == pid))}
            first_sync = not rows
            for t in trays:
                self._last_cols[(pid, t.slot)] = t.colors
                row = rows.get(t.slot)
                kind = classify(tray_signature(row), t)
                if kind == "new_row":
                    row = PrinterTray(printer_id=pid, slot=t.slot)
                    db.add(row)
                    self._apply(row, t)
                    self.ensure_slot_location(db, p, t.slot)
                    db.commit()
                    if not t.empty:
                        self._fill(db, p, row, t, old_spool=None, old_descr=None, quiet=first_sync)
                elif kind == "same":
                    remain_changed = row.remain != t.remain
                    self._apply(row, t)
                    db.commit()
                    if remain_changed:
                        self._sync_rfid_usage(db, row)
                else:
                    old_spool = db.get(Spool, row.spool_id) if row.spool_id else None
                    old_descr = services.spool_label(old_spool) if old_spool else self._row_descr(row)
                    row.spool_id = None
                    self._apply(row, t)
                    db.commit()
                    if old_spool:
                        self._release(db, old_spool)
                    if kind == "removed":
                        self._notify_removed(db, p, row, old_spool, old_descr)
                    else:
                        self._fill(db, p, row, t, old_spool=old_spool, old_descr=old_descr, quiet=False)
            events.printer_changed(pid)

    @staticmethod
    def _row_descr(row: PrinterTray) -> str:
        if row.empty:
            return "leeg"
        return f"{row.sub_brand or row.material or '?'} {colors.name_for(row.color_hex)}"

    @staticmethod
    def _apply(row: PrinterTray, t: TrayInfo) -> None:
        row.unit, row.unit_type, row.position, row.empty = t.unit, t.unit_type, t.position, t.empty
        row.material, row.sub_brand, row.color_hex = t.material, t.sub_brand, t.color_hex
        row.tray_uuid, row.tray_info_idx, row.remain = t.tray_uuid, t.tray_info_idx, t.remain
        row.tray_weight, row.humidity, row.updated_at = t.tray_weight, t.humidity, utcnow()

    # -------------------------------------------------- koppelen
    def candidates(self, db: Session, row: PrinterTray, limit: int = 5) -> list[tuple[Spool, float]]:
        linked = {r.spool_id for r in db.scalars(select(PrinterTray).where(PrinterTray.spool_id.is_not(None)))
                  if r.id != row.id}
        fam = family(row.sub_brand or row.material)
        out = []
        for s in db.scalars(select(Spool).where(Spool.status.in_(services.ACTIVE_STATUSES))).unique():
            if s.id in linked:
                continue
            if fam and family(s.filament.material) != fam and family(row.material) != family(s.filament.material):
                continue
            out.append((s, colors.distance(row.color_hex or "#808080", s.filament.color_hex)))
        # open rollen eerst bij gelijke kleur, dan kleurafstand
        out.sort(key=lambda x: (round(x[1] / 25), 0 if x[0].status == "open" else 1, x[1]))
        return out[:limit]

    def link(self, db: Session, p: Printer, row: PrinterTray, spool: Spool, actor: str = "printer") -> None:
        loc = self.ensure_slot_location(db, p, row.slot)
        for other in db.scalars(select(PrinterTray).where(PrinterTray.spool_id == spool.id, PrinterTray.id != row.id)):
            other.spool_id = None
        row.spool_id = spool.id
        if spool.location_id != loc.id:
            cur = db.get(Location, spool.location_id) if spool.location_id else None
            if not cur or cur.kind not in ("ams", "printer"):
                spool.previous_location_id = spool.location_id
            spool.location_id = loc.id
        if row.tray_uuid and not spool.external_id:
            spool.external_id = row.tray_uuid
        db.commit()
        db.refresh(spool)
        events.spool_changed(spool.id)
        events.publish_event("tray_linked", printer_id=p.id, printer=p.name, slot=row.slot,
                             slot_label=slot_label(row.slot), spool_id=spool.id, label=services.spool_label(spool),
                             actor=actor)
        self._sync_rfid_usage(db, row)

    def _release(self, db: Session, spool: Spool) -> None:
        target = appsettings.get("removed_spool_location_id") or spool.previous_location_id
        if target and not db.get(Location, target):
            target = None
        spool.location_id = target
        spool.previous_location_id = None
        db.commit()
        db.refresh(spool)
        events.spool_changed(spool.id)

    def _sync_rfid_usage(self, db: Session, row: PrinterTray) -> None:
        if not (row.spool_id and row.remain is not None and row.tray_uuid and appsettings.get("rfid_usage_sync")):
            return
        s = db.get(Spool, row.spool_id)
        if not s or s.external_id != row.tray_uuid:
            return
        target = round(s.initial_weight * row.remain / 100, 1)
        if target < s.remaining_weight - 5:   # alleen afboeken, nooit ophogen
            services.set_remaining(db, s, target, "printer", f"AMS {row.slot}", f"RFID {row.remain:.0f}%")

    def create_spool_from_tray(self, db: Session, p: Printer, row: PrinterTray, actor: str = "printer") -> Spool:
        net = row.tray_weight or 1000
        is_bambu = bool(row.tray_uuid or (row.tray_info_idx or "").startswith("GF"))
        data = {
            "manufacturer": "Bambu Lab" if is_bambu else "Onbekend",
            "material": row.sub_brand or row.material or "PLA",
            "color_name": colors.name_for(row.color_hex), "color_hex": row.color_hex or "#888888",
            "color_mode": "multi" if len(self._last_cols.get((p.id, row.slot)) or []) > 1 else None,
            "color_hexes": self._last_cols.get((p.id, row.slot)),
            "net_weight": net, "external_id": row.tray_uuid, "bambu_info_idx": row.tray_info_idx,
            "remaining_weight": round(net * row.remain / 100, 1) if row.remain is not None else None,
            "location_id": self.ensure_slot_location(db, p, row.slot).id,
        }
        spool = services.quick_add(db, data, actor)[0]
        events.publish_event("spool_auto_created", spool_id=spool.id, label=services.spool_label(spool),
                             printer_id=p.id, slot=row.slot)
        self.link(db, p, row, spool, actor)
        return spool

    def _fill(self, db: Session, p: Printer, row: PrinterTray, t: TrayInfo, *, old_spool: Spool | None,
              old_descr: str | None, quiet: bool) -> None:
        """Er zit (nu) een rol in het slot: koppelen en/of melden."""
        where = f"{p.name} · {slot_label(row.slot)}"
        new_descr = t.descr
        linked: Spool | None = None
        how = ""
        if t.tray_uuid:
            linked = db.scalar(select(Spool).where(Spool.external_id == t.tray_uuid))
            if linked:
                how = "herkend via RFID"
            elif appsettings.get("auto_create_rfid_spools"):
                linked = self.create_spool_from_tray(db, p, row)
                how = "nieuwe Bambu-rol automatisch aangemaakt"
        cands = []
        if not linked:
            cands = self.candidates(db, row)
            close = [c for c in cands if c[1] < 60]
            if appsettings.get("auto_link_single_match") and len(close) == 1:
                linked = close[0][0]
                how = "automatisch gekoppeld op materiaal en kleur"
        if linked and row.spool_id != linked.id:
            self.link(db, p, row, linked)

        if quiet:
            return
        actions = []
        if old_spool:
            msg = f"{where}: {old_descr} is vervangen door {new_descr}."
            if appsettings.get("swap_ask_weigh"):
                msg += f" Wil je {old_spool.filament.material} {old_spool.filament.name} (rol #{old_spool.id}) " \
                       f"op de weegschaal leggen om het gewicht door te geven?"
                actions.append({"id": "weigh", "label": f"Ja, #{old_spool.id} wegen", "cmd": "arm_scale",
                                "params": {"spool_id": old_spool.id}})
                actions.append({"id": "skip", "label": "Nee", "cmd": "dismiss"})
            ntype, title = "tray_changed", f"Rol gewisseld: {slot_label(row.slot)}"
        else:
            msg = f"{where}: {new_descr} geplaatst."
            ntype, title = "tray_changed", f"Rol geplaatst: {slot_label(row.slot)}"
        if linked:
            msg += f" Gekoppeld aan {services.spool_label(linked)} ({how})."
            actions.append({"id": "relink", "label": "Andere rol kiezen", "url": f"#/printers?p={p.id}&slot={row.slot}"})
        else:
            ntype = "tray_unknown" if not old_spool else ntype
            msg += " Welke rol is dit?"
            for s, _d in cands[:3]:
                actions.append({"id": f"link{s.id}", "label": f"#{s.id} {s.filament.name}", "cmd": "link_tray",
                                "params": {"printer_id": p.id, "slot": row.slot, "spool_id": s.id}})
            actions.append({"id": "create", "label": "Nieuwe rol aanmaken", "cmd": "create_from_tray",
                            "params": {"printer_id": p.id, "slot": row.slot}})
        data = {"printer_id": p.id, "printer": p.name, "slot": row.slot, "slot_label": slot_label(row.slot),
                "old": old_descr, "new": new_descr, "old_spool_id": old_spool.id if old_spool else None,
                "new_spool_id": linked.id if linked else None, "color_hex": t.color_hex}
        notify.send(db, ntype, title, msg, data=data, actions=actions,
                    event_type="tray_changed" if old_spool else ("tray_unknown" if not linked else "tray_inserted"))

    def _notify_removed(self, db: Session, p: Printer, row: PrinterTray, old_spool: Spool | None, old_descr: str):
        where = f"{p.name} · {slot_label(row.slot)}"
        data = {"printer_id": p.id, "printer": p.name, "slot": row.slot, "slot_label": slot_label(row.slot),
                "old": old_descr, "old_spool_id": old_spool.id if old_spool else None}
        if not old_spool:
            events.publish_event("tray_removed", **data)
            return
        actions = []
        msg = f"{where}: {old_descr} is uitgenomen."
        if appsettings.get("swap_ask_weigh"):
            msg += " Wil je de rol op de weegschaal leggen om het gewicht door te geven?"
            actions = [{"id": "weigh", "label": f"Ja, #{old_spool.id} wegen", "cmd": "arm_scale",
                        "params": {"spool_id": old_spool.id}}, {"id": "skip", "label": "Nee", "cmd": "dismiss"}]
        notify.send(db, "tray_changed", f"Rol uitgenomen: {slot_label(row.slot)}", msg, data=data, actions=actions,
                    event_type="tray_removed")

    # -------------------------------------------------- handmatige acties
    def manual_link(self, db: Session, printer_id: int, slot: str, spool_id: int | None, actor: str) -> str:
        p = db.get(Printer, printer_id)
        row = db.scalar(select(PrinterTray).where(PrinterTray.printer_id == printer_id, PrinterTray.slot == slot))
        if not p or not row:
            raise ValueError("Slot niet gevonden")
        if spool_id is None:
            old = db.get(Spool, row.spool_id) if row.spool_id else None
            row.spool_id = None
            db.commit()
            if old:
                self._release(db, old)
            events.printer_changed(printer_id)
            return "Ontkoppeld"
        s = db.get(Spool, spool_id)
        if not s:
            raise ValueError("Rol niet gevonden")
        if row.spool_id and row.spool_id != s.id:
            old = db.get(Spool, row.spool_id)
            if old:
                self._release(db, old)
        self.link(db, p, row, s, actor)
        events.printer_changed(printer_id)
        return f"{slot_label(slot)} gekoppeld aan {services.spool_label(s)}"

    def manual_create(self, db: Session, printer_id: int, slot: str, actor: str) -> Spool:
        p = db.get(Printer, printer_id)
        row = db.scalar(select(PrinterTray).where(PrinterTray.printer_id == printer_id, PrinterTray.slot == slot))
        if not p or not row or row.empty:
            raise ValueError("Slot is leeg of bestaat niet")
        s = self.create_spool_from_tray(db, p, row, actor)
        events.printer_changed(printer_id)
        return s


hub = PrinterHub()
