"""Vrienden: Filamentvoorraad-installaties met elkaar koppelen.

Werkt tussen alle installatievormen (Proxmox LXC, Docker, Home Assistant-app): alleen HTTP(S).

Koppelen
  1. A maakt een uitnodiging: link met koppelcode (bv. K7QM-3XPA, 1 uur geldig, éénmalig), te delen
     via WhatsApp/e-mail. De link opent een pagina op A's server die doorstuurt naar de app van B.
     A kiest daarbij wat de vriend mag zien.
  2. B vult A's adres + code in en kiest wat A van B mag zien.
     B's server roept A aan: POST {A}/api/federation/v1/accept {code, name, url, token_voor_A}
     A controleert de code, bewaart B en geeft een token_voor_B terug.
  3. Daarna roepen beide servers elkaar aan met hun eigen token (Authorization: Bearer fvf_...).
     Van elk token wordt bij de ontvanger alleen de SHA-256 bewaard.

Wat een vriend mag zien (scope): {"all": true} of {"categories": [id hoofdcategorie, ...]}.
Prijzen worden nooit gedeeld.
"""
import hashlib
import json
import logging
import secrets
import ssl
import time
import urllib.error
import urllib.request
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import appsettings, categories, events, notify
from .models import Category, Filament, Friend, FriendInvite, Item, Location, Spool, User, utcnow
from .version import __version__

log = logging.getLogger("vrienden")
API = "/api/federation/v1"
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # zonder 0/O/1/I
INVITE_MINUTES = 60   # uitnodigingslink/code is maximaal een uur geldig
_cache: dict[int, tuple[float, dict]] = {}
_fails: dict[str, list[float]] = {}


class FriendError(Exception):
    pass


# ---------------------------------------------------------------- hulpjes
def sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def new_token() -> str:
    return "fvf_" + secrets.token_urlsafe(32)


def new_code() -> str:
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def norm_code(code: str) -> str:
    c = "".join(ch for ch in (code or "").upper() if ch.isalnum())
    return f"{c[:4]}-{c[4:]}" if len(c) == 8 else c


def norm_url(url: str) -> str:
    u = (url or "").strip().rstrip("/")
    if u and "://" not in u:
        u = "https://" + u
    if not u.startswith(("http://", "https://")):
        raise FriendError("Adres moet met http:// of https:// beginnen")
    for suffix in ("/#", "/api"):
        if u.endswith(suffix):
            u = u[: -len(suffix)]
    return u


def my_name(db: Session | None = None) -> str:
    name = (appsettings.get("instance_name") or "").strip()
    if name:
        return name
    if db is not None:
        u = db.scalar(select(User).where(User.role == "admin").order_by(User.id))
        if u:
            return u.display_name or u.username
    return "SpoolBunker"


def my_url() -> str:
    return (appsettings.get("public_url") or "").strip().rstrip("/")


def scope_of(f) -> dict:
    try:
        s = json.loads(f.scope or "{}")
    except ValueError:
        s = {}
    return s if isinstance(s, dict) else {}


def clean_scope(scope: dict | None) -> dict:
    scope = scope or {}
    if scope.get("all"):
        return {"all": True}
    return {"all": False, "categories": sorted({int(x) for x in scope.get("categories") or [] if str(x).isdigit()})}


def scope_label(db: Session, scope: dict) -> str:
    if scope.get("all"):
        return "alles"
    ids = scope.get("categories") or []
    if not ids:
        return "niets"
    names = [c.name for c in db.scalars(select(Category).where(Category.id.in_(ids)))]
    return ", ".join(names) or "niets"


def request_json(method: str, url: str, body: dict | None = None, token: str | None = None, timeout: float = 10) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Content-Type": "application/json", "Accept": "application/json",
        "User-Agent": f"SpoolBunker/{__version__}",
        **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl.create_default_context()) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read() or b"{}").get("detail")
        except ValueError:
            detail = None
        if e.code == 401:
            raise FriendError(detail or "Koppeling geweigerd (token ongeldig of vriend heeft ontkoppeld)")
        if e.code == 404:
            raise FriendError("Geen SpoolBunker (2.8 of nieuwer) op dit adres")
        raise FriendError(detail or f"Fout {e.code}")
    except urllib.error.URLError as e:
        raise FriendError(f"Niet bereikbaar: {e.reason}")
    except (TimeoutError, OSError) as e:
        raise FriendError(f"Niet bereikbaar: {e}")
    except ValueError:
        raise FriendError("Onverwacht antwoord (is dit wel een SpoolBunker-adres?)")


def friend_out(db: Session, f: Friend) -> dict:
    sc = scope_of(f)
    try:
        theirs = json.loads(f.their_scope or "{}")
    except ValueError:
        theirs = {}
    return {"id": f.id, "name": f.name, "url": f.url, "enabled": f.enabled, "scope": sc,
            "scope_label": scope_label(db, sc), "their_scope_label": theirs.get("label"),
            "last_seen": f.last_seen.isoformat() if f.last_seen else None, "last_error": f.last_error,
            "online": bool(f.last_seen and not f.last_error),
            "created_at": f.created_at.isoformat() if f.created_at else None}


# ---------------------------------------------------------------- uitnodigen / koppelen
def create_invite(db: Session, scope: dict, label: str | None, by: str) -> dict:
    code = new_code()
    inv = FriendInvite(code_hash=sha(code), label=label, scope=json.dumps(clean_scope(scope)), created_by=by,
                       expires_at=utcnow() + timedelta(minutes=INVITE_MINUTES))
    db.add(inv)
    db.commit()
    return {"code": code, "url": my_url(), "link": f"{my_url()}/#/koppel?c={code}", "name": my_name(db),
            "expires_at": inv.expires_at.isoformat(), "minutes": INVITE_MINUTES}


def check_invite(db: Session, code: str, ip: str) -> dict:
    """Openbaar: is deze uitnodiging nog geldig? (voor de koppelpagina achter de link)"""
    throttle(ip)
    inv = db.scalar(select(FriendInvite).where(FriendInvite.code_hash == sha(norm_code(code))))
    from .services import _aware
    if not inv or inv.used_at or _aware(inv.expires_at) < utcnow():
        _fails.setdefault(ip, []).append(time.time())
        return {"valid": False, "name": my_name(db), "url": my_url()}
    return {"valid": True, "name": my_name(db), "url": my_url(), "expires_at": _aware(inv.expires_at).isoformat()}


def throttle(ip: str) -> None:
    now = time.time()
    hits = [t for t in _fails.get(ip, []) if now - t < 600]
    _fails[ip] = hits
    if len(hits) >= 8:
        raise FriendError("Te veel foute pogingen, probeer het over 10 minuten opnieuw")


def accept_incoming(db: Session, body: dict, ip: str) -> dict:
    """Wordt door de server van de vriend aangeroepen met onze koppelcode."""
    throttle(ip)
    code = norm_code(str(body.get("code") or ""))
    inv = db.scalar(select(FriendInvite).where(FriendInvite.code_hash == sha(code)))
    now = utcnow()
    from .services import _aware
    if not inv or inv.used_at or _aware(inv.expires_at) < now:
        _fails.setdefault(ip, []).append(time.time())
        raise FriendError("Koppelcode ongeldig of verlopen")
    token_for_us = str(body.get("token") or "")
    if not token_for_us.startswith("fvf_") or len(token_for_us) < 30:
        raise FriendError("Ongeldig token")
    url = norm_url(str(body.get("url") or "")) if body.get("url") else ""
    their_token = new_token()
    f = Friend(name=str(body.get("name") or "Vriend")[:120], url=url, their_token=token_for_us,
               my_token_hash=sha(their_token), scope=inv.scope, last_seen=now,
               their_scope=json.dumps({"label": str(body.get("scope_label") or "")[:200]}))
    inv.used_at = now
    db.add(f)
    db.commit()
    notify.send(db, "friend_request", f"{f.name} is gekoppeld als vriend",
                f"{f.name} kan nu bij jou zien: {scope_label(db, scope_of(f))}.", data={"friend_id": f.id},
                event_type="friend_linked")
    return {"name": my_name(db), "url": my_url(), "token": their_token, "version": __version__,
            "scope_label": scope_label(db, scope_of(f))}


def link_outgoing(db: Session, url: str, code: str, scope: dict) -> Friend:
    """Wij vullen het adres + de code van een vriend in."""
    url = norm_url(url)
    if not my_url():
        log.info("Geen eigen adres ingesteld: vriend kan ons niet terugbellen (eenrichtingskoppeling)")
    token_for_them = new_token()
    sc = clean_scope(scope)
    r = request_json("POST", f"{url}{API}/accept", {
        "code": norm_code(code), "name": my_name(db), "url": my_url(), "token": token_for_them,
        "scope_label": scope_label(db, sc)})
    if not str(r.get("token", "")).startswith("fvf_"):
        raise FriendError("Onverwacht antwoord van de vriend")
    f = Friend(name=str(r.get("name") or "Vriend")[:120], url=norm_url(r.get("url") or url),
               their_token=r["token"], my_token_hash=sha(token_for_them), scope=json.dumps(sc),
               their_scope=json.dumps({"label": r.get("scope_label")}), last_seen=utcnow())
    db.add(f)
    db.commit()
    events.publish_event("friend_linked", friend_id=f.id, name=f.name)
    return f


def friend_by_token(db: Session, token: str | None) -> Friend | None:
    if not token or not token.startswith("fvf_"):
        return None
    f = db.scalar(select(Friend).where(Friend.my_token_hash == sha(token)))
    if f and f.enabled:
        f.last_seen = utcnow()
        db.commit()
        return f
    return None


def call(db: Session, f: Friend, method: str, path: str, body: dict | None = None, timeout: float = 10) -> dict:
    if not f.url:
        raise FriendError(f"{f.name} heeft geen adres ingesteld; jij kunt hun voorraad niet ophalen")
    try:
        r = request_json(method, f"{f.url}{API}{path}", body, f.their_token, timeout)
    except FriendError as e:
        f.last_error = str(e)[:300]
        db.commit()
        raise
    f.last_seen, f.last_error = utcnow(), None
    db.commit()
    return r


# ---------------------------------------------------------------- wat delen we
def allowed_tops(db: Session, scope: dict) -> set[int]:
    tops = set(db.scalars(select(Category.id).where(Category.parent_id.is_(None))))
    if scope.get("all"):
        return tops
    return tops & set(scope.get("categories") or [])


def shared_stock(db: Session, f: Friend, q: str | None = None) -> dict:
    scope = scope_of(f)
    tops = allowed_tops(db, scope)
    categories.assign_filaments(db)
    cats = {c.id: c for c in db.scalars(select(Category))}
    top_of = {cid: (c.parent_id or c.id) for cid, c in cats.items()}
    fil_root = categories.filament_root(db)
    from .services import location_out

    out_f = []
    from .models import Loan, Reservation
    reserved = set(db.scalars(select(Reservation.spool_id)))
    lent = set(db.scalars(select(Loan.spool_id).where(Loan.returned_at.is_(None), Loan.direction == "out",
                                                       Loan.spool_id.is_not(None))))
    if fil_root.id in tops:
        rows: dict[int, dict] = {}
        for s in db.scalars(select(Spool).join(Filament).where(Spool.status.in_(("nieuw", "open")))).unique():
            fl = s.filament
            d = rows.setdefault(fl.id, {
                "id": fl.id, "manufacturer": fl.manufacturer.name, "material": fl.material, "name": fl.name,
                "color_hex": fl.color_hex, "color_mode": fl.color_mode,
                "color_hexes": json.loads(fl.color_hexes or "[]") or [fl.color_hex],
                "article_number": fl.article_number,
                "category": cats[fl.category_id].name if fl.category_id in cats else None,
                "count": 0, "count_new": 0, "count_open": 0, "remaining_g": 0.0, "locations": set(), "owners": set(),
                "reserved": 0, "lent": 0})
            d["count"] += 1
            d["reserved"] += s.id in reserved
            d["lent"] += s.id in lent
            d["count_new" if s.status == "nieuw" else "count_open"] += 1
            d["remaining_g"] += s.remaining_weight or 0
            if s.location:
                lo = location_out(s.location)
                d["locations"].add(lo["path"])
                if lo.get("owner"):
                    d["owners"].add(lo["owner"])
        for d in rows.values():
            d["remaining_g"] = round(d["remaining_g"])
            d["locations"], d["owners"] = sorted(d["locations"]), sorted(d["owners"])
            out_f.append(d)
    out_i = []
    labels = categories.cat_labels(db)
    for i in db.scalars(select(Item).where(Item.archived.is_(False), Item.quantity > 0)).unique():
        if top_of.get(i.category_id) not in tops:
            continue
        lo = location_out(i.location) if i.location else None
        out_i.append({"id": i.id, "name": i.name, "category": labels.get(i.category_id, {}).get("path"),
                      "icon": labels.get(i.category_id, {}).get("icon"), "quantity": i.quantity, "unit": i.unit,
                      "article_number": i.article_number, "printers": json.loads(i.printers or "[]"),
                      "location": lo["path"] if lo else None, "owner": lo.get("owner") if lo else None})
    if q:
        ql = q.lower()

        def hit(d: dict) -> bool:
            return ql in json.dumps(d, ensure_ascii=False, default=list).lower()
        out_f = [d for d in out_f if hit(d)]
        out_i = [d for d in out_i if hit(d)]
    out_f.sort(key=lambda d: (d["material"].lower(), d["name"].lower()))
    out_i.sort(key=lambda d: d["name"].lower())
    return {"name": my_name(db), "version": __version__, "generated": utcnow().isoformat(),
            "scope": scope_label(db, scope), "filaments": out_f, "items": out_i,
            "categories": [cats[t].name for t in tops if t in cats]}


def fetch_stock(db: Session, f: Friend, q: str | None = None, max_age: float = 45) -> dict:
    key = f.id
    if not q and key in _cache and time.time() - _cache[key][0] < max_age:
        return _cache[key][1]
    path = "/stock" + (f"?q={urllib.request.quote(q)}" if q else "")
    data = call(db, f, "GET", path, timeout=12)
    if not q:
        _cache[key] = (time.time(), data)
    return data


# ---------------------------------------------------------------- berichten
def receive_message(db: Session, f: Friend, body: dict) -> None:
    kind = body.get("kind") or "message"
    text = str(body.get("message") or "").strip()[:1000]
    who = str(body.get("from_user") or f.name)[:120]
    contact = str(body.get("contact") or "").strip()[:200]
    data = {"friend_id": f.id, "friend": f.name, "from_user": who, "kind": kind,
            "ref": body.get("ref"), "label": str(body.get("label") or "")[:200], "quantity": body.get("quantity"),
            "contact": contact}
    actions = [{"id": "reply", "label": "Antwoorden", "url": f"#/vrienden?friend={f.id}&reply=1"}]
    if kind == "request":
        from . import trade
        r = trade.receive_request(db, f, body)
        if r:
            data["request_id"] = r.id
            actions = [{"id": "decide", "label": "Accepteren of afwijzen", "url": f"#/uitlenen?request={r.id}"}, *actions]
        qty = body.get("quantity") or 1
        title = f"Spoedverzoek van {who} ({f.name}): {data['label']}"
        msg = f"{who} vraagt {qty:g}× {data['label']}." if isinstance(qty, (int, float)) else f"{who} vraagt {data['label']}."
        if text:
            msg += f"\n“{text}”"
        if contact:
            msg += f"\nContact: {contact}"
        notify.send(db, "friend_request", title, msg, data=data, actions=actions, level="warn",
                    event_type="friend_request")
    else:
        notify.send(db, "friend_request", f"Bericht van {who} ({f.name})", text + (f"\nContact: {contact}" if contact else ""),
                    data=data, actions=actions, event_type="friend_message")


def send_message(db: Session, f: Friend, body: dict) -> dict:
    return call(db, f, "POST", "/message", body)
