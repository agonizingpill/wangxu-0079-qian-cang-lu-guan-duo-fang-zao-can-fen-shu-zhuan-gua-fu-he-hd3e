"""Move unused portion inventory once, after evidenced non-arrival at cutoff."""
from pydantic import BaseModel, Field

from core.errors import DomainError
from domain.counter import balance
from domain.forecast import result
from domain.stays import Ref, active, room, stay


class IntentForm(BaseModel):
    code: Ref
    destination_room: Ref
    servings: int = Field(ge=1, le=12)
    forecast_id: int = Field(gt=0)
    absence_witness: Ref


def intent(conn, code):
    row = conn.execute("SELECT * FROM transfer_intents WHERE code=%s", (code,)).fetchone()
    if row is None:
        raise DomainError(404, "Meal portion transfer intent not found")
    return row


def signed(conn, code):
    row = conn.execute("SELECT * FROM signed_moves WHERE intent_code=%s", (code,)).fetchone()
    if row is None:
        raise DomainError(404, "No signed breakfast portion transfer")
    return row


def check(conn, original, receiver, portions):
    source, destination = room(conn, original), room(conn, receiver)
    if original == receiver or source["stay_code"] != destination["stay_code"]:
        raise DomainError(409, "Only distinct rooms belonging to the same stay can exchange portions")
    interval = stay(conn, source["stay_code"], lock=True)
    if active(conn, interval) < interval["no_show_cutoff"]:
        raise DomainError(409, "No portions can move before the no-show cutoff")
    source, destination = balance(conn, original), balance(conn, receiver)
    if conn.execute("SELECT 1 FROM signed_moves WHERE source_room=%s", (original,)).fetchone():
        raise DomainError(409, "This room has already received its once-only outgoing authorization")
    if source["consumed"] or not source["actual_departure"] or source["actual_departure"] > interval["no_show_cutoff"]:
        raise DomainError(409, "Source must be checked out by cutoff and have no actual redemption")
    if source["received"]:
        raise DomainError(409, "Transferred portions cannot be forwarded from their receiving room")
    if destination["actual_departure"] or portions > source["available"] or destination["entitlement"] + portions > destination["capacity"]:
        raise DomainError(409, "Unused portions or receiving-room capacity cannot cover the transfer")


def propose(conn, code, form, actor):
    check(conn, code, form.destination_room, form.servings)
    result(conn, code, form.forecast_id)
    return conn.execute("INSERT INTO transfer_intents VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *",
                        (form.code, code, form.destination_room, form.servings, form.forecast_id,
                         form.absence_witness, actor)).fetchone()


def sign(conn, code, actor):
    row = intent(conn, code)
    check(conn, row["source_room"], row["destination_room"], row["servings"])
    if actor == row["prepared_by"]:
        raise DomainError(409, "A supervisor independent of the absence witness must sign")
    return conn.execute(
        "INSERT INTO signed_moves(intent_code,source_room,destination_room,servings,signed_by) VALUES (%s,%s,%s,%s,%s) RETURNING *",
        (code, row["source_room"], row["destination_room"], row["servings"], actor),
    ).fetchone()
