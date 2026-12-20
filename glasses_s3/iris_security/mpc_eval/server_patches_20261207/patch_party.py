"""Activation deletes older template versions and the enrollment share copy (2026-12-07).

usage: python3 patch_party.py <iris-secure dir>
Edits party_node.py (one block, string replacement) and its hash in MANIFEST_SHA256.json.
"""
import hashlib
import sys
from pathlib import Path

OLD = b"""            db.execute("update sessions set state='ENROLLED' where session=?",(sid,))
            # older staged/prepared enrollments of the same device+version can never be used now
            db.execute("update sessions set state='SUPERSEDED', share_pair='' where operation='enroll' and device=? and version=? "
                       "and session<>? and state in ('PREPARED','STAGED')",(row['device'],row['version'],sid))
            return sign('ENROLLED')"""
NEW = b"""            # 2026-12-07 sec: the template row is now the only copy; the session keeps no share
            db.execute("update sessions set state='ENROLLED', share_pair='' where session=?",(sid,))
            # older staged/prepared enrollments of the same device+version can never be used now
            db.execute("update sessions set state='SUPERSEDED', share_pair='' where operation='enroll' and device=? and version=? "
                       "and session<>? and state in ('PREPARED','STAGED')",(row['device'],row['version'],sid))
            # 2026-12-07 sec: a new version revokes every older template of this device (cancelable re-issue:
            # the old rotation key's template must not stay usable or stored). secure_delete zeroes the pages.
            old=db.execute('delete from templates where device=? and version<?',(row['device'],row['version'])).rowcount
            db.execute("update sessions set share_pair='', state=case when state in ('PREPARED','STAGED') then 'SUPERSEDED' "
                       "else state end where operation='enroll' and device=? and version<? and share_pair<>''",
                       (row['device'],row['version']))
            if old:
                db.execute('insert into device_audit(ts,device,action,detail) values(?,?,?,?)',
                           (int(time.time()),row['device'],'old_templates_deleted',
                            json.dumps({'new_version':row['version'],'templates_deleted':old})))
            return sign('ENROLLED')"""

pkg = Path(sys.argv[1]).expanduser()
f = pkg / "party_node.py"
b = f.read_bytes()
if b.count(OLD) != 1:
    raise SystemExit(f"party_node.py: expected block once, found {b.count(OLD)}")
before = hashlib.sha256(b).hexdigest()
f.write_bytes(b.replace(OLD, NEW))
after = hashlib.sha256(f.read_bytes()).hexdigest()
man = pkg / "MANIFEST_SHA256.json"
m = man.read_bytes()
if m.count(before.encode()) != 1:
    raise SystemExit("manifest: party_node.py hash not found once")
man.write_bytes(m.replace(before.encode(), after.encode()))
print("party_node.py", before[:16], "->", after[:16])
