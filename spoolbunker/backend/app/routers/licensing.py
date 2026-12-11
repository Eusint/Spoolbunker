from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .. import license as lic
from ..auth import Principal, get_principal, require

router = APIRouter(prefix="/api", tags=["licentie"])
admin = require("admin")


class CodeIn(BaseModel):
    code: str


@router.get("/license")
def get_license(_: Principal = Depends(get_principal)):
    return lic.public_status()


@router.post("/license")
def set_license(body: CodeIn, p: Principal = Depends(admin)):
    try:
        st = lic.activate(body.code)
    except lic.LicenseError as e:
        raise HTTPException(400, str(e))
    from ..db import SessionLocal
    from .. import audit
    with SessionLocal() as db:
        audit.log_event(db, p.name, "licentie geactiveerd", "licentie", label=f"{st.get('plan_nl')} · {st.get('holder') or ''}")
    return st


@router.delete("/license")
def delete_license(_: Principal = Depends(admin)):
    lic.remove()
    return lic.public_status()


@router.post("/license/check")
def check_online(_: Principal = Depends(admin)):
    res = lic.online_check(force=True)
    st = lic.public_status()
    st["checked"] = res is not None
    return st
