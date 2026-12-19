"""Verbinding met gekoppelde weegschalen (FV Scale): koppelen, opdrachten en live kanaal.

Richting app -> weegschaal: opdrachten (bewaard in scale_commands tot bevestigd) en losse
berichten (spool_changed, notification). Bezorgd via WebSocket of, als terugval, long-poll.
Richting weegschaal -> app: heartbeat, live gewicht, gelezen tag, bevestiging van opdrachten.

Alles wat vanuit threads komt (MQTT, printers, sync-endpoints) gaat via call_soon_threadsafe
naar de event-loop, waar de WebSockets leven.
"""
import asyncio
import json
import logging
import secrets
import threading
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import appsettings, events, services
from .auth import new_api_token
from .db import SessionLocal
from .models import ApiToken, Scale, ScaleCommand, ScalePairing, Spool, utcnow

log = logging.getLogger("scalelink")

COMMAND_TYPES = {
    "weigh_request": "Rol wegen",          # {spool_id, label, color_hex, remaining_weight, reason}
    "show_message": "Bericht tonen",       # {title, text, level}
    "tare": "Tarra",
    "identify": "Identificeren",           # piepen/knipperen
    "refresh": "Gegevens verversen",
    "config": "Instellingen",              # {name, notify_on_scale, ...}
    "cancel_weigh": "Wegen annuleren",
}
COMMAND_TTL = timedelta(hours=6)
PAIR_CODE_CHARS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # zonder 0/O/1/I


def normalize_code(code: str | None) -> str:
    return "".join(c for c in (code or "").upper() if c.isalnum())


def _aware(dt):
    return services._aware(dt)


# ====================================================================== live verbindingen
class ScaleHub:
    def __init__(self) -> None:
        self.loop: asyncio.AbstractEventLoop | None = None
        self.sockets: dict[int, set] = {}
        self.waiters: dict[int, asyncio.Event] = {}
        self._lock = threading.Lock()

    def attach(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        events.subscribe(self._on_event)

    def connected(self, scale_id: int) -> bool:
        return bool(self.sockets.get(scale_id))

    # ------------------------------------------------ registratie (alleen in de event-loop)
    def add_socket(self, scale_id: int, ws) -> None:
        self.sockets.setdefault(scale_id, set()).add(ws)

    def remove_socket(self, scale_id: int, ws) -> None:
        s = self.sockets.get(scale_id)
        if s:
            s.discard(ws)
            if not s:
                self.sockets.pop(scale_id, None)

    def waiter(self, scale_id: int) -> asyncio.Event:
        ev = self.waiters.get(scale_id)
        if ev is None:
            ev = self.waiters[scale_id] = asyncio.Event()
        return ev

    # ------------------------------------------------ vanuit elke thread
    def wake(self, scale_id: int) -> None:
        """Er staan nieuwe opdrachten klaar voor deze weegschaal."""
        if self.loop and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self._wake_in_loop, scale_id)

    def send(self, scale_id: int | None, message: dict) -> None:
        """Los bericht (niet bewaard) naar verbonden weegschalen; scale_id None = allemaal."""
        if self.loop and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self._send_in_loop, scale_id, message)

    # ------------------------------------------------ in de event-loop
    def _wake_in_loop(self, scale_id: int) -> None:
        self.waiter(scale_id).set()
        if self.sockets.get(scale_id):
            asyncio.ensure_future(self.flush(scale_id))

    def _send_in_loop(self, scale_id: int | None, message: dict) -> None:
        targets = [scale_id] if scale_id is not None else list(self.sockets)
        for sid in targets:
            for ws in list(self.sockets.get(sid, ())):
                asyncio.ensure_future(self._safe_send(sid, ws, message))

    async def _safe_send(self, sid: int, ws, message: dict) -> None:
        try:
            await ws.send_json(message)
        except Exception:
            self.remove_socket(sid, ws)

    async def flush(self, scale_id: int) -> None:
        """Openstaande opdrachten via de WebSocket versturen."""
        socks = list(self.sockets.get(scale_id, ()))
        if not socks:
            return
        with SessionLocal() as db:
            cmds = take_pending(db, scale_id)
        for c in cmds:
            for ws in socks:
                await self._safe_send(scale_id, ws, {"type": "command", **c})

    # ------------------------------------------------ app-gebeurtenissen doorzetten
    def _on_event(self, kind, ref) -> None:
        if not self.sockets:
            return
        if kind == "spool":
            self.send(None, {"type": "spool_changed", "spool_id": ref})
        elif kind == "spool_deleted":
            self.send(None, {"type": "spool_deleted", "spool_id": ref})
        elif kind == "event" and isinstance(ref, dict) and ref.get("notification_id"):
            ntype = ref.get("notification_type") or ref.get("event_type")
            if ntype in ("tray_changed", "tray_unknown", "low_stock", "almost_empty"):
                msg = {"type": "notification", "notification_type": ntype, "title": ref.get("title"),
                       "text": ref.get("message"), "level": ref.get("level", "info"),
                       "notification_id": ref.get("notification_id"),
                       "actions": [a for a in ref.get("actions", []) if a.get("id") in ("weigh", "skip")]}
                for sid in list(self.sockets):
                    if _notify_enabled(sid):
                        self.send(sid, msg)


def _notify_enabled(scale_id: int) -> bool:
    with SessionLocal() as db:
        sc = db.get(Scale, scale_id)
        return bool(sc and sc.notify_on_scale)


hub = ScaleHub()


# ====================================================================== opdrachten
def command_out(c: ScaleCommand) -> dict:
    return {"id": c.id, "command": c.type, "payload": json.loads(c.payload or "{}"), "status": c.status,
            "created_at": services._iso(c.created_at), "sent_at": services._iso(c.sent_at),
            "done_at": services._iso(c.done_at), "result": c.result, "created_by": c.created_by}


def enqueue(db: Session, scale_id: int, ctype: str, payload: dict | None = None, by: str | None = None) -> ScaleCommand:
    if ctype not in COMMAND_TYPES:
        raise ValueError(f"Onbekende opdracht {ctype}")
    if ctype in ("weigh_request", "cancel_weigh"):
        # oudere wegen-verzoeken die nog openstaan vervallen
        for old in db.scalars(select(ScaleCommand).where(ScaleCommand.scale_id == scale_id,
                                                         ScaleCommand.type == "weigh_request",
                                                         ScaleCommand.status.in_(("pending", "sent")))):
            old.status = "expired"
    c = ScaleCommand(scale_id=scale_id, type=ctype, payload=json.dumps(payload or {}, default=str), created_by=by)
    db.add(c)
    db.commit()
    hub.wake(scale_id)
    return c


def take_pending(db: Session, scale_id: int) -> list[dict]:
    """Pending (en lang onbevestigde 'sent') opdrachten ophalen en als verzonden markeren."""
    now = utcnow()
    out = []
    rows = db.scalars(select(ScaleCommand).where(ScaleCommand.scale_id == scale_id,
                                                 ScaleCommand.status.in_(("pending", "sent")))
                      .order_by(ScaleCommand.id)).all()
    for c in rows:
        if now - _aware(c.created_at) > COMMAND_TTL:
            c.status = "expired"
            continue
        if c.status == "sent" and c.sent_at and now - _aware(c.sent_at) < timedelta(seconds=30):
            continue   # net verstuurd, wacht op bevestiging
        c.status = "sent"
        c.sent_at = now
        out.append(command_out(c))
    db.commit()
    return out


def ack(db: Session, scale_id: int, command_id: int, ok: bool, result: str | None = None) -> ScaleCommand | None:
    c = db.get(ScaleCommand, command_id)
    if not c or c.scale_id != scale_id:
        return None
    c.status = "done" if ok else "failed"
    c.done_at = utcnow()
    c.result = (result or "")[:255] or None
    db.commit()
    return c


def request_weigh(db: Session, sc: Scale, spool: Spool, by: str | None, reason: str = "") -> ScaleCommand | None:
    """Vraag de weegschaal om deze rol te wegen (bv. na een AMS-wissel)."""
    if sc.kind != "fvscale":
        return None
    f = spool.filament
    return enqueue(db, sc.id, "weigh_request", {
        "spool_id": spool.id, "label": services.spool_label(spool), "material": f.material, "name": f.name,
        "manufacturer": f.manufacturer.name, "color_hex": f.color_hex, "remaining_weight": spool.remaining_weight,
        "tare": services.tare_for(spool), "tag": spool.external_id, "reason": reason,
    }, by)


def weighed(db: Session, spool: Spool) -> None:
    """Rol is gewogen: openstaande wegen-verzoeken afronden."""
    for c in db.scalars(select(ScaleCommand).where(ScaleCommand.type == "weigh_request",
                                                   ScaleCommand.status.in_(("pending", "sent")))):
        if json.loads(c.payload or "{}").get("spool_id") == spool.id:
            c.status = "done"
            c.done_at = utcnow()
            c.result = f"gewogen: {spool.remaining_weight:.0f} g"
    for sc in db.scalars(select(Scale).where(Scale.active_spool_id == spool.id)):
        sc.active_spool_id = None
        sc.armed_at = None
        sc.last_result = f"Rol #{spool.id} gewogen: {spool.remaining_weight:.0f} g over"
    db.commit()


# ====================================================================== koppelen
def pairing_out(p: ScalePairing) -> dict:
    return {"id": p.id, "device_id": p.device_id, "name": p.name, "firmware": p.firmware, "model": p.model,
            "ip": p.ip, "status": p.status, "created_at": services._iso(p.created_at),
            "expires_at": services._iso(p.expires_at)}


def expire_old(db: Session) -> None:
    now = utcnow()
    for p in db.scalars(select(ScalePairing).where(ScalePairing.status.in_(("pending", "approved")))):
        if _aware(p.expires_at) < now:
            p.status = "expired"
            p.token_plain = None
    db.commit()


def request_pairing(db: Session, device_id: str, code: str, name: str, firmware: str | None, model: str | None,
                    ip: str | None) -> ScalePairing:
    expire_old(db)
    code = normalize_code(code)
    if not (4 <= len(code) <= 10):
        raise ValueError("Code moet 4 tot 10 letters/cijfers zijn")
    minutes = int(appsettings.get("scale_pairing_minutes") or 10)
    # bestaand open verzoek van hetzelfde apparaat vervangen
    for old in db.scalars(select(ScalePairing).where(ScalePairing.device_id == device_id,
                                                     ScalePairing.status == "pending")):
        old.status = "expired"
    pending_from_ip = db.scalars(select(ScalePairing).where(ScalePairing.ip == ip, ScalePairing.status == "pending")).all()
    if len(pending_from_ip) >= 3:
        raise ValueError("Te veel openstaande verzoeken vanaf dit adres")
    p = ScalePairing(device_id=device_id[:64], code=code, name=(name or "FV Scale")[:120], firmware=firmware,
                     model=model, ip=ip, expires_at=utcnow() + timedelta(minutes=minutes))
    db.add(p)
    db.commit()
    events.publish_event("scale_pairing_requested", device_id=device_id, name=p.name, ip=ip)
    return p


def approve(db: Session, code: str, name: str | None, by: str) -> Scale:
    expire_old(db)
    code = normalize_code(code)
    p = db.scalar(select(ScalePairing).where(ScalePairing.code == code, ScalePairing.status == "pending")
                  .order_by(ScalePairing.id.desc()))
    if not p:
        raise ValueError("Geen weegschaal gevonden met deze code. Controleer de code op het scherm van de weegschaal "
                         "en of die in hetzelfde netwerk staat.")
    sc = db.scalar(select(Scale).where(Scale.device_id == p.device_id))
    if sc and sc.token_id:   # opnieuw koppelen: oud token intrekken
        old = db.get(ApiToken, sc.token_id)
        if old:
            db.delete(old)
    if not sc:
        key = "fvscale-" + "".join(c for c in p.device_id.lower() if c.isalnum())[-8:]
        if db.scalar(select(Scale).where(Scale.key == key)):
            key = f"{key}-{secrets.token_hex(2)}"
        sc = Scale(key=key, kind="fvscale", device_id=p.device_id)
        db.add(sc)
    sc.name = (name or p.name or "FV Scale")[:120]
    sc.kind = "fvscale"
    sc.firmware, sc.model, sc.ip = p.firmware, p.model, p.ip
    sc.paired_at = utcnow()
    raw, h, prefix = new_api_token()
    t = ApiToken(name=f"Weegschaal {sc.name}", role="editor", token_hash=h, prefix=prefix)
    db.add(t)
    db.flush()
    sc.token_id = t.id
    p.status = "approved"
    p.token_plain = raw
    p.approved_by = by
    p.scale_id = sc.id
    p.expires_at = utcnow() + timedelta(minutes=5)   # weegschaal moet het token nu ophalen
    db.commit()
    events.scale_changed(sc.key)
    events.publish_event("scale_paired", scale=sc.key, name=sc.name, by=by)
    return sc


def claim(db: Session, device_id: str, code: str) -> dict:
    """Door de weegschaal: status van het verzoek; bij 'approved' eenmalig het token."""
    expire_old(db)
    code = normalize_code(code)
    p = db.scalar(select(ScalePairing).where(ScalePairing.device_id == device_id, ScalePairing.code == code)
                  .order_by(ScalePairing.id.desc()))
    if not p:
        return {"status": "unknown"}
    if p.status == "approved" and p.token_plain:
        sc = db.get(Scale, p.scale_id)
        token = p.token_plain
        p.token_plain = None
        p.status = "claimed"
        db.commit()
        return {"status": "approved", "token": token, "scale": {"id": sc.id, "key": sc.key, "name": sc.name},
                "api": "/api/scale/v1", "ws": "/api/scale/v1/ws"}
    return {"status": p.status}


def unpair(db: Session, sc: Scale) -> None:
    if sc.token_id:
        t = db.get(ApiToken, sc.token_id)
        if t:
            db.delete(t)
    db.delete(sc)
    db.commit()
    hub.send(sc.id, {"type": "unpaired"})


def scale_for_token(db: Session, token_id: int | None) -> Scale | None:
    if not token_id:
        return None
    return db.scalar(select(Scale).where(Scale.token_id == token_id))


def make_code() -> str:
    return "".join(secrets.choice(PAIR_CODE_CHARS) for _ in range(6))
