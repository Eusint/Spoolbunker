"""Login, sessietokens en API-tokens. Alleen standaardbibliotheek (scrypt + HMAC)."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .db import get_db
from .models import ApiToken, User, utcnow

ROLE_LEVEL = {"viewer": 1, "editor": 2, "admin": 3}


# ---------- wachtwoorden ----------
def hash_password(password: str) -> str:
    salt = os.urandom(16)
    h = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${h.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_hex, h_hex = stored.split("$")
        h = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(h.hex(), h_hex)
    except Exception:
        return False


# ---------- sessietokens (ondertekend, stateless) ----------
def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def create_session_token(user: User) -> str:
    payload = {"uid": user.id, "exp": int(time.time()) + settings.token_hours * 3600,
               "pw": user.password_hash[-8:]}  # wachtwoord wijzigen = oude sessies ongeldig
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    sig = _b64(hmac.new(settings.secret_key.encode(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def _decode_session_token(token: str) -> dict | None:
    try:
        body, sig = token.split(".")
        expected = _b64(hmac.new(settings.secret_key.encode(), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected):
            return None
        payload = json.loads(_unb64(body))
        if payload.get("exp", 0) < time.time():
            return None
        return payload
    except Exception:
        return None


# ---------- API-tokens ----------
def new_api_token() -> tuple[str, str, str]:
    raw = "fv_" + secrets.token_urlsafe(32)
    return raw, hashlib.sha256(raw.encode()).hexdigest(), raw[:10]


# ---------- dependencies ----------
@dataclass
class Principal:
    name: str
    role: str
    user_id: int | None = None
    is_token: bool = False
    token_id: int | None = None
    via_ingress: bool = False

    def can(self, role: str) -> bool:
        return ROLE_LEVEL.get(self.role, 0) >= ROLE_LEVEL[role]


def token_from_headers(headers, query=None) -> str | None:
    auth = headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return headers.get("x-api-key") or (query.get("token") if query is not None else None)


def api_token_lookup(db: Session, token: str | None):
    if not token or not token.startswith("fv_"):
        return None
    return db.scalar(select(ApiToken).where(ApiToken.token_hash == hashlib.sha256(token.encode()).hexdigest()))


def _extract_token(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return request.headers.get("x-api-key") or request.cookies.get("fv_session")


def _unique_username(db: Session, name: str) -> str:
    base = "".join(ch for ch in name.lower() if ch.isalnum() or ch in "._-")[:50] or "ha-gebruiker"
    cand, n = base, 1
    while db.scalar(select(User).where(User.username == cand)):
        n += 1
        cand = f"{base}-ha{n if n > 2 else ''}"
    return cand


def ingress_principal(request: Request, db: Session) -> Principal | None:
    """Home Assistant-app: verzoeken via ingress komen van de Supervisor (172.30.32.2) en dragen de
    ingelogde HA-gebruiker mee. Die wordt automatisch gekoppeld aan (of aangemaakt als) app-gebruiker."""
    if not settings.ha_mode or not request.client or request.client.host != settings.ha_ingress_peer:
        return None
    uid = request.headers.get("x-remote-user-id")
    if not uid:
        return None
    name = request.headers.get("x-remote-user-name") or uid[:12]
    display = request.headers.get("x-remote-user-display-name") or name
    is_admin = name.lower() in settings.ha_admins
    user = db.scalar(select(User).where(User.ha_user_id == uid))
    if not user:
        if not settings.ha_admins:   # geen beheerders opgegeven: eerste HA-gebruiker wordt beheerder
            is_admin = not db.scalar(select(User).where(User.ha_user_id.is_not(None), User.role == "admin"))
        role = "admin" if is_admin else (settings.ha_default_role if settings.ha_default_role in ROLE_LEVEL else "editor")
        user = User(username=_unique_username(db, name), display_name=display, role=role, ha_user_id=uid,
                    password_hash=hash_password(secrets.token_urlsafe(24)))
        db.add(user)
        db.commit()
        db.refresh(user)
    elif is_admin and user.role != "admin":
        user.role = "admin"
        db.commit()
    if not user.active:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Je account is uitgeschakeld in SpoolBunker")
    return Principal(name=user.display_name or user.username, role=user.role, user_id=user.id, via_ingress=True)


def get_principal(request: Request, db: Session = Depends(get_db)) -> Principal:
    p = _principal(request, db)
    request.state.principal = p      # voor het logboek
    return p


def _principal(request: Request, db: Session) -> Principal:
    p = ingress_principal(request, db)
    if p:
        return p
    token = _extract_token(request)
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Niet ingelogd")
    if token.startswith("fv_"):
        h = hashlib.sha256(token.encode()).hexdigest()
        t = db.scalar(select(ApiToken).where(ApiToken.token_hash == h))
        if not t:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Ongeldig API-token")
        if t.role == "monitor":   # sleutel van een SpoolBunker Monitor: alleen geldig op /api/monitor/v1
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Deze sleutel is alleen voor een monitor")
        t.last_used_at = utcnow()
        db.commit()
        return Principal(name=f"token:{t.name}", role=t.role, is_token=True, token_id=t.id)
    payload = _decode_session_token(token)
    if not payload:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sessie verlopen")
    user = db.get(User, payload["uid"])
    if not user or not user.active or user.password_hash[-8:] != payload.get("pw"):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sessie ongeldig")
    return Principal(name=user.display_name or user.username, role=user.role, user_id=user.id)


def require(role: str):
    def dep(p: Principal = Depends(get_principal)) -> Principal:
        if not p.can(role):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "Onvoldoende rechten")
        return p
    return dep
