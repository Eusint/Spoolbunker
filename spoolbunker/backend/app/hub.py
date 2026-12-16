"""Verbinding met de centrale SpoolBunker-server (meldingen, ontwikkelaars, gedeelde barcodes).

Alleen deze server-kant praat met de centrale server; de browser/telefoon ziet het adres nooit.
Het adres staat niet leesbaar in de code (versleuteld met een sleutelstroom) en kan voor tests of een eigen
centrale server worden overschreven met SB_HUB_URL.
"""
import base64
import hashlib
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
import uuid

from . import appsettings, license as lic
from .version import __version__

log = logging.getLogger("hub")
_S, _E = "8`_Q2F37EGPR#x=", "YhMbhn36GqUp&?6ASJY6O`h&WI5<Z**Dt8Kx5-N"


def _xor(salt: bytes, data: bytes) -> bytes:
    ks, i = b"", 0
    while len(ks) < len(data):
        ks += hashlib.sha256(salt + i.to_bytes(4, "big")).digest()
        i += 1
    return bytes(a ^ b for a, b in zip(data, ks))


def _addr() -> str:
    """Volgorde: SB_HUB_URL (tests/eigen server) > adres waarnaar de centrale server ons heeft verhuisd > ingebouwd."""
    env = os.getenv("SB_HUB_URL", "").strip()
    if env:
        return env.rstrip("/")
    moved = (appsettings.get("license_hub_state") or {}).get("addr")
    if moved:
        try:
            salt, data = moved.split(":", 1)
            return _xor(base64.b85decode(salt), base64.b85decode(data)).decode()
        except (ValueError, UnicodeDecodeError):
            pass
    return _xor(base64.b85decode(_S), base64.b85decode(_E)).decode()


def _remember_move(url: str) -> None:
    """De centrale server is verhuisd: nieuw adres (versleuteld) onthouden. Alleen https."""
    url = (url or "").strip().rstrip("/")
    if not url.startswith("https://") or url == _addr() or os.getenv("SB_HUB_URL"):
        return
    salt = os.urandom(12)
    save_state(addr=f"{base64.b85encode(salt).decode()}:{base64.b85encode(_xor(salt, url.encode())).decode()}")
    _perm_cache["at"] = 0
    log.info("Centrale server is verhuisd")


class HubError(Exception):
    def __init__(self, msg: str, status: int = 0):
        super().__init__(msg)
        self.status = status


def call(method: str, path: str, body: dict | None = None, user: str = "", timeout: float = 15, raw: bool = False):
    code = lic.current_code()
    if not code:
        raise HubError("Geen licentie", 401)
    req = urllib.request.Request(_addr() + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json", "X-SB-L": code, "X-SB-I": lic.install_id(),
                                          "X-SB-V": __version__, "X-SB-N": (user or "")[:80],
                                          "User-Agent": f"SpoolBunker/{__version__}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = r.read()
            return (data, r.headers.get("Content-Type", "")) if raw else json.loads(data or b"{}")
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read() or b"{}").get("detail") or str(e)
        except ValueError:
            detail = str(e)
        raise HubError(detail, e.code) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise HubError("De centrale server is niet bereikbaar", 0) from e


# ---------------------------------------------------------------- rechten (gecachet)
_perm_cache: dict = {"at": 0, "data": None}
_lock = threading.Lock()


def state() -> dict:
    s = appsettings.get("license_hub_state") or {}
    return json.loads(json.dumps(s)) if isinstance(s, dict) else {}   # kopie: de cache niet zelf wijzigen


def save_state(**kw) -> None:
    s = state()
    s.update(kw)
    appsettings.update({"license_hub_state": s}, internal=True)


def perms(force: bool = False) -> dict:
    """Wat mag deze licentie op de centrale server? Offline: laatst bekende waarden."""
    with _lock:
        if not force and _perm_cache["data"] and time.time() - _perm_cache["at"] < 900:
            return _perm_cache["data"]
    try:
        d = call("GET", "/v1/me", timeout=8)
        d["online"] = True
        if d.get("move_to"):
            _remember_move(d["move_to"])
        if d.get("license_update"):
            threading.Thread(target=refresh_license, daemon=True).start()
        save_state(perms={k: d.get(k) for k in ("developer", "feedback", "barcode_lookup", "barcode_contribute")})
    except HubError as e:
        d = {**(state().get("perms") or {"feedback": True}), "online": False, "error": str(e)}
    with _lock:
        _perm_cache.update(at=time.time(), data=d)
    return d


# ---------------------------------------------------------------- wachtrij voor meldingen
def queue(payload: dict) -> None:
    s = state()
    q = s.get("outbox") or []
    q.append({**payload, "queued_at": time.time()})
    save_state(outbox=q[-50:])


def flush_outbox() -> int:
    s = state()
    q = s.get("outbox") or []
    if not q:
        return 0
    left, sent = [], 0
    for item in q:
        try:
            body = {k: v for k, v in item.items() if k not in ("queued_at", "user")}
            r = call("POST", "/v1/tickets", body, user=item.get("user", ""), timeout=30)
            sent += 1
            from . import notify
            from .db import SessionLocal
            with SessionLocal() as db:
                notify.send(db, "feedback", f"Melding {r['code']} verstuurd", f"“{r['title']}” is alsnog aangekomen bij de ontwikkelaars.",
                            level="info", event_type="feedback_sent")
        except HubError as e:
            if e.status in (400, 403, 413):   # komt nooit aan: weggooien
                log.warning("Melding uit wachtrij geweigerd: %s", e)
                continue
            left.append(item)
    save_state(outbox=left)
    return sent


def new_client_uid() -> str:
    return uuid.uuid4().hex


# ---------------------------------------------------------------- updates ophalen (antwoorden, nieuwe meldingen)
def poll() -> None:
    if not lic.is_valid():
        return
    flush_outbox()
    try:
        from . import errors
        errors.flush()
    except Exception:  # noqa: BLE001
        log.info("Foutrapporten versturen overgeslagen")
    s = state()
    try:
        d = call("GET", f"/v1/updates?since={urllib.parse.quote(s.get('since', ''))}", timeout=15)
    except HubError:
        return
    first = not s.get("since")
    save_state(since=d.get("now"))
    if first:   # eerste keer: geen stortvloed aan oude meldingen
        return
    from . import notify
    from .db import SessionLocal
    with SessionLocal() as db:
        for t in d.get("mine", []):
            for rep in t.get("replies", []):
                note = rep.get("kind") == "note"
                notify.send(db, "feedback", f"{t['code']}: {'status bijgewerkt' if note else 'antwoord van ' + rep['author']}",
                            f"{t['title']} · {rep['text']}"[:300] if note else rep["text"][:300],
                            level="info",
                            actions=[{"id": "open", "label": "Bekijken", "url": f"#/feedback?ticket={t['number']}"}],
                            event_type="feedback_reply")
        dv = d.get("dev")
        if dv:
            for t in dv.get("new", []):
                notify.send(db, "feedback", f"Nieuwe melding {t['code']} ({t['severity']})", f"{t['title']} · {t['reporter']}",
                            level="warn" if t["severity"] in ("hoog", "kritiek") else "info",
                            actions=[{"id": "open", "label": "Bekijken", "url": f"#/ontwikkelaar?ticket={t['number']}"}],
                            event_type="feedback_new", )
            for t in dv.get("assigned", []):
                notify.send(db, "feedback", f"{t['code']} is aan jou toegewezen", t["title"],
                            level="warn" if t.get("severity") in ("hoog", "kritiek") else "info",
                            actions=[{"id": "open", "label": "Bekijken", "url": f"#/ontwikkelaar?ticket={t['number']}"}],
                            event_type="feedback_new")
            for m in dv.get("replies", []):
                notify.send(db, "feedback", f"{m['code']}: reactie van {m['author']}", m["text"][:300],
                            actions=[{"id": "open", "label": "Bekijken", "url": f"#/ontwikkelaar?ticket={m['number']}"}],
                            event_type="feedback_reply")
            save_state(dev_open=dv.get("open", 0))
    fetch_announcements()


def fetch_announcements() -> None:
    """Aankondigingen van de ontwikkelaars (nieuwe versie, onderhoud …): één keer als melding, en als balk op het overzicht."""
    try:
        from .config import settings
        anns = call("GET", f"/v1/announcements?mode={urllib.parse.quote(settings.install_mode)}", timeout=10)
    except HubError:
        return
    if not isinstance(anns, list):
        return
    s = state()
    seen = set(s.get("ann_seen") or [])
    new = [a for a in anns if a.get("id") not in seen]
    first = not s.get("ann_init")
    save_state(announcements=anns[:20], ann_seen=sorted(seen | {a.get("id") for a in anns})[-300:], ann_init=True)
    if first:   # eerste keer: geen stortvloed, alleen belangrijke
        new = [a for a in new if a.get("level") in ("warn", "update")]
    if not new:
        return
    from . import notify
    from .db import SessionLocal
    with SessionLocal() as db:
        for a in new:
            notify.send(db, "announcement", a.get("title", "Aankondiging")[:200],
                        ((a.get("text") or "") + (f"\n{a['link']}" if a.get("link") else ""))[:600],
                        level="warn" if a.get("level") == "warn" else "info",
                        actions=[{"id": "open", "label": "Bekijken", "url": "#/"}], event_type="announcement")


# ---------------------------------------------------------------- anonieme statistieken
def collect_stats(db) -> dict:
    """Alleen aantallen: geen namen, geen inhoud. Gaat één keer per dag naar de centrale server."""
    from sqlalchemy import func, select

    from .config import settings
    from .models import Category, Friend, Item, Location, Spool, User
    users = db.scalars(select(User).where(User.active.is_(True))).all()
    langs: dict[str, int] = {}
    for u in users:
        try:
            lang = (json.loads(u.prefs or "{}") or {}).get("lang") or "nl"
        except ValueError:
            lang = "nl"
        langs[lang] = langs.get(lang, 0) + 1
    cats = {c.id: c for c in db.scalars(select(Category))}

    def top_icon(cid):
        c = cats.get(cid)
        while c is not None and c.parent_id:
            c = cats.get(c.parent_id)
        return c.icon if c else ""
    groups = {"plate": 0.0, "nozzle": 0.0, "gear": 0.0}
    for it in db.scalars(select(Item).where(Item.archived.is_(False))):
        ic = top_icon(it.category_id)
        if ic in groups:
            groups[ic] += max(0.0, it.quantity or 0)
    return {"install_mode": settings.install_mode, "users": len(users), "langs": langs,
            "spools": db.scalar(select(func.count(Spool.id))) or 0,
            "plates": int(groups["plate"]), "hotends": int(groups["nozzle"]), "parts": int(groups["gear"]),
            "friends": db.scalar(select(func.count(Friend.id))) or 0,
            "locations": db.scalar(select(func.count(Location.id))) or 0}


_views_lock = threading.Lock()


def add_views(views: dict) -> None:
    with _views_lock:
        cur = state().get("views") or {}
        for k, v in list(views.items())[:60]:
            k = "".join(ch for ch in str(k) if ch.isalnum() or ch in "-_")[:30]
            if k and isinstance(v, (int, float)) and 0 < v < 100000:
                cur[k] = cur.get(k, 0) + int(v)
        save_state(views=cur)


def collect_usage(db) -> dict:
    """Welke functies worden gebruikt (ja/nee of aantallen), zonder inhoud."""
    from sqlalchemy import func, select

    from . import appsettings
    from .config import settings
    from .models import (Friend, GroupOrder, LabelPrinter, Loan, Order, Printer, PushSubscription, Reservation, Scale,
                         ShoppingItem, User)
    cnt = lambda m: db.scalar(select(func.count(m.id))) or 0
    feats = {
        "printers": cnt(Printer), "weegschalen": cnt(Scale), "labelprinters": cnt(LabelPrinter), "vrienden": cnt(Friend),
        "uitlenen": cnt(Loan), "bestellingen": cnt(Order), "groepsbestellingen": cnt(GroupOrder), "reserveringen": cnt(Reservation),
        "bestellijst": cnt(ShoppingItem), "pushmeldingen": cnt(PushSubscription),
        "tweestaps": db.scalar(select(func.count(User.id)).where(User.totp_enabled.is_(True))) or 0,
        "backup_auto": int(bool(appsettings.get("backup_enabled"))),
        "backup_nas": int(bool(appsettings.get("backup_smb_host"))),
        "home_assistant": int(settings.install_mode == "homeassistant" or bool(appsettings.get("mqtt_host"))),
    }
    return {"features": feats, "views": state().get("views") or {}}


def push_stats() -> bool:
    if not lic.is_valid():
        return False
    from .db import SessionLocal
    with SessionLocal() as db:
        data = collect_stats(db)
        try:
            data["usage"] = collect_usage(db)
        except Exception:  # noqa: BLE001
            log.exception("Gebruik per functie verzamelen mislukt")
    try:
        call("POST", "/v1/stats", data, timeout=15)
        with _views_lock:   # weergaven zijn verstuurd: opnieuw tellen
            sent = (data.get("usage") or {}).get("views") or {}
            cur = state().get("views") or {}
            save_state(stats_at=time.time(), views={k: v - sent.get(k, 0) for k, v in cur.items() if v - sent.get(k, 0) > 0})
        return True
    except HubError as e:
        log.info("Statistieken versturen mislukt: %s", e)
        return False


def refresh_license() -> bool:
    """Is de licentie op de centrale server aangepast (naam, looptijd)? Dan de nieuwe code overnemen.
    Werkt ook met een verlopen code, zodat een verlenging altijd aankomt."""
    code = lic.current_code()
    if not code:
        return False
    try:
        d = call("POST", "/v1/license/refresh", {}, timeout=10)
    except HubError:
        return False
    new = (d or {}).get("code")
    if not new or lic.clean(new) == code:
        return False
    try:
        old_d, new_d = lic.parse(code), lic.parse(new)
    except lic.LicenseError:
        return False
    if new_d.get("id") != old_d.get("id") or int(new_d.get("rev") or 0) <= int(old_d.get("rev") or 0):
        return False
    try:
        lic.activate(new)
    except lic.LicenseError as e:
        log.warning("Nieuwe licentiecode geweigerd: %s", e)
        return False
    log.info("Licentie bijgewerkt door de centrale server (revisie %s)", new_d.get("rev"))
    try:
        from . import notify
        from .db import SessionLocal
        with SessionLocal() as db:
            notify.send(db, "system", "Licentie bijgewerkt",
                        f"Op naam van {new_d.get('to')} · {'geldig tot ' + new_d['exp'] if new_d.get('exp') else 'levenslang'}",
                        actions=[{"id": "open", "label": "Bekijken", "url": "#/instellingen?tab=licentie"}], event_type="license_updated")
    except Exception:  # noqa: BLE001
        log.exception("Melding licentie bijgewerkt mislukt")
    return True


def dev_session(name: str) -> dict:
    return call("POST", "/v1/dev/session", {"name": name}, user=name, timeout=15)


# ---------------------------------------------------------------- gedeelde barcodes
def barcode_lookup(code: str) -> dict | None:
    p = perms()
    if not p.get("barcode_lookup") or not p.get("online", True):
        return None
    try:
        r = call("GET", f"/v1/barcodes/{urllib.parse.quote(code, safe='')}", timeout=6)
        return r.get("product") if r.get("found") else None
    except HubError:
        return None


def barcode_contribute(code: str, product: dict) -> None:
    """Op de achtergrond: geleerde barcode delen met de centrale database (als dat mag)."""
    def work():
        try:
            if perms().get("barcode_contribute"):
                call("POST", "/v1/barcodes", {"code": code, "product": product}, timeout=10)
        except HubError as e:
            log.info("Barcode delen mislukt: %s", e)
    threading.Thread(target=work, daemon=True).start()


import urllib.parse  # noqa: E402
