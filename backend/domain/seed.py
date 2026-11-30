"""Seed a past breakfast group and four historical departure cohorts."""
PRIOR = {
    ("small", "early"): [(4, 3), (3, 2), (4, 3), (4, 4)],
    ("small", "regular"): [(4, 1), (3, 0), (4, 1), (4, 1)],
    ("large", "early"): [(10, 7), (12, 9), (11, 8), (9, 7)],
    ("large", "regular"): [(10, 2), (12, 2), (11, 1), (9, 3)],
}


def seed(conn):
    conn.execute("INSERT INTO breakfast_stays VALUES ('STAY-ARCHIVE','湾萍旅馆往期剧班',"
                 "'2025-11-30T00:00:00Z','2025-11-30T01:00:00Z','2025-11-30T02:00:00Z') ON CONFLICT DO NOTHING")
    conn.execute(
        "INSERT INTO group_rooms(code,stay_code,room_label,planned_departure,allocated,capacity) VALUES "
        "('ROOM-ARCH-A','STAY-ARCHIVE','旧馆201','2025-11-30T00:20:00Z',2,3),"
        "('ROOM-ARCH-B','STAY-ARCHIVE','旧馆203','2025-11-30T03:00:00Z',2,4) ON CONFLICT DO NOTHING"
    )
    with conn.cursor() as cursor:
        cursor.executemany("INSERT INTO historic_breakfasts VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                           [(f"MEAL-{size.upper()}-{departure.upper()}-{i:02}",size,departure,n,miss)
                            for (size,departure),rows in PRIOR.items() for i,(n,miss) in enumerate(rows,1)])
