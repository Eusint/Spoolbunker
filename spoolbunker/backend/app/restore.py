"""Terugzetten van een back-up (.db of back-up-zip). Wordt bij de volgende start toegepast."""
import os
import shutil
import sqlite3
import tempfile
import threading
import time
import zipfile
from pathlib import Path

from .config import settings

PENDING_DB = "restore-pending.db"
PENDING_MEDIA = "restore-pending-media"


class RestoreError(Exception):
    pass


def _check_db(p: Path) -> dict:
    try:
        con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        try:
            if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RestoreError("De database in de back-up is beschadigd")
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"filaments", "spools"} <= tables:
                raise RestoreError("Dit is geen back-up van SpoolBunker / Filamentvoorraad")
            return {"spools": con.execute("SELECT count(*) FROM spools").fetchone()[0],
                    "filaments": con.execute("SELECT count(*) FROM filaments").fetchone()[0]}
        finally:
            con.close()
    except sqlite3.DatabaseError as e:
        raise RestoreError(f"Geen geldige database: {e}") from e


def stage(upload: Path, filename: str) -> dict:
    """Controleert de upload en zet hem klaar. Geeft aantallen terug ter bevestiging."""
    data = settings.data_dir
    tmp = Path(tempfile.mkdtemp(dir=data))
    try:
        media = None
        if filename.lower().endswith(".zip"):
            try:
                with zipfile.ZipFile(upload) as z:
                    names = z.namelist()
                    if "filament.db" not in names:
                        raise RestoreError("In de zip zit geen filament.db")
                    for n in names:   # geen paden buiten de map
                        if n.startswith("/") or ".." in Path(n).parts:
                            raise RestoreError("Ongeldig bestand in de zip")
                    z.extractall(tmp)
            except zipfile.BadZipFile as e:
                raise RestoreError("Geen geldig zip-bestand") from e
            db = tmp / "filament.db"
            media = tmp / "media" if (tmp / "media").is_dir() else None
        else:
            db = upload
        counts = _check_db(db)
        shutil.copyfile(db, data / PENDING_DB)
        shutil.rmtree(data / PENDING_MEDIA, ignore_errors=True)
        if media:
            shutil.move(str(media), data / PENDING_MEDIA)
        return {**counts, "media": bool(media)}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def apply_pending() -> bool:
    """Bij het opstarten, vóór de database wordt geopend."""
    data = settings.data_dir
    pend = data / PENDING_DB
    if not pend.exists():
        return False
    db = settings.db_path
    stamp = time.strftime("%Y%m%d-%H%M%S")
    if db.exists():
        shutil.copyfile(db, data / f"filament.db.voor-terugzetten-{stamp}")
    for suffix in ("-wal", "-shm"):
        Path(f"{db}{suffix}").unlink(missing_ok=True)
    os.replace(pend, db)
    pm = data / PENDING_MEDIA
    if pm.is_dir():
        media = data / "media"
        if media.exists():
            shutil.move(str(media), data / f"media.voor-terugzetten-{stamp}")
        shutil.move(str(pm), media)
    print(f"Back-up teruggezet ({stamp})", flush=True)
    return True


def restart_soon(delay: float = 1.5) -> None:
    """Proces stoppen; de container (run.py), systemd of Docker start de app opnieuw."""
    def _go():
        time.sleep(delay)
        os._exit(0)
    threading.Thread(target=_go, daemon=True).start()
