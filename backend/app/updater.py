"""Controle van een geüpload installatie/upgrade-pakket (filamentvoorraad-x.y.z.tar.gz).

Het pakket wordt hier alleen gecontroleerd en klaargezet. De daadwerkelijke installatie doet
de systemd-dienst 'filamentvoorraad-updater' (als root) met het install.sh uit het pakket.
"""
import hashlib
import json
import tarfile
from datetime import datetime, timezone
from pathlib import PurePosixPath

from .config import settings
from .version import __version__, parse

PENDING = "pending.tar.gz"
STATUS = "status.json"
LOG = "update.log"


class PackageError(ValueError):
    pass


def validate_package(path) -> dict:
    try:
        tf = tarfile.open(path, "r:gz")
    except (tarfile.TarError, OSError) as e:
        raise PackageError(f"Geen geldig .tar.gz-bestand: {e}")
    with tf:
        members = tf.getmembers()
        if not members:
            raise PackageError("Pakket is leeg")
        tops = {PurePosixPath(m.name).parts[0] for m in members}
        if len(tops) != 1:
            raise PackageError("Pakket moet precies één hoofdmap bevatten")
        top = tops.pop()
        for m in members:
            parts = PurePosixPath(m.name).parts
            if m.name.startswith("/") or ".." in parts:
                raise PackageError(f"Onveilig pad in pakket: {m.name}")
            if not (m.isfile() or m.isdir()):
                raise PackageError(f"Niet toegestaan bestandstype in pakket: {m.name}")
        try:
            manifest = json.load(tf.extractfile(f"{top}/manifest.json"))
        except (KeyError, ValueError, TypeError):
            raise PackageError("manifest.json ontbreekt of is ongeldig")
        if manifest.get("name") != "filamentvoorraad" or not manifest.get("version"):
            raise PackageError("Dit is geen Filamentvoorraad-pakket")
        files: dict = manifest.get("files") or {}
        if "install.sh" not in files:
            raise PackageError("install.sh ontbreekt in het pakket")
        seen = set()
        for m in members:
            if not m.isfile():
                continue
            rel = m.name[len(top) + 1:]
            if rel == "manifest.json":
                continue
            digest = hashlib.sha256(tf.extractfile(m).read()).hexdigest()
            if files.get(rel) != digest:
                raise PackageError(f"Controlesom klopt niet voor {rel} (pakket beschadigd of aangepast)")
            seen.add(rel)
        missing = set(files) - seen
        if missing:
            raise PackageError(f"Bestanden ontbreken: {', '.join(sorted(missing)[:5])}")
        manifest["top"] = top
        return manifest


def compare(new_version: str) -> int:
    a, b = parse(new_version), parse(__version__)
    return (a > b) - (a < b)


def write_status(state: str, **extra) -> None:
    settings.update_dir.mkdir(parents=True, exist_ok=True)
    data = {"state": state, "time": datetime.now(timezone.utc).isoformat(), **extra}
    (settings.update_dir / STATUS).write_text(json.dumps(data))


def read_status() -> dict:
    f = settings.update_dir / STATUS
    try:
        data = json.loads(f.read_text())
    except (OSError, ValueError):
        data = {"state": "idle"}
    log = settings.update_dir / LOG
    try:
        lines = log.read_text(errors="replace").splitlines()[-120:]
    except OSError:
        lines = []
    data["log"] = lines
    data["pending"] = (settings.update_dir / PENDING).exists()
    data["current_version"] = __version__
    return data
