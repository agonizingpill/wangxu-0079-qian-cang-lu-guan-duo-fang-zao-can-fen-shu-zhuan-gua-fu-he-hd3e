"""DB-backed checks for no-show weight trials, version pinning, withdrawal and signing.

Point TEST_DATABASE_URL at a throwaway database; without it these tests skip.
They reset the forecast tables in that database.
"""
import os
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from psycopg.rows import dict_row

from core import bootstrap
from core.passwords import encode_password
from domain import forecast, forecast_versions, transfers

TEST_URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_URL, reason="needs TEST_DATABASE_URL")

BASELINE = {"full_match": 1.0, "single_match": .25, "no_match": 0.0}
PASSING = {"full_match": 1.5, "single_match": 0.0, "no_match": 0.0}
FAILING = {"full_match": 1.0, "single_match": 1.0, "no_match": 1.0}
# One holdout stay per class; the passing weights lower every class's error on them.
HOLDOUT = ["MEAL-LARGE-EARLY-01", "MEAL-LARGE-REGULAR-01",
           "MEAL-SMALL-EARLY-01", "MEAL-SMALL-REGULAR-01"]


@pytest.fixture(scope="module", autouse=True)
def database():
    bootstrap.migrate()
    with psycopg.connect(TEST_URL, row_factory=dict_row) as conn:
        for role in ("admin", "operator", "viewer"):
            conn.execute("INSERT INTO users(username,password,role) VALUES (%s,%s,%s) "
                         "ON CONFLICT DO NOTHING",
                         (role, encode_password(f"{role}-test-password"), role))
        for size, departure in [("small", "early"), ("small", "regular"),
                                ("large", "early"), ("large", "regular")]:
            rows = {("small", "early"): [(4, 3), (3, 2), (4, 3), (4, 4)],
                    ("small", "regular"): [(4, 1), (3, 0), (4, 1), (4, 1)],
                    ("large", "early"): [(10, 7), (12, 9), (11, 8), (9, 7)],
                    ("large", "regular"): [(10, 2), (12, 2), (11, 1), (9, 3)]}[(size, departure)]
            for index, (rooms, misses) in enumerate(rows, 1):
                conn.execute("INSERT INTO historic_breakfasts VALUES (%s,%s,%s,%s,%s) "
                             "ON CONFLICT DO NOTHING",
                             (f"MEAL-{size.upper()}-{departure.upper()}-{index:02}",
                              size, departure, rooms, misses))
        conn.commit()


@pytest.fixture()
def conn():
    connection = psycopg.connect(TEST_URL, row_factory=dict_row)
    connection.execute(
        "TRUNCATE meal_redemptions, signed_moves, transfer_intents, room_forecasts, "
        "forecast_trial_candidates, forecast_trial_holdouts, forecast_trials, "
        "forecast_version_withdrawals, forecast_weight_versions, active_forecast_version, "
        "group_rooms, breakfast_stays RESTART IDENTITY CASCADE")
    baseline = connection.execute(
        "INSERT INTO forecast_weight_versions(weights,weights_sha256,status) VALUES (%s,%s,'active') "
        "RETURNING id",
        (psycopg.types.json.Jsonb(BASELINE), forecast_versions.digest(BASELINE))).fetchone()
    connection.execute("INSERT INTO active_forecast_version(singleton,version_id) VALUES (true,%s)",
                       (baseline["id"],))
    try:
        yield connection
    finally:
        connection.rollback()
        connection.close()


def _now():
    return datetime.now(timezone.utc)


def _live_stay(conn, code="STAY-LIVE", rooms=("ROOM-201", "ROOM-203")):
    """A stay whose cutoff has passed but whose service is still open, with an early checkout."""
    moment = _now()
    conn.execute("INSERT INTO breakfast_stays VALUES (%s,'剧班',%s,%s,%s)",
                 (code, moment - timedelta(hours=2), moment - timedelta(minutes=30),
                  moment + timedelta(hours=2)))
    conn.execute("INSERT INTO group_rooms(code,stay_code,room_label,planned_departure,"
                 "actual_departure,allocated,capacity) VALUES "
                 "(%s,%s,'201',%s,%s,3,5),(%s,%s,'203',%s,NULL,1,4)",
                 (rooms[0], code, moment - timedelta(hours=1), moment - timedelta(minutes=40),
                  rooms[1], code, moment + timedelta(hours=1)))
    return code, rooms


def _forecast(conn, room_code):
    return forecast.calculate(conn, room_code)


def _trial(conn, code, holdout, candidates):
    form = forecast_versions.TrialForm(code=code, holdout=holdout, candidates=candidates)
    return forecast_versions.open_trial(conn, form, "admin")


def test_trial_scores_both_versions_on_the_same_holdout_and_activates_one(conn):
    report = _trial(conn, "TRIAL-1", HOLDOUT,
                    [forecast_versions.Weights(**PASSING), forecast_versions.Weights(**FAILING)])
    passed = [item["passed"] for item in report["candidates"]]
    assert passed == [True, False]
    for entry in report["candidates"][0]["metrics"]["classes"]:
        assert entry["holdout_rows"] == 1
        assert entry["candidate_mse"] <= entry["current_mse"]
    # The holdout stays never entered either fit: both are fitted on the rest.
    assert sorted(report["holdout"]) == sorted(HOLDOUT)
    with pytest.raises(Exception) as rejected:
        forecast_versions.activate(conn, "TRIAL-1", 2, "admin")
    assert "gate" in str(rejected.value)
    first = forecast_versions.activate(conn, "TRIAL-1", 1, "admin")
    assert first["replayed"] is False
    replay = forecast_versions.activate(conn, "TRIAL-1", 1, "admin")
    assert replay["replayed"] is True and replay["version"]["id"] == first["version"]["id"]


def test_trial_may_repeat_the_version_in_use_as_the_first_comparison(conn):
    """The usual current-vs-new trial: candidate 1 is the live version, candidate 2 is new."""
    report = _trial(conn, "TRIAL-CUR", HOLDOUT,
                    [forecast_versions.Weights(**BASELINE), forecast_versions.Weights(**PASSING)])
    assert [item["passed"] for item in report["candidates"]] == [True, True]
    first, second = report["candidates"]
    assert first["version_id"] == forecast_versions.active(conn)["id"]
    assert second["version_id"] != first["version_id"]
    # Automatic choice skips the version already in use.
    activated = forecast_versions.activate(conn, "TRIAL-CUR", None, "admin")
    assert activated["candidate"] == 2
    assert activated["version"]["id"] == second["version_id"]


def test_trial_can_be_opened_with_just_the_new_weights(conn):
    form = forecast_versions.TrialForm(code="TRIAL-ONE", holdout=HOLDOUT,
                                       weights=forecast_versions.Weights(**PASSING))
    report = forecast_versions.open_trial(conn, form, "admin")
    first, second = report["candidates"]
    assert first["version_id"] == forecast_versions.active(conn)["id"]
    assert second["passed"] is True
    activated = forecast_versions.activate(conn, "TRIAL-ONE", None, "admin")
    assert activated["candidate"] == 2


def test_activation_without_a_candidate_refuses_when_no_version_passes(conn):
    report = _trial(conn, "TRIAL-2", HOLDOUT,
                    [forecast_versions.Weights(**FAILING),
                     forecast_versions.Weights(full_match=1.0, single_match=2.0, no_match=1.0)])
    assert [item["passed"] for item in report["candidates"]] == [False, False]
    with pytest.raises(Exception) as refused:
        forecast_versions.activate(conn, "TRIAL-2", None, "admin")
    assert "Neither" in str(refused.value)


def test_a_missing_holdout_class_blocks_the_launch(conn):
    report = _trial(conn, "TRIAL-3", HOLDOUT[:2],
                    [forecast_versions.Weights(**PASSING), forecast_versions.Weights(**FAILING)])
    assert report["candidates"][0]["passed"] is False
    missing = [entry for entry in report["candidates"][0]["metrics"]["classes"]
               if entry["missing_sample"]]
    assert {entry["group_band"] for entry in missing} == {"small"}
    with pytest.raises(Exception):
        forecast_versions.activate(conn, "TRIAL-3", 1, "admin")


def test_a_new_transfer_must_cite_the_estimate_in_use(conn):
    _, rooms = _live_stay(conn)
    old = _forecast(conn, rooms[0])
    assert old["version_id"] == forecast_versions.active(conn)["id"]

    _trial(conn, "TRIAL-4", HOLDOUT,
           [forecast_versions.Weights(**PASSING), forecast_versions.Weights(**FAILING)])
    forecast_versions.activate(conn, "TRIAL-4", 1, "admin")
    with pytest.raises(Exception) as stale:
        transfers.propose(conn, rooms[0], transfers.IntentForm(
            code="TRANSFER-1", destination_room=rooms[1], servings=1,
            forecast_id=old["id"], absence_witness="WIT-1"), "operator")
    assert "superseded" in str(stale.value)

    current = _forecast(conn, rooms[0])
    assert current["version_id"] != old["version_id"]
    prepared = transfers.propose(conn, rooms[0], transfers.IntentForm(
        code="TRANSFER-1", destination_room=rooms[1], servings=1,
        forecast_id=current["id"], absence_witness="WIT-1"), "operator")
    assert prepared["forecast_id"] == current["id"]


def test_activation_alone_does_not_invalidate_a_waiting_transfer(conn):
    """A version taking over is not a withdrawal: earlier requests keep their estimate."""
    _, rooms = _live_stay(conn)
    first = _forecast(conn, rooms[0])
    transfers.propose(conn, rooms[0], transfers.IntentForm(
        code="TRANSFER-0", destination_room=rooms[1], servings=1,
        forecast_id=first["id"], absence_witness="WIT-0"), "operator")
    _trial(conn, "TRIAL-8", HOLDOUT,
           [forecast_versions.Weights(**PASSING), forecast_versions.Weights(**FAILING)])
    forecast_versions.activate(conn, "TRIAL-8", 1, "admin")
    assert transfers.detail(conn, "TRANSFER-0")["needs_reestimate"] is False
    assert transfers.flagged(conn) == []
    assert transfers.sign(conn, "TRANSFER-0", "admin")["servings"] == 1


def test_withdrawal_rolls_back_once_and_pending_transfers_need_a_recalculation(conn):
    _, rooms = _live_stay(conn)
    _trial(conn, "TRIAL-5", HOLDOUT,
           [forecast_versions.Weights(**PASSING), forecast_versions.Weights(**FAILING)])
    activated = forecast_versions.activate(conn, "TRIAL-5", 1, "admin")
    current = _forecast(conn, rooms[0])
    assert current["version_id"] == activated["version"]["id"]
    transfers.propose(conn, rooms[0], transfers.IntentForm(
        code="TRANSFER-2", destination_room=rooms[1], servings=1,
        forecast_id=current["id"], absence_witness="WIT-2"), "operator")

    withdrawn = forecast_versions.withdraw(conn, current["version_id"], "weights mis-keyed", "admin")
    assert withdrawn["replayed"] is False
    assert forecast_versions.active(conn)["id"] == withdrawn["restored"]["id"]
    assert withdrawn["restored"]["id"] != current["version_id"]

    pending = transfers.detail(conn, "TRANSFER-2")
    assert pending["needs_reestimate"] is True
    assert [row["code"] for row in transfers.flagged(conn)] == ["TRANSFER-2"]
    with pytest.raises(Exception) as blocked:
        transfers.sign(conn, "TRANSFER-2", "admin")
    assert "withdrawn" in str(blocked.value)

    # Retrying the withdrawal replays the stored move and does not roll back again.
    again = forecast_versions.withdraw(conn, current["version_id"], "weights mis-keyed", "admin")
    assert again["replayed"] is True
    assert forecast_versions.active(conn)["id"] == withdrawn["restored"]["id"]
    assert conn.execute("SELECT count(*) AS n FROM forecast_version_withdrawals").fetchone()["n"] == 1

    recalculated = _forecast(conn, rooms[0])
    assert recalculated["version_id"] == withdrawn["restored"]["id"]
    transfers.reestimate(conn, "TRANSFER-2", transfers.ReestimateForm(forecast_id=recalculated["id"]))
    assert transfers.flagged(conn) == []
    move = transfers.sign(conn, "TRANSFER-2", "admin")
    assert move["servings"] == 1
    # A signed transfer is never re-flagged and its portions stay accounted for.
    assert transfers.flagged(conn) == []
    assert transfers.detail(conn, "TRANSFER-2")["needs_reestimate"] is False


def test_a_concurrent_withdrawal_and_signing_settle_in_commit_order():
    """Two connections race on the version row lock; the first commit decides."""
    import threading

    with psycopg.connect(TEST_URL, row_factory=dict_row) as setup:
        setup.execute(
            "TRUNCATE meal_redemptions, signed_moves, transfer_intents, room_forecasts, "
            "forecast_trial_candidates, forecast_trial_holdouts, forecast_trials, "
            "forecast_version_withdrawals, forecast_weight_versions, active_forecast_version, "
            "group_rooms, breakfast_stays RESTART IDENTITY CASCADE")
        old = setup.execute(
            "INSERT INTO forecast_weight_versions(weights,weights_sha256,status) VALUES (%s,%s,'active') "
            "RETURNING id", (psycopg.types.json.Jsonb(BASELINE),
                             forecast_versions.digest(BASELINE))).fetchone()
        new = setup.execute(
            "INSERT INTO forecast_weight_versions(weights,weights_sha256,status,parent_version) "
            "VALUES (%s,%s,'candidate',%s) RETURNING id",
            (psycopg.types.json.Jsonb(PASSING), forecast_versions.digest(PASSING),
             old["id"])).fetchone()
        setup.execute("INSERT INTO active_forecast_version(singleton,version_id) VALUES (true,%s)",
                      (new["id"],))
        setup.execute("UPDATE forecast_weight_versions SET status='superseded' WHERE id=%s", (old["id"],))
        setup.execute("UPDATE forecast_weight_versions SET status='active' WHERE id=%s", (new["id"],))
        moment = _now()
        setup.execute("INSERT INTO breakfast_stays VALUES ('STAY-RACE','剧班',%s,%s,%s)",
                      (moment - timedelta(hours=2), moment - timedelta(minutes=30),
                       moment + timedelta(hours=2)))
        setup.execute(
            "INSERT INTO group_rooms(code,stay_code,room_label,planned_departure,actual_departure,"
            "allocated,capacity) VALUES ('ROOM-R1','STAY-RACE','201',%s,%s,3,5),"
            "('ROOM-R2','STAY-RACE','203',%s,NULL,1,4)",
            (moment - timedelta(hours=1), moment - timedelta(minutes=40), moment + timedelta(hours=1)))
        setup.execute(
            "INSERT INTO room_forecasts(room_code,alpha,beta,no_show_probability,model,"
            "history_digest,version_id) VALUES ('ROOM-R1',1,1,0.5,'{}',%s,%s)",
            ("0" * 64, new["id"]))
        estimate = setup.execute("SELECT max(id) AS id FROM room_forecasts").fetchone()["id"]
        setup.execute(
            "INSERT INTO transfer_intents VALUES ('TR-RACE','ROOM-R1','ROOM-R2',1,%s,'WIT-RACE','operator')",
            (estimate,))
        setup.commit()

    signing = psycopg.connect(TEST_URL, row_factory=dict_row)
    # The signing transaction already holds the version row; a withdrawal that
    # commits later must wait and then restore, leaving the signed move intact.
    signing.execute("SELECT 1 FROM forecast_weight_versions WHERE id=%s FOR UPDATE", (new["id"],))
    outcomes = {}

    def withdraw():
        try:
            with psycopg.connect(TEST_URL, row_factory=dict_row) as other:
                forecast_versions.withdraw(other, new["id"], "race test", "admin")
            outcomes["withdraw"] = "done"
        except Exception as error:  # pragma: no cover - diagnostic
            outcomes["withdraw"] = error

    worker = threading.Thread(target=withdraw)
    worker.start()
    try:
        transfers.sign(signing, "TR-RACE", "admin")
        signing.commit()
        outcomes["sign"] = "signed"
    except Exception as error:  # pragma: no cover - diagnostic
        outcomes["sign"] = error
    finally:
        signing.close()
        worker.join(timeout=10)
    assert outcomes["sign"] == "signed"
    assert outcomes["withdraw"] == "done"
    with psycopg.connect(TEST_URL, row_factory=dict_row) as check:
        assert check.execute("SELECT 1 FROM signed_moves WHERE intent_code='TR-RACE'").fetchone()
        assert forecast_versions.active(check)["id"] == old["id"]
        assert forecast_versions.withdrawal(check, new["id"]) is not None


def test_combined_withdrawal_and_signature_lets_the_withdrawal_win(conn):
    from domain import withdrawals
    _, rooms = _live_stay(conn)
    _trial(conn, "TRIAL-9", HOLDOUT,
           [forecast_versions.Weights(**PASSING), forecast_versions.Weights(**FAILING)])
    forecast_versions.activate(conn, "TRIAL-9", 1, "admin")
    current = _forecast(conn, rooms[0])
    transfers.propose(conn, rooms[0], transfers.IntentForm(
        code="TRANSFER-5", destination_room=rooms[1], servings=1,
        forecast_id=current["id"], absence_witness="WIT-5"), "operator")
    outcome = withdrawals.submit(conn, withdrawals.WithdrawalSubmission(
        version_id=current["version_id"], reason="withdraw while signing",
        transfer_code="TRANSFER-5"), "admin")
    # The withdrawal lands first, so the signature against the withdrawn estimate is refused.
    assert outcome["withdrawal"]["replayed"] is False
    assert outcome["action"]["ok"] is False
    assert "withdrawn" in outcome["action"]["detail"]
    assert conn.execute("SELECT 1 FROM signed_moves WHERE intent_code='TRANSFER-5'").fetchone() is None
    # The withdrawal itself is not rolled back by the refused signature.
    assert forecast_versions.active(conn)["id"] == outcome["withdrawal"]["restored"]["id"]


def test_signing_after_withdrawal_accepts_a_recalculated_estimate_directly(conn):
    _, rooms = _live_stay(conn)
    _trial(conn, "TRIAL-6", HOLDOUT,
           [forecast_versions.Weights(**PASSING), forecast_versions.Weights(**FAILING)])
    forecast_versions.activate(conn, "TRIAL-6", 1, "admin")
    current = _forecast(conn, rooms[0])
    transfers.propose(conn, rooms[0], transfers.IntentForm(
        code="TRANSFER-3", destination_room=rooms[1], servings=1,
        forecast_id=current["id"], absence_witness="WIT-3"), "operator")
    forecast_versions.withdraw(conn, current["version_id"], "bad weights", "admin")
    recalculated = _forecast(conn, rooms[0])
    signed = transfers.sign(conn, "TRANSFER-3", "admin", replacement=recalculated["id"])
    assert signed["intent_code"] == "TRANSFER-3"
    assert transfers.intent(conn, "TRANSFER-3")["forecast_id"] == recalculated["id"]


def test_withdrawal_equalizes_restored_version_estimates_and_keeps_signed_portions(conn):
    from domain import counter
    _, rooms = _live_stay(conn)
    legacy = _forecast(conn, rooms[0])  # Produced by the seeded active version.
    _trial(conn, "TRIAL-7", HOLDOUT,
           [forecast_versions.Weights(**PASSING), forecast_versions.Weights(**FAILING)])
    forecast_versions.activate(conn, "TRIAL-7", 1, "admin")
    current = _forecast(conn, rooms[0])
    transfers.propose(conn, rooms[0], transfers.IntentForm(
        code="TRANSFER-4", destination_room=rooms[1], servings=2,
        forecast_id=current["id"], absence_witness="WIT-4"), "operator")
    transfers.sign(conn, "TRANSFER-4", "admin")
    before = counter.balance(conn, rooms[1])
    forecast_versions.withdraw(conn, current["version_id"], "bad weights", "admin")
    after = counter.balance(conn, rooms[1])
    assert after["entitlement"] == before["entitlement"] == 3
    assert counter.redeem(conn, rooms[1], counter.RedeemForm(ref="MEAL-1", servings=1),
                          "operator")["consumed"] == 1
    # Late estimates still carry their own version; only the active pointer moved.
    assert legacy["version_id"] == forecast_versions.active(conn)["id"]
    assert current["version_id"] != forecast_versions.active(conn)["id"]

