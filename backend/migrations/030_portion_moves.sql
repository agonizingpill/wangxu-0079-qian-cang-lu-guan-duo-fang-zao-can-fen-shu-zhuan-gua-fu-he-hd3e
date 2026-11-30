CREATE TABLE transfer_intents(code text PRIMARY KEY, source_room text NOT NULL REFERENCES group_rooms(code),
    destination_room text NOT NULL REFERENCES group_rooms(code), servings integer NOT NULL CHECK(servings>0),
    forecast_id bigint NOT NULL,absence_witness text NOT NULL UNIQUE,prepared_by text NOT NULL REFERENCES users(username),
    CHECK(source_room<>destination_room), FOREIGN KEY(source_room,forecast_id) REFERENCES room_forecasts(room_code,id));
CREATE TABLE signed_moves(intent_code text PRIMARY KEY REFERENCES transfer_intents(code),
    source_room text UNIQUE NOT NULL REFERENCES group_rooms(code), destination_room text NOT NULL REFERENCES group_rooms(code),
    servings integer NOT NULL CHECK(servings>0), signed_by text NOT NULL REFERENCES users(username),
    signed_at timestamptz NOT NULL DEFAULT now());
