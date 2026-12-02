"""Versioned grouped no-show weights, holdout trials, and version withdrawal."""
from hashlib import sha256
import json

from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb

from core.errors import DomainError
from domain.stays import Ref

CLASSES = [(size, departure)
           for size in ("small", "large") for departure in ("early", "regular")]
# A candidate is fitted on the same remaining stays as the active version, so
# both need the same minimum history the live forecast already demands.
MIN_FIT_ROWS = 8


class Weights(BaseModel):
    full_match: float = Field(ge=0, le=20, allow_inf_nan=False)
    single_match: float = Field(ge=0, le=20, allow_inf_nan=False)
    no_match: float = Field(ge=0, le=20, allow_inf_nan=False)


class TrialForm(BaseModel):
    code: Ref
    holdout: list[Ref] = Field(min_length=1, max_length=150)
    # One or two proposed sets. A single new set is compared with the version in
    # use; two may be the current version copied in first and the new one second.
    candidates: list[Weights] | None = Field(default=None, min_length=1, max_length=2)
    weights: Weights | None = None


class ActivationForm(BaseModel):
    candidate: int | None = Field(default=None, ge=1, le=2)


class WithdrawalForm(BaseModel):
    # A reason is recorded on the ledger but is not required to withdraw.
    reason: str = Field(default="版本撤回", min_length=2, max_length=200)


def canonical(weights):
    return json.dumps(weights, sort_keys=True, separators=(",", ":"))


def digest(weights):
    return sha256(canonical(weights).encode()).hexdigest()


def validate(weights) -> dict:
    values = {key: float(weights[key]) for key in ("full_match", "single_match", "no_match")}
    if not any(value > 0 for value in values.values()):
        raise DomainError(422, "At least one weight must be positive")
    return values


def version(conn, version_id, *, lock=False):
    row = conn.execute(
        "SELECT * FROM forecast_weight_versions WHERE id=%s" + (" FOR UPDATE" if lock else ""),
        (version_id,),
    ).fetchone()
    if row is None:
        raise DomainError(404, "Forecast weight version not found")
    return row


def active(conn, *, lock=False):
    # Serialize on the single active-pointer row: preparing/signing a transfer and
    # withdrawing a version lock the same row, so the first commit decides.
    if lock:
        conn.execute("SELECT 1 FROM active_forecast_version WHERE singleton FOR UPDATE")
    row = conn.execute(
        "SELECT v.* FROM forecast_weight_versions v JOIN active_forecast_version a ON a.version_id=v.id"
    ).fetchone()
    if row is None:
        raise DomainError(409, "No active forecast weight version")
    return row


def require_active(conn, *, lock=False):
    """The active version, or a refusal: live estimates and transfers need one."""
    return active(conn, lock=lock)


def weights_for(row) -> dict:
    return validate(row["weights"])


def previous(conn, row):
    """The version a withdrawal falls back to: its parent, else the latest superseded one."""
    if row["parent_version"] is not None:
        candidate = conn.execute(
            "SELECT * FROM forecast_weight_versions WHERE id=%s", (row["parent_version"],)
        ).fetchone()
        if candidate is not None and candidate["status"] != "withdrawn":
            return candidate
    return conn.execute(
        "SELECT * FROM forecast_weight_versions WHERE id<%s AND status='superseded' "
        "ORDER BY id DESC LIMIT 1", (row["id"],),
    ).fetchone()


def posterior(rows, weights, group_band, departure_band):
    """Matched-group empirical-Bayes probability under a weight set."""
    if not rows:
        return None
    rooms = sum(row["rooms"] for row in rows)
    no_shows = sum(row["no_shows"] for row in rows)
    pooled = (no_shows + .5) / (rooms + 1)
    alpha = 4 * pooled + .5
    beta = 4 * (1 - pooled) + .5
    for row in rows:
        matched = int(row["group_band"] == group_band) + int(row["departure_band"] == departure_band)
        weight = (weights["no_match"], weights["single_match"], weights["full_match"])[matched]
        alpha += weight * row["no_shows"]
        beta += weight * (row["rooms"] - row["no_shows"])
    return alpha / (alpha + beta)


def _rows(conn):
    return conn.execute("SELECT * FROM historic_breakfasts ORDER BY code").fetchall()


def _classes(rows, holdout):
    """Per-class holdout counts and the fitting rows each class still has."""
    report = []
    for group_band, departure_band in CLASSES:
        held = [row for row in rows if row["code"] in holdout
                and row["group_band"] == group_band and row["departure_band"] == departure_band]
        fitting = [row for row in rows if row["code"] not in holdout
                   and row["group_band"] == group_band and row["departure_band"] == departure_band]
        entry = {"group_band": group_band, "departure_band": departure_band,
                 "holdout_rows": len(held), "fitting_rows": len(fitting),
                 "missing": not held or not fitting}
        if held:
            entry["actual_rate"] = round(
                sum(row["no_shows"] for row in held) / sum(row["rooms"] for row in held), 6)
        report.append(entry)
    return report


def compare(conn, holdout_codes, candidate_weights, current_weights):
    """Score the active version and the candidate on exactly the same holdout stays.

    Mean squared error is the per-room Brier score: each held-out room either did
    or did not no-show, and the estimates turn every historical room into a
    probability, so the squared differences are averaged over those rooms. The
    four room classes are scored separately and a candidate may not be worse in
    any of them.
    """
    rows = _rows(conn)
    known = {row["code"] for row in rows}
    missing = sorted(set(holdout_codes) - known)
    if missing:
        raise DomainError(409, f"Holdout stays do not exist: {', '.join(missing)}")
    remaining = [row for row in rows if row["code"] not in holdout_codes]
    if len(remaining) < MIN_FIT_ROWS:
        raise DomainError(409, f"At least {MIN_FIT_ROWS} non-holdout stays are needed to fit both versions")
    report = _classes(rows, set(holdout_codes))
    for entry in report:
        group_band, departure_band = entry["group_band"], entry["departure_band"]
        if entry["missing"]:
            entry["candidate_mse"] = entry["current_mse"] = None
            entry["missing_sample"] = True
            entry["worse"] = False
            continue
        held = [row for row in rows if row["code"] in set(holdout_codes)
                and row["group_band"] == group_band and row["departure_band"] == departure_band]
        candidate = posterior(remaining, candidate_weights, group_band, departure_band)
        current = posterior(remaining, current_weights, group_band, departure_band)
        entry["predicted_rate"] = round(candidate, 6)
        entry["current_predicted_rate"] = round(current, 6)
        entry["candidate_mse"] = round(_brier(held, candidate), 9)
        entry["current_mse"] = round(_brier(held, current), 9)
        entry["missing_sample"] = False
        entry["worse"] = entry["candidate_mse"] > entry["current_mse"]
    blockers = [f"{entry['group_band']}/{entry['departure_band']} "
                + ("has no holdout stay or no fitting stay" if entry["missing_sample"]
                   else "has a higher mean squared error") for entry in report
                if entry["missing_sample"] or entry["worse"]]
    return {"classes": report, "passed": not blockers, "blockers": blockers}


def _brier(rows, probability):
    """Mean squared error over the held-out rooms: predicted rate against actual 0/1."""
    errors = sum(row["no_shows"] * (1 - probability) ** 2
                 + (row["rooms"] - row["no_shows"]) * probability ** 2 for row in rows)
    return errors / sum(row["rooms"] for row in rows)


def trial(conn, code, *, lock=False):
    row = conn.execute(
        "SELECT * FROM forecast_trials WHERE code=%s" + (" FOR UPDATE" if lock else ""), (code,),
    ).fetchone()
    if row is None:
        raise DomainError(404, "Forecast weight trial not found")
    return row


def holdouts(conn, trial_id):
    return [row["history_code"] for row in conn.execute(
        "SELECT history_code FROM forecast_trial_holdouts WHERE trial_id=%s ORDER BY history_code",
        (trial_id,),
    ).fetchall()]


def _proposals(form, current_weights):
    """The trial's two compared weight sets, with the current version supplied when omitted."""
    if form.weights is not None and form.candidates is not None:
        raise DomainError(422, "Name the trial versions once, either as weights or as candidates")
    if form.weights is not None:
        proposed = [current_weights, validate(form.weights.model_dump())]
    elif form.candidates is not None:
        proposed = [validate(item.model_dump()) for item in form.candidates]
        if len(proposed) == 1:
            proposed = [current_weights, proposed[0]]
    else:
        raise DomainError(422, "A trial needs a proposed weight set")
    if digest(proposed[0]) == digest(proposed[1]):
        raise DomainError(409, "The two trial versions must use different weights")
    return proposed


def open_trial(conn, form, actor):
    """Fit both candidates on the remaining stays and gate them on the supervisor's holdout."""
    if len(set(form.holdout)) != len(form.holdout):
        raise DomainError(409, "Each holdout stay can only be named once")
    if conn.execute("SELECT 1 FROM forecast_trials WHERE code=%s", (form.code,)).fetchone():
        raise DomainError(409, "Forecast weight trial code already exists")
    current = active(conn)
    current_weights = weights_for(current)
    candidates = _proposals(form, current_weights)
    results = [compare(conn, form.holdout, weights, current_weights) for weights in candidates]
    row = conn.execute(
        "INSERT INTO forecast_trials(code,base_version,created_by) VALUES (%s,%s,%s) RETURNING *",
        (form.code, current["id"], actor),
    ).fetchone()
    conn.execute("INSERT INTO forecast_trial_holdouts(trial_id,history_code) "
                 "SELECT %s,unnest(%s::text[])", (row["id"], form.holdout))
    for number, weights in enumerate(candidates, 1):
        # When the trial repeats the version in use (the usual current-vs-new
        # comparison), reuse that row instead of storing a duplicate.
        if digest(weights) == digest(current_weights):
            stored = current
        else:
            stored = _store_version(conn, weights, current["id"], actor)
        conn.execute(
            "INSERT INTO forecast_trial_candidates(trial_id,candidate_no,version_id,passed,metrics) "
            "VALUES (%s,%s,%s,%s,%s)",
            (row["id"], number, stored["id"], results[number - 1]["passed"], Jsonb(results[number - 1])),
        )
    return detail(conn, form.code)


def _store_version(conn, weights, parent, actor, status="candidate"):
    return conn.execute(
        "INSERT INTO forecast_weight_versions(weights,weights_sha256,status,parent_version,created_by) "
        "VALUES (%s,%s,%s,%s,%s) RETURNING *",
        (Jsonb(weights), digest(weights), status, parent, actor),
    ).fetchone()


def detail(conn, code):
    row = trial(conn, code)
    candidates = conn.execute(
        "SELECT c.candidate_no,c.version_id,c.passed,c.metrics,v.weights "
        "FROM forecast_trial_candidates c JOIN forecast_weight_versions v ON v.id=c.version_id "
        "WHERE c.trial_id=%s ORDER BY c.candidate_no", (row["id"],),
    ).fetchall()
    return {"trial": row, "holdout": holdouts(conn, row["id"]), "candidates": candidates}


def activate(conn, code, candidate_no, actor):
    """Promote one passing candidate atomically; a repeated call replays the first result."""
    row = trial(conn, code, lock=True)
    if row["status"] == "activated":
        return {"version": version(conn, row["activated_version"]),
                "candidate": row["activated_candidate"], "replayed": True}
    current = active(conn, lock=True)
    current_weights = weights_for(current)
    stored = conn.execute(
        "SELECT c.*,v.weights FROM forecast_trial_candidates c "
        "JOIN forecast_weight_versions v ON v.id=c.version_id "
        "WHERE c.trial_id=%s ORDER BY c.candidate_no", (row["id"],),
    ).fetchall()
    if not stored:
        raise DomainError(409, "This trial has no fitted candidate versions")
    # The active version may have moved since the trial, so gate again against
    # the version that is live right now, on the trial's original holdout.
    graded = {item["candidate_no"]: compare(conn, holdouts(conn, row["id"]),
                                            weights_for(item), current_weights)
              for item in stored}
    for item in stored:
        report = graded[item["candidate_no"]]
        conn.execute("UPDATE forecast_trial_candidates SET passed=%s,metrics=%s "
                     "WHERE trial_id=%s AND candidate_no=%s",
                     (report["passed"], Jsonb(report), row["id"], item["candidate_no"]))
    if candidate_no is None:
        chosen = next((item for item in stored if item["version_id"] != current["id"]
                       and graded[item["candidate_no"]]["passed"]), None)
        if chosen is None:
            reasons = "; ".join(f"version {item['candidate_no']}: {'; '.join(graded[item['candidate_no']]['blockers'])}"
                                for item in stored)
            raise DomainError(409, f"Neither trial version passes the launch gate: {reasons}")
    else:
        chosen = next((item for item in stored if item["candidate_no"] == candidate_no), None)
        if chosen is None:
            raise DomainError(404, "That candidate number is not part of this trial")
        if chosen["version_id"] == current["id"]:
            raise DomainError(409, "That trial version is the one already in use")
        if not graded[candidate_no]["passed"]:
            raise DomainError(409, "That trial version does not pass the launch gate: "
                              + "; ".join(graded[candidate_no]["blockers"]))
    conn.execute("UPDATE forecast_weight_versions SET status='superseded' WHERE id=%s", (current["id"],))
    # Point the promoted version at the one it actually replaced, so a later
    # withdrawal restores exactly that version and not some older trial parent.
    conn.execute("UPDATE forecast_weight_versions SET status='active',parent_version=%s,"
                 "activated_at=now() WHERE id=%s", (current["id"], chosen["version_id"]))
    conn.execute("UPDATE active_forecast_version SET version_id=%s,activated_at=now() WHERE singleton",
                 (chosen["version_id"],))
    conn.execute(
        "UPDATE forecast_trials SET status='activated',activated_candidate=%s,"
        "activated_version=%s,activated_at=now() WHERE id=%s",
        (chosen["candidate_no"], chosen["version_id"], row["id"]),
    )
    return {"version": version(conn, chosen["version_id"]),
            "candidate": chosen["candidate_no"], "replayed": False}


def withdrawal(conn, version_id):
    return conn.execute(
        "SELECT * FROM forecast_version_withdrawals WHERE version_id=%s", (version_id,)
    ).fetchone()


def withdraw(conn, version_id, reason, actor):
    """Withdraw the active version and restore the previous one; retries replay the first move."""
    # Lock the active pointer first, exactly like a transfer does, so a signing
    # and a withdrawal submitted together settle in commit order: if the signing
    # commits first it keeps its estimate, otherwise the withdrawal wins and the
    # signing sees the restored version and is refused.
    current = active(conn, lock=True)
    row = version(conn, version_id, lock=True)
    recorded = withdrawal(conn, row["id"])
    if recorded is not None:
        # A retry must never roll the active pointer back a second time.
        return {"withdrawal": recorded, "restored": version(conn, recorded["restored_version"])
                if recorded["restored_version"] else None, "replayed": True}
    if row["status"] != "active" or row["id"] != current["id"]:
        raise DomainError(409, "Only the active forecast weight version can be withdrawn")
    restored = previous(conn, row)
    if restored is None:
        raise DomainError(409, "No earlier forecast weight version is available to restore")
    conn.execute("UPDATE forecast_weight_versions SET status='withdrawn',withdrawn_at=now() WHERE id=%s",
                 (row["id"],))
    conn.execute("UPDATE forecast_weight_versions SET status='active',activated_at=now() WHERE id=%s",
                 (restored["id"],))
    conn.execute("UPDATE active_forecast_version SET version_id=%s,activated_at=now() WHERE singleton",
                 (restored["id"],))
    recorded = conn.execute(
        "INSERT INTO forecast_version_withdrawals(version_id,restored_version,reason,withdrawn_by) "
        "VALUES (%s,%s,%s,%s) RETURNING *",
        (row["id"], restored["id"], reason, actor),
    ).fetchone()
    return {"withdrawal": recorded, "restored": version(conn, restored["id"]), "replayed": False}
