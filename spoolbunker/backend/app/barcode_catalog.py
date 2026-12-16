"""Een onbekende barcode toch herkennen: ingebouwde lijst en geleerde barcodes van vrienden."""
import json
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import quote

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import federation as fed
from . import services
from .models import Barcode, Filament, Friend, Manufacturer, Spool

log = logging.getLogger("barcodes")
_BUILTIN: dict | None = None


def builtin() -> dict:
    global _BUILTIN
    if _BUILTIN is None:
        try:
            _BUILTIN = {k: v for k, v in json.loads((Path(__file__).parent / "data" / "barcodes.json").read_text()).items()
                        if not k.startswith("_")}
        except (OSError, ValueError):
            _BUILTIN = {}
    return _BUILTIN


def product_of(f: Filament, spool_kind: str | None = None) -> dict:
    return {"manufacturer": f.manufacturer.name if f.manufacturer else "", "material": f.material, "color_name": f.name,
            "color_hex": f.color_hex, "color_hexes": services.colors_of(f), "color_mode": f.color_mode,
            "article_number": f.article_number, "net_weight": f.net_weight, "spool_kind": spool_kind,
            "nozzle_temp": f.nozzle_temp, "bed_temp": f.bed_temp}


def local_product(db: Session, code: str) -> dict | None:
    """Voor vrienden: wat weten wij over deze barcode (alleen het product, geen voorraad)."""
    b = db.scalar(select(Barcode).where(Barcode.code == code, Barcode.filament_id.is_not(None)))
    if b:
        f = db.get(Filament, b.filament_id)
        if f:
            return product_of(f, b.spool_kind)
    p = builtin().get(code)
    return dict(p) if p else None


def from_friends(db: Session, code: str, timeout: float = 5) -> tuple[dict, str] | None:
    friends = [f for f in db.scalars(select(Friend).where(Friend.enabled.is_(True))) if f.url]
    if not friends:
        return None

    def ask(fr: Friend):
        from .db import SessionLocal
        with SessionLocal() as s2:
            f2 = s2.get(Friend, fr.id)
            r = fed.call(s2, f2, "GET", f"/barcode/{quote(code, safe='')}", timeout=timeout)
            return (r.get("product"), fr.name) if r.get("found") else None

    with ThreadPoolExecutor(max_workers=min(6, len(friends))) as ex:
        futs = [ex.submit(ask, fr) for fr in friends]
        for fu in as_completed(futs, timeout=timeout + 2):
            try:
                res = fu.result()
            except Exception as e:  # noqa: BLE001 - vriend offline of oude versie
                log.debug("Barcode bij vriend opvragen mislukt: %s", e)
                continue
            if res and res[0]:
                return res
    return None


def match_local(db: Session, p: dict) -> Filament | None:
    """Hebben we dit filament zelf al (op kleurcode, of merk + materiaal + kleur)?"""
    if p.get("article_number"):
        f = db.scalar(select(Filament).where(Filament.article_number == p["article_number"], Filament.archived.is_(False)))
        if f:
            return f
    return db.scalar(select(Filament).join(Manufacturer, Manufacturer.id == Filament.manufacturer_id).where(
        func.lower(Manufacturer.name) == (p.get("manufacturer") or "").lower(),
        func.lower(Filament.material) == (p.get("material") or "").lower(),
        func.lower(Filament.name) == (p.get("color_name") or "").lower(),
        Filament.archived.is_(False)))


def last_spool_info(db: Session, filament_id: int) -> dict | None:
    s = db.scalar(select(Spool).where(Spool.filament_id == filament_id).order_by(Spool.id.desc()))
    if not s:
        return None
    return {"supplier": s.supplier, "location_id": s.location_id, "price_excl": s.price_excl, "vat_rate": s.vat_rate,
            "spool_kind": s.spool_kind}


def suggest(db: Session, code: str) -> dict:
    """Onbekende barcode: ingebouwde lijst, dan vrienden. Bestaat het filament al, dan meteen koppelen."""
    src, p = None, builtin().get(code)
    if p:
        src, p = "ingebouwde lijst", dict(p)
    else:
        res = from_friends(db, code)
        if res:
            p, src = res
        else:
            from . import hub
            hp = hub.barcode_lookup(code)
            if hp:
                p, src = hp, "SpoolBunker-database"
    if not p:
        return {"type": "unknown", "code": code}
    f = match_local(db, p)
    if f:
        from .orders import learn
        learn(db, code, f.id, None, p.get("spool_kind"))
        return {"type": "filament", "filament_id": f.id, "spool_kind": p.get("spool_kind"), "learned": True,
                "source": src, "last": last_spool_info(db, f.id)}
    return {"type": "suggestion", "code": code, "product": p, "source": src}
