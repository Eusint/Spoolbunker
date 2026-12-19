"""Hulp & feedback: meldingen naar de centrale server, en het ontwikkelaarsscherm (alleen voor toegewezen licenties)."""
import base64

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel, Field

from .. import hub
from ..auth import Principal, get_principal, require

router = APIRouter(prefix="/api/feedback", tags=["feedback"])
admin = require("admin")


def _err(e: hub.HubError):
    raise HTTPException(e.status if e.status in (400, 403, 404, 413) else 502, str(e))


@router.get("/me")
async def me(p: Principal = Depends(get_principal)):
    d = await run_in_threadpool(hub.perms, True)   # bij openen van de app altijd actueel
    st = hub.state()
    return {"online": d.get("online", False), "feedback": d.get("feedback", True),
            "developer": bool(d.get("developer")) and p.role == "admin",
            "barcode_lookup": d.get("barcode_lookup"), "barcode_contribute": d.get("barcode_contribute"),
            "next_number": d.get("next_number"), "queued": len(st.get("outbox") or []), "dev_open": st.get("dev_open", 0)}


class TicketIn(BaseModel):
    title: str = Field(min_length=3, max_length=160)
    type: str = "bug"
    severity: str = "normaal"
    description: str = Field(default="", max_length=8000)
    context: dict = {}
    screenshot: str | None = Field(default=None, max_length=9_000_000)


@router.post("")
async def submit(body: TicketIn, p: Principal = Depends(get_principal)):
    if body.screenshot and not body.screenshot.startswith(("data:image/png;base64,", "data:image/jpeg;base64,")):
        raise HTTPException(400, "Ongeldige schermafbeelding")
    payload = {**body.model_dump(), "client_uid": hub.new_client_uid(),
               "context": {**body.context, "user_role": p.role}}
    try:
        return await run_in_threadpool(hub.call, "POST", "/v1/tickets", payload, p.name, 30)
    except hub.HubError as e:
        if e.status == 0:   # offline: bewaren en later versturen
            hub.queue({**payload, "user": p.name})
            return {"queued": True, "title": body.title}
        _err(e)


@router.get("/mine")
async def mine(p: Principal = Depends(get_principal)):
    try:
        return await run_in_threadpool(hub.call, "GET", "/v1/tickets/mine", None, p.name)
    except hub.HubError as e:
        _err(e)


class MsgIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


@router.post("/tickets/{num}/messages")
async def message(num: int, body: MsgIn, p: Principal = Depends(get_principal)):
    try:
        return await run_in_threadpool(hub.call, "POST", f"/v1/tickets/{num}/messages", body.model_dump(), p.name)
    except hub.HubError as e:
        _err(e)


@router.get("/tickets/{num}/screenshot")
async def screenshot(num: int, p: Principal = Depends(get_principal)):
    try:
        data, ctype = await run_in_threadpool(lambda: hub.call("GET", f"/v1/tickets/{num}/screenshot", None, p.name, 20, True))
    except hub.HubError as e:
        _err(e)
    return Response(data, media_type=ctype or "image/png", headers={"Cache-Control": "private, max-age=3600"})


# ---------------------------------------------------------------- ontwikkelaars (licentie toegewezen + beheerder)
async def _dev(p: Principal = Depends(admin)) -> Principal:
    if not (await run_in_threadpool(hub.perms)).get("developer") and not (await run_in_threadpool(hub.perms, True)).get("developer"):
        raise HTTPException(403, "Deze installatie is niet als ontwikkelaar toegewezen")
    return p


@router.get("/dev/tickets")
async def dev_list(status: str = "actief", mine: bool = False, q: str = "", p: Principal = Depends(_dev)):
    from urllib.parse import urlencode
    try:
        return await run_in_threadpool(hub.call, "GET", "/v1/dev/tickets?" + urlencode({"status": status, "mine": str(mine).lower(), "q": q}), None, p.name)
    except hub.HubError as e:
        _err(e)


@router.get("/dev/tickets/{num}")
async def dev_get(num: int, p: Principal = Depends(_dev)):
    try:
        return await run_in_threadpool(hub.call, "GET", f"/v1/dev/tickets/{num}", None, p.name)
    except hub.HubError as e:
        _err(e)


class PatchIn(BaseModel):
    status: str | None = None
    severity: str | None = None
    assigned_to: str | None = None
    fixed_in: str | None = None
    type: str | None = None


@router.patch("/dev/tickets/{num}")
async def dev_patch(num: int, body: PatchIn, p: Principal = Depends(_dev)):
    try:
        return await run_in_threadpool(hub.call, "PATCH", f"/v1/dev/tickets/{num}", body.model_dump(exclude_none=True), p.name)
    except hub.HubError as e:
        _err(e)


@router.get("/dev/developers")
async def dev_devs(p: Principal = Depends(_dev)):
    try:
        return await run_in_threadpool(hub.call, "GET", "/v1/dev/developers", None, p.name)
    except hub.HubError as e:
        _err(e)
