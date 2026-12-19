"""Geplande taken (elke minuut gecontroleerd): back-up, prijscontrole, uitleen-herinneringen, opruimen."""
import asyncio
import logging
import time
from datetime import datetime

from . import appsettings

log = logging.getLogger("taken")
_last: dict[str, str] = {}
_started = time.time()
_last_stats_try = [0.0]
_last_lic_try = [0.0]


def _due_daily(name: str, hhmm: str) -> bool:
    now = datetime.now()
    today = now.strftime("%Y-%m-%d")
    try:
        h, m = (int(x) for x in (hhmm or "03:30").split(":")[:2])
    except ValueError:
        h, m = 3, 30
    state = appsettings.get("jobs_state") or {}
    if (now.hour, now.minute) >= (h, m) and state.get(name) != today and _last.get(name) != today:
        _last[name] = today
        appsettings.update({"jobs_state": {**state, name: today}})
        return True
    return False


def tick() -> None:
    from .db import SessionLocal
    try:
        from . import hub
        if int(time.time()) % 600 < 60:   # elke 10 minuten: antwoorden/nieuwe meldingen ophalen, wachtrij versturen
            hub.poll()
        # elk uur: is de licentie op de centrale server aangepast? (ook als hij verlopen is)
        if time.time() - _last_lic_try[0] > 3600 and time.time() - _started > 60:
            _last_lic_try[0] = time.time()
            hub.refresh_license()
        # één keer per dag anonieme aantallen (eerste keer kort na het opstarten)
        if time.time() - float(hub.state().get("stats_at") or 0) > 86400 and time.time() - _started > 120 \
                and time.time() - _last_stats_try[0] > 3600:
            _last_stats_try[0] = time.time()
            hub.push_stats()
    except Exception:  # noqa: BLE001
        log.exception("Centrale server bijwerken mislukt")
    if int(time.time()) % 300 < 60:   # elke 5 minuten: droogbox-sensoren uit Home Assistant
        try:
            from . import ha_api
            ha_api.poll_dryboxes()
        except Exception:  # noqa: BLE001
            log.exception("Droogbox-sensoren lezen mislukt")
    try:
        from . import license as lic
        lic.online_check()   # doet zelf niets als het minder dan 30 dagen geleden is of geen server is ingesteld
    except Exception:  # noqa: BLE001
        log.exception("Online licentiecontrole mislukt")
    try:
        from .integrations.printers.hub import hub
        hub.tick_all()
    except Exception:  # noqa: BLE001
        log.exception("Urentellers printers bijwerken mislukt")
    if appsettings.get("backup_enabled") and _due_daily("backup", appsettings.get("backup_time")):
        from . import backup
        backup.run("automatisch")
    if datetime.now().day == 1 and appsettings.get("monthly_report") and _due_daily("monthly_report", "09:10"):
        from . import report
        with SessionLocal() as db:
            report.send(db)
    if _due_daily("forecast", "07:20"):
        from . import forecast
        with SessionLocal() as db:
            forecast.auto_order(db)
    if _due_daily("prices", f"{int(appsettings.get('price_check_hour') or 7):02d}:05"):
        from . import shopping
        with SessionLocal() as db:
            r = shopping.check_prices(db)
            log.info("Prijscontrole: %s", r)
    hour = datetime.now().strftime("%Y-%m-%d %H")
    if _last.get("hourly") != hour:
        _last["hourly"] = hour
        from . import audit
        from .routers.crew import remind_loans
        with SessionLocal() as db:
            remind_loans(db)
            audit.purge(db)
            _expire_reservations(db)
            _retry_friend_loans(db)


def _retry_friend_loans(db) -> None:
    """Uitleningen aan vrienden die nog niet bij hen staan opnieuw doorgeven."""
    from sqlalchemy import or_, select

    from . import trade
    from .models import Loan
    for ln in db.scalars(select(Loan).where(or_(Loan.synced.is_(False), Loan.remote_uid.is_(None)), Loan.direction == "out",
                                            Loan.returned_at.is_(None), Loan.friend_id.is_not(None))):
        trade.push_loan(db, ln)


def _expire_reservations(db) -> None:
    from sqlalchemy import select

    from .models import Reservation, utcnow
    from .services import _aware
    for r in db.scalars(select(Reservation).where(Reservation.until.is_not(None))):
        if _aware(r.until) < utcnow():
            db.delete(r)
    db.commit()


async def loop() -> None:
    await asyncio.sleep(20)
    while True:
        try:
            await asyncio.to_thread(tick)
        except Exception:  # noqa: BLE001
            log.exception("Geplande taak mislukt")
        await asyncio.sleep(60)
