CREATE TABLE historic_breakfasts(code text PRIMARY KEY, group_band text NOT NULL CHECK(group_band IN ('small','large')),
    departure_band text NOT NULL CHECK(departure_band IN ('early','regular')),
    rooms integer NOT NULL CHECK(rooms>0), no_shows integer NOT NULL CHECK(no_shows BETWEEN 0 AND rooms));
CREATE TABLE room_forecasts(id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,room_code text NOT NULL REFERENCES group_rooms(code),
    alpha float NOT NULL CHECK(alpha>0),beta float NOT NULL CHECK(beta>0),
    no_show_probability float NOT NULL CHECK(no_show_probability BETWEEN 0 AND 1),model jsonb NOT NULL,
    history_digest text NOT NULL CHECK(length(history_digest)=64), UNIQUE(room_code,id));
