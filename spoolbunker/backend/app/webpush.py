"""Pushmeldingen naar telefoon/computer (Web Push, RFC 8030/8291/8292) zonder externe dienst.

- VAPID-sleutels (P-256) worden bij het eerste gebruik gemaakt en in de instellingen bewaard.
- Berichten worden versleuteld met aes128gcm (RFC 8291) zodat alleen het toestel ze kan lezen.
- Werkt met Chrome/Edge/Firefox en Safari (iPhone: PWA op het beginscherm, iOS 16.4+).
"""
import base64
import hashlib
import hmac
import json
import logging
import os
import struct
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

from sqlalchemy import select

from . import appsettings
from .db import SessionLocal
from .models import PushSubscription, User, utcnow

log = logging.getLogger("push")


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _crypto():
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    return ec, hashes, serialization, decode_dss_signature, AESGCM


def available() -> bool:
    try:
        _crypto()
        return True
    except ImportError:
        return False


def vapid_keys() -> tuple[str, str]:
    priv, pub = appsettings.get("push_vapid_private"), appsettings.get("push_vapid_public")
    if priv and pub:
        return priv, pub
    ec, _h, serialization, _d, _a = _crypto()
    key = ec.generate_private_key(ec.SECP256R1())
    priv = b64u(key.private_numbers().private_value.to_bytes(32, "big"))
    pub = b64u(key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint))
    appsettings.update({"push_vapid_private": priv, "push_vapid_public": pub})
    return priv, pub


def _private_key(priv_b64: str):
    ec, *_ = _crypto()
    return ec.derive_private_key(int.from_bytes(unb64u(priv_b64), "big"), ec.SECP256R1())


def _contact() -> str:
    """'sub' in de VAPID-token. Apple (iPhone) weigert alles wat niet op een echt mailto:/https:-adres lijkt
    (zoals @...local of localhost): dan komt er 403 BadJwtToken terug."""
    c = (appsettings.get("push_contact") or "").strip()
    bad = (not c or ".local" in c or "localhost" in c or not (c.startswith("mailto:") and "@" in c or c.startswith("https://")))
    if not bad:
        return c
    pub = (appsettings.get("public_url") or "").strip().rstrip("/")
    host = urlparse(pub).hostname or ""
    if pub.startswith("https://") and host and "." in host and not host.endswith(".local"):
        return pub
    return "mailto:push@spoolbunker.app"


def _jwt(endpoint: str, priv_b64: str) -> str:
    ec, hashes, _s, decode_dss_signature, _a = _crypto()
    u = urlparse(endpoint)
    header = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    # max. 24 uur volgens de standaard; Apple is strenger, 1 uur werkt overal
    claims = b64u(json.dumps({"aud": f"{u.scheme}://{u.netloc}", "exp": int(time.time()) + 3600, "sub": _contact()},
                             separators=(",", ":")).encode())
    signing = f"{header}.{claims}".encode()
    der = _private_key(priv_b64).sign(signing, ec.ECDSA(hashes.SHA256()))
    r, s = decode_dss_signature(der)
    return f"{header}.{claims}.{b64u(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))}"


def _hmac(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()


def encrypt(payload: bytes, p256dh: str, auth: str) -> bytes:
    """aes128gcm volgens RFC 8291."""
    ec, _h, serialization, _d, AESGCM = _crypto()
    ua_public = unb64u(p256dh)
    auth_secret = unb64u(auth)
    as_key = ec.generate_private_key(ec.SECP256R1())
    as_public = as_key.public_key().public_bytes(serialization.Encoding.X962,
                                                 serialization.PublicFormat.UncompressedPoint)
    ua_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
    shared = as_key.exchange(ec.ECDH(), ua_key)
    prk_key = _hmac(auth_secret, shared)
    ikm = _hmac(prk_key, b"WebPush: info\x00" + ua_public + as_public + b"\x01")
    salt = os.urandom(16)
    prk = _hmac(salt, ikm)
    cek = _hmac(prk, b"Content-Encoding: aes128gcm\x00\x01")[:16]
    nonce = _hmac(prk, b"Content-Encoding: nonce\x00\x01")[:12]
    ciphertext = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
    return salt + struct.pack(">I", 4096) + bytes([len(as_public)]) + as_public + ciphertext


def service_name(endpoint: str) -> str:
    h = urlparse(endpoint).hostname or ""
    if "apple.com" in h:
        return "Apple (iPhone/iPad/Mac)"
    if "googleapis.com" in h:
        return "Google (Chrome/Android/Edge)"
    if "mozilla" in h:
        return "Mozilla (Firefox)"
    if "windows.com" in h or "notify.windows" in h:
        return "Microsoft (Edge)"
    return h or "onbekend"


def explain(code: int, reason: str, endpoint: str) -> str:
    svc = service_name(endpoint)
    if 200 <= code < 300:
        return f"Verstuurd via {svc}"
    if code == -1:
        return "De server mist het onderdeel 'cryptography' om pushberichten te versleutelen. Werk SpoolBunker bij of herstart de add-on."
    if code == 0:
        return (f"De server kan {svc} niet bereiken ({reason}). Controleer of de SpoolBunker-server/container internet heeft "
                "(uitgaand verkeer naar poort 443, DNS).")
    if code in (404, 410):
        return "Dit toestel is afgemeld bij de pushdienst. Zet pushmeldingen op dit toestel uit en weer aan."
    if "BadJwtToken" in reason or "VapidPkHashMismatch" in reason or "BadWebPushTopic" in reason:
        return (f"{svc} keurt de ondertekening af ({reason}). Zet pushmeldingen op dit toestel uit en weer aan; "
                "blijft het, stuur dan een melding via Hulp & feedback.")
    if code in (400, 401, 403):
        return (f"{svc} weigert het bericht ({code} {reason}). Meestal hoort het abonnement bij een oude sleutel: "
                "zet pushmeldingen op dit toestel uit en weer aan.")
    if code == 413:
        return "Het bericht is te groot."
    if code == 429:
        return f"{svc} vraagt even te wachten (te veel berichten)."
    return f"{svc} gaf code {code} {reason}".strip()


def send_detail(sub: PushSubscription, data: dict, ttl: int = 86400) -> tuple[int, str]:
    try:
        priv, pub = vapid_keys()
        body = encrypt(json.dumps(data, default=str).encode(), sub.p256dh, sub.auth)
        jwt = _jwt(sub.endpoint, priv)
    except ImportError:
        return -1, "cryptography ontbreekt"
    except Exception as e:  # noqa: BLE001 - kapot abonnement (sleutels)
        log.warning("Push voorbereiden mislukt: %s", e)
        return 400, "ongeldig abonnement"
    req = urllib.request.Request(sub.endpoint, data=body, method="POST", headers={
        "TTL": str(ttl), "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
        "Urgency": "high" if data.get("level") == "warn" else "normal",
        "Authorization": f"vapid t={jwt}, k={pub}"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, ""
    except urllib.error.HTTPError as e:
        try:
            raw = e.read()[:300].decode("utf-8", "replace")
            reason = (json.loads(raw).get("reason") or json.loads(raw).get("message") or raw) if raw.strip().startswith("{") else (raw or e.reason)
        except ValueError:
            reason = str(e.reason)
        log.warning("Push naar %s geweigerd: %s %s", service_name(sub.endpoint), e.code, reason)
        return e.code, str(reason)[:200]
    except Exception as e:  # noqa: BLE001
        log.warning("Push naar %s mislukt: %s", service_name(sub.endpoint), e)
        return 0, str(getattr(e, "reason", e))[:200]


def send_one(sub: PushSubscription, data: dict, ttl: int = 86400) -> int:
    return send_detail(sub, data, ttl)[0]


def _deliver(user_ids: list[int], data: dict) -> None:
    with SessionLocal() as db:
        subs = db.scalars(select(PushSubscription).where(PushSubscription.user_id.in_(user_ids))).all()
        for sub in subs:
            code = send_one(sub, data)
            if code in (404, 410):          # abonnement verlopen of ingetrokken
                db.delete(sub)
            elif 200 <= code < 300:
                sub.last_ok = utcnow()
        db.commit()


def notify_users(ntype: str, data: dict) -> None:
    """Na een nieuwe melding: push naar iedereen die meldingen in de app wil en dit type niet uitzette."""
    if not available():
        return
    try:
        with SessionLocal() as db:
            ids = []
            for u in db.scalars(select(User).where(User.active.is_(True), User.notify_inapp.is_(True))):
                try:
                    muted = set(json.loads(u.notify_muted or "[]"))
                except ValueError:
                    muted = set()
                if ntype not in muted:
                    ids.append(u.id)
            if not ids or not db.scalar(select(PushSubscription.id).where(PushSubscription.user_id.in_(ids)).limit(1)):
                return
        threading.Thread(target=_deliver, args=(ids, data), daemon=True).start()
    except Exception as e:  # noqa: BLE001
        log.warning("Pushmelding niet verstuurd: %s", e)
