"""Ontwikkelaarshub openen vanuit de app.

De browser praat nooit rechtstreeks met de centrale server: deze installatie geeft de pagina en alle verzoeken door
(onder /devhub/ op het eigen adres). Inloggen gaat automatisch met de licentie van deze installatie en de naam van
de ingelogde gebruiker:

1. De app vraagt een eenmalige link aan (POST /api/devhub/ticket, 60 seconden geldig).
2. Het nieuwe tabblad opent devhub/?t=..; deze server vraagt dan bij de centrale server een ontwikkelaarssessie aan
   en bewaart die achter een cookie (alleen geldig voor /devhub).
"""
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from .. import hub
from ..auth import Principal, get_principal

router = APIRouter(tags=["devhub"])
_tickets: dict[str, tuple[str, float]] = {}
_sessions: dict[str, dict] = {}
_lock = threading.Lock()
COOKIE = "sb_devhub"
TTL = 12 * 3600


def _clean() -> None:
    now = time.time()
    with _lock:
        for k in [k for k, v in _tickets.items() if v[1] < now]:
            _tickets.pop(k, None)
        for k in [k for k, v in _sessions.items() if v["exp"] < now]:
            _sessions.pop(k, None)


@router.post("/api/devhub/ticket")
async def ticket(p: Principal = Depends(get_principal)):
    if p.role != "admin":
        raise HTTPException(403, "Alleen beheerders kunnen de ontwikkelaarshub openen")
    d = await run_in_threadpool(hub.perms, True)
    if not d.get("developer"):
        raise HTTPException(403, "Deze licentie is geen ontwikkelaar")
    _clean()
    code = secrets.token_urlsafe(24)
    with _lock:
        _tickets[code] = (p.name, time.time() + 60)
    return {"url": f"devhub/?t={code}"}


def _page(title: str, text: str, status: int = 400) -> HTMLResponse:
    return HTMLResponse(f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>SpoolBunker</title><style>body{{font:16px system-ui,sans-serif;display:grid;place-items:center;min-height:90vh;margin:0;
background:#f3f3f3;color:#111}}@media(prefers-color-scheme:dark){{body{{background:#0b0b0b;color:#f2f2f2}}}}
div{{max-width:420px;padding:24px;text-align:center}}b{{color:#18800C}}</style><div><h2>{title}</h2><p>{text}</p></div>""",
                        status_code=status)


def _https(request: Request) -> bool:
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "").split(",")[0].strip()
    return proto == "https"


@router.get("/devhub", include_in_schema=False)
async def devhub_root():
    return RedirectResponse("devhub/", status_code=307)


@router.api_route("/devhub/{path:path}", methods=["GET", "POST", "PATCH", "PUT", "DELETE"], include_in_schema=False)
async def proxy(path: str, request: Request):
    t = request.query_params.get("t")
    if t and not path and request.method == "GET":
        _clean()
        with _lock:
            entry = _tickets.pop(t, None)
        if not entry:
            return _page("Link verlopen", "Open de <b>Ontwikkelaarshub</b> opnieuw vanuit SpoolBunker.")
        try:
            d = await run_in_threadpool(hub.call, "POST", "/v1/dev/session", {"name": entry[0]}, entry[0], 15)
        except hub.HubError as e:
            return _page("Niet gelukt", str(e), 502 if e.status == 0 else 403)
        sid = secrets.token_urlsafe(32)
        with _lock:
            _sessions[sid] = {"token": d["token"], "name": entry[0], "exp": time.time() + TTL}
        r = RedirectResponse("./", status_code=303)
        # geen pad meegeven: de browser neemt dan de map van dit adres (werkt ook achter Home Assistant-ingress)
        r.set_cookie(COOKIE, sid, max_age=TTL, httponly=True, samesite="lax", secure=_https(request), path=None)
        return r

    sess = _sessions.get(request.cookies.get(COOKIE, ""))
    if sess and sess["exp"] < time.time():
        sess = None
    is_api = path.startswith("api/")
    if is_api and not sess and path not in ("api/version",):
        return JSONResponse({"detail": "Je sessie is verlopen. Open de ontwikkelaarshub opnieuw vanuit SpoolBunker."}, status_code=401)
    if path in ("api/login", "api/logout", "api/password"):   # het beheerwachtwoord wordt nooit via de app gebruikt
        return JSONResponse({"detail": "Niet beschikbaar via de app"}, status_code=404)

    qs = urllib.parse.urlencode([(k, v) for k, v in request.query_params.multi_items() if k != "t"])
    url = hub._addr() + "/beheer" + (f"/{path}" if path else "") + (f"?{qs}" if qs else "")
    body = await request.body() if request.method in ("POST", "PATCH", "PUT") else None
    headers = {"User-Agent": "SpoolBunker-devhub"}
    if request.headers.get("content-type"):
        headers["Content-Type"] = request.headers["content-type"]
    if sess:
        headers["X-SB-Dev"] = sess["token"]

    def fetch():
        req = urllib.request.Request(url, data=body, method=request.method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)
        except (urllib.error.URLError, TimeoutError, OSError):
            return 0, b"", {}

    status, data, h = await run_in_threadpool(fetch)
    if status == 0:
        if is_api:
            return JSONResponse({"detail": "De centrale server is niet bereikbaar"}, status_code=502)
        return _page("Niet bereikbaar", "De ontwikkelaarshub is op dit moment niet bereikbaar. Probeer het later opnieuw.", 502)
    ctype = h.get("Content-Type") or h.get("content-type") or "application/octet-stream"
    if ctype.startswith("text/html"):
        data = data.replace(b"/beheer/", b"./")   # alle verwijzingen relatief: blijft op ons eigen adres
    out = {k: v for k, v in h.items() if k.lower() in ("content-disposition", "cache-control")}
    if ctype.startswith("text/html"):
        out["Cache-Control"] = "no-store"
    return Response(data, status_code=status, media_type=ctype, headers=out)
