"""Per-device attempt limits for authentication (2026-12-07).

usage: python3 patch_lockout.py <iris-secure dir>
Edits party_node.py (string replacements, each must match exactly once) and its MANIFEST hash.
"""
import hashlib
import sys
from pathlib import Path

EDITS = [
    # 1. constants + lock rule
    (b"""REGISTER_RATE=60            # register requests per minute per server (cheap HMAC first, then signature)
""",
     b"""REGISTER_RATE=60            # register requests per minute per server (cheap HMAC first, then signature)

# 2026-12-07 sec: per-device attempt limits. Each server decides ALONE from its own signed decisions,
# so one server refusing is enough (3-of-3). Counted per device and template version.
AUTH_DEVICE_RATE=10         # signed auth requests per minute per device (after signature + fresh nonce)
AUTH_FAIL_LOCK=5            # consecutive DENY -> no new auth for AUTH_FAIL_LOCK_S after the last DENY
AUTH_FAIL_LOCK_S=900
AUTH_FAIL_HARD=10           # consecutive DENY -> locked until 'party_node.py unlock-device' on this server

def auth_lock_reason(db,device,version,now=None):
    \"\"\"None, or why new auth sessions of this device are refused on this server.
    ACCEPT ends the streak. ABORT/ERROR revealed no decision: they neither count nor end it.
    A new template version (re-enrollment) and unlock-device both start a new count.\"\"\"
    now=int(time.time() if now is None else now)
    since=db.execute("select coalesce(max(ts),0) from device_audit where device=? and action='auth_unlocked'",
                     (device,)).fetchone()[0]
    rows=db.execute("select decision,completed_at from sessions where operation='auth' and device=? and version=? "
                    "and completed_at is not null and completed_at>=? order by completed_at desc, rowid desc limit 200",
                    (device,version,since)).fetchall()
    fails,last=0,None
    for decision,completed in rows:
        if decision=='ACCEPT':break
        if decision=='DENY':
            fails+=1
            last=completed if last is None else last
    if fails>=AUTH_FAIL_HARD:return 'device_locked_admin_unlock_required'
    if fails>=AUTH_FAIL_LOCK and now<last+AUTH_FAIL_LOCK_S:
        return 'device_locked_retry_after_%ds'%(last+AUTH_FAIL_LOCK_S-now)
    return None
"""),
    # 2. /nonce: refuse early (read only; nothing is consumed for the device)
    (b"""                    if not dev or dev['allowed_version']!=tb['version']:raise ValueError('unregistered_device_or_wrong_version')
""",
     b"""                    if not dev or dev['allowed_version']!=tb['version']:raise ValueError('unregistered_device_or_wrong_version')
                    if tb['operation']=='auth':
                        lock=auth_lock_reason(db,tb['device'],tb['version'])
                        if lock:raise ValueError(lock)
"""),
    # 3. prepare: rate + lock, only for a valid signature over a fresh nonce (replays cannot burn the budget)
    (b"""            raise ValueError('nonce_missing_expired_or_used')
        if operation=='auth':
            enr=""",
     b"""            raise ValueError('nonce_missing_expired_or_used')
        if operation=='auth':
            lock=auth_lock_reason(db,tb['device'],tb['version'])
            if lock:raise ValueError(lock)
            if not _rate_ok(s,'auth:'+tb['device'],AUTH_DEVICE_RATE):raise ValueError('device_rate_limited')
        if operation=='auth':
            enr="""),
    # 4. reserve/run: last check right before the MPC can start (earlier sessions' decisions are in by now)
    (b"""                    if not ttl or ttl['expires']<=time.time():raise ValueError('session_expired')
                    check_not_revoked(db,row['device'])
""",
     b"""                    if not ttl or ttl['expires']<=time.time():raise ValueError('session_expired')
                    check_not_revoked(db,row['device'])
                    lock=auth_lock_reason(db,row['device'],row['version'])
                    if lock:raise ValueError(lock)
"""),
    # 5. CLI: unlock-device
    (b"""    for command in ('init','add-device','authorize-version','config-monitor','serve','status','revoke-device','reapply-revocations',
                    'issue-enroll-token','cancel-enroll-token'):""",
     b"""    for command in ('init','add-device','authorize-version','config-monitor','serve','status','revoke-device','reapply-revocations',
                    'issue-enroll-token','cancel-enroll-token','unlock-device'):"""),
    (b"""        if command=='cancel-enroll-token':
            ss.add_argument('--device',required=True)
""",
     b"""        if command=='cancel-enroll-token':
            ss.add_argument('--device',required=True)
        if command=='unlock-device':
            ss.add_argument('--device',required=True)
            ss.add_argument('--reason',required=True,help='short audit note, e.g. owner verified in person')
"""),
    (b"""    elif a.cmd=='status':
""",
     b"""    elif a.cmd=='unlock-device':
        if not 1<=len(a.reason)<=200:raise SystemExit('reason must be 1-200 chars')
        import getpass
        setup_db(db_path)
        with closing(sqlite3.connect(db_path)) as db, db:
            if not db.execute('select 1 from devices where device=?',(a.device,)).fetchone():raise SystemExit('unknown_device')
            db.execute('insert into device_audit(ts,device,action,detail) values(?,?,?,?)',
                       (int(time.time()),a.device,'auth_unlocked',json.dumps({'reason':a.reason,'by':getpass.getuser()})))
        print('UNLOCKED:',a.device,'on',a.role,'- unlock it on the other two servers too')
    elif a.cmd=='status':
"""),
    # 6. status shows current locks
    (b"""            out['audit_last_20']=""",
     b"""            out['auth_locks']={d:auth_lock_reason(db,d,v) for d,v in db.execute(
                'select device,allowed_version from devices where revoked_at is null').fetchall()}
            out['audit_last_20']="""),
]

pkg = Path(sys.argv[1]).expanduser()
f = pkg / "party_node.py"
b = f.read_bytes()
before = hashlib.sha256(b).hexdigest()
for old, new in EDITS:
    if b.count(old) != 1:
        raise SystemExit(f"party_node.py: expected once, found {b.count(old)}: {old[:70]!r}")
    b = b.replace(old, new)
f.write_bytes(b)
after = hashlib.sha256(b).hexdigest()
man = pkg / "MANIFEST_SHA256.json"
m = man.read_bytes()
if m.count(before.encode()) != 1:
    raise SystemExit("manifest: party_node.py hash not found once")
man.write_bytes(m.replace(before.encode(), after.encode()))
print("party_node.py", before[:16], "->", after[:16])
