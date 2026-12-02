"""Expose no-show weight trials, activation, withdrawal and stale-transfer flags."""
from fastapi import APIRouter, Depends

from core.access import allow
from core.db import transaction
from domain import forecast_versions, transfers, withdrawals

router = APIRouter(tags=["No-show weight versions"])


def _weights(conn):
    row = forecast_versions.active(conn)
    return {"version": row, "weights": forecast_versions.weights_for(row)}


def _versions(conn):
    return {"active": forecast_versions.active(conn)["id"], "versions": conn.execute(
        "SELECT id,weights,weights_sha256,status,parent_version,created_by,created_at,"
        "activated_at,withdrawn_at FROM forecast_weight_versions ORDER BY id"
    ).fetchall()}


def _trials(conn):
    return {"trials": conn.execute(
        "SELECT id,code,base_version,status,created_by,created_at,activated_candidate,"
        "activated_version,activated_at FROM forecast_trials ORDER BY id DESC"
    ).fetchall()}


def _trial(conn, code):
    return forecast_versions.detail(conn, code)


@router.get("/forecast/weights")
def active_weights(_actor=Depends(allow())):
    with transaction() as conn:
        return _weights(conn)


# The same answers under the shorter weight vocabulary used elsewhere.
@router.get("/weights", include_in_schema=False)
def active_weights_alias(_actor=Depends(allow())):
    with transaction() as conn:
        return _weights(conn)


@router.get("/forecast/versions")
def versions(_actor=Depends(allow())):
    with transaction() as conn:
        return _versions(conn)


@router.get("/weight-versions", include_in_schema=False)
def versions_alias(_actor=Depends(allow())):
    with transaction() as conn:
        return _versions(conn)


@router.get("/forecast/trials")
def trials(_actor=Depends(allow())):
    with transaction() as conn:
        return _trials(conn)


@router.get("/weights/trials", include_in_schema=False)
def trials_alias(_actor=Depends(allow())):
    with transaction() as conn:
        return _trials(conn)


@router.get("/forecast/trials/{code}")
def trial(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return _trial(conn, code)


@router.get("/weights/trials/{code}", include_in_schema=False)
def trial_alias(code: str, _actor=Depends(allow())):
    with transaction() as conn:
        return _trial(conn, code)


@router.post("/forecast/trials", status_code=201)
def open_trial(form: forecast_versions.TrialForm, actor=Depends(allow("admin"))):
    with transaction() as conn:
        return forecast_versions.open_trial(conn, form, actor["username"])


@router.post("/weights/trials", status_code=201, include_in_schema=False)
def open_trial_alias(form: forecast_versions.TrialForm, actor=Depends(allow("admin"))):
    with transaction() as conn:
        return forecast_versions.open_trial(conn, form, actor["username"])


def _activate(conn, code, form, actor):
    return forecast_versions.activate(conn, code, form.candidate if form else None,
                                      actor["username"])


@router.post("/forecast/trials/{code}/activate")
def activate(code: str, form: forecast_versions.ActivationForm | None = None,
             actor=Depends(allow("admin"))):
    with transaction() as conn:
        return _activate(conn, code, form, actor)


@router.post("/forecast/trials/{code}/publish", include_in_schema=False)
def publish(code: str, form: forecast_versions.ActivationForm | None = None,
            actor=Depends(allow("admin"))):
    with transaction() as conn:
        return _activate(conn, code, form, actor)


@router.post("/weights/trials/{code}/publish", include_in_schema=False)
def publish_alias(code: str, form: forecast_versions.ActivationForm | None = None,
                  actor=Depends(allow("admin"))):
    with transaction() as conn:
        return _activate(conn, code, form, actor)


def _withdraw(conn, version_id, form, actor):
    return forecast_versions.withdraw(conn, version_id,
                                      form.reason if form else "版本撤回", actor["username"])


@router.post("/forecast/versions/{version_id}/withdraw")
def withdraw(version_id: int, form: forecast_versions.WithdrawalForm | None = None,
             actor=Depends(allow("admin"))):
    with transaction() as conn:
        return _withdraw(conn, version_id, form, actor)


@router.post("/weight-versions/{version_id}/withdraw", include_in_schema=False)
def withdraw_alias(version_id: int, form: forecast_versions.WithdrawalForm | None = None,
                   actor=Depends(allow("admin"))):
    with transaction() as conn:
        return _withdraw(conn, version_id, form, actor)


@router.post("/forecast/versions/{version_id}/retract", include_in_schema=False)
def retract_alias(version_id: int, form: forecast_versions.WithdrawalForm | None = None,
                  actor=Depends(allow("admin"))):
    with transaction() as conn:
        return _withdraw(conn, version_id, form, actor)


@router.post("/withdrawals")
def withdrawal_submission(form: withdrawals.WithdrawalSubmission,
                          actor=Depends(allow("admin"))):
    """Withdraw and sign in one submission; the withdrawal wins if it gets there first."""
    with transaction() as conn:
        return withdrawals.submit(conn, form, actor["username"])


# Path aliases used by the other breakfast workflows for the same combined call.
@router.post("/withdrawal-submissions", include_in_schema=False)
def withdrawal_submission_alias(form: withdrawals.WithdrawalSubmission,
                                actor=Depends(allow("admin"))):
    with transaction() as conn:
        return withdrawals.submit(conn, form, actor["username"])


@router.get("/transfers")
def listing(_actor=Depends(allow())):
    """Every unsigned intent, with the ones whose estimate went stale flagged."""
    with transaction() as conn:
        return {"transfers": conn.execute(
            "SELECT code,source_room,destination_room,servings,forecast_id,prepared_by,"
            "EXISTS(SELECT 1 FROM signed_moves s WHERE s.intent_code=transfer_intents.code) AS signed "
            "FROM transfer_intents ORDER BY code").fetchall(),
            "stale": [row["code"] for row in transfers.flagged(conn)]}
