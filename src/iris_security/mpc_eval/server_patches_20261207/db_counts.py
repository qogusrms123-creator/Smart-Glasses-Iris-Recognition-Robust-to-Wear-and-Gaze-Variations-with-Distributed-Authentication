import sqlite3, sys
db = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
print("devices", [(d, v, r is not None) for d, v, r in db.execute("select device, allowed_version, revoked_at from devices order by device")])
print("templates", list(db.execute("select device, version, active from templates order by device, version")))
print("sessions_with_shares", list(db.execute("select operation, state, count(*) from sessions where share_pair<>'' group by operation, state")))
print("journal", db.execute("pragma journal_mode").fetchone())
