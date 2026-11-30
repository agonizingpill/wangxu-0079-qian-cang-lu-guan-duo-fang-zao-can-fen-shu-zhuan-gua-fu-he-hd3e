"""Fit breakfast attendance probabilities on the durable worker."""
from core.errors import DomainError
from domain.forecast import calculate


def run(conn, kind, payload):
    if kind == "forecast_room_no_show":
        return calculate(conn, payload["code"])
    raise DomainError(422, "Unknown breakfast forecast job")
