"""Compute a portion ledger and consume a uniquely witnessed redemption."""
from pydantic import BaseModel, Field

from core.errors import DomainError
from domain.stays import Ref, active, room, stay


class RedeemForm(BaseModel):
    ref: Ref
    servings: int = Field(ge=1, le=16)


def balance(conn, code):
    row = conn.execute(
        "SELECT r.*, coalesce((SELECT sum(servings) FROM meal_redemptions WHERE room_code=r.code),0) AS consumed,"
        "coalesce((SELECT sum(servings) FROM signed_moves WHERE source_room=r.code),0) AS sent,"
        "coalesce((SELECT sum(servings) FROM signed_moves WHERE destination_room=r.code),0) AS received "
        "FROM group_rooms r WHERE r.code=%s", (code,),
    ).fetchone()
    if row is None:
        raise DomainError(404, "Group room not found")
    authorised = row["allocated"] - row["sent"] + row["received"]
    return {**row, "entitlement": authorised, "available": authorised - row["consumed"]}


def redeem(conn, code, form, actor):
    scheduled = room(conn, code)
    interval = stay(conn, scheduled["stay_code"], lock=True)
    active(conn, interval)
    current = balance(conn, code)
    if current["actual_departure"] or form.servings > current["available"]:
        raise DomainError(409, "This room cannot redeem that many available portions")
    conn.execute("INSERT INTO meal_redemptions(ref,room_code,servings,redeemed_by) VALUES (%s,%s,%s,%s)",
                 (form.ref, code, form.servings, actor))
    return balance(conn, code)
