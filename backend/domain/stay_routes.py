"""Expose group breakfast times, room roster, and checkout witness."""
from fastapi import APIRouter, Depends

from core.access import allow
from core.db import transaction
from domain import stays

router = APIRouter(tags=["Grouped breakfast inventory"])


@router.post("/stays", status_code=201)
def open_stay(form: stays.StayForm, _actor=Depends(allow("admin"))):
    with transaction() as conn:
        return stays.add(conn, form)


@router.get("/stays/{code}")
def view(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        found = stays.stay(conn, code)
        rooms = conn.execute("SELECT * FROM group_rooms WHERE stay_code=%s ORDER BY room_label", (code,)).fetchall()
        return {**found, "rooms": rooms}


@router.post("/stays/{code}/rooms", status_code=201)
def register(code: str, form: stays.RoomForm, _actor=Depends(allow("admin"))):
    with transaction() as conn:
        return stays.register_room(conn, code, form)


@router.post("/rooms/{code}/checkout")
def witness(code: str, form: stays.DepartureForm, _actor=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return stays.depart(conn, code, form)
