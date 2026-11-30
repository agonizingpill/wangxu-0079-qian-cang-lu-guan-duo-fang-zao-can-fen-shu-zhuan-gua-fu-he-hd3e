CREATE TABLE breakfast_stays(code text PRIMARY KEY, group_label text NOT NULL,
    service_opens timestamptz NOT NULL, no_show_cutoff timestamptz NOT NULL,
    service_closes timestamptz NOT NULL, CHECK(service_opens<no_show_cutoff AND no_show_cutoff<service_closes));
CREATE TABLE group_rooms(code text PRIMARY KEY, stay_code text NOT NULL REFERENCES breakfast_stays(code),
    room_label text NOT NULL, planned_departure timestamptz NOT NULL, actual_departure timestamptz,
    allocated integer NOT NULL CHECK(allocated BETWEEN 1 AND 12), capacity integer NOT NULL CHECK(capacity BETWEEN allocated AND 16),
    UNIQUE(stay_code,room_label));
CREATE TABLE meal_redemptions(ref text PRIMARY KEY, room_code text NOT NULL REFERENCES group_rooms(code),
    servings integer NOT NULL CHECK(servings>0), redeemed_by text NOT NULL REFERENCES users(username),
    recorded_at timestamptz NOT NULL DEFAULT now());
