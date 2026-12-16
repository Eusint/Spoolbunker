"""Licentie: ondertekende code (Ed25519) die de app vrijgeeft.

Code: SB1.<payload>.<handtekening>  (base64url). Payload (JSON):
  v   formaat (1)          id  licentienummer      to  naam koper     em  e-mail (optioneel)
  plan pakketnaam          f   functies (["*"] = alles)
  iat uitgiftedatum        exp vervaldatum JJJJ-MM-DD of null (levenslang)
  n   aantal installaties (informatief; wordt door de licentieserver afgedwongen)

Offline te controleren met de publieke sleutel hieronder. Eens per maand (als er een licentieserver
is ingesteld) wordt online gecontroleerd of de code niet is ingetrokken; zonder verbinding blijft hij werken.
"""
import base64
import json
import logging
import os
import threading
import time
import uuid
from datetime import date, datetime, timedelta

from . import appsettings, ed25519
from .version import __version__

log = logging.getLogger("license")

PUBLIC_KEY = bytes.fromhex("3193fcf32f5231a49650bbb78f3037964f968a01ab0f90bc6460f505a3c74de7")
PREFIX = "SB1"
GRACE_DAYS = 7          # na de vervaldatum nog zo lang bruikbaar (met waarschuwing)
WARN_DAYS = 14          # zo lang van tevoren waarschuwen
ONLINE_EVERY_DAYS = 30
OFFLINE_MAX_DAYS = 90   # (voor later) zo lang mag de online controle mislukken
PLAN_NL = {"maand": "Maandlicentie", "jaar": "Jaarlicentie", "levenslang": "Levenslang", "proef": "Proeflicentie"}

_lock = threading.Lock()
_cache: dict | None = None


class LicenseError(Exception):
    pass


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def clean(code: str) -> str:
    return "".join((code or "").split())


def parse(code: str) -> dict:
    """Controleert de handtekening en geeft de inhoud terug."""
    c = clean(code)
    parts = c.split(".")
    if len(parts) != 3 or parts[0] != PREFIX:
        raise LicenseError("Dit is geen SpoolBunker-licentiecode")
    try:
        body, sig = _b64d(parts[1]), _b64d(parts[2])
    except (ValueError, TypeError) as e:
        raise LicenseError("De code is niet compleet of bevat een typfout") from e
    if not ed25519.verify(PUBLIC_KEY, f"{parts[0]}.{parts[1]}".encode(), sig):
        raise LicenseError("De code is ongeldig (handtekening klopt niet). Controleer of je hem helemaal hebt gekopieerd.")
    try:
        data = json.loads(body)
    except ValueError as e:
        raise LicenseError("De code is beschadigd") from e
    if data.get("v") != 1:
        raise LicenseError("Deze code is voor een nieuwere versie van SpoolBunker")
    return data


def _state() -> dict:
    s = appsettings.get("license_state") or {}
    return json.loads(json.dumps(s)) if isinstance(s, dict) else {}   # kopie: de cache niet zelf wijzigen


def _save_state(**kw) -> None:
    s = _state()
    s.update(kw)
    appsettings.update({"license_state": s}, internal=True)
    invalidate()


def install_id() -> str:
    s = _state()
    if not s.get("install_id"):
        _save_state(install_id=uuid.uuid4().hex)
        s = _state()
    return s["install_id"]


def current_code() -> str:
    return clean(appsettings.get("license_code") or os.getenv("SB_LICENSE", ""))


def invalidate() -> None:
    global _cache
    with _lock:
        _cache = None


def status() -> dict:
    global _cache
    with _lock:
        if _cache and _cache["_at"] > time.time() - 300:
            return _cache
    code = current_code()
    out = {"valid": False, "active": False, "reason": "geen", "message": "Er is nog geen licentiecode ingevoerd."}
    if code:
        try:
            d = parse(code)
            st = _state()
            exp = date.fromisoformat(d["exp"]) if d.get("exp") else None
            today = date.today()
            days = (exp - today).days if exp else None
            out = {"valid": True, "active": True, "reason": "ok", "message": "",
                   "id": d.get("id"), "holder": d.get("to"), "email": d.get("em"), "plan": d.get("plan"),
                   "plan_nl": PLAN_NL.get(d.get("plan"), (d.get("plan") or "Licentie").capitalize()),
                   "features": d.get("f") or ["*"], "issued": d.get("iat"), "expires": d.get("exp"),
                   "days_left": days, "installs": d.get("n"),
                   "expiring": days is not None and 0 <= days <= WARN_DAYS,
                   "last_online": st.get("last_online"), "online_message": st.get("online_message")}
            if st.get("revoked_id") == d.get("id"):
                out.update(valid=False, active=False, reason="ingetrokken",
                           message="Deze licentie is ingetrokken. Neem contact op voor een nieuwe code.")
            elif days is not None and days < 0:
                if -days <= GRACE_DAYS:
                    out.update(reason="verlopen_coulance", expiring=True,
                               message=f"Je licentie is verlopen. Nog {GRACE_DAYS + days} dag(en) bruikbaar; verleng hem op tijd.")
                else:
                    out.update(valid=False, active=False, reason="verlopen",
                               message=f"Je licentie is verlopen op {exp.strftime('%d-%m-%Y')}. Voer een nieuwe code in.")
        except LicenseError as e:
            out = {"valid": False, "active": False, "reason": "ongeldig", "message": str(e)}
    out["install_id"] = install_id()
    out["_at"] = time.time()
    with _lock:
        _cache = out
    return out


def public_status() -> dict:
    return {k: v for k, v in status().items() if not k.startswith("_")}


def is_valid() -> bool:
    return status()["valid"]


def has(feature: str) -> bool:
    s = status()
    return s["valid"] and ("*" in s.get("features", []) or feature in s.get("features", []))


def activate(code: str) -> dict:
    d = parse(code)   # gooit LicenseError
    if d.get("exp") and (date.fromisoformat(d["exp"]) - date.today()).days < -GRACE_DAYS:
        raise LicenseError(f"Deze code is verlopen op {d['exp']}")
    st = _state()
    if st.get("revoked_id") == d.get("id"):
        raise LicenseError("Deze licentie is ingetrokken")
    appsettings.update({"license_code": clean(code)}, internal=True)
    invalidate()
    threading.Thread(target=online_check, kwargs={"force": True}, daemon=True).start()
    return public_status()


def remove() -> None:
    appsettings.update({"license_code": ""}, internal=True)
    invalidate()


def online_check(force: bool = False) -> dict | None:
    """Vraagt de licentieserver (indien ingesteld) of de code nog geldig is. Mislukt dit, dan verandert er niets."""
    url = (appsettings.get("license_server_url") or os.getenv("SB_LICENSE_SERVER", "")).strip().rstrip("/")
    code = current_code()
    if not url or not code:
        return None
    st = _state()
    last = st.get("last_online")
    if not force and last and datetime.fromisoformat(last) > datetime.now() - timedelta(days=ONLINE_EVERY_DAYS):
        return None
    tried = st.get("last_try")
    if not force and tried and datetime.fromisoformat(tried) > datetime.now() - timedelta(hours=6):
        return None
    try:
        import urllib.request
        d = parse(code)
        req = urllib.request.Request(f"{url}/v1/check", method="POST", headers={"Content-Type": "application/json"},
                                     data=json.dumps({"id": d.get("id"), "install": install_id(),
                                                      "version": __version__}).encode())
        with urllib.request.urlopen(req, timeout=15) as r:
            res = json.loads(r.read() or b"{}")
    except Exception as e:  # noqa: BLE001 - offline blijft gewoon werken
        log.info("Online licentiecontrole niet gelukt: %s", e)
        _save_state(last_try=datetime.now().isoformat(timespec="seconds"))
        return None
    upd = {"last_online": datetime.now().isoformat(timespec="seconds"), "online_message": res.get("message")}
    if res.get("revoked"):
        upd["revoked_id"] = d.get("id")
    elif res.get("code"):      # server kan een verlengde code meesturen
        try:
            parse(res["code"])
            appsettings.update({"license_code": clean(res["code"])}, internal=True)
        except LicenseError:
            pass
    _save_state(**upd)
    return res


def make_code(sk: bytes, payload: dict) -> str:
    """Alleen voor de generator en tests (met de privésleutel)."""
    body = _b64e(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode())
    signed = f"{PREFIX}.{body}"
    return f"{signed}.{_b64e(ed25519.sign(sk, signed.encode()))}"
