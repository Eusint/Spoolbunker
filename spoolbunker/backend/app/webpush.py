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


def _jwt(endpoint: str, priv_b64: str) -> str:
    ec, hashes, _s, decode_dss_signature, _a = _crypto()
    u = urlparse(endpoint)
    header = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    claims = b64u(json.dumps({"aud": f"{u.scheme}://{u.netloc}", "exp": int(time.time()) + 12 * 3600,
                              "sub": appsettings.get("push_contact") or "mailto:admin@spoolbunker.local"},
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


def send_one(sub: PushSubscription, data: dict, ttl: int = 86400) -> int:
    priv, pub = vapid_keys()
    body = encrypt(json.dumps(data, default=str).encode(), sub.p256dh, sub.auth)
    req = urllib.request.Request(sub.endpoint, data=body, method="POST", headers={
        "TTL": str(ttl), "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
        "Urgency": "high" if data.get("level") == "warn" else "normal",
        "Authorization": f"vapid t={_jwt(sub.endpoint, priv)}, k={pub}"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception as e:  # noqa: BLE001
        log.debug("Push naar %s mislukt: %s", sub.endpoint[:40], e)
        return 0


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
