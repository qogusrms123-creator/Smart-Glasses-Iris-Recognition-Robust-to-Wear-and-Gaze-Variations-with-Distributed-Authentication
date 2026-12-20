"""One-time cleanup matching the 2026-12-07 activation patch.

usage: python3 cleanup_shares.py <party_state.sqlite3> [--apply]
  - templates older than the device's newest ACTIVE version are deleted
  - enrollment sessions keep no share copy (ENROLLED: the template row is the copy; older versions: unusable)
Then VACUUM and search the DB file for every removed share text. Prints counts only, never share text.
"""
import json
import sqlite3
import sys
import time
from pathlib import Path

path, apply = Path(sys.argv[1]), "--apply" in sys.argv
db = sqlite3.connect(path, timeout=10, isolation_level=None)
db.execute("pragma busy_timeout=10000")
db.execute("pragma secure_delete=ON")
db.execute("BEGIN IMMEDIATE")
newest = dict(db.execute("select device, max(version) from templates where active=1 group by device"))
old_t = [(d, v, p) for d, v, p in db.execute("select device, version, pair from templates")
         if d in newest and v < newest[d]]
live = {p for (p,) in db.execute("select pair from templates")} - {p for _, _, p in old_t}
sess = list(db.execute("select session, device, version, state, share_pair from sessions "
                       "where operation='enroll' and share_pair<>'' and "
                       "(state='ENROLLED' or version < coalesce((select max(version) from templates t "
                       "where t.device=sessions.device and t.active=1), -1))"))
removed = [p for _, _, p in old_t] + [s[4] for s in sess]
print("old templates:", [(d, v) for d, v, _ in old_t])
print("enroll session copies:", [(s[1], s[2], s[3]) for s in sess])
if not apply:
    db.execute("ROLLBACK")
    raise SystemExit("dry run")
for d, v, _ in old_t:
    db.execute("delete from templates where device=? and version=?", (d, v))
for s in sess:
    db.execute("update sessions set share_pair='', state=case when state in ('PREPARED','STAGED') "
               "then 'SUPERSEDED' else state end where session=?", (s[0],))
by_dev = {}
for d, v, _ in old_t:
    by_dev.setdefault(d, []).append(v)
for d, vs in by_dev.items():
    db.execute("insert into device_audit(ts,device,action,detail) values(?,?,?,?)",
               (int(time.time()), d, "old_templates_deleted",
                json.dumps({"versions": vs, "by": "security-cleanup-20261207"})))
db.execute("COMMIT")
db.execute("vacuum")
blob = path.read_bytes()
# a removed text that is still the live template of the same device would be found legitimately (ENROLLED copy)
must_be_gone = [p for p in removed if p and p not in live]
print("removed:", len(old_t), "templates,", len(sess), "session copies; residue in DB file:",
      sum(p.encode() in blob for p in must_be_gone), "of", len(must_be_gone), "checked")
