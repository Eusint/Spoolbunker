"""Inloggen in twee stappen (TOTP, RFC 6238) en herstelcodes. Alleen standaardbibliotheek."""
import base64
import hashlib
import hmac
import json
import secrets
import struct
import time
from urllib.parse import quote

from .auth import _b64, _unb64
from .config import settings

ISSUER = "SpoolBunker"
_fails: dict[str, list[float]] = {}


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _code(secret: str, counter: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = digest[-1] & 0x0F
    return f"{(struct.unpack('>I', digest[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def totp_now(secret: str, at: float | None = None) -> str:
    return _code(secret, int((at or time.time()) // 30))


def verify_totp(secret: str | None, code: str, window: int = 1) -> bool:
    code = "".join(ch for ch in (code or "") if ch.isdigit())
    if not secret or len(code) != 6:
        return False
    now = int(time.time() // 30)
    return any(hmac.compare_digest(_code(secret, now + d), code) for d in range(-window, window + 1))


def otpauth_uri(secret: str, account: str) -> str:
    return (f"otpauth://totp/{quote(ISSUER)}:{quote(account)}?secret={secret}"
            f"&issuer={quote(ISSUER)}&algorithm=SHA1&digits=6&period=30")


def qr_svg(data: str) -> str | None:
    try:
        import io

        import segno
        buf = io.BytesIO()
        segno.make(data, error="m").save(buf, kind="svg", scale=5, border=2, dark="#111", light="#fff", xmldecl=False)
        return buf.getvalue().decode()
    except Exception:   # noqa: BLE001 - zonder segno: alleen de geheime sleutel tonen
        return None


def new_recovery_codes(n: int = 10) -> tuple[list[str], str]:
    codes = [f"{secrets.token_hex(2)}-{secrets.token_hex(2)}-{secrets.token_hex(2)}" for _ in range(n)]
    return codes, json.dumps([hashlib.sha256(c.encode()).hexdigest() for c in codes])


def use_recovery_code(stored: str, code: str) -> str | None:
    """Geeft de nieuwe lijst terug als de code klopte (en verbruikt hem), anders None."""
    c = (code or "").strip().lower().replace(" ", "")
    if len(c) == 12 and "-" not in c:
        c = f"{c[:4]}-{c[4:8]}-{c[8:]}"
    h = hashlib.sha256(c.encode()).hexdigest()
    try:
        hashes = json.loads(stored or "[]")
    except ValueError:
        return None
    if h not in hashes:
        return None
    hashes.remove(h)
    return json.dumps(hashes)


# ---------- korte 'ticket' tussen wachtwoord en code ----------
def make_ticket(uid: int) -> str:
    body = _b64(json.dumps({"uid": uid, "t": "2fa", "exp": int(time.time()) + 300}, separators=(",", ":")).encode())
    sig = _b64(hmac.new(settings.secret_key.encode(), b"2fa." + body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def read_ticket(ticket: str) -> int | None:
    try:
        body, sig = ticket.split(".")
        expect = _b64(hmac.new(settings.secret_key.encode(), b"2fa." + body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expect):
            return None
        p = json.loads(_unb64(body))
        return int(p["uid"]) if p.get("t") == "2fa" and p.get("exp", 0) > time.time() else None
    except Exception:   # noqa: BLE001
        return None


def throttled(key: str, limit: int = 6, per: float = 300) -> bool:
    now = time.time()
    hits = [t for t in _fails.get(key, []) if now - t < per]
    _fails[key] = hits
    return len(hits) >= limit


def fail(key: str) -> None:
    _fails.setdefault(key, []).append(time.time())
