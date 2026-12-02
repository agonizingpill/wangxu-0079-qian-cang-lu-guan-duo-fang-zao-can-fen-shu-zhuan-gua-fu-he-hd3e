-- Versioned grouped no-show weights.  The three numbers weight a historical
-- stay by how many of (group band, departure band) it matches the target room:
-- full match, one match, or none.  Exactly one version is active at a time.
CREATE TABLE forecast_weight_versions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    weights jsonb NOT NULL CHECK (jsonb_typeof(weights) = 'object'),
    weights_sha256 text NOT NULL CHECK (length(weights_sha256) = 64),
    status text NOT NULL CHECK (status IN ('candidate', 'active', 'superseded', 'withdrawn')),
    parent_version bigint REFERENCES forecast_weight_versions(id),
    created_by text REFERENCES users(username),
    created_at timestamptz NOT NULL DEFAULT now(),
    activated_at timestamptz,
    withdrawn_at timestamptz
);
CREATE UNIQUE INDEX forecast_weight_versions_one_active
    ON forecast_weight_versions(status) WHERE status = 'active';

-- The weights that were hard-coded in forecast.calculate before versioning.
INSERT INTO forecast_weight_versions(weights, weights_sha256, status)
VALUES ('{"full_match": 1.0, "no_match": 0.0, "single_match": 0.25}'::jsonb,
        'e72958b9c1e8d13f1ec5d243111e69f2b13efda4840969e4b52a7180a4ea156a',
        'active');

CREATE TABLE active_forecast_version (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    version_id bigint NOT NULL REFERENCES forecast_weight_versions(id),
    activated_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO active_forecast_version(singleton, version_id)
SELECT true, id FROM forecast_weight_versions WHERE status = 'active';

-- Every estimate records the weight version that produced it, so a transfer
-- can tell whether the estimate is still the active one.
ALTER TABLE room_forecasts ADD COLUMN version_id bigint REFERENCES forecast_weight_versions(id);
UPDATE room_forecasts SET version_id = (
    SELECT id FROM forecast_weight_versions WHERE status = 'active' LIMIT 1
);
UPDATE room_forecasts SET version_id = (SELECT min(id) FROM forecast_weight_versions)
WHERE version_id IS NULL;
ALTER TABLE room_forecasts ALTER COLUMN version_id SET NOT NULL;
CREATE INDEX room_forecasts_by_version ON room_forecasts(version_id);

-- A trial fixes the supervisor's holdout stays and scores two candidate weight
-- sets on them.  Holdout rows never enter either candidate's fit.
CREATE TABLE forecast_trials (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code text NOT NULL UNIQUE,
    base_version bigint NOT NULL REFERENCES forecast_weight_versions(id),
    status text NOT NULL DEFAULT 'evaluated' CHECK (status IN ('evaluated', 'activated')),
    created_by text NOT NULL REFERENCES users(username),
    created_at timestamptz NOT NULL DEFAULT now(),
    activated_candidate smallint CHECK (activated_candidate IN (1, 2)),
    activated_version bigint REFERENCES forecast_weight_versions(id),
    activated_at timestamptz,
    CHECK (status <> 'activated' OR (activated_candidate IS NOT NULL AND activated_version IS NOT NULL))
);
CREATE TABLE forecast_trial_holdouts (
    trial_id bigint NOT NULL REFERENCES forecast_trials(id) ON DELETE CASCADE,
    history_code text NOT NULL REFERENCES historic_breakfasts(code),
    PRIMARY KEY (trial_id, history_code)
);
CREATE TABLE forecast_trial_candidates (
    trial_id bigint NOT NULL REFERENCES forecast_trials(id) ON DELETE CASCADE,
    candidate_no smallint NOT NULL CHECK (candidate_no IN (1, 2)),
    version_id bigint NOT NULL REFERENCES forecast_weight_versions(id),
    passed boolean NOT NULL,
    metrics jsonb NOT NULL,
    PRIMARY KEY (trial_id, candidate_no)
);
-- A trial version is a candidate until it is promoted; a failed trial's
-- versions stay candidate as an audit record and are never estimated with.

-- One withdrawal per version.  A retry returns the stored row and never moves
-- the active pointer a second time.
CREATE TABLE forecast_version_withdrawals (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    version_id bigint NOT NULL UNIQUE REFERENCES forecast_weight_versions(id),
    restored_version bigint REFERENCES forecast_weight_versions(id),
    reason text NOT NULL,
    withdrawn_by text NOT NULL REFERENCES users(username),
    withdrawn_at timestamptz NOT NULL DEFAULT now()
);
