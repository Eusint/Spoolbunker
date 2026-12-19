"""Automatische back-up naar een SMB-share (bv. Synology NAS).

Elke back-up is één zip met een consistente kopie van de database (SQLite backup-API), optioneel de
media (productfoto's en artikelfoto's) en een klein info-bestand. Oude back-ups op de share worden
opgeruimd zodat er 'backup_keep' overblijven.
"""
import io
import json
import logging
import sqlite3
import tempfile
import time
import zipfile
from pathlib import Path

from . import appsettings, notify
from .config import settings
from .db import SessionLocal
from .version import __version__

log = logging.getLogger("backup")
PREFIX = "spoolbunker-backup-"
OLD_PREFIXES = ("spoolcrew-backup-",)


def _ours(n: str) -> bool:
    return n.startswith((PREFIX, *OLD_PREFIXES)) and n.endswith(".zip")


def _stamp(n: str) -> str:
    return n.split("-backup-", 1)[-1]


class BackupError(Exception):
    pass


def make_zip(include_media: bool = True) -> tuple[str, bytes]:
    db_path = settings.data_dir / "filament.db"
    name = f"{PREFIX}{time.strftime('%Y%m%d-%H%M%S')}-v{__version__}.zip"
    buf = io.BytesIO()
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "filament.db"
        src, dst = sqlite3.connect(db_path), sqlite3.connect(copy)
        with dst:
            src.backup(dst)
        src.close()
        dst.close()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(copy, "filament.db")
            if include_media:
                media = settings.data_dir / "media"
                for f in media.rglob("*"):
                    if f.is_file():
                        z.write(f, f"media/{f.relative_to(media)}")
            z.writestr("info.json", json.dumps({"app": "spoolbunker", "version": __version__,
                                                "created": time.strftime("%Y-%m-%dT%H:%M:%S")}))
    return name, buf.getvalue()


def _cfg() -> dict:
    c = {k: appsettings.get(f"backup_smb_{k}") for k in ("host", "share", "path", "user", "password")}
    if not c["host"] or not c["share"]:
        raise BackupError("Vul de NAS (host) en de gedeelde map (share) in")
    c["path"] = (c["path"] or "").strip("/\\").replace("/", "\\")
    return c


def _smb():
    try:
        import smbclient  # smbprotocol
        return smbclient
    except ImportError as e:
        raise BackupError("SMB-ondersteuning ontbreekt (pakket smbprotocol). Installeer de update opnieuw.") from e


def _target(c: dict) -> str:
    base = f"\\\\{c['host']}\\{c['share']}"
    return f"{base}\\{c['path']}" if c["path"] else base


def _connect(c: dict):
    smb = _smb()
    try:
        smb.register_session(c["host"], username=c["user"] or None, password=c["password"] or None,
                             connection_timeout=10)
    except Exception as e:  # noqa: BLE001
        raise BackupError(f"Kan niet verbinden met {c['host']}: {e}") from e
    target = _target(c)
    try:
        if c["path"]:
            smb.makedirs(target, exist_ok=True)
    except Exception as e:  # noqa: BLE001
        raise BackupError(f"Map {target} niet bereikbaar of geen schrijfrechten: {e}") from e
    return smb, target


def test_connection() -> dict:
    c = _cfg()
    smb, target = _connect(c)
    probe = f"{target}\\.spoolbunker-test"
    try:
        with smb.open_file(probe, mode="wb") as fh:
            fh.write(b"ok")
        smb.remove(probe)
        existing = [n for n in smb.listdir(target) if _ours(n)]
    except Exception as e:  # noqa: BLE001
        raise BackupError(f"Schrijven in {target} lukt niet: {e}") from e
    return {"ok": True, "target": target, "backups": len(existing)}


def run(reason: str = "automatisch") -> dict:
    started = time.time()
    try:
        c = _cfg()
        name, data = make_zip(bool(appsettings.get("backup_include_media")))
        smb, target = _connect(c)
        with smb.open_file(f"{target}\\{name}", mode="wb") as fh:
            fh.write(data)
        keep = max(1, int(appsettings.get("backup_keep") or 14))
        files = sorted((n for n in smb.listdir(target) if _ours(n)), key=_stamp)
        for old in files[:-keep]:
            try:
                smb.remove(f"{target}\\{old}")
            except Exception:  # noqa: BLE001
                log.warning("Oude back-up %s niet verwijderd", old)
        result = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "ok": True, "file": name, "size": len(data),
                  "target": target, "kept": min(len(files), keep), "reason": reason,
                  "seconds": round(time.time() - started, 1)}
        log.info("Back-up %s naar %s (%d kB)", name, target, len(data) // 1024)
    except BackupError as e:
        result = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "ok": False, "error": str(e), "reason": reason}
    except Exception as e:  # noqa: BLE001
        log.exception("Back-up mislukt")
        result = {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "ok": False, "error": str(e), "reason": reason}
    appsettings.update({"backup_last": result})
    if not result["ok"]:
        with SessionLocal() as db:
            notify.send(db, "backup", "Back-up mislukt", result["error"], level="warn", data=result)
    return result
