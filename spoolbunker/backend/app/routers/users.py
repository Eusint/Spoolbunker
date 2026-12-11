from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..auth import (Principal, create_session_token, get_principal, hash_password, new_api_token,
                    require, verify_password)
from ..db import get_db
from ..models import ApiToken, User
import json

from pydantic import BaseModel

from .. import appsettings, audit, security
from ..schemas import LoginIn, PasswordChangeIn, PrefsIn, TokenIn, UserIn

router = APIRouter(prefix="/api", tags=["gebruikers"])


def _prefs(u: User) -> dict:
    try:
        d = json.loads(u.prefs or "{}")
        return d if isinstance(d, dict) else {}
    except ValueError:
        return {}


def user_out(u: User) -> dict:
    try:
        muted = json.loads(u.notify_muted or "[]")
    except ValueError:
        muted = []
    return {"id": u.id, "username": u.username, "display_name": u.display_name, "role": u.role,
            "active": u.active, "notify_inapp": u.notify_inapp, "notify_muted": muted,
            "ha_linked": bool(u.ha_user_id), "totp_enabled": bool(u.totp_enabled),
            "recovery_left": len(json.loads(u.recovery_codes or "[]")) if u.totp_enabled else 0,
            "prefs": _prefs(u),
            "created_at": u.created_at.isoformat() if u.created_at else None}


@router.post("/auth/login")
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    key = f"login:{request.client.host if request.client else '?'}:{body.username.strip().lower()}"
    if security.throttled(key, limit=10):
        raise HTTPException(429, "Te veel pogingen, probeer het over 5 minuten opnieuw")
    u = db.scalar(select(User).where(func.lower(User.username) == body.username.strip().lower()))
    if not u or not u.active or not verify_password(body.password, u.password_hash):
        security.fail(key)
        raise HTTPException(401, "Onjuiste gebruikersnaam of wachtwoord")
    if u.totp_enabled:
        return {"need_2fa": True, "ticket": security.make_ticket(u.id)}
    token = create_session_token(u)
    response.set_cookie("fv_session", token, httponly=True, samesite="lax", max_age=30 * 86400)
    return {"token": token, "user": user_out(u)}


class TwoFaLoginIn(BaseModel):
    ticket: str
    code: str


class CodeIn(BaseModel):
    code: str = ""
    password: str = ""


@router.post("/auth/login/2fa")
def login_2fa(body: TwoFaLoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    uid = security.read_ticket(body.ticket)
    if not uid:
        raise HTTPException(401, "Inlogpoging verlopen, log opnieuw in")
    key = f"2fa:{uid}"
    if security.throttled(key):
        raise HTTPException(429, "Te veel foute codes, probeer het over 5 minuten opnieuw")
    u = db.get(User, uid)
    if not u or not u.active or not u.totp_enabled:
        raise HTTPException(401, "Onbekende gebruiker")
    ok = security.verify_totp(u.totp_secret, body.code)
    used_recovery = False
    if not ok:
        rest = security.use_recovery_code(u.recovery_codes, body.code)
        if rest is not None:
            u.recovery_codes, ok, used_recovery = rest, True, True
            db.commit()
    if not ok:
        security.fail(key)
        raise HTTPException(401, "Code klopt niet")
    token = create_session_token(u)
    response.set_cookie("fv_session", token, httponly=True, samesite="lax", max_age=30 * 86400)
    audit.log(db, u.display_name or u.username, "ingelogd", "user", u.id, u.username,
              "met herstelcode" if used_recovery else "met 2FA")
    return {"token": token, "user": user_out(u), "used_recovery": used_recovery}


@router.post("/auth/2fa/setup")
def twofa_setup(p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    u = db.get(User, p.user_id) if p.user_id else None
    if not u:
        raise HTTPException(400, "Alleen voor gebruikers")
    if u.totp_enabled:
        raise HTTPException(400, "2FA staat al aan")
    u.totp_secret = security.new_secret()
    db.commit()
    uri = security.otpauth_uri(u.totp_secret, u.username)
    return {"secret": u.totp_secret, "uri": uri, "qr_svg": security.qr_svg(uri)}


@router.post("/auth/2fa/enable")
def twofa_enable(body: CodeIn, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    u = db.get(User, p.user_id) if p.user_id else None
    if not u or not u.totp_secret:
        raise HTTPException(400, "Start eerst het instellen")
    if not security.verify_totp(u.totp_secret, body.code):
        raise HTTPException(400, "Code klopt niet. Controleer de tijd op je telefoon en probeer opnieuw")
    codes, hashed = security.new_recovery_codes()
    u.totp_enabled, u.recovery_codes = True, hashed
    db.commit()
    audit.log(db, p.name, "2FA aangezet", "user", u.id, u.username)
    return {"ok": True, "recovery_codes": codes}


@router.post("/auth/2fa/disable")
def twofa_disable(body: CodeIn, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    u = db.get(User, p.user_id) if p.user_id else None
    if not u or not u.totp_enabled:
        raise HTTPException(400, "2FA staat niet aan")
    if not (security.verify_totp(u.totp_secret, body.code) or (body.password and verify_password(body.password, u.password_hash))):
        raise HTTPException(400, "Vul een geldige code of je wachtwoord in")
    u.totp_enabled, u.totp_secret, u.recovery_codes = False, None, "[]"
    db.commit()
    audit.log(db, p.name, "2FA uitgezet", "user", u.id, u.username)
    return {"ok": True}


@router.post("/auth/2fa/recovery")
def twofa_recovery(body: CodeIn, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    u = db.get(User, p.user_id) if p.user_id else None
    if not u or not u.totp_enabled or not security.verify_totp(u.totp_secret, body.code):
        raise HTTPException(400, "Vul een geldige code uit je authenticator-app in")
    codes, hashed = security.new_recovery_codes()
    u.recovery_codes = hashed
    db.commit()
    return {"recovery_codes": codes}


@router.post("/users/{uid}/2fa/reset")
def twofa_reset(uid: int, p: Principal = Depends(require("admin")), db: Session = Depends(get_db)):
    u = db.get(User, uid)
    if not u:
        raise HTTPException(404, "Gebruiker niet gevonden")
    u.totp_enabled, u.totp_secret, u.recovery_codes = False, None, "[]"
    db.commit()
    audit.log(db, p.name, "2FA gereset", "user", u.id, u.username)
    return {"ok": True}


@router.post("/auth/logout")
def logout(response: Response):
    response.delete_cookie("fv_session")
    return {"ok": True}


class ViewPrefIn(BaseModel):
    key: str
    value: dict | list | str | int | float | bool | None = None


@router.put("/auth/me/view")
def set_view_pref(body: ViewPrefIn, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Persoonlijke voorkeuren (bijv. indeling van het overzicht). Per gebruiker, op elk apparaat gelijk."""
    if not p.user_id:
        raise HTTPException(400, "Alleen voor gebruikers met een account")
    if not body.key.isidentifier() or len(body.key) > 40:
        raise HTTPException(400, "Ongeldige sleutel")
    u = db.get(User, p.user_id)
    d = _prefs(u)
    if body.value is None:
        d.pop(body.key, None)
    else:
        d[body.key] = body.value
    raw = json.dumps(d)
    if len(raw) > 20000:
        raise HTTPException(400, "Te veel voorkeuren")
    u.prefs = raw
    db.commit()
    return d


@router.get("/auth/me")
def me(p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    if p.user_id:
        return user_out(db.get(User, p.user_id))
    return {"id": None, "username": p.name, "display_name": p.name, "role": p.role,
            "notify_inapp": False, "notify_muted": []}


@router.put("/auth/preferences")
def set_prefs(body: PrefsIn, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    """Persoonlijke meldingsinstellingen: wel/geen meldingen in de app en welke soorten."""
    if not p.user_id:
        raise HTTPException(400, "Alleen voor gebruikers")
    u = db.get(User, p.user_id)
    u.notify_inapp = body.notify_inapp
    u.notify_muted = json.dumps(sorted(set(body.notify_muted) & set(appsettings.NOTIFY_TYPES)))
    db.commit()
    return user_out(u)


@router.post("/auth/password")
def change_password(body: PasswordChangeIn, p: Principal = Depends(get_principal), db: Session = Depends(get_db)):
    if not p.user_id:
        raise HTTPException(400, "Alleen voor gebruikers")
    u = db.get(User, p.user_id)
    if not p.via_ingress and not verify_password(body.current_password or "", u.password_hash):
        raise HTTPException(400, "Huidig wachtwoord klopt niet")
    u.password_hash = hash_password(body.new_password)
    db.commit()
    return {"token": create_session_token(u)}


# ---------------- gebruikersbeheer (admin)
@router.get("/users")
def list_users(_: Principal = Depends(require("admin")), db: Session = Depends(get_db)):
    return [user_out(u) for u in db.scalars(select(User).order_by(User.username))]


@router.post("/users")
def create_user(body: UserIn, _: Principal = Depends(require("admin")), db: Session = Depends(get_db)):
    if not body.password:
        raise HTTPException(400, "Wachtwoord verplicht (min. 8 tekens)")
    if db.scalar(select(User).where(func.lower(User.username) == body.username.lower())):
        raise HTTPException(400, "Gebruikersnaam bestaat al")
    u = User(username=body.username.strip(), display_name=body.display_name, role=body.role,
             active=body.active, password_hash=hash_password(body.password),
             notify_muted=json.dumps(appsettings.get("notify_default_muted") or []))
    db.add(u)
    db.commit()
    return user_out(u)


@router.put("/users/{uid}")
def update_user(uid: int, body: UserIn, p: Principal = Depends(require("admin")), db: Session = Depends(get_db)):
    u = db.get(User, uid) or _404()
    if u.id == p.user_id and (body.role != "admin" or not body.active):
        raise HTTPException(400, "Je kunt jezelf niet degraderen of uitschakelen")
    u.username, u.display_name, u.role, u.active = body.username.strip(), body.display_name, body.role, body.active
    if body.password:
        u.password_hash = hash_password(body.password)
    db.commit()
    return user_out(u)


@router.delete("/users/{uid}")
def delete_user(uid: int, p: Principal = Depends(require("admin")), db: Session = Depends(get_db)):
    u = db.get(User, uid) or _404()
    if u.id == p.user_id:
        raise HTTPException(400, "Je kunt jezelf niet verwijderen")
    db.delete(u)
    db.commit()
    return {"ok": True}


# ---------------- API-tokens (Home Assistant, ESP, scripts)
@router.get("/tokens")
def list_tokens(_: Principal = Depends(require("admin")), db: Session = Depends(get_db)):
    return [{"id": t.id, "name": t.name, "role": t.role, "prefix": t.prefix,
             "created_at": t.created_at.isoformat() if t.created_at else None,
             "last_used_at": t.last_used_at.isoformat() if t.last_used_at else None}
            for t in db.scalars(select(ApiToken).order_by(ApiToken.id))]


@router.post("/tokens")
def create_token(body: TokenIn, _: Principal = Depends(require("admin")), db: Session = Depends(get_db)):
    raw, h, prefix = new_api_token()
    t = ApiToken(name=body.name, role=body.role, token_hash=h, prefix=prefix)
    db.add(t)
    db.commit()
    return {"id": t.id, "name": t.name, "role": t.role, "token": raw,
            "warning": "Dit token wordt maar één keer getoond."}


@router.delete("/tokens/{tid}")
def delete_token(tid: int, _: Principal = Depends(require("admin")), db: Session = Depends(get_db)):
    t = db.get(ApiToken, tid) or _404()
    db.delete(t)
    db.commit()
    return {"ok": True}


def _404():
    raise HTTPException(404, "Niet gevonden")
