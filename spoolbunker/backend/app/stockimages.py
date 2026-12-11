"""Automatische productfoto's uit de Bambu Lab-webshop.

De webshop draait op Shopify. Per product levert Shopify gestructureerde gegevens:
  {store}/search/suggest.json?q=PLA%20Basic&resources[type]=product   -> producten zoeken
  {store}/products/<handle>.js                                          -> varianten + foto per variant
Per filament: product zoeken op materiaal, dan de kleurvariant kiezen:
  1. op naam (Nederlandse kleurnamen worden vertaald: Zwart -> Black, Wit -> White ...)
  2. lukt dat niet: op de kleur in de productfoto (vergeleken met de kleur van het filament)
Handmatig ingestelde foto's (upload/link) worden nooit overschreven.
"""
import io
import json
import logging
import queue
import re
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import timedelta

from sqlalchemy import select

from . import appsettings, colors, events
from .config import settings
from .db import SessionLocal
from .models import Filament, utcnow

log = logging.getLogger("stockimages")

CACHE_DIR = settings.data_dir / "cache" / "store"
MEDIA_DIR = settings.data_dir / "media" / "filaments"
UA = "Mozilla/5.0 (Filamentvoorraad; +self-hosted)"
CACHE_TTL = 24 * 3600

NL_EN = {
    "zwart": "black", "wit": "white", "grijs": "gray", "lichtgrijs": "light gray", "donkergrijs": "dark gray",
    "rood": "red", "donkerrood": "dark red", "oranje": "orange", "geel": "yellow", "groen": "green",
    "lichtgroen": "light green", "donkergroen": "dark green", "blauw": "blue", "lichtblauw": "light blue",
    "donkerblauw": "dark blue", "paars": "purple", "lila": "lilac", "roze": "pink", "bruin": "brown",
    "transparant": "clear", "doorzichtig": "clear", "zilver": "silver", "goud": "gold", "beige": "beige",
    "turquoise": "turquoise", "magenta": "magenta", "naturel": "natural", "ivoor": "ivory", "brons": "bronze",
    "koper": "copper", "mint": "mint", "olijf": "olive", "marine": "navy",
}
SYNONYMS = {"grey": "gray", "transparent": "clear", "translucent": "clear"}
SKIP_PRODUCT = re.compile(r"refill pack|bundle|bulk|sample|\b\d+\s*rolls?\b|kit|dryer|spool holder|ams", re.I)


# ====================================================================== HTTP + cache
def _get(url: str, timeout: float = 15, binary: bool = False):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read(10 * 1024 * 1024)
    return data if binary else json.loads(data.decode("utf-8", "replace"))


def _cached_json(key: str, url: str):
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    f = CACHE_DIR / (re.sub(r"[^a-z0-9]+", "_", key.lower())[:80] + ".json")
    if f.exists() and time.time() - f.stat().st_mtime < CACHE_TTL:
        try:
            return json.loads(f.read_text())
        except ValueError:
            pass
    data = _get(url)
    f.write_text(json.dumps(data))
    time.sleep(0.4)   # netjes blijven tegen de webshop
    return data


def store_url() -> str:
    return (appsettings.get("bambu_store_url") or "https://eu.store.bambulab.com").rstrip("/")


# ====================================================================== tekst vergelijken
def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\([^)]*\)", " ", s)          # kleurcodes zoals (10100) weg
    s = re.sub(r"[^a-z0-9+ ]+", " ", s)
    return " ".join(SYNONYMS.get(w, w) for w in s.split())


def _tokens(s: str) -> set:
    return set(_norm(s).split())


def translate_color(name: str) -> str:
    n = _norm(name)
    return " ".join(NL_EN.get(w, w) for w in n.split()) if n else n


def name_score(wanted: str, label: str) -> float:
    a, b = _tokens(translate_color(wanted)), _tokens(CODE_RE.sub("", label))
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    inter = len(a & b)
    if inter == len(a):            # alle gezochte woorden komen voor ("white" in "Jade White")
        return 0.85 - 0.05 * (len(b) - len(a))
    return inter / len(a | b)


# ====================================================================== webshop
def find_product(material: str) -> dict | None:
    """Beste product bij een materiaal (bv. 'PLA Basic', 'PETG HF', 'PLA Silk+')."""
    q = urllib.parse.quote(material)
    url = f"{store_url()}/search/suggest.json?q={q}&resources[type]=product&resources[limit]=10"
    try:
        data = _cached_json(f"search_{material}", url)
    except Exception as e:
        log.warning("Zoeken in webshop mislukt (%s): %s", material, e)
        return None
    products = (((data or {}).get("resources") or {}).get("results") or {}).get("products") or []
    want = _tokens(material)
    best, best_score = None, 0.0
    for p in products:
        title = p.get("title") or ""
        if SKIP_PRODUCT.search(title):
            continue
        t = _tokens(title) - {"filament", "bambu", "lab"}
        if not t:
            continue
        score = len(want & t) / len(want | t)
        if want <= t:
            score += 0.3
        if score > best_score:
            best, best_score = p, score
    return best if best_score >= 0.5 else None


CODE_RE = re.compile(r"\((\d{4,6})\)")   # Bambu kleurcode, bv. "Lemon Yellow (11400)"


def product_variants(handle: str) -> list[dict]:
    """[{'label': 'Jade White', 'image': 'https://...'}] per kleur."""
    data = _cached_json(f"product_{handle}", f"{store_url()}/products/{handle}.js")
    opts = data.get("options") or []
    names = [(o.get("name") if isinstance(o, dict) else str(o)) or "" for o in opts]
    idx = next((i for i, n in enumerate(names) if re.search(r"colou?r|farbe|kleur|couleur|color", n, re.I)), None)
    if idx is None:   # optie met de meeste waarden is vrijwel altijd de kleur
        counts = [len(o.get("values") or []) if isinstance(o, dict) else 0 for o in opts]
        idx = counts.index(max(counts)) if counts else 0
    out, seen = [], set()
    for v in data.get("variants") or []:
        vopts = v.get("options") or [v.get("option1"), v.get("option2"), v.get("option3")]
        label = (vopts[idx] if idx < len(vopts) else None) or v.get("title") or ""
        img = (v.get("featured_image") or {}).get("src") if isinstance(v.get("featured_image"), dict) else None
        if not img or label in seen:
            continue
        seen.add(label)
        m = CODE_RE.search(label) or CODE_RE.search(v.get("title") or "")
        sku = str(v.get("sku") or "")
        code = m.group(1) if m else (sku if re.fullmatch(r"\d{5}", sku) else None)
        price = v.get("price")
        cmp = v.get("compare_at_price")
        out.append({"label": label, "image": ("https:" + img) if img.startswith("//") else img, "code": code,
                    "id": v.get("id"), "handle": handle,
                    "price": round(price / 100, 2) if isinstance(price, (int, float)) else None,
                    "compare": round(cmp / 100, 2) if isinstance(cmp, (int, float)) and cmp else None})
    return out


def image_color(url: str) -> str | None:
    """Overheersende filamentkleur in een productfoto (achtergrond en spoel genegeerd)."""
    try:
        from PIL import Image
    except ImportError:
        return None
    key = "imgcolor_" + re.sub(r"[^a-z0-9]+", "_", url.lower())[-70:]
    f = CACHE_DIR / (key + ".txt")
    if f.exists():
        return f.read_text().strip() or None
    try:
        im = Image.open(io.BytesIO(_get(url, binary=True))).convert("RGB")
        im.thumbnail((80, 80))
        w, h = im.size
        buckets: dict = {}
        for y in range(h):
            for x in range(w):
                r, g, b = im.getpixel((x, y))
                if min(r, g, b) > 225:          # witte/lichte achtergrond
                    continue
                key2 = (r // 24, g // 24, b // 24)
                buckets.setdefault(key2, []).append((r, g, b))
        if not buckets:
            res = "#f5f5f5"
        else:
            px = max(buckets.values(), key=len)
            res = "#%02x%02x%02x" % tuple(sum(c[i] for c in px) // len(px) for i in range(3))
    except Exception as e:
        log.debug("Kleur van foto bepalen mislukt: %s", e)
        res = ""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    f.write_text(res)
    return res or None


def choose_variant(f: Filament, variants: list[dict]) -> tuple[dict | None, str]:
    if not variants:
        return None, "geen kleurvarianten"
    code = (f.article_number or "").strip()
    if code:
        hit = next((v for v in variants if v.get("code") == code), None)
        if hit:
            return hit, "kleurcode"
    scored = sorted(((name_score(f.name, v["label"]), v) for v in variants), key=lambda x: -x[0])
    if scored[0][0] >= 0.6:
        return scored[0][1], f"naam ({scored[0][0]:.2f})"
    best, best_d = None, 999.0
    for v in variants:
        c = image_color(v["image"])
        if c:
            d = colors.distance(f.color_hex or "#808080", c)
            if d < best_d:
                best, best_d = v, d
    if best and best_d < 110:
        return best, f"kleur (afstand {best_d:.0f})"
    return None, "geen passende kleur gevonden"


def _store(db, f: Filament, data: bytes, match: str) -> None:
    from .routers.catalog import _image_ext
    ext = _image_ext(data)
    if not ext:
        raise ValueError("geen geldige afbeelding")
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    name = f"{f.id}-bambu-{int(time.time())}.{ext}"
    (MEDIA_DIR / name).write_bytes(data)
    if f.image and (MEDIA_DIR / f.image).exists():
        (MEDIA_DIR / f.image).unlink()
    f.image, f.image_source, f.image_match = name, "bambu", match[:160]


def is_bambu(f: Filament) -> bool:
    return bool(f.manufacturer and "bambu" in f.manufacturer.name.lower())


def process(fid: int, force: bool = False) -> str:
    with SessionLocal() as db:
        f = db.get(Filament, fid)
        if not f or not is_bambu(f):
            return "geen Bambu Lab-filament"
        want_image = appsettings.get("filament_display") == "image" and not (f.image and f.image_source in ("upload", "url"))
        if not want_image and f.article_number and f.shop_url:
            return "handmatige foto blijft staan" if f.image_source in ("upload", "url") else "niets te doen"
        if not force and f.image_checked_at and utcnow() - _aware(f.image_checked_at) < timedelta(days=7) \
                and (f.image or not want_image) and f.article_number and f.shop_url:
            return "al gedaan"
        f.image_checked_at = utcnow()
        db.commit()
        product = find_product(f.material)
        if not product:
            f.image_match = f"product '{f.material}' niet gevonden"
            db.commit()
            return f.image_match
        try:
            variants = product_variants(product["handle"])
        except Exception as e:
            f.image_match = f"{product.get('title')}: kon product niet laden ({e})"[:160]
            db.commit()
            return f.image_match
        v, how = choose_variant(f, variants)
        if not v:
            f.image_match = f"{product.get('title')}: {how}"
            db.commit()
            return f.image_match
        if v.get("code") and not f.article_number:
            f.article_number = v["code"]
            log.info("Kleurcode voor %s %s: %s", f.material, f.name, v["code"])
        if v.get("id") and (not f.shop_url or f.shop_url.startswith(store_url())):
            f.shop_url = f"{store_url()}/products/{v['handle']}?variant={v['id']}"
            if v.get("price") is not None and f.shop_price is None:
                f.shop_price, f.shop_compare_price = v["price"], v.get("compare")
        if want_image:
            _store(db, f, _get(v["image"], binary=True), f"{product.get('title')} · {v['label']}")
        db.commit()
        for s in f.spools:
            events.spool_changed(s.id)
        log.info("Foto voor %s %s: %s (%s)", f.material, f.name, v["label"], how)
        return f"{product.get('title')} · {v['label']} ({how})"


def _aware(dt):
    from .services import _aware as a
    return a(dt)


# ====================================================================== achtergrondtaak
class Worker:
    def __init__(self) -> None:
        self.q: "queue.Queue[tuple[int, bool]]" = queue.Queue()
        self.thread: threading.Thread | None = None
        self.status = {"running": False, "queued": 0, "done": 0, "found": 0, "last": None, "error": None}

    def _ensure(self) -> None:
        if not self.thread or not self.thread.is_alive():
            self.thread = threading.Thread(target=self._run, daemon=True, name="stockimages")
            self.thread.start()

    def add(self, fid: int, force: bool = False) -> None:
        self.q.put((fid, force))
        self.status["queued"] = self.q.qsize()
        self._ensure()

    def add_all(self, force: bool = False) -> int:
        with SessionLocal() as db:
            ids = [f.id for f in db.scalars(select(Filament).where(Filament.archived.is_(False))).unique()
                   if is_bambu(f) and (force or not f.article_number or not f.shop_url
                                       or (not f.image and appsettings.get("filament_display") == "image"))]
        self.status.update(done=0, found=0, error=None)
        for i in ids:
            self.add(i, force)
        return len(ids)

    def _run(self) -> None:
        while True:
            try:
                fid, force = self.q.get(timeout=30)
            except queue.Empty:
                self.status["running"] = False
                return
            self.status.update(running=True, queued=self.q.qsize())
            try:
                res = process(fid, force)
                self.status["last"] = res
                if "(" in res and ("naam" in res or "kleur" in res):
                    self.status["found"] += 1
            except Exception as e:
                log.warning("Productfoto voor filament %s mislukt: %s", fid, e)
                self.status["error"] = str(e)[:200]
            self.status["done"] += 1
            self.status["queued"] = self.q.qsize()
            if self.q.empty():
                self.status["running"] = False


worker = Worker()
