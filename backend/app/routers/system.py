"""Instellingen, systeeminfo, back-up en updates via upload."""
import os
import platform
import secrets
import sqlite3
import tempfile
import time

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from .. import appsettings, mqtt_bridge, notify, updater
from ..auth import Principal, require
from ..config import settings
from ..db import SessionLocal
from ..integrations.printers.manager import manager
from ..version import __version__

router = APIRouter(prefix="/api", tags=["systeem"])
viewer, admin = require("viewer"), require("admin")
STARTED = time.time()

PUBLIC_KEYS = {"currency", "vat_rate", "prices_include_vat", "almost_empty_g", "default_scale", "filament_display"}


@router.get("/settings")
def get_settings(p: Principal = Depends(viewer)):
    s = appsettings.all_settings(mask_secrets=True)
    if not p.can("admin"):
        s = {k: v for k, v in s.items() if k in PUBLIC_KEYS}
    return {"settings": s, "notify_types": appsettings.NOTIFY_TYPES, "mqtt": mqtt_bridge.status()}


@router.put("/settings")
async def put_settings(body: dict, _: Principal = Depends(admin)):
    changed = appsettings.update(body)
    if changed & appsettings.MQTT_KEYS:
        await run_in_threadpool(mqtt_bridge.restart)
    if changed & {"filament_display", "bambu_store_url"} and appsettings.get("filament_display") == "image":
        from .. import stockimages
        stockimages.worker.add_all(force="bambu_store_url" in changed)
    return {"changed": sorted(changed), "settings": appsettings.all_settings(), "mqtt": mqtt_bridge.status()}


@router.get("/system/info")
def info(_: Principal = Depends(viewer)):
    db_size = settings.db_path.stat().st_size if settings.db_path.exists() else 0
    return {"version": __version__, "install_mode": settings.install_mode,
            "updater_enabled": settings.updater_enabled, "python": platform.python_version(),
            "db_size_mb": round(db_size / 1_048_576, 2), "uptime_s": int(time.time() - STARTED),
            "mqtt": mqtt_bridge.status(), "printers_connected": len(manager.adapters),
            "data_dir": str(settings.data_dir)}


@router.get("/system/backup")
def backup(full: bool = False, _: Principal = Depends(admin)):
    if full:   # zip met database én foto's (zelfde formaat als de NAS-back-up)
        from .. import backup as bk
        name, data = bk.make_zip(include_media=True)
        fd, tmp = tempfile.mkstemp(suffix=".zip")
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        return FileResponse(tmp, filename=name, media_type="application/zip", background=BackgroundTask(os.unlink, tmp))
    fd, tmp = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    src = sqlite3.connect(settings.db_path)
    dst = sqlite3.connect(tmp)
    with dst:
        src.backup(dst)
    src.close()
    dst.close()
    name = f"filamentvoorraad-backup-{__version__}-{time.strftime('%Y%m%d-%H%M')}.db"
    return FileResponse(tmp, filename=name, media_type="application/octet-stream",
                        background=BackgroundTask(os.unlink, tmp))


@router.get("/system/update")
def update_status(_: Principal = Depends(admin)):
    return {**updater.read_status(), "updater_enabled": settings.updater_enabled}


@router.post("/system/update")
async def upload_update(file: UploadFile = File(...), force: bool = Form(False), p: Principal = Depends(admin)):
    """Upload filamentvoorraad-x.y.z.tar.gz. Wordt gecontroleerd en daarna door de updater-dienst geïnstalleerd."""
    if not settings.updater_enabled:
        raise HTTPException(400, "Updaten via de app is niet beschikbaar in deze ontwikkelinstallatie.")
    if not (file.filename or "").endswith((".tar.gz", ".tgz")):
        raise HTTPException(400, "Kies het bestand filamentvoorraad-<versie>.tar.gz")
    settings.update_dir.mkdir(parents=True, exist_ok=True)
    if (settings.update_dir / updater.PENDING).exists():
        raise HTTPException(409, "Er staat al een update klaar die nog wordt geïnstalleerd")
    tmp = settings.update_dir / f"upload-{secrets.token_hex(4)}.tar.gz"
    size, limit = 0, settings.max_upload_mb * 1_048_576
    try:
        with open(tmp, "wb") as out:
            while chunk := await file.read(1 << 20):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"Bestand groter dan {settings.max_upload_mb} MB")
                out.write(chunk)
        try:
            manifest = await run_in_threadpool(updater.validate_package, tmp)
        except updater.PackageError as e:
            raise HTTPException(400, str(e))
        cmp = updater.compare(manifest["version"])
        if cmp < 0 and not force:
            raise HTTPException(400, f"Versie {manifest['version']} is ouder dan de huidige {__version__}. "
                                     "Vink 'forceren' aan om toch terug te gaan.")
        if cmp == 0 and not force:
            raise HTTPException(400, f"Versie {__version__} is al geïnstalleerd. Vink 'forceren' aan om opnieuw te installeren.")
        os.replace(tmp, settings.update_dir / updater.PENDING)   # LXC: systemd path unit, container: run.py
        updater.write_status("pending", version=manifest["version"], previous=__version__, by=p.name)
        with SessionLocal() as db:
            notify.send(db, "system", f"Update naar {manifest['version']} gestart",
                        f"Gestart door {p.name}. De app is ongeveer een minuut niet bereikbaar.",
                        data={"version": manifest["version"], "previous": __version__})
        return {"ok": True, "version": manifest["version"], "previous": __version__,
                "changelog": manifest.get("changelog", "")}
    finally:
        if tmp.exists():
            tmp.unlink()


@router.post("/system/restore")
async def upload_restore(file: UploadFile = File(...), p: Principal = Depends(admin)):
    """Back-up terugzetten (.db of back-up-zip). De huidige gegevens worden eerst bewaard; daarna herstart de app."""
    from .. import restore
    name = file.filename or ""
    if not name.lower().endswith((".db", ".zip", ".sqlite")):
        raise HTTPException(400, "Kies een back-up: .db of .zip")
    tmp = settings.data_dir / f"restore-upload-{secrets.token_hex(4)}"
    size, limit = 0, max(settings.max_upload_mb, 500) * 1_048_576
    try:
        with open(tmp, "wb") as out:
            while chunk := await file.read(1 << 20):
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, "Bestand te groot")
                out.write(chunk)
        try:
            counts = await run_in_threadpool(restore.stage, tmp, name)
        except restore.RestoreError as e:
            raise HTTPException(400, str(e))
    finally:
        tmp.unlink(missing_ok=True)
    restore.restart_soon()
    return {"ok": True, **counts, "by": p.name}
