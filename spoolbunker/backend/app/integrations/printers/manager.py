"""Start/stopt de printerverbindingen."""
import logging
import threading

from sqlalchemy import select

from ...db import SessionLocal
from ...models import Printer
from .bambulab import BambuLabAdapter
from .hub import hub

log = logging.getLogger("printers")


class PrinterManager:
    def __init__(self) -> None:
        self.adapters: dict[int, BambuLabAdapter] = {}
        self._lock = threading.Lock()

    def start_all(self) -> None:
        with SessionLocal() as db:
            ids = [p.id for p in db.scalars(select(Printer).where(Printer.enabled.is_(True)))]
        for pid in ids:
            self.restart(pid)

    def restart(self, pid: int) -> None:
        self.stop(pid)
        with SessionLocal() as db:
            p = db.get(Printer, pid)
            if not p or not p.enabled or p.vendor != "bambulab":
                return
            if not (p.host and p.serial and p.access_code):
                p.status = "Onvolledig: IP, serienummer en access code nodig"
                db.commit()
                return
            a = BambuLabAdapter(p.id, p.host, p.serial, p.access_code, hub)
        with self._lock:
            self.adapters[pid] = a
        try:
            a.start()
            log.info("Printer %s: verbinden met %s", pid, a.host)
        except Exception as e:
            log.exception("Printer %s starten mislukt", pid)
            hub.on_connection(pid, False, str(e))

    def stop(self, pid: int) -> None:
        with self._lock:
            a = self.adapters.pop(pid, None)
        if a:
            a.stop()
        hub.live.pop(pid, None)

    def stop_all(self) -> None:
        for pid in list(self.adapters):
            self.stop(pid)

    def refresh(self, pid: int) -> bool:
        a = self.adapters.get(pid)
        if a:
            a.pushall()
            return True
        return False


manager = PrinterManager()
