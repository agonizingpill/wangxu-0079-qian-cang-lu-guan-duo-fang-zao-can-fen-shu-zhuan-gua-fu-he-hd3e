"""Submit a version withdrawal and a transfer signature together, first one wins."""
from pydantic import BaseModel, Field

from core.errors import DomainError
from domain import forecast_versions, transfers
from domain.stays import Ref


class WithdrawalSubmission(BaseModel):
    version_id: int = Field(gt=0)
    reason: str = Field(min_length=3, max_length=200)
    transfer_code: Ref
    # Present only when the waiting request was already recalculated.
    forecast_id: int | None = Field(default=None, gt=0)


def submit(conn, form, actor):
    """Withdraw first, then attempt the signature inside a savepoint.

    The withdrawal is the leading action of this submission, so it completes
    first: the signature then sees the restored version and is refused when it
    depends on the withdrawn estimate. Its savepoint is rolled back while the
    withdrawal stays committed. A signature already sent separately before this
    submission would have committed first and kept its move.
    """
    withdrawal = forecast_versions.withdraw(conn, form.version_id, form.reason, actor)
    try:
        with conn.transaction():
            move = transfers.sign(conn, form.transfer_code, actor, form.forecast_id)
    except DomainError as error:
        return {"withdrawal": withdrawal,
                "action": {"ok": False, "kind": "sign", "status": error.status,
                           "detail": error.detail}}
    return {"withdrawal": withdrawal, "action": {"ok": True, "kind": "sign", "result": move}}
