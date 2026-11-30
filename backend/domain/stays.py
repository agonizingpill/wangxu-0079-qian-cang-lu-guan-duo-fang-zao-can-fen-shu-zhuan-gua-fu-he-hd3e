"""Record grouped room entitlements and actual departure evidence."""
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, Field, StringConstraints

from core.errors import DomainError

Ref = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Z0-9-]{3,35}$")]


class StayForm(BaseModel):
    code: Ref
    group_label: str = Field(min_length=3, max_length=96)
    service_opens: AwareDatetime
    no_show_cutoff: AwareDatetime
    service_closes: AwareDatetime


class RoomForm(BaseModel):
    code: Ref
    room_label: str = Field(min_length=2, max_length=36)
    planned_departure: AwareDatetime
    allocated: int = Field(ge=1, le=12)
    capacity: int = Field(ge=1, le=16)


class DepartureForm(BaseModel):
    actual_departure: AwareDatetime


def stay(conn, code, *, lock=False):
    sql = "SELECT * FROM breakfast_stays WHERE code=%s"
    row = conn.execute(sql + (" FOR UPDATE" if lock else ""), (code,)).fetchone()
    if row is None:
        raise DomainError(404, "Guest group stay not found")
    return row


def room(conn, code):
    row = conn.execute("SELECT * FROM group_rooms WHERE code=%s", (code,)).fetchone()
    if row is None:
        raise DomainError(404, "Group room not found")
    return row


def now(conn):
    return conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]


def active(conn, context):
    moment = now(conn)
    if not context["service_opens"] <= moment < context["service_closes"]:
        raise DomainError(409, "Breakfast service is closed")
    return moment


def add(conn, form):
    if not form.service_opens < form.no_show_cutoff < form.service_closes:
        raise DomainError(422, "Breakfast cutoff must sit inside the meal service")
    return conn.execute("INSERT INTO breakfast_stays VALUES (%s,%s,%s,%s,%s) RETURNING *",
                        (form.code, form.group_label, form.service_opens, form.no_show_cutoff, form.service_closes)).fetchone()


def register_room(conn, code, form):
    stay(conn, code, lock=True)
    if form.allocated > form.capacity:
        raise DomainError(422, "Initial breakfast portions exceed room capacity")
    return conn.execute("INSERT INTO group_rooms(code,stay_code,room_label,planned_departure,allocated,capacity) "
                        "VALUES (%s,%s,%s,%s,%s,%s) RETURNING *",
                        (form.code, code, form.room_label, form.planned_departure, form.allocated, form.capacity)).fetchone()


def depart(conn, code, form):
    current = room(conn, code)
    stay(conn, current["stay_code"], lock=True)
    current = room(conn, code)
    if current["actual_departure"] or form.actual_departure > now(conn):
        raise DomainError(409, "Departure must be a new actual checkout")
    recent = conn.execute(
        "SELECT max(recorded_at) AS redeemed_at FROM meal_redemptions WHERE room_code=%s", (code,),
    ).fetchone()["redeemed_at"]
    if recent is not None and form.actual_departure < recent:
        raise DomainError(409, "Checkout cannot precede this room's already recorded redemption")
    return conn.execute("UPDATE group_rooms SET actual_departure=%s WHERE code=%s RETURNING *",
                        (form.actual_departure, code)).fetchone()
