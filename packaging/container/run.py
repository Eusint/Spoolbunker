#!/usr/bin/env python3
"""Opstartprogramma voor Filamentvoorraad in een container (Docker of Home Assistant-app).

Doet in een container wat systemd + install.sh in de LXC-installatie doen:

* start de app (uvicorn) en herstart hem als hij stopt;
* installeert een update die via de app is geüpload (zelfde filamentvoorraad-x.y.z.tar.gz als
  voor LXC): controlesommen, uitpakken naar /data/app/releases/<versie>, database-back-up,
  starten, gezondheidscontrole en bij een fout automatisch terug naar de vorige versie;
* kiest bij het starten de nieuwste versie: de versie in het image (na docker pull / app-update
  in Home Assistant) of de via de app geüploade versie;
* in Home Assistant: leest de app-opties en haalt de MQTT-gegevens van de Mosquitto-app op.

Alleen standaardbibliotheek, zodat dit ook werkt als een update andere pakketten nodig heeft.
"""
import hashlib
import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

BASE = Path(os.getenv("FV_BASE", "/opt/fv/base"))
DATA = Path(os.getenv("DATA_DIR", "/data"))
PORT = int(os.getenv("PORT", "8000"))
HA = os.getenv("FV_HA", "") == "1" or bool(os.getenv("SUPERVISOR_TOKEN"))
MODE = "homeassistant" if HA else "docker"

APP = DATA / "app"
RELEASES = APP / "releases"
DEPS = APP / "deps"
CURRENT = APP / "current.json"
UPD = DATA / "updates"
PENDING = UPD / "pending.tar.gz"
STATUS = UPD / "status.json"
LOG = UPD / "update.log"
BACKUPS = DATA / "backups"
KEEP_RELEASES = 3

child: subprocess.Popen | None = None
stopping = False


# ---------------------------------------------------------------- hulpjes
def say(msg: str) -> None:
    print(f"[fv-run] {msg}", flush=True)


def ulog(msg: str) -> None:
    say(msg)
    UPD.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as fh:
        fh.write(msg + "\n")


def parse(v: str) -> tuple:
    out = []
    for part in (v or "0").strip().split("."):
        num = "".join(ch for ch in part if ch.isdigit())
        out.append(int(num or 0))
    return tuple(out + [0] * (3 - len(out)))


def version_of(root: Path) -> str:
    try:
        return (root / "VERSION").read_text().strip()
    except OSError:
        return "0.0.0"


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def set_status(state: str, **extra) -> None:
    UPD.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(STATUS.read_text())
    except (OSError, ValueError):
        data = {}
    data.update(extra, state=state, time=datetime.now(timezone.utc).isoformat())
    data.pop("announced", None)
    STATUS.write_text(json.dumps(data))


def read_current() -> dict:
    try:
        return json.loads(CURRENT.read_text())
    except (OSError, ValueError):
        return {}


def write_current(version: str | None) -> None:
    APP.mkdir(parents=True, exist_ok=True)
    if version is None:
        CURRENT.unlink(missing_ok=True)
    else:
        CURRENT.write_text(json.dumps({"version": version, "base": version_of(BASE)}))


def active_root() -> Path:
    """Geüploade versie gebruiken als die nieuwer is dan het image, of bewust (geforceerd) gekozen
    is terwijl het image sindsdien niet veranderd is. Anders het image zelf."""
    cur = read_current()
    v = cur.get("version")
    root = RELEASES / str(v) if v else None
    base_v = version_of(BASE)
    if root and (root / "backend" / "app" / "main.py").exists():
        if parse(v) > parse(base_v) or cur.get("base") == base_v:
            return root
    if v:
        say(f"Image-versie {base_v} wordt gebruikt (geüploade versie {v} is niet nieuwer)")
        write_current(None)
    return BASE


def deps_path(root: Path) -> Path | None:
    """Extra Python-pakketten als requirements.txt van de release afwijkt van het image."""
    req = root / "backend" / "requirements.txt"
    base_req = BASE / "backend" / "requirements.txt"
    if not req.exists() or (base_req.exists() and sha(req) == sha(base_req)):
        return None
    return DEPS / sha(req)[:16]


def ensure_deps(root: Path) -> Path | None:
    target = deps_path(root)
    if target is None or (target / ".ok").exists():
        return target
    ulog("Andere Python-pakketten nodig, installeren ...")
    tmp = Path(tempfile.mkdtemp(dir=APP))
    r = subprocess.run([sys.executable, "-m", "pip", "install", "--no-cache-dir", "--disable-pip-version-check",
                        "--target", str(tmp), "-r", str(root / "backend" / "requirements.txt")],
                       capture_output=True, text=True)
    ulog(r.stdout[-3000:] + r.stderr[-3000:])
    if r.returncode != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        raise RuntimeError("pakketten installeren mislukt (geen internet?)")
    shutil.rmtree(target, ignore_errors=True)
    tmp.rename(target)
    (target / ".ok").write_text("ok")
    return target


# ---------------------------------------------------------------- Home Assistant
def ha_env() -> dict:
    env: dict = {}
    try:
        opts = json.loads((DATA / "options.json").read_text())
    except (OSError, ValueError):
        opts = {}
    env["FV_HA_DEFAULT_ROLE"] = str(opts.get("default_role", "editor"))
    env["FV_HA_ADMINS"] = ",".join(str(x) for x in (opts.get("admin_users") or []))
    if opts.get("log_level"):
        env["LOG_LEVEL"] = str(opts["log_level"])
    token = os.getenv("SUPERVISOR_TOKEN")
    if token:
        try:
            req = urllib.request.Request("http://supervisor/services/mqtt",
                                         headers={"Authorization": f"Bearer {token}"})
            with urllib.request.urlopen(req, timeout=5) as res:
                m = json.load(res).get("data") or {}
            if m.get("host"):
                env.update(MQTT_ENABLED="1", MQTT_HOST=str(m["host"]), MQTT_PORT=str(m.get("port", 1883)),
                           MQTT_USER=str(m.get("username", "")), MQTT_PASSWORD=str(m.get("password", "")),
                           FV_MQTT_FROM_HA="1")
                say(f"MQTT van Home Assistant: {m['host']}:{m.get('port', 1883)}")
        except Exception as e:  # noqa: BLE001 - Mosquitto-app niet aanwezig is geen fout
            say(f"Geen MQTT-dienst van Home Assistant gevonden ({e})")
    return env


# ---------------------------------------------------------------- app starten / stoppen
def start(root: Path) -> subprocess.Popen:
    env = dict(os.environ)
    paths = [str(root / "backend")]
    extra = deps_path(root)
    if extra and (extra / ".ok").exists():
        paths.insert(0, str(extra))
    if os.getenv("PYTHONPATH"):
        paths.append(os.environ["PYTHONPATH"])
    env.update(PYTHONPATH=os.pathsep.join(paths), FRONTEND_DIR=str(root / "frontend"), DATA_DIR=str(DATA),
               INSTALL_MODE=MODE, UPDATER_ENABLED="1", UPDATE_DIR=str(UPD), BACKUP_DIR=str(BACKUPS))
    if HA:
        env.update(ha_env())
    cmd = [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", str(PORT)]
    if HA:
        cmd.append("--no-proxy-headers")   # client-IP is altijd de echte afzender (ingress-controle)
    else:
        cmd += ["--proxy-headers", "--forwarded-allow-ips", os.getenv("FORWARDED_ALLOW_IPS", "*")]
    say(f"Start Filamentvoorraad {version_of(root)} ({MODE}) vanuit {root}")
    return subprocess.Popen(cmd, cwd=str(root / "backend"), env=env)


def stop(p: subprocess.Popen | None, timeout: float = 25) -> None:
    if not p or p.poll() is not None:
        return
    p.send_signal(signal.SIGTERM)
    try:
        p.wait(timeout)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()


def healthy(expect: str, timeout: float = 90) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if child and child.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/api/health", timeout=3) as res:
                if json.load(res).get("version") == expect:
                    return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(2)
    return False


# ---------------------------------------------------------------- update
def unpack(pkg: Path, work: Path) -> Path:
    with tarfile.open(pkg, "r:gz") as tf:
        members = tf.getmembers()
        for m in members:
            parts = PurePosixPath(m.name).parts
            if m.name.startswith("/") or ".." in parts or not (m.isfile() or m.isdir()):
                raise RuntimeError(f"onveilig bestand in pakket: {m.name}")
        tops = {PurePosixPath(m.name).parts[0] for m in members}
        if len(tops) != 1:
            raise RuntimeError("pakket moet één hoofdmap hebben")
        tf.extractall(work)
    top = work / tops.pop()
    manifest = json.loads((top / "manifest.json").read_text())
    if manifest.get("name") != "filamentvoorraad":
        raise RuntimeError("geen Filamentvoorraad-pakket")
    for rel, digest in manifest["files"].items():
        if sha(top / rel) != digest:
            raise RuntimeError(f"controlesom klopt niet: {rel}")
    if not (top / "backend" / "app" / "main.py").exists():
        raise RuntimeError("backend ontbreekt in pakket")
    ulog(f"Pakket {manifest['version']} gecontroleerd ({len(manifest['files'])} bestanden)")
    return top


def db_backup(tag: str) -> Path | None:
    db = DATA / "filament.db"
    if not db.exists():
        return None
    BACKUPS.mkdir(parents=True, exist_ok=True)
    dest = BACKUPS / f"voor-update-{tag}-{datetime.now():%Y%m%d-%H%M%S}.db"
    src = sqlite3.connect(db)
    out = sqlite3.connect(dest)
    with out:
        src.backup(out)
    src.close()
    out.close()
    ulog(f"Database-back-up: {dest.name}")
    return dest


def db_restore(backup: Path | None) -> None:
    if not backup:
        return
    db = DATA / "filament.db"
    for suffix in ("-wal", "-shm"):
        Path(str(db) + suffix).unlink(missing_ok=True)
    shutil.copy2(backup, db)
    ulog("Database teruggezet van vóór de update")


def prune() -> None:
    if not RELEASES.exists():
        return
    keep = read_current().get("version")
    rel = sorted((d for d in RELEASES.iterdir() if d.is_dir()), key=lambda d: parse(d.name), reverse=True)
    for d in rel[KEEP_RELEASES:]:
        if d.name != keep:
            shutil.rmtree(d, ignore_errors=True)


def install_pending() -> None:
    global child
    UPD.mkdir(parents=True, exist_ok=True)
    LOG.write_text(f"=== Update gestart {datetime.now():%Y-%m-%d %H:%M:%S} ({MODE}) ===\n")
    set_status("running")
    old_cur = read_current().get("version")
    old_root = active_root()
    old_v = version_of(old_root)
    work = Path(tempfile.mkdtemp(dir=UPD))
    backup = None
    started_new = False
    try:
        pkg = work / "pkg.tar.gz"
        shutil.move(str(PENDING), pkg)
        top = unpack(pkg, work / "x")
        new_v = version_of(top)
        dest = RELEASES / new_v
        RELEASES.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            shutil.rmtree(dest)
        shutil.copytree(top, dest)
        ensure_deps(dest)
        stop(child)
        child = None
        backup = db_backup(old_v)
        write_current(new_v)
        started_new = True
        child = start(dest)
        if not healthy(new_v):
            raise RuntimeError(f"versie {new_v} start niet goed (gezondheidscontrole mislukt)")
        ulog(f"=== Update naar {new_v} voltooid {datetime.now():%Y-%m-%d %H:%M:%S} ===")
        set_status("done", version=new_v, previous=old_v)
        prune()
    except Exception as e:  # noqa: BLE001
        ulog(f"FOUT: {e}")
        if started_new:
            stop(child)
            child = None
            db_restore(backup)
        if old_cur:
            write_current(old_cur)
        else:
            write_current(None)
        if child is None or child.poll() is not None:
            ulog(f"Terug naar versie {old_v}")
            child = start(active_root())
        ulog(f"=== Update mislukt {datetime.now():%Y-%m-%d %H:%M:%S} ===")
        set_status("failed", previous=old_v)
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------- hoofdlus
def on_signal(signum, _frame) -> None:
    global stopping
    stopping = True
    stop(child)
    sys.exit(0)


def main() -> None:
    global child
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    DATA.mkdir(parents=True, exist_ok=True)
    for d in (APP, RELEASES, UPD, BACKUPS):
        d.mkdir(parents=True, exist_ok=True)
    try:   # was een update bezig toen de container stopte?
        if json.loads(STATUS.read_text()).get("state") == "running" and not PENDING.exists():
            set_status("failed")
    except (OSError, ValueError):
        pass
    if PENDING.exists():
        install_pending()
    if child is None:
        child = start(active_root())
    crashes: list[float] = []
    while not stopping:
        time.sleep(2)
        if PENDING.exists():
            # even wachten zodat de app zijn antwoord en melding kan versturen
            time.sleep(2)
            install_pending()
            continue
        if child.poll() is not None:
            now = time.time()
            crashes = [t for t in crashes if now - t < 300] + [now]
            if len(crashes) >= 4 and read_current().get("version"):
                say("Geüploade versie blijft vastlopen, terug naar de versie uit het image")
                write_current(None)
                crashes = []
            say(f"App gestopt (code {child.returncode}), herstart over 3 s")
            time.sleep(3)
            child = start(active_root())


if __name__ == "__main__":
    main()
