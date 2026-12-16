"""Automatische, anonieme foutrapporten naar de ontwikkelaars (via de centrale server).

Wat wordt verstuurd: soort fout, een opgeschoonde foutmelding (zonder namen, getallen of e-mailadressen), en de plek in de
code (bestandsnaam, regel, functie). Geen gebruikersnamen, geen voorraad, geen instellingen. Uit te zetten in
Instellingen → Licentie.
"""
import hashlib
import logging
import os
import re
import threading
import time
import traceback

from .version import __version__

_buf: dict[str, dict] = {}
_lock = threading.Lock()
_sent_hour: dict[str, float] = {}
APP_DIR = os.path.dirname(os.path.abspath(__file__))
MAX_BUF = 50


def enabled() -> bool:
    try:
        from . import appsettings
        return bool(appsettings.get("error_reports"))
    except Exception:  # noqa: BLE001
        return False


def scrub(text: str) -> str:
    t = str(text or "")
    t = re.sub(r"[\w.+-]+@[\w-]+\.[\w.]+", "<e-mail>", t)
    t = re.sub(r"https?://\S+", "<url>", t)
    t = re.sub(r"'[^']{0,200}'|\"[^\"]{0,200}\"", "'…'", t)
    t = re.sub(r"\b\d{3,}\b", "<n>", t)
    t = re.sub(r"(/[\w.-]+){2,}", "<pad>", t)
    return t[:300]


def _frames(tb) -> list[str]:
    out = []
    for fr in traceback.extract_tb(tb):
        f = os.path.abspath(fr.filename)
        if f.startswith(APP_DIR):
            out.append(f"app/{os.path.relpath(f, APP_DIR)}:{fr.lineno} in {fr.name}")
        elif not out:
            continue
        else:
            out.append(f"{os.path.basename(f)} in {fr.name}")
    return out[-25:]


def _add(entry: dict) -> None:
    if not enabled():
        return
    key = hashlib.sha1(f"{entry['source']}|{entry['type']}|{entry['where']}|{'|'.join(entry['trace'][-6:])}".encode()).hexdigest()[:16]
    with _lock:
        if key in _buf:
            _buf[key]["count"] += 1
        elif len(_buf) < MAX_BUF:
            _buf[key] = {**entry, "count": 1}


def report_exception(exc: BaseException, where: str = "", route: bool = False) -> None:
    """route=True: 'where' is een routesjabloon (GET /api/spools/{sid}), dat bevat geen gegevens."""
    try:
        tb = exc.__traceback__
        fr = _frames(tb)
        w = re.sub(r"[^\w /{}.-]", "", where)[:120] if route else scrub(where)[:120]
        _add({"source": "server", "type": type(exc).__name__, "message": scrub(str(exc)), "where": w or (fr[-1] if fr else ""),
              "trace": fr})
    except Exception:  # noqa: BLE001 - foutrapportage mag zelf nooit iets laten vastlopen
        pass


def report_client(d: dict) -> None:
    stack = []
    for line in str(d.get("stack") or "").splitlines()[:20]:
        m = re.search(r"([\w.-]+\.js):(\d+):(\d+)", line)
        fn = re.match(r"\s*(?:at\s+)?(?:async\s+)?([\w$.<>]+)", line)
        if m:
            stack.append(f"{m.group(1)}:{m.group(2)}:{m.group(3)}" + (f" in {fn.group(1)}" if fn and fn.group(1) not in ("at", "http", "https") else ""))
    _add({"source": "browser", "type": str(d.get("type") or "Error")[:60], "message": scrub(d.get("message")),
          "where": re.sub(r"[^\w/-]", "", str(d.get("route") or ""))[:60], "trace": stack[:20],
          "agent": re.sub(r"[^\w ./();,-]", "", str(d.get("agent") or ""))[:120]})


class Handler(logging.Handler):
    """Vangt log.exception(...) overal in de app op (taken op de achtergrond, printers, enz.)."""
    def emit(self, record: logging.LogRecord) -> None:
        if record.levelno < logging.ERROR or not record.exc_info or record.name in ("hub", "fouten", "app") \
                or record.name.startswith(("uvicorn", "starlette", "fastapi")):   # die komen al via de exception handler
            return
        exc = record.exc_info[1]
        if exc is not None:
            report_exception(exc, f"{record.name}: {scrub(record.getMessage())[:80]}")


def flush() -> int:
    """Verstuur verzamelde fouten (aangeroepen vanuit hub.poll, elke 10 minuten)."""
    if not enabled():
        with _lock:
            _buf.clear()
        return 0
    with _lock:
        items = list(_buf.values())
        _buf.clear()
    if not items:
        return 0
    from . import hub
    try:
        hub.call("POST", "/v1/errors", {"errors": items[:30]}, timeout=15)
        return len(items)
    except hub.HubError as e:
        logging.getLogger("fouten").info("Foutrapporten versturen mislukt: %s", e)
        if e.status == 0:   # offline: bewaren voor de volgende keer
            with _lock:
                for it in items[:MAX_BUF]:
                    _buf.setdefault(hashlib.sha1(repr(it).encode()).hexdigest()[:16], it)
        return 0


def install() -> None:
    logging.getLogger().addHandler(Handler())
