"""Expose witnessed no-show reallocation and independent approval."""
from fastapi import APIRouter, Depends

from core.access import allow
from core.db import transaction
from domain import transfers

router = APIRouter(tags=["Breakfast entitlement transfer"])


@router.post("/rooms/{code}/transfers", status_code=201)
def prepare(code: str, form: transfers.IntentForm, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return transfers.propose(conn, code, form, actor["username"])


@router.get("/transfers/stale")
def stale(_actor=Depends(allow())):
    """Unsigned intents whose estimate predates the active version, so they need recalculation."""
    with transaction() as conn:
        return {"stale": transfers.flagged(conn)}


@router.get("/transfers/{code}")
def read(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return transfers.detail(conn, code)


@router.post("/transfers/{code}/reestimate")
def recalculate(code: str, form: transfers.ReestimateForm, _actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return transfers.reestimate(conn, code, form)


@router.post("/transfers/{code}/sign", status_code=201)
def sign(code: str, form: transfers.SignatureForm | None = None, actor=Depends(allow("admin"))):
    with transaction() as conn:
        return transfers.sign(conn, code, actor["username"],
                              form.forecast_id if form is not None else None)


@router.get("/transfers/{code}/sign")
def receipt(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return transfers.signed(conn, code)
