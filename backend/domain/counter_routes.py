"""Expose actual breakfast redemptions and historical no-show modeling."""
from fastapi import APIRouter, Depends

from core.access import allow
from core.db import transaction
from domain import counter, forecast

router = APIRouter(tags=["Meal service and no-show prior"])


@router.get("/rooms/{code}/breakfast")
def capacity(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return counter.balance(conn, code)


@router.post("/rooms/{code}/redeem", status_code=201)
def consume(code: str, form: counter.RedeemForm, actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return counter.redeem(conn, code, form, actor["username"])


@router.post("/meal-history", status_code=201)
def calibrate(form: forecast.HistoryForm, _actor=Depends(allow("admin"))):
    with transaction() as conn:
        return forecast.observe(conn, form)


@router.post("/rooms/{code}/forecast", status_code=202)
def estimate(code: str, _actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return {"job": forecast.queue(conn, code)}


@router.get("/rooms/{code}/forecast/{ref}")
def read(code: str, ref: int, _actor=Depends(allow())):
    with transaction() as conn:
        return forecast.result(conn, code, ref)
