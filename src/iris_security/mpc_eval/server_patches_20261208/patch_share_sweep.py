"""Wipe the share pairs of sessions that can no longer run (2026-12-08).

usage: python3 patch_share_sweep.py <iris-secure dir>
Edits party_node.py (string replacements, each must match exactly once) and its MANIFEST hash.

Found 2026-12-07: a client that stops after /auth/prepare (crash, network loss, a forged receipt it refused)
leaves one replicated probe pair per server in 'sessions' until the device's next enrollment.
Reserve and run already refuse once the nonce (= ticket) expired, so such a session is dead at expiry:
  auth   PREPARED  -> EXPIRED, share_pair='' once nonces.expires has passed
  enroll PREPARED  -> EXPIRED, share_pair='' once the stage window (expires + ENROLL_STAGE_WINDOW) has passed
  either, when its nonce row is already gone (/nonce deletes rows 2 h after the stage window), at once
  (12-08 on A/B/C: the 2 abandoned auth sessions per server had no nonce row left)
STAGED enrollments are untouched (they never expire by design; enroll-resume finishes them).
Runs in the existing heartbeat thread every 30 s and once at startup.
"""
import hashlib
import sys
from pathlib import Path

EDITS = [
    (b"""def heartbeat(s):
    \"\"\"Lets the admin CLI (revoke-device) tell whether this service is running.\"\"\"
    f=s.state_dir/HEARTBEAT
    while True:
        try:
            f.write_text(json.dumps({'pid':os.getpid(),'ts':int(time.time())}));os.chmod(f,0o600)
        except OSError:pass
        time.sleep(5)
""",
     b"""SWEEP_EVERY_S=30
SWEEP_GRACE_S=5

def sweep_expired_shares(s,now=None):
    \"\"\"2026-12-08 sec: a prepared session that can no longer run must not keep its share pair.
    /auth/reserve and /auth/run refuse once the nonce expired; /enroll/stage after the stage window.\"\"\"
    now=int(time.time() if now is None else now)
    with dbconnect(s) as db:
        # no nonce row = expired long ago (/nonce deletes rows 2 h after the stage window; prepare, reserve,
        # run and stage all refuse a session without its nonce row)
        a=db.execute("update sessions set state='EXPIRED', share_pair='' where operation='auth' and state='PREPARED' "
                     "and share_pair<>'' and (session not in (select session from nonces) "
                     "or session in (select session from nonces where expires<=?))",
                     (now-SWEEP_GRACE_S,)).rowcount
        e=db.execute("update sessions set state='EXPIRED', share_pair='' where operation='enroll' and state='PREPARED' "
                     "and share_pair<>'' and (session not in (select session from nonces) "
                     "or session in (select session from nonces where expires<=?))",
                     (now-ENROLL_STAGE_WINDOW-SWEEP_GRACE_S,)).rowcount
    return a,e

def heartbeat(s):
    \"\"\"Lets the admin CLI (revoke-device) tell whether this service is running.
    Also sweeps dead prepared sessions (sweep_expired_shares) every SWEEP_EVERY_S.\"\"\"
    f=s.state_dir/HEARTBEAT
    last_sweep=-SWEEP_EVERY_S
    while True:
        try:
            f.write_text(json.dumps({'pid':os.getpid(),'ts':int(time.time())}));os.chmod(f,0o600)
        except OSError:pass
        if time.monotonic()-last_sweep>=SWEEP_EVERY_S:
            last_sweep=time.monotonic()
            try:
                a,e=sweep_expired_shares(s)
                if a or e:print(f'SWEEP expired prepared sessions auth={a} enroll={e}',flush=True)
            except Exception as exc:
                print('SWEEP failed',type(exc).__name__,flush=True)
        time.sleep(5)
"""),
]


def main():
    root = Path(sys.argv[1]).expanduser()
    path = root / "party_node.py"
    data = path.read_bytes()
    if b"def sweep_expired_shares" in data:
        print("already patched")
        return
    before = hashlib.sha256(data).hexdigest()
    for old, new in EDITS:
        if data.count(old) != 1:
            raise SystemExit(f"party_node.py: expected once, found {data.count(old)}: {old[:60]!r}")
        data = data.replace(old, new)
    compile(data, str(path), "exec")
    man = root / "MANIFEST_SHA256.json"
    m = man.read_bytes()
    if m.count(before.encode()) != 1:
        raise SystemExit("manifest: party_node.py hash not found once")
    after = hashlib.sha256(data).hexdigest()
    path.write_bytes(data)
    man.write_bytes(m.replace(before.encode(), after.encode()))
    print("party_node.py", before[:16], "->", after[:16])


if __name__ == "__main__":
    main()
