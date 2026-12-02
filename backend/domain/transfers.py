"""Move unused portion inventory once, after evidenced non-arrival at cutoff."""
from pydantic import BaseModel, Field

from core.errors import DomainError
from domain import forecast_versions
from domain.counter import balance
from domain.forecast import result
from domain.stays import Ref, active, room, stay


class IntentForm(BaseModel):
    code: Ref
    destination_room: Ref
    servings: int = Field(ge=1, le=12)
    forecast_id: int = Field(gt=0)
    absence_witness: Ref


class ReestimateForm(BaseModel):
    forecast_id: int = Field(gt=0)


class SignatureForm(BaseModel):
    # Optional: only needed when the estimate was recalculated after a withdrawal.
    forecast_id: int | None = Field(default=None, gt=0)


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
    # Require some version in use, but decide the estimate's fate in live_forecast.
    forecast_versions.require_active(conn)
    source, destination = balance(conn, original), balance(conn, receiver)
    if conn.execute("SELECT 1 FROM signed_moves WHERE source_room=%s", (original,)).fetchone():
        raise DomainError(409, "This room has already received its once-only outgoing authorization")
    if source["consumed"] or not source["actual_departure"] or source["actual_departure"] > interval["no_show_cutoff"]:
        raise DomainError(409, "Source must be checked out by cutoff and have no actual redemption")
    if source["received"]:
        raise DomainError(409, "Transferred portions cannot be forwarded from their receiving room")
    if destination["actual_departure"] or portions > source["available"] or destination["entitlement"] + portions > destination["capacity"]:
        raise DomainError(409, "Unused portions or receiving-room capacity cannot cover the transfer")


def live_forecast(conn, code, ref):
    """Resolve an estimate for a new request; it must come from the version in use now.

    The version row is locked so a withdrawal committing at the same moment is
    ordered against this request: whichever commits first decides.
    """
    row = result(conn, code, ref)
    found = forecast_versions.version(conn, row["version_id"], lock=True)
    current = forecast_versions.active(conn)
    if row["version_id"] != current["id"] or found["status"] != "active":
        raise DomainError(409, "This estimate was produced by a superseded weight version; recalculate it first")
    return row


def usable_forecast(conn, code, ref):
    """Resolve an estimate already pinned to a waiting request.

    A new version taking over does not disturb requests prepared earlier; only a
    withdrawn version makes its estimates unusable. The version row is locked so
    this check serializes with a concurrent withdrawal.
    """
    row = result(conn, code, ref)
    found = forecast_versions.version(conn, row["version_id"], lock=True)
    if found["status"] == "withdrawn":
        raise DomainError(409, "This estimate belongs to a withdrawn weight version; recalculate it first")
    return row


def propose(conn, code, form, actor):
    check(conn, code, form.destination_room, form.servings)
    # A brand-new request must point at the version in use, never a candidate.
    live_forecast(conn, code, form.forecast_id)
    return conn.execute("INSERT INTO transfer_intents VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *",
                        (form.code, code, form.destination_room, form.servings, form.forecast_id,
                         form.absence_witness, actor)).fetchone()


def reestimate(conn, code, form):
    """Repin a still-unsigned intent to an estimate recalculated under the active version."""
    row = intent(conn, code)
    if conn.execute("SELECT 1 FROM signed_moves WHERE intent_code=%s", (code,)).fetchone():
        raise DomainError(409, "A signed transfer cannot be recalculated")
    check(conn, row["source_room"], row["destination_room"], row["servings"])
    live_forecast(conn, row["source_room"], form.forecast_id)
    return conn.execute("UPDATE transfer_intents SET forecast_id=%s WHERE code=%s RETURNING *",
                        (form.forecast_id, code)).fetchone()


def sign(conn, code, actor, replacement=None):
    row = intent(conn, code)
    if replacement is not None and replacement != row["forecast_id"]:
        # Accept a recalculated estimate on the signature itself, never a stale one.
        row = conn.execute("UPDATE transfer_intents SET forecast_id=%s WHERE code=%s RETURNING *",
                           (replacement, code)).fetchone()
        live_forecast(conn, row["source_room"], row["forecast_id"])
    check(conn, row["source_room"], row["destination_room"], row["servings"])
    # Re-check the pinned estimate when the signature commits: if the withdrawal
    # of its version commits first, this signing is refused; if the signing
    # commits first, the transfer stands and the withdrawal leaves it alone.
    usable_forecast(conn, row["source_room"], row["forecast_id"])
    if actor == row["prepared_by"]:
        raise DomainError(409, "A supervisor independent of the absence witness must sign")
    return conn.execute(
        "INSERT INTO signed_moves(intent_code,source_room,destination_room,servings,signed_by) VALUES (%s,%s,%s,%s,%s) RETURNING *",
        (code, row["source_room"], row["destination_room"], row["servings"], actor),
    ).fetchone()


def needs_reestimate(conn, row):
    """True when an unsigned intent's pinned estimate belongs to a withdrawn version."""
    if conn.execute("SELECT 1 FROM signed_moves WHERE intent_code=%s", (row["code"],)).fetchone():
        return False
    found = conn.execute(
        "SELECT v.status FROM room_forecasts f JOIN forecast_weight_versions v ON v.id=f.version_id "
        "WHERE f.id=%s", (row["forecast_id"],)).fetchone()
    return found is None or found["status"] == "withdrawn"


def detail(conn, code):
    row = intent(conn, code)
    return {**row, "needs_reestimate": needs_reestimate(conn, row)}


def flagged(conn):
    """Unsigned intents whose estimate belongs to a withdrawn weight version."""
    return conn.execute(
        "SELECT i.code,i.source_room,i.destination_room,i.servings,i.forecast_id,f.version_id AS forecast_version,"
        "v.status AS forecast_status FROM transfer_intents i "
        "JOIN room_forecasts f ON f.id=i.forecast_id "
        "JOIN forecast_weight_versions v ON v.id=f.version_id "
        "LEFT JOIN signed_moves s ON s.intent_code=i.code "
        "WHERE s.intent_code IS NULL AND v.status='withdrawn' ORDER BY i.code"
    ).fetchall()
