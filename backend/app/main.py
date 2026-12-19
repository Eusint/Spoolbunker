import asyncio
import logging
import mimetypes
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select

from . import events, migrations, mqtt_bridge, notify, updater
from .auth import hash_password, Principal, get_principal
from .config import settings
from .db import SessionLocal
from .integrations.printers.manager import manager
from .models import Location, Manufacturer, User
from .routers import (devhub, projects, feedback, licensing, catalog, crew, devices, friends, inventory, monitors, safety, shop, notifications, printers, scale_api, spoolman_compat, spools,
                      system, users)
from .version import __version__

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")
mimetypes.add_type("application/manifest+json", ".webmanifest")
mimetypes.add_type("text/javascript", ".js")

DEFAULT_MANUFACTURERS = {  # naam -> gewicht lege spoel (g), indicatief
    "Bambu Lab": 250, "Prusament": 193, "Polymaker": 140, "eSun": 224, "Elegoo": 165,
    "Sunlu": 145, "Overture": 165, "Geeetech": 180, "Jayo": 130, "Creality": 140,
}
DEFAULT_LOCATIONS = [("Kast", "opslag", 10), ("Droogbox", "droogbox", 20)]


def init_db() -> None:
    migrations.run()
    with SessionLocal() as db:
        if not db.scalar(select(func.count(User.id))):
            pw = settings.admin_password
            generated = False
            if not pw:
                import secrets
                pw, generated = secrets.token_urlsafe(10), True
            db.add(User(username=settings.admin_user, display_name="Beheerder", role="admin",
                        password_hash=hash_password(pw)))
            log.warning("Admin-account '%s' aangemaakt%s", settings.admin_user,
                        f" met wachtwoord: {pw}  (wijzig dit!)" if generated else "")
        if not db.scalar(select(func.count(Manufacturer.id))):
            for name, w in DEFAULT_MANUFACTURERS.items():
                db.add(Manufacturer(name=name, empty_spool_weight=w))
        if not db.scalar(select(func.count(Location.id))):
            for name, kind, sort in DEFAULT_LOCATIONS:
                db.add(Location(name=name, kind=kind, sort=sort))
        db.commit()


def announce_update() -> None:
    st = updater.read_status()
    if st.get("state") in ("done", "failed") and not st.get("announced"):
        with SessionLocal() as db:
            if st["state"] == "done":
                notify.send(db, "system", f"Update naar {__version__} geïnstalleerd",
                            f"Vorige versie: {st.get('previous', '?')}.", data={"version": __version__})
                events.publish_event("update_installed", version=__version__, previous=st.get("previous"))
            else:
                notify.send(db, "system", "Update mislukt",
                            "De vorige versie is teruggezet. Bekijk het logboek bij Instellingen > Systeem.",
                            level="warn", data={"version": st.get("version")})
        updater.write_status(st["state"], **{k: v for k, v in st.items() if k not in ("state", "time", "log", "pending", "current_version")}, announced=True)


async def housekeeping():
    # na een update: de updater schrijft 'done' pas nadat de nieuwe versie al draait
    for _ in range(90):
        await asyncio.sleep(10)
        try:
            announce_update()
        except Exception:
            pass
    while True:
        await asyncio.sleep(6 * 3600)
        try:
            with SessionLocal() as db:
                notify.cleanup(db)
        except Exception:
            log.exception("Opruimen mislukt")


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("SpoolBunker %s start (%s)", __version__, settings.install_mode)
    init_db()
    from . import categories
    with SessionLocal() as db:
        categories.ensure_defaults(db)
        categories.assign_filaments(db)
    from . import scalelink
    scalelink.hub.attach(asyncio.get_running_loop())
    mqtt_bridge.start()
    manager.start_all()
    from . import stockimages
    stockimages.worker.add_all()   # alleen als Weergave = productafbeelding; ontbrekende foto's
    try:
        announce_update()
    except Exception:
        log.exception("Update-status lezen mislukt")
    task = asyncio.create_task(housekeeping())
    from . import jobs
    jobs_task = asyncio.create_task(jobs.loop())
    yield
    task.cancel()
    jobs_task.cancel()
    manager.stop_all()
    mqtt_bridge.stop()


app = FastAPI(title="SpoolBunker", version=__version__, lifespan=lifespan,
              docs_url="/api/docs", openapi_url="/api/openapi.json")

for r in (devhub.router, projects.router, feedback.router, licensing.router, users.router, catalog.router, spools.router, devices.router, printers.router,
          notifications.router, system.router, scale_api.router, spoolman_compat.router, inventory.router,
          friends.router, monitors.router, safety.router, shop.router, crew.router):
    app.include_router(r)


from . import errors as _errors  # noqa: E402
_errors.install()


@app.exception_handler(Exception)
async def _unhandled(request, exc):
    """Onverwachte fout: netjes antwoorden en (anoniem) melden aan de ontwikkelaars."""
    route = request.scope.get("route")
    _errors.report_exception(exc, f"{request.method} {getattr(route, 'path', '') or '?'}", route=True)
    log.error("Onverwachte fout bij %s %s: %s", request.method, getattr(route, "path", ""), exc)
    return JSONResponse({"detail": "Er ging iets mis. De ontwikkelaars zijn (anoniem) op de hoogte gebracht."}, status_code=500)


@app.post("/api/errors/client")
async def client_error(request: Request, _p: Principal = Depends(get_principal)):
    """Fout in de browser (JavaScript). Alleen voor ingelogde gebruikers; anoniem doorgestuurd."""
    try:
        d = await request.json()
    except ValueError:
        return {"ok": False}
    _errors.report_client(d if isinstance(d, dict) else {})
    return {"ok": True}


@app.post("/api/usage")
async def usage(request: Request, _p: Principal = Depends(get_principal)):
    """Schermweergaven uit de browser optellen (alleen aantallen per scherm)."""
    try:
        d = await request.json()
    except ValueError:
        return {"ok": False}
    from . import hub
    hub.add_views((d or {}).get("views") or {})
    return {"ok": True}


@app.get("/api/whatsnew")
def whatsnew(since: str = "", _p: Principal = Depends(get_principal)):
    """'Wat is er nieuw' na een update: releasenotities van de centrale server, anders het meegeleverde CHANGELOG."""
    import re
    from pathlib import Path
    from . import hub

    def vt(v: str):
        return tuple(int(x) if x.isdigit() else 0 for x in re.split(r"[.\-]", v or "0"))
    out, src = [], "changelog"
    try:
        rel = hub.call("GET", f"/v1/releases?since={since}&to={__version__}", timeout=6)
        if isinstance(rel, list) and rel:
            out, src = rel, "hub"
    except Exception:  # noqa: BLE001 - offline of geen licentie: val terug op het CHANGELOG
        pass
    if not out:
        for f in (Path(__file__).parent / "data" / "CHANGELOG.md", Path(__file__).resolve().parents[2] / "CHANGELOG.md"):
            if f.exists():
                parts = re.split(r"^## +(\S+)\s*$", f.read_text(encoding="utf-8"), flags=re.M)
                for i in range(1, len(parts) - 1, 2):
                    v = parts[i]
                    if (not since or vt(v) > vt(since)) and vt(v) <= vt(__version__):
                        out.append({"version": v, "title": "", "notes": parts[i + 1].strip(), "released_at": None})
                break
    out.sort(key=lambda r: vt(r["version"]), reverse=True)
    return {"version": __version__, "source": src, "releases": out[:5]}


@app.get("/api/announcements")
def announcements(_p: Principal = Depends(get_principal)):
    """Actieve aankondigingen van de ontwikkelaars (opgehaald via de centrale server)."""
    from datetime import datetime, timezone
    from . import hub
    now = datetime.now(timezone.utc).isoformat()
    return [a for a in (hub.state().get("announcements") or []) if not a.get("ends_at") or a["ends_at"] > now]


@app.get("/api/health")
def health():
    return {"ok": True, "version": __version__, "mqtt": mqtt_bridge.status()["connected"]}


@app.exception_handler(404)
async def not_found(request, exc):
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": getattr(exc, "detail", "Niet gevonden")}, status_code=404)
    return FileResponse(settings.frontend_dir / "index.html")


LICENSE_FREE = ("/api/health", "/api/meta", "/api/auth/", "/api/license", "/api/version")


@app.middleware("http")
async def license_gate(request, call_next):
    """Zonder geldige licentie werkt alleen inloggen en de licentie invoeren."""
    path = request.url.path
    if path.startswith("/api/") and not path.startswith(LICENSE_FREE) and request.method != "OPTIONS":
        from . import license as lic
        st = await asyncio.to_thread(lic.status)
        if not st["valid"]:
            return JSONResponse({"detail": st["message"] or "Licentie vereist", "license_required": True,
                                 "reason": st["reason"]}, status_code=402)
    return await call_next(request)


@app.middleware("http")
async def no_cache_shell(request, call_next):
    resp = await call_next(request)
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and request.url.path.startswith("/api/") \
            and not request.url.path.startswith(("/api/scale/", "/api/monitor/", "/api/federation/", "/api/v1/", "/api/auth/")):
        p = getattr(request.state, "principal", None)
        if p is not None and resp.status_code < 400:
            from . import audit
            try:
                await asyncio.to_thread(audit.from_request, request.method, request.url.path, p, resp.status_code)
            except Exception:  # noqa: BLE001
                pass
    p = request.url.path
    if p in ("/", "/index.html", "/sw.js", "/app.js", "/styles.css") or p.endswith(".webmanifest"):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


(settings.data_dir / "media" / "filaments").mkdir(parents=True, exist_ok=True)
(settings.data_dir / "media" / "items").mkdir(parents=True, exist_ok=True)
app.mount("/media", StaticFiles(directory=settings.data_dir / "media"), name="media")
app.mount("/", StaticFiles(directory=settings.frontend_dir, html=True), name="frontend")
