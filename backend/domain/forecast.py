"""Forecast non-arrival with matched-group empirical Bayes summaries."""
from enum import StrEnum
from hashlib import sha256
import json

from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb

from core.errors import DomainError
from core.jobs import enqueue
from domain import forecast_versions
from domain.stays import Ref, room, stay


class GroupBand(StrEnum):
    SMALL = "small"
    LARGE = "large"


class DepartureBand(StrEnum):
    EARLY = "early"
    REGULAR = "regular"


class HistoryForm(BaseModel):
    code: Ref
    group_band: GroupBand
    departure_band: DepartureBand
    rooms: int = Field(ge=1, le=150)
    no_shows: int = Field(ge=0, le=150)


def observe(conn, form):
    if form.no_shows > form.rooms:
        raise DomainError(422, "No-show count cannot exceed the matched group room count")
    return conn.execute("INSERT INTO historic_breakfasts VALUES (%s,%s,%s,%s,%s) RETURNING *",
                        (form.code, form.group_band.value, form.departure_band.value, form.rooms, form.no_shows)).fetchone()


def queue(conn, code):
    room(conn, code)
    return enqueue(conn, "forecast_room_no_show", {"code": code})


def result(conn, code, ref):
    row = conn.execute("SELECT * FROM room_forecasts WHERE room_code=%s AND id=%s", (code, ref)).fetchone()
    if row is None:
        raise DomainError(404, "No-show forecast does not belong to this room")
    return row


def calculate(conn, code):
    chosen = room(conn, code)
    group = stay(conn, chosen["stay_code"], lock=True)
    count = conn.execute("SELECT count(*) AS n FROM group_rooms WHERE stay_code=%s", (group["code"],)).fetchone()["n"]
    size = GroupBand.SMALL if count <= 4 else GroupBand.LARGE
    departure = DepartureBand.EARLY if chosen["planned_departure"] <= group["no_show_cutoff"] else DepartureBand.REGULAR
    rows = conn.execute("SELECT * FROM historic_breakfasts ORDER BY code").fetchall()
    if len(rows) < 8:
        raise DomainError(409, "Eight prior grouped breakfast services are needed")
    # Estimates always use the version that is active when the job runs; a
    # candidate under trial never feeds a live estimate.
    version = forecast_versions.active(conn)
    weights = forecast_versions.weights_for(version)
    pooled = (sum(row["no_shows"] for row in rows) + .5) / (sum(row["rooms"] for row in rows) + 1)
    alpha = 4 * pooled + .5
    beta = 4 * (1 - pooled) + .5
    support = 0
    for row in rows:
        matches = int(row["group_band"] == size) + int(row["departure_band"] == departure)
        weight = (weights["no_match"], weights["single_match"], weights["full_match"])[matches]
        alpha += weight * row["no_shows"]
        beta += weight * (row["rooms"] - row["no_shows"])
        if matches == 2:
            support += 1
    digest = sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
    model = {"prior_probability": pooled, "group_band": size.value, "departure_band": departure.value,
             "historical_rows": len(rows), "matched_groups": support,
             "version_id": version["id"], "weights": weights}
    return conn.execute(
        "INSERT INTO room_forecasts(room_code,alpha,beta,no_show_probability,model,history_digest,version_id) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING *",
        (code, alpha, beta, alpha / (alpha + beta), Jsonb(model), digest, version["id"]),
    ).fetchone()
