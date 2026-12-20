#!/usr/bin/env python3
"""Per-party authenticated input broker + MPC runner + signed result. Capstone prototype.

Release v6.1 (FINAL) = v6 (all-party reservation, status tokens, explicit DB close, idempotent run)
                     + v5.2 (two-phase enrollment with automatic rollback, /auth/cancel, sandboxed real-MPC tests).
Release V7           = v6.1 + (B) startup cleanup of leftover MPC input files, (C) per-server device
                       revocation with share deletion, (D) signed read-only device list for the monitor.
                       The client side (A) moved to 3-of-3 judgment; the wire protocol is unchanged.
Release V10          = V9 content (factory pre-registration, USB factory station) under a new release name.
Release V8           = V7 + automatic first registration of a glass: one-time per-server enrollment secrets
                       (issued on each server), HMAC-bound requests, proof of key possession, and the same
                       PREPARED -> REGISTERED 3-of-3 commit pattern as iris enrollment. No admin step per glass.
"""
import argparse
import base64
import json
import hmac
import hashlib
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing, contextmanager
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from iris_common import *

DB_NAME='party_state.sqlite3'
MAX_BODY=14000
# v6.1 enrollment = PREPARED -> STAGED -> ACTIVE (two-phase):
#   stage    needs 3 PREPARED receipts; allowed up to ENROLL_STAGE_WINDOW after the ticket expired.
#            A staged template is NOT used for authentication.
#   activate needs 3 STAGED receipts (= every node holds the template). No deadline, idempotent.
# If staging does not reach all 3 nodes, no node can ever activate that session: nothing becomes
# active anywhere and the device simply enrolls again (automatic rollback). Inert staged/prepared
# shares are cleared when another session for the same device+version activates, and PREPARED-only
# enroll sessions are cleared after the stage window.
ENROLL_STAGE_WINDOW=3600
MPC_TIMEOUT=600
# v6.2 device management
REVOKE_POLL=1.0               # seconds between revocation checks while an MPC run is in progress
LIST_REQUEST_SKEW=60          # V7 policy: monitor read request issued within +-60 s of server time
LIST_NONCE_KEEP=120           # request nonces kept in SQLite for 120 s (replay refused, also after restart)
LIST_REQUEST_MAX=2048         # bytes
MONITOR_READ_PUB='monitor_read.pub.pem'   # in the role state dir; absent -> /admin/devices disabled
# V6 coordination: a short exclusive lease across all three parties prevents
# two clients from starting mismatched MP-SPDZ jobs on different hosts.
RESERVATION_TTL=60


def mpc_launch_command(root, arguments, os_name=None):
    """Launch the official native MPC binary on Linux.

    Windows-local integration tests use a Python fake saved under the
    sy-rep-ring-party.x name, not an actual MP-SPDZ executable. Windows
    cannot execute a shebang script with a .x extension directly, so the
    test fixture is launched through this Python interpreter instead.
    This compatibility path does not apply to Linux production servers.
    """
    if os_name is None:
        os_name = os.name
    native = Path(root) / 'sy-rep-ring-party.x'
    if os_name == 'nt':
        with native.open('rb') as f:
            first_bytes = f.read(2)
        if first_bytes == b'#!':
            return [sys.executable, str(native), *arguments]
    return ['./sy-rep-ring-party.x', *arguments]

@contextmanager
def dbconnect(s):
    """Always close SQLite handles, including on exceptions and worker restarts."""
    db=sqlite3.connect(s.db_path,timeout=10)
    try:
        db.row_factory=sqlite3.Row
        db.execute('pragma busy_timeout=10000')
        db.execute('pragma secure_delete=ON')   # v6.2: freed pages that held shares are zeroed
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()

def setup_db(path):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    c=sqlite3.connect(path)
    c.executescript('''
    CREATE TABLE IF NOT EXISTS devices(device TEXT PRIMARY KEY, public_pem TEXT NOT NULL, allowed_version INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS templates(device TEXT, version INTEGER, pair TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(device,version));
    CREATE TABLE IF NOT EXISTS nonces(session TEXT PRIMARY KEY, digest TEXT NOT NULL, nonce TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0, expires INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS sessions(session TEXT PRIMARY KEY, device TEXT NOT NULL, version INTEGER NOT NULL, operation TEXT NOT NULL, message_hash TEXT NOT NULL, share_pair TEXT NOT NULL, state TEXT NOT NULL, receipt TEXT, result TEXT, status_token_hash TEXT);
    ''')
    # Safe idempotent migration for existing v5.1 SQLite databases.
    cols={x[1] for x in c.execute('PRAGMA table_info(sessions)')}
    if 'status_token_hash' not in cols:
        c.execute('ALTER TABLE sessions ADD COLUMN status_token_hash TEXT')
    # v6.1: remember which enrollment session produced the active template.
    if 'session' not in {x[1] for x in c.execute('PRAGMA table_info(templates)')}:
        c.execute('ALTER TABLE templates ADD COLUMN session TEXT')
    # V7: device management. Existing rows keep NULL = registered before V7, not revoked.
    dcols={x[1] for x in c.execute('PRAGMA table_info(devices)')}
    for col in ('registered_at INTEGER','updated_at INTEGER','revoked_at INTEGER','revocation_reason TEXT','revoked_by TEXT'):
        if col.split()[0] not in dcols:
            c.execute('ALTER TABLE devices ADD COLUMN '+col)
    scols={x[1] for x in c.execute('PRAGMA table_info(sessions)')}
    for col in ('completed_at INTEGER','decision TEXT','staged_at INTEGER'):
        if col.split()[0] not in scols:
            c.execute('ALTER TABLE sessions ADD COLUMN '+col)
    c.execute('CREATE TABLE IF NOT EXISTS device_audit(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, '
              'device TEXT NOT NULL, action TEXT NOT NULL, detail TEXT)')
    c.execute('CREATE TABLE IF NOT EXISTS list_nonces(nonce TEXT PRIMARY KEY, expires INTEGER NOT NULL)')
    # V8: one-time enrollment secrets (one row per device on THIS server; the secret is wiped when used)
    c.execute('CREATE TABLE IF NOT EXISTS enroll_tokens(device TEXT PRIMARY KEY, token_id TEXT NOT NULL, secret TEXT, '
              'version INTEGER NOT NULL, issued_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, state TEXT NOT NULL, '
              'enrollment_id TEXT, public_pem TEXT, message_hash TEXT, updated_at INTEGER)')
    # V7: fill completed_at/decision of finished auth sessions from their signed receipts (once).
    for sid,res in c.execute("select session,result from sessions where operation='auth' and result is not null "
                             "and completed_at is null").fetchall():
        try:
            b=json.loads(res)['body']
            c.execute('update sessions set completed_at=?, decision=? where session=?',
                      (b.get('completed_unix'),b.get('decision') or b.get('status'),sid))
        except (ValueError,KeyError,TypeError):
            pass
    c.commit();c.close();os.chmod(path,0o600)

def is_revoked(db,device):
    row=db.execute('select revoked_at from devices where device=?',(device,)).fetchone()
    return bool(row and row['revoked_at'] is not None)

def check_not_revoked(db,device):
    if is_revoked(db,device):raise ValueError('device_revoked')

def device_revoked_now(s,device):
    with dbconnect(s) as db:
        return is_revoked(db,device)

def pub_fingerprint(public_pem):
    """SHA-256 of the raw 32-byte Ed25519 public key (hex). Same value the device can display."""
    raw=load_pub_text(public_pem).public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw)
    return hashlib.sha256(raw).hexdigest()

def load_pub_text(s):
    key=serialization.load_pem_public_key(s.encode())
    if not isinstance(key,Ed25519PublicKey):raise ValueError('bad_key_type')
    return key

def receipt_body(s,body):
    data={'v':4,'purpose':'iris-party-receipt','role':s.role,**body}
    return signed(s.key,data)

def check_receipts(s,obj,sid,operation,msg_hash,status='PREPARED'):
    if not isinstance(obj,dict) or set(obj)!=set('ABC'):
        raise ValueError('need_three_party_receipts')
    for role in 'ABC':
        if role not in s.peers: raise ValueError('missing_pinned_peer_key')
        body=verified(obj[role],s.peers[role])
        if (body.get('v')!=4 or body.get('purpose')!='iris-party-receipt' or body.get('role')!=role or
            body.get('session')!=sid or body.get('operation')!=operation or body.get('status')!=status or
            body.get('message_hash')!=msg_hash):
            raise ValueError(f'invalid_party_{status.lower()}_receipt_'+role)

def check_message(s,req,operation):
    ticket=req['ticket'];msg=req['message'];pair=req['pair'];sig=req['device_signature']
    tb=parse_ticket(ticket,s.gcp_public,operation=operation)
    if not isinstance(msg,dict) or set(msg)!={'v','purpose','session','device','version','operation','ticket_hash','nonces','pair_hashes'}:
        raise ValueError('bad_device_message_fields')
    if (msg['v']!=4 or msg['purpose']!='iris-device-request-v4' or
        msg['session']!=tb['session'] or msg['device']!=tb['device'] or
        msg['version']!=tb['version'] or msg['operation']!=operation or msg['ticket_hash']!=sha(ticket)):
        raise ValueError('ticket_message_mismatch')
    if not isinstance(msg['nonces'],dict) or set(msg['nonces'])!=set('ABC') or not all(isinstance(x,str) and HEX64.fullmatch(x) for x in msg['nonces'].values()):
        raise ValueError('bad_nonce_set')
    if not isinstance(msg['pair_hashes'],dict) or set(msg['pair_hashes'])!=set('ABC') or not all(isinstance(x,str) and HEX64.fullmatch(x) for x in msg['pair_hashes'].values()):
        raise ValueError('bad_pair_commitments')
    decode_pair(pair)
    if digest_pair(pair)!=msg['pair_hashes'][s.role]: raise ValueError('pair_hash_mismatch')
    with dbconnect(s) as db:
        device=db.execute('select * from devices where device=?',(tb['device'],)).fetchone()
        if device and device['revoked_at'] is not None:raise ValueError('device_revoked')
        if not device or device['allowed_version']!=tb['version']:raise ValueError('device_not_authorized_for_version')
        key=load_pub_text(device['public_pem'])
        try:key.verify(unb64(sig,128),canonical(msg))
        except (InvalidSignature,ValueError,TypeError) as e:raise ValueError('bad_device_signature') from e
        row=db.execute('select * from nonces where session=?',(tb['session'],)).fetchone()
        if not row or row['digest']!=sha(ticket) or row['nonce']!=msg['nonces'][s.role] or row['used'] or row['expires']<time.time():
            raise ValueError('nonce_missing_expired_or_used')
        if operation=='auth':
            lock=auth_lock_reason(db,tb['device'],tb['version'])
            if lock:raise ValueError(lock)
            if not _rate_ok(s,'auth:'+tb['device'],AUTH_DEVICE_RATE):raise ValueError('device_rate_limited')
        if operation=='auth':
            enr=db.execute('select * from templates where device=? and version=? and active=1',(tb['device'],tb['version'])).fetchone()
            if not enr:raise ValueError('no_active_template')
        else:
            already=db.execute('select 1 from templates where device=? and version=? and active=1',(tb['device'],tb['version'])).fetchone()
            if already:raise ValueError('version_already_enrolled')
        db.execute('update nonces set used=1 where session=? and used=0',(tb['session'],))
        # Persist only the hash of the per-session read token; not the token.
        st=status_token(sig,s.role,tb['session'])
        token_hash=hashlib.sha256(st.encode('ascii')).hexdigest()
        db.execute('insert into sessions(session,device,version,operation,message_hash,share_pair,state,status_token_hash) values(?,?,?,?,?,?,?,?)',
            (tb['session'],tb['device'],tb['version'],operation,sha(msg),pair,'PREPARED',token_hash))
        receipt=receipt_body(s,{'session':tb['session'],'device':tb['device'],'version':tb['version'],
            'operation':operation,'status':'PREPARED','message_hash':sha(msg)})
        db.execute('update sessions set receipt=? where session=?',(json.dumps(receipt),tb['session']))
    return receipt

def _worker(s,sid):
    with dbconnect(s) as db:
        ses=db.execute('select * from sessions where session=?',(sid,)).fetchone()
        templ=db.execute('select * from templates where device=? and version=? and active=1',(ses['device'],ses['version'])).fetchone()
        revoked=is_revoked(db,ses['device'])
    if revoked:
        finish(s,sid,'ERROR',None,'device_revoked',None)
        return
    if not templ:
        finish(s,sid,'ERROR',None,'missing_template',None)
        return
    try:
        ep=decode_pair(templ['pair']); qp=decode_pair(ses['share_pair'])
        # Input integrity is checked INSIDE iris_final.mpc, using BOTH copies
        # of the replicated share, never only the first component.
        numbers=mpc_input_words_v5(ep,qp,sid)   # v5: full 64-bit components, no 32-bit limbs
        input_dir=s.state_dir/'inputs'/sid
        input_dir.mkdir(parents=True,exist_ok=False)
        input_prefix=input_dir/'Input'
        input_file=input_dir/f'Input-P{ROLE_PARTY[s.role]}-0'
        output_prefix=input_dir/'Output'
        output_file=Path(str(output_prefix)+f'-P{ROLE_PARTY[s.role]}-0')
        fd=os.open(input_file,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'w') as file:
            file.write('\n'.join(map(str,numbers))+'\n')
        cmd=mpc_launch_command(s.root, ['-v','-OF',str(output_prefix),
             '-IF',str(input_prefix),'-ip','mpc-hosts.txt',
             str(ROLE_PARTY[s.role]),'iris_final'])
        log_path=s.state_dir/'logs'/f'{sid}-{s.role}.log'
        log_path.parent.mkdir(parents=True,exist_ok=True)
        # No shell; each party executes once per requested session. The handle is kept so that
        # /auth/cancel (client proved by the 3 PREPARED receipts) can stop a half-started run.
        with s.proc_lock:
            if sid in s.cancelled:
                raise RuntimeError('cancelled_by_client')
            proc=subprocess.Popen(cmd,cwd=s.root,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                                  text=True,errors='replace')
            s.current=(sid,proc)
        deadline=time.monotonic()+MPC_TIMEOUT
        stopped_for=None
        try:
            # v6.2: poll so that a revocation (written by the admin CLI in another process)
            # stops the run within ~REVOKE_POLL seconds. communicate() may be retried after a timeout.
            while True:
                try:
                    out,err=proc.communicate(timeout=REVOKE_POLL)
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic()>=deadline:
                        stopped_for='TIMEOUT'
                    elif device_revoked_now(s,ses['device']):
                        stopped_for='device_revoked'
                    if stopped_for:
                        proc.kill(); out,err=proc.communicate()
                        break
            output=(out or '')+'\n'+(err or '')
            exit_code=proc.returncode
            if stopped_for=='TIMEOUT':
                output+='\nTIMEOUT'; exit_code=124
        finally:
            with s.proc_lock:
                s.current=None
        if sid in s.cancelled:
            raise RuntimeError('cancelled_by_client')
        if stopped_for=='device_revoked':
            raise RuntimeError('device_revoked')
        # -OF <prefix> explicitly writes public print_ln() to a per-party
        # output file. DO NOT infer a remote party's result from GCP's log.
        public_output=output_file.read_text(encoding='utf-8') if output_file.exists() else ''
        audit_text=output+'\n'+public_output
        log_path.write_text(audit_text,encoding='utf-8')
        os.chmod(log_path,0o600)
        # The only valid public value is one of -1,0,1. Reject anything else.
        codes=re.findall(r'(?m)^MPC_STATUS_CODE\s*=\s*(-?\d+)\s*$',public_output)
        valid=(exit_code==0 and len(codes)==1 and
               codes[0] in ('-1','0','1') and
               bool(re.search(r'(?m)^Global data sent\s*=',output)))
        if not valid:
            status='ABORT';decision=None;reason=f'mpc_exit_{exit_code}_missing_or_bad_public_output'
        elif codes[0]=='-1':
            status='ABORT';decision=None;reason='in_circuit_share_or_session_mismatch'
        else:
            status='COMPLETE';decision='ACCEPT' if codes[0]=='1' else 'DENY';reason='ok'
        finish(s,sid,status,decision,reason,output,exit_code)
    except Exception as e:
        # Store the traceback in the private per-server state directory.
        # The HTTP receipt exposes only the exception class, not secrets.
        import traceback
        failure_log = s.state_dir / 'logs' / f'{sid}-{s.role}-exception.log'
        failure_log.parent.mkdir(parents=True, exist_ok=True)
        failure_log.write_text(traceback.format_exc(), encoding='utf-8')
        os.chmod(failure_log, 0o600)
        finish(s,sid,'ERROR',None,str(e) if str(e) in ('cancelled_by_client','device_revoked') else type(e).__name__,None)
    finally:
        # Do not retain temporary plaintext additive share text files after run.
        try:
            input_file.unlink(missing_ok=True)
            output_file.unlink(missing_ok=True)
            input_dir.rmdir()
        except (OSError,UnboundLocalError):pass

def expire_reservation_locked(s):
    """Caller holds reservation_guard. Never expire a RUNNING MPC job."""
    if (s.reserved_sid is not None and not s.reserved_running and
            time.monotonic() >= s.reserved_until):
        s.reserved_sid=None
        s.reserved_until=0
        if s.execution_lock.locked():
            s.execution_lock.release()


def reserve_session(s,sid):
    """Acquire a bounded lease or report busy; duplicate requests are idempotent."""
    with s.reservation_guard:
        expire_reservation_locked(s)
        if s.reserved_sid==sid:
            if s.reserved_running:raise ValueError('session_already_running')
            return s.reserved_until
        if s.reserved_sid is not None or not s.execution_lock.acquire(blocking=False):
            return None
        s.reserved_sid=sid
        s.reserved_running=False
        s.reserved_until=time.monotonic()+RESERVATION_TTL
        return s.reserved_until


def release_session(s,sid):
    """Explicit release is allowed only before the session has started."""
    with s.reservation_guard:
        expire_reservation_locked(s)
        if s.reserved_sid!=sid or s.reserved_running:
            return False
        s.reserved_sid=None
        s.reserved_until=0
        s.execution_lock.release()
        return True


def worker(s,sid):
    # FIX (v5): v4/v4.1 returned early on 'missing_template' (and could raise in the DB read)
    # outside try/finally, so execution_lock stayed held and every later /auth/run got 503
    # until the service restarted. Release the lock on every path; failures become ERROR receipts.
    try:
        _worker(s,sid)
    except Exception as e:
        try:finish(s,sid,'ERROR',None,'worker_'+type(e).__name__,None)
        except Exception:pass
    finally:
        # Unit tests instantiate a minimal Config without V6 reservation fields.
        if hasattr(s,'reservation_guard'):
            with s.reservation_guard:
                if s.reserved_sid==sid:
                    s.reserved_sid=None
                    s.reserved_running=False
                    s.reserved_until=0
                    if s.execution_lock.locked():s.execution_lock.release()
        elif s.execution_lock.locked():
            s.execution_lock.release()

def finish(s,sid,status,decision,detail,log,exit_code=1):
    metrics={}
    if log:
        def num(pattern):
            match=re.search(pattern,log,re.MULTILINE)
            return float(match.group(1)) if match else None
        metrics={
            'time_s':num(r'^Time\s*=\s*([\d.]+)\s+seconds'),
            'setup_s':num(r'^Setup took\s+([\d.]+)\s+seconds'),
            'sent_mb':num(r'^Data sent\s*=\s*([\d.]+)\s+MB'),
            'global_mb':num(r'^Global data sent\s*=\s*([\d.]+)\s+MB'),
        }
        m=re.search(r'^Data sent\s*=[^\n]*\bin\s*~(\d+)\s+rounds',log,re.MULTILINE)
        metrics['rounds']=int(m.group(1)) if m else None
    with dbconnect(s) as db:
        # V7: the revocation check and the result row are ONE write transaction. Whichever of
        # revoke-device and this commits first wins; a revoked device never gets a signed decision.
        db.execute('BEGIN IMMEDIATE')
        ses=db.execute('select * from sessions where session=?',(sid,)).fetchone()
        if decision is not None and is_revoked(db,ses['device']):
            status,decision,detail='ERROR',None,'device_revoked'
        body={'session':sid,'device':ses['device'],'version':ses['version'],'status':status,
              'decision':decision,'operation':'auth','message_hash':ses['message_hash'],
              'program':'iris_final','source_sha256':hashlib.sha256((s.root/'Programs/Source/iris_final.mpc').read_bytes()).hexdigest() if (s.root/'Programs/Source/iris_final.mpc').exists() else None,'reason':detail,'metrics':metrics,'completed_unix':int(time.time())}
        rec=receipt_body(s,body)
        # probe shares are never needed again once the auth session is final
        db.execute("update sessions set state=?, result=?, share_pair='', completed_at=?, decision=? where session=?",
                   (status,json.dumps(rec),body['completed_unix'],decision or status,sid))
    # the receipt leaves this server only after the transaction committed
    pending=s.state_dir/'outbox'
    pending.mkdir(exist_ok=True)
    f=pending/(sid+'.json')
    f.write_text(json.dumps({'receipt':rec},sort_keys=True),encoding='utf-8')
    os.chmod(f,0o600)
    send_pending(s)

def send_pending(s):
    conf=s.state_dir/'monitor.json'
    if not conf.exists():return
    try:
        config=json.loads(conf.read_text())
        url=f'http://{config["ip"]}:{config.get("port",18819)}'
        for p in sorted((s.state_dir/'outbox').glob('*.json')):
            try:
                post(url,'/api/report',json.loads(p.read_text()),timeout=3)
                p.unlink(missing_ok=True)
            except Exception:
                break
    except Exception:
        pass

def monitor_retries(s):
    while True:
        send_pending(s)
        time.sleep(12)

def enroll_step(s,p,step):
    """stage: 3 PREPARED receipts -> STAGED receipt.  activate: 3 STAGED receipts -> ENROLLED receipt.
    Both are idempotent so a client may retry them freely."""
    sid=p['session']; receipts=p['receipts']
    if not isinstance(sid,str) or not SESSION_RE.fullmatch(sid):raise ValueError('bad_session')
    with dbconnect(s) as db:
        row=db.execute('select * from sessions where session=?',(sid,)).fetchone()
        if not row or row['operation']!='enroll':raise ValueError('unknown_enroll_session')
        mh=row['message_hash']
        sign=lambda status:receipt_body(s,{'session':sid,'device':row['device'],'version':row['version'],
                                           'operation':'enroll','status':status,'message_hash':mh})
        dev=db.execute('select allowed_version from devices where device=?',(row['device'],)).fetchone()
        check_not_revoked(db,row['device'])
        if step=='stage':
            check_receipts(s,receipts,sid,'enroll',mh,'PREPARED')
            if row['state'] in ('STAGED','ENROLLED'):
                return sign('STAGED')
            if row['state']!='PREPARED':raise ValueError('enroll_session_'+row['state'].lower())
            ttl=db.execute('select expires from nonces where session=?',(sid,)).fetchone()
            if not ttl or ttl['expires']+ENROLL_STAGE_WINDOW<=time.time():raise ValueError('stage_window_expired')
            if not dev or dev['allowed_version']!=row['version']:raise ValueError('version_no_longer_authorized')
            if db.execute('select 1 from templates where device=? and version=? and active=1',(row['device'],row['version'])).fetchone():
                raise ValueError('version_already_enrolled')
            db.execute("update sessions set state='STAGED', staged_at=? where session=?",(int(time.time()),sid))
            return sign('STAGED')
        if step=='activate':
            check_receipts(s,receipts,sid,'enroll',mh,'STAGED')
            if row['state']=='ENROLLED':
                return sign('ENROLLED')
            if row['state']!='STAGED':raise ValueError('enroll_session_'+row['state'].lower())
            if not dev or dev['allowed_version']!=row['version']:raise ValueError('version_no_longer_authorized')
            if db.execute('select 1 from templates where device=? and version=? and active=1',(row['device'],row['version'])).fetchone():
                raise ValueError('other_enrollment_already_active')
            db.execute('insert into templates(device,version,pair,active,session) values(?,?,?,1,?)',
                       (row['device'],row['version'],row['share_pair'],sid))
            # 2026-12-07 sec: the template row is now the only copy; the session keeps no share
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
            return sign('ENROLLED')
    raise ValueError('bad_enroll_step')


def cancel_auth(s,p):
    """Terminate an auth session on this node. Only the client holding all 3 PREPARED receipts may do it.
    PREPARED (reserved or not) -> CANCELLED and the lease is freed at once; RUNNING -> the MP-SPDZ
    process is killed and an ERROR 'cancelled_by_client' receipt is signed. Never yields a decision."""
    sid=p['session']; receipts=p['receipts']
    if not isinstance(sid,str) or not SESSION_RE.fullmatch(sid):raise ValueError('bad_session')
    with dbconnect(s) as db:
        row=db.execute('select * from sessions where session=?',(sid,)).fetchone()
        if not row or row['operation']!='auth':raise ValueError('unknown_auth_session')
        check_receipts(s,receipts,sid,'auth',row['message_hash'])
        state=row['state']
        if state=='PREPARED':
            with s.reservation_guard:
                if s.reserved_sid==sid and s.reserved_running:
                    state='RUNNING'          # /auth/run won the race; handle as running below
                else:
                    db.execute("update sessions set state='CANCELLED', share_pair='' where session=?",(sid,))
                    if s.reserved_sid==sid:
                        s.reserved_sid=None; s.reserved_until=0
                        if s.execution_lock.locked():s.execution_lock.release()
                    return {'session':sid,'status':'CANCELLED'}
    if state=='RUNNING':
        with s.proc_lock:
            s.cancelled.add(sid)
            if s.current and s.current[0]==sid:
                s.current[1].kill()
        return {'session':sid,'status':'CANCELLING'}
    return {'session':sid,'status':state}


STALLED_AFTER=24*3600      # a STAGED enrollment older than this is shown as ENROLLMENT_STALLED (never expired)

def device_state(db,d,now=None):
    """Policy section 5: computed, never stored. REVOKED > ACTIVE > ENROLLMENT_STALLED > ENROLLING > PENDING."""
    now=int(time.time()) if now is None else now
    if d['revoked_at'] is not None:return 'REVOKED'
    if db.execute('select 1 from templates where device=? and version=? and active=1',
                  (d['device'],d['allowed_version'])).fetchone():return 'ACTIVE'
    stalled=enrolling=False
    for st,staged_at,exp in db.execute(
            "select s.state,s.staged_at,n.expires from sessions s left join nonces n on n.session=s.session "
            "where s.operation='enroll' and s.device=? and s.version=? and s.state in ('PREPARED','STAGED')",
            (d['device'],d['allowed_version'])).fetchall():
        if st=='STAGED':
            ref=staged_at if staged_at is not None else exp          # sessions staged before V7: ticket time
            if ref is None or now-ref>=STALLED_AFTER:stalled=True
            else:enrolling=True
        elif exp is not None and exp+ENROLL_STAGE_WINDOW>now:
            enrolling=True                                          # PREPARED still inside the stage window
    return 'ENROLLMENT_STALLED' if stalled else 'ENROLLING' if enrolling else 'PENDING'


def device_rows(db,now=None):
    """Per-device state as seen by THIS server. No shares, no keys, no embeddings, no public key text."""
    out=[]
    for d in db.execute('select * from devices order by device').fetchall():
        try:fp=pub_fingerprint(d['public_pem'])
        except Exception:fp='unavailable'
        active=db.execute('select 1 from templates where device=? and version=? and active=1',
                          (d['device'],d['allowed_version'])).fetchone() is not None
        last=db.execute("select completed_at,decision from sessions where operation='auth' and device=? "
                        "and completed_at is not null order by completed_at desc limit 1",(d['device'],)).fetchone()
        out.append({'device':d['device'],'status':device_state(db,d,now),'fingerprint':fp,
                    'allowed_version':d['allowed_version'],'template_active':active,
                    'revoked_at':d['revoked_at'],'registered_at':d['registered_at'],
                    'last_auth_at':last['completed_at'] if last else None,
                    'last_auth_result':last['decision'] if last else None})
    # V8: glasses issued an enrollment secret here but not registered yet
    known={x['device'] for x in out}
    for t in db.execute("select device,version,issued_at,expires_at,state,public_pem from enroll_tokens "
                        "where state in ('ISSUED','PREPARED') order by device").fetchall():
        if t['device'] in known:continue
        now_=int(time.time()) if now is None else now
        st='PROVISIONED' if t['state']=='PREPARED' or t['expires_at']>now_ else 'PROVISION_EXPIRED'
        fp=None
        if t['public_pem']:
            try:fp=pub_fingerprint(t['public_pem'])
            except Exception:fp=None
        out.append({'device':t['device'],'status':st,'fingerprint':fp,'allowed_version':t['version'],
                    'template_active':False,'revoked_at':None,'registered_at':None,
                    'last_auth_at':None,'last_auth_result':None,'registration':t['state'],'token_expires_at':t['expires_at']})
    out.sort(key=lambda x:x['device'])
    return out


def device_list(s,p):
    """POST /admin/devices — read-only. Request: envelope signed by the monitor READ key with exactly
    {purpose, role, request_id, nonce, issued}. Nonces are kept in SQLite (survive restarts).
    Response: signed by this server's result key, bound to role + request_id + nonce.
    Freshness is judged by the monitor's own clock (it only accepts the answer to the nonce it just sent)."""
    pub_path=s.state_dir/MONITOR_READ_PUB
    if not pub_path.exists():
        return 403,{'error':'device_list_disabled'}
    env=p.get('request')
    try:
        if not isinstance(env,dict) or len(canonical(env))>LIST_REQUEST_MAX:
            raise ValueError('bad_request_envelope')
        req=verified(env,public_key(pub_path))
    except (ValueError,TypeError,AttributeError):
        return 403,{'error':'admin_read_auth_required'}
    now=int(time.time())
    if (set(req)!={'purpose','role','request_id','nonce','issued'} or req['purpose']!='iris-device-list-request' or
            req['role']!=s.role or not isinstance(req['nonce'],str) or not HEX64.fullmatch(req['nonce']) or
            not isinstance(req['request_id'],str) or not re.fullmatch(r'[0-9a-f]{32}',req['request_id']) or
            type(req['issued']) is not int or abs(now-req['issued'])>LIST_REQUEST_SKEW):
        return 403,{'error':'bad_or_stale_list_request'}
    with dbconnect(s) as db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('delete from list_nonces where expires<?',(now,))
        try:
            db.execute('insert into list_nonces(nonce,expires) values(?,?)',(req['nonce'],now+LIST_NONCE_KEEP))
        except sqlite3.IntegrityError:
            return 403,{'error':'list_request_replayed'}
    with dbconnect(s) as db:
        devices=device_rows(db,now)
    body={'v':1,'purpose':'iris-device-list','role':s.role,'request_id':req['request_id'],
          'request_nonce':req['nonce'],'server_time':now,'devices':devices}
    return 200,{'response':signed(s.key,body)}


REGISTER_RATE=60            # register requests per minute per server (cheap HMAC first, then signature)

# 2026-12-07 sec: per-device attempt limits. Each server decides ALONE from its own signed decisions,
# so one server refusing is enough (3-of-3). Counted per device and template version.
AUTH_DEVICE_RATE=10         # signed auth requests per minute per device (after signature + fresh nonce)
AUTH_FAIL_LOCK=5            # consecutive DENY -> no new auth for AUTH_FAIL_LOCK_S after the last DENY
AUTH_FAIL_LOCK_S=900
AUTH_FAIL_HARD=10           # consecutive DENY -> locked until 'party_node.py unlock-device' on this server

def auth_lock_reason(db,device,version,now=None):
    """None, or why new auth sessions of this device are refused on this server.
    ACCEPT ends the streak. ABORT/ERROR revealed no decision: they neither count nor end it.
    A new template version (re-enrollment) and unlock-device both start a new count."""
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

def _rate_ok(s,key,limit=REGISTER_RATE):
    now=time.monotonic()
    with s.rate_lock:
        q=s.rate.setdefault(key,[])
        q[:]=[t for t in q if now-t<60]
        if len(q)>=limit:return False
        q.append(now);return True

def device_register(s,p,step,peer):
    """V8 automatic first registration. Each server decides ALONE, from its own one-time secret:
      prepare : HMAC tag for THIS server over the exact request (device, public key, enrollment id, token ids)
                + Ed25519 signature by the new device key (proof of possession) -> signed PREPARED receipt.
                The secret is bound to the request, so a relay or another server cannot swap the key.
      activate: 3 PREPARED receipts (A, B and C) -> device row created, secret wiped -> signed REGISTERED receipt.
    Both steps are idempotent for the same enrollment id; a different key for the same device is refused."""
    if not _rate_ok(s,'register'):return 429,{'error':'rate_limited'}
    now=int(time.time())
    if step=='prepare':
        req=p.get('request'); tag=p.get('tag'); sig=p.get('device_signature')
        if (not isinstance(req,dict) or set(req)!={'v','purpose','device','public_key','enrollment_id','token_ids','version','issued'}
                or req['v']!=8 or req['purpose']!=REGISTER_PURPOSE or not isinstance(req['device'],str)
                or not DEVICE_RE.fullmatch(req['device']) or not isinstance(req['enrollment_id'],str)
                or not SESSION_RE.fullmatch(req['enrollment_id']) or not isinstance(req['token_ids'],dict)
                or set(req['token_ids'])!=set('ABC') or type(req['version']) is not int or type(req['issued']) is not int
                or not isinstance(req['public_key'],str) or len(req['public_key'])>400
                or not isinstance(tag,str) or not HEX64.fullmatch(tag) or not isinstance(sig,str)):
            return 400,{'error':'bad_register_request'}
        mh=sha(req)
        with dbconnect(s) as db:
            db.execute('BEGIN IMMEDIATE')
            t=db.execute('select * from enroll_tokens where device=?',(req['device'],)).fetchone()
            # same answer for "no token" and "wrong tag": do not reveal which device ids are provisioned
            if not t or t['token_id']!=req['token_ids'][s.role]:return 403,{'error':'registration_not_authorized'}
            if t['state']=='CONSUMED':
                if t['enrollment_id']==req['enrollment_id'] and t['message_hash']==mh:
                    return 200,{'receipt':_register_receipt(s,req['device'],req['enrollment_id'],mh,'PREPARED',t['public_pem'])}
                return 403,{'error':'registration_not_authorized'}
            if t['state'] not in ('ISSUED','PREPARED') or not t['secret']:return 403,{'error':'registration_not_authorized'}
            expected=register_tag(t['secret'],s.role,req)
            if not hmac.compare_digest(expected,tag):
                db.execute('insert into device_audit(ts,device,action,detail) values(?,?,?,?)',
                           (now,req['device'],'register-rejected',json.dumps({'reason':'bad_tag','peer':peer})))
                return 403,{'error':'registration_not_authorized'}
            if t['state']=='PREPARED':
                if t['enrollment_id']==req['enrollment_id'] and t['message_hash']==mh:   # retry of the same request
                    return 200,{'receipt':_register_receipt(s,req['device'],req['enrollment_id'],mh,'PREPARED',t['public_pem'])}
                return 409,{'error':'token_already_used_by_another_request'}
            if t['expires_at']<=now:return 403,{'error':'enroll_token_expired'}
            if req['version']!=t['version']:return 400,{'error':'version_mismatch'}
            # no freshness window on purpose: a replay can only re-submit the legitimate key, and a server
            # that was down must still accept the SAME request later so all three bind the same key.
            d=db.execute('select revoked_at from devices where device=?',(req['device'],)).fetchone()
            if d is not None:return 409,{'error':'device_revoked' if d['revoked_at'] is not None else 'device_already_registered'}
            try:
                key=load_pub_text(req['public_key'])
                key.verify(unb64(sig,128),canonical(req))
            except (InvalidSignature,ValueError,TypeError):
                return 403,{'error':'bad_device_signature'}
            db.execute("update enroll_tokens set state='PREPARED', enrollment_id=?, public_pem=?, message_hash=?, updated_at=? "
                       "where device=?",(req['enrollment_id'],req['public_key'],mh,now,req['device']))
            db.execute('insert into device_audit(ts,device,action,detail) values(?,?,?,?)',
                       (now,req['device'],'register-prepared',json.dumps({'enrollment_id':req['enrollment_id'],
                        'fingerprint':pub_fingerprint(req['public_key']),'peer':peer})))
            return 200,{'receipt':_register_receipt(s,req['device'],req['enrollment_id'],mh,'PREPARED',req['public_key'])}
    if step=='activate':
        eid=p.get('enrollment_id'); receipts=p.get('receipts')
        if not isinstance(eid,str) or not SESSION_RE.fullmatch(eid):return 400,{'error':'bad_enrollment_id'}
        with dbconnect(s) as db:
            db.execute('BEGIN IMMEDIATE')
            t=db.execute('select * from enroll_tokens where enrollment_id=?',(eid,)).fetchone()
            if not t or t['state'] not in ('PREPARED','CONSUMED'):return 404,{'error':'unknown_enrollment'}
            try:check_receipts(s,receipts,eid,'device-register',t['message_hash'],'PREPARED')
            except ValueError as e:return 403,{'error':str(e)}
            if t['state']=='CONSUMED':
                return 200,{'receipt':_register_receipt(s,t['device'],eid,t['message_hash'],'REGISTERED',t['public_pem'])}
            d=db.execute('select revoked_at from devices where device=?',(t['device'],)).fetchone()
            if d is not None:return 409,{'error':'device_revoked' if d['revoked_at'] is not None else 'device_already_registered'}
            db.execute('insert into devices(device,public_pem,allowed_version,registered_at,updated_at) values(?,?,?,?,?)',
                       (t['device'],t['public_pem'],t['version'],now,now))
            db.execute("update enroll_tokens set state='CONSUMED', secret=NULL, updated_at=? where device=?",(now,t['device']))
            db.execute('insert into device_audit(ts,device,action,detail) values(?,?,?,?)',
                       (now,t['device'],'auto-register',json.dumps({'enrollment_id':eid,'version':t['version'],
                        'fingerprint':pub_fingerprint(t['public_pem'])})))
            return 200,{'receipt':_register_receipt(s,t['device'],eid,t['message_hash'],'REGISTERED',t['public_pem'])}
    return 404,{'error':'not_found'}

def _register_receipt(s,device,eid,mh,status,public_pem):
    return receipt_body(s,{'session':eid,'device':device,'operation':'device-register','status':status,
                           'message_hash':mh,'fingerprint':pub_fingerprint(public_pem)})

def issue_enroll_token(db_path,device,days,version,replace=False):
    if not DEVICE_RE.fullmatch(device):raise SystemExit('invalid_device')
    if not 1<=days<=365 or version<1:raise SystemExit('invalid_days_or_version')
    now=int(time.time())
    with closing(sqlite3.connect(db_path,timeout=10,isolation_level=None)) as db:
        db.execute('pragma busy_timeout=10000');db.execute('pragma secure_delete=ON')
        db.execute('BEGIN IMMEDIATE')
        d=db.execute('select revoked_at from devices where device=?',(device,)).fetchone()
        if d is not None:
            db.execute('ROLLBACK')
            raise SystemExit('device_id_revoked_cannot_reuse' if d[0] is not None else 'device_already_registered')
        old=db.execute('select state,expires_at from enroll_tokens where device=?',(device,)).fetchone()
        if old and old[0] in ('ISSUED','PREPARED') and not replace:
            db.execute('ROLLBACK');raise SystemExit('token_exists_use_--replace')
        if old and old[0]=='CONSUMED':
            db.execute('ROLLBACK');raise SystemExit('device_already_registered')
        token_id=secrets.token_hex(8); secret=secrets.token_hex(32)
        db.execute('insert or replace into enroll_tokens(device,token_id,secret,version,issued_at,expires_at,state,updated_at) '
                   'values(?,?,?,?,?,?,?,?)',(device,token_id,secret,version,now,now+days*86400,'ISSUED',now))
        db.execute('insert into device_audit(ts,device,action,detail) values(?,?,?,?)',
                   (now,device,'issue-enroll-token',json.dumps({'token_id':token_id,'days':days,'replaced':bool(old)})))
        db.execute('COMMIT')
    return {'device':device,'token_id':token_id,'secret':secret,'version':version,'expires_at':now+days*86400}

def cancel_enroll_token(db_path,device):
    with closing(sqlite3.connect(db_path,timeout=10,isolation_level=None)) as db:
        db.execute('pragma busy_timeout=10000');db.execute('pragma secure_delete=ON')
        n=db.execute("update enroll_tokens set state='CANCELLED', secret=NULL, updated_at=? where device=? "
                     "and state in ('ISSUED','PREPARED')",(int(time.time()),device)).rowcount
        db.execute('insert into device_audit(ts,device,action,detail) values(?,?,?,?)',
                   (int(time.time()),device,'cancel-enroll-token',json.dumps({'cancelled':n})))
    return n

class Handler(BaseHTTPRequestHandler):
    def reply(self,code,obj):
        data=canonical(obj)
        self.send_response(code)
        self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store')
        self.end_headers();self.wfile.write(data)
    def payload(self):
        if self.headers.get('Content-Type','').split(';')[0]!='application/json':raise ValueError('expected_json')
        n=int(self.headers.get('Content-Length','0'))
        if n<=0 or n>MAX_BODY:raise ValueError('bad_payload_length')
        obj=json.loads(self.rfile.read(n))
        if not isinstance(obj,dict):raise ValueError('not_object')
        return obj
    def do_GET(self):
        s=self.server.cfg
        if self.path=='/health':return self.reply(200,{'status':'UP','role':s.role,'version':'10','wire_protocol':4})
        match=re.fullmatch(r'/status/([0-9a-f]{32})',self.path)
        if match:
            with dbconnect(s) as db:
                row=db.execute('select state,result from sessions where session=?',(match.group(1),)).fetchone()
            if row:
                with dbconnect(s) as db:
                    auth=db.execute('select status_token_hash from sessions where session=?',(match.group(1),)).fetchone()
                bearer=self.headers.get('Authorization','')
                token=bearer[7:] if bearer.startswith('Bearer ') else ''
                expected=auth['status_token_hash'] if auth is not None else None
                if (not re.fullmatch('[0-9a-f]{64}',token) or not expected or
                        not hmac.compare_digest(hashlib.sha256(token.encode('ascii')).hexdigest(),expected)):
                    return self.reply(403,{'error':'status_auth_required'})
                return self.reply(200,{'status':row['state'],'receipt':json.loads(row['result']) if row['result'] else None})
        return self.reply(404,{'error':'not_found'})
    def do_POST(self):
        s=self.server.cfg
        try:
            p=self.payload()
            if self.path in ('/device/register/prepare','/device/register/activate'):
                code,obj=device_register(s,p,self.path.rsplit('/',1)[1],self.client_address[0])
                return self.reply(code,obj)
            if self.path=='/admin/devices':
                code,obj=device_list(s,p)
                return self.reply(code,obj)
            if self.path=='/nonce':
                tb=parse_ticket(p['ticket'],s.gcp_public)
                with dbconnect(s) as db:
                    dev=db.execute('select * from devices where device=?',(tb['device'],)).fetchone()
                    if dev and dev['revoked_at'] is not None:raise ValueError('device_revoked')
                    if not dev or dev['allowed_version']!=tb['version']:raise ValueError('unregistered_device_or_wrong_version')
                    if tb['operation']=='auth':
                        lock=auth_lock_reason(db,tb['device'],tb['version'])
                        if lock:raise ValueError(lock)
                    # keep nonce rows long enough for the enrollment stage window
                    db.execute('delete from nonces where expires < ?', (int(time.time())-ENROLL_STAGE_WINDOW-3600,))
                    # enroll sessions that never staged: their shares are useless after the window
                    db.execute("update sessions set state='EXPIRED', share_pair='' where operation='enroll' and state='PREPARED' "
                               "and session not in (select session from nonces)")
                    count=db.execute('select count(*) from nonces where used=0 and expires>=?',(int(time.time()),)).fetchone()[0]
                    if count>5000:raise ValueError('too_many_pending_sessions')
                    old=db.execute('select nonce, digest, used from nonces where session=?',(tb['session'],)).fetchone()
                    if old: raise ValueError('nonce_already_issued')
                    nonce=secrets.token_hex(32)
                    db.execute('insert into nonces(session,digest,nonce,expires) values(?,?,?,?)',
                        (tb['session'],sha(p['ticket']),nonce,tb['expires']))
                return self.reply(201,{'role':s.role,'session':tb['session'],'nonce':nonce})
            if self.path in ('/enroll/prepare','/auth/prepare'):
                op='enroll' if self.path.startswith('/enroll') else 'auth'
                return self.reply(200,{'receipt':check_message(s,p,op)})
            if self.path in ('/enroll/stage','/enroll/activate'):
                return self.reply(200,{'receipt':enroll_step(s,p,self.path.rsplit('/',1)[1])})
            if self.path=='/auth/cancel':
                return self.reply(200,cancel_auth(s,p))
            if self.path in ('/auth/reserve','/auth/release','/auth/run'):
                sid=p['session']; receipts=p['receipts']
                if not isinstance(sid,str) or not SESSION_RE.fullmatch(sid):raise ValueError('bad_session')
                with dbconnect(s) as db:
                    row=db.execute('select * from sessions where session=?',(sid,)).fetchone()
                    if not row:raise ValueError('unknown_session')
                    op=row['operation']
                    if op!='auth':
                        raise ValueError('wrong_operation')
                    # Every control message requires all 3 authenticated PREPARED receipts.
                    check_receipts(s,receipts,sid,op,row['message_hash'])
                    # A lost HTTP 202 response must not cause a second MPC launch.
                    if op=='auth' and self.path=='/auth/run' and row['state']=='RUNNING':
                        return self.reply(202,{'session':sid,'status':'RUNNING'})
                    if self.path=='/auth/release':
                        if row['state']!='PREPARED':raise ValueError('not_prepared')
                        released=release_session(s,sid)
                        return self.reply(200,{'released':released,'session':sid})
                    if row['state']!='PREPARED':raise ValueError('not_prepared')
                    ttl=db.execute('select expires from nonces where session=?',(sid,)).fetchone()
                    if not ttl or ttl['expires']<=time.time():raise ValueError('session_expired')
                    check_not_revoked(db,row['device'])
                    lock=auth_lock_reason(db,row['device'],row['version'])
                    if lock:raise ValueError(lock)
                    if self.path=='/auth/reserve':
                        until=reserve_session(s,sid)
                        if until is None:
                            return self.reply(503,{'error':'mpc_busy_reservation_retry'})
                        lease=receipt_body(s,{'session':sid,'device':row['device'],'version':row['version'],
                            'operation':'auth','status':'RESERVED','message_hash':row['message_hash']})
                        return self.reply(200,{'receipt':lease,'lease_seconds':max(0,int(until-time.monotonic()))})
                    # Client must reserve every node before triggering any actual MPC.
                    # The reservation guard prevents idle-lease expiry racing start.
                    with s.reservation_guard:
                        expire_reservation_locked(s)
                        if s.reserved_sid!=sid or s.reserved_running:
                            raise ValueError('session_not_reserved_or_started')
                        # Commit first, mark lease RUNNING only after durable DB success.
                        # An SQLite error must not turn an idle lease into a permanent lock.
                        db.execute('update sessions set state=? where session=?',('RUNNING',sid))
                        db.commit()
                        s.reserved_running=True
                try:
                    threading.Thread(target=worker,args=(s,sid),daemon=True).start()
                except Exception:
                    try:finish(s,sid,'ERROR',None,'worker_start_failed',None)
                    finally:
                        with s.reservation_guard:
                            if s.reserved_sid==sid:
                                s.reserved_sid=None;s.reserved_running=False;s.reserved_until=0
                                if s.execution_lock.locked():s.execution_lock.release()
                    raise
                return self.reply(202,{'session':sid,'status':'RUNNING'})
            return self.reply(404,{'error':'not_found'})
        except (KeyError,ValueError,TypeError,sqlite3.IntegrityError,json.JSONDecodeError) as e:
            return self.reply(400,{'error':str(e)})
        except Exception as e:
            print(f'[SERVER INTERNAL] {type(e).__name__}: {e}',flush=True)
            return self.reply(500,{'error':'internal_server_error'})

REVOKE_WAIT=30
REVOKE_CODES={'REVOKED_ON_THIS_SERVER':0,'REVOKING_PENDING':3,'SERVICE_NOT_RUNNING':4,'RESIDUE_FOUND':5}

def _service_alive(state_dir,max_age=15):
    try:return time.time()-json.loads((state_dir/HEARTBEAT).read_text())['ts']<=max_age
    except (OSError,ValueError,KeyError,TypeError):return False

def _apply_revocation(db,device,revoked_at,reason,by,action):
    """One BEGIN IMMEDIATE transaction: revocation record + share deletion. Returns (shares, counts)."""
    db.execute('BEGIN IMMEDIATE')
    row=db.execute('select revoked_at from devices where device=?',(device,)).fetchone()
    if row is None:
        # restored DB older than the device: keep a tombstone so the ID can never be registered again
        db.execute("insert into devices(device,public_pem,allowed_version,registered_at,updated_at,revoked_at,"
                   "revocation_reason,revoked_by) values(?,?,?,?,?,?,?,?)",(device,'',0,None,revoked_at,revoked_at,reason,by))
        already=False
    else:
        already=row[0] is not None
        if not already:
            db.execute('update devices set revoked_at=?, revocation_reason=?, revoked_by=?, updated_at=? where device=?',
                       (revoked_at,reason,by,int(time.time()),device))
    # share text kept in memory only for the residue check below; never written or logged
    shares=[r[0] for r in db.execute('select pair from templates where device=?',(device,))]
    shares+=[r[0] for r in db.execute("select share_pair from sessions where device=? and share_pair<>''",(device,))]
    t=db.execute('delete from templates where device=?',(device,)).rowcount
    sess=db.execute("update sessions set share_pair='', state=case when state in ('PREPARED','STAGED') "
                    "then 'REVOKED' else state end where device=? and share_pair<>''",(device,)).rowcount
    sids=[r[0] for r in db.execute('select session from sessions where device=?',(device,))]
    db.execute('insert into device_audit(ts,device,action,detail) values(?,?,?,?)',
               (int(time.time()),device,action,json.dumps({'reason':reason,'by':by,'templates_deleted':t,
                                                         'session_shares_cleared':sess,'repeat':already})))
    db.commit()
    return shares,{'templates_deleted':t,'session_shares_cleared':sess,'already_revoked_before':already},sids

def _vacuum_and_check(db,db_path,shares):
    """VACUUM (3 tries), then search the DB file and its rollback journal for the deleted share text."""
    for attempt in range(3):
        try:
            db.execute('vacuum');break
        except sqlite3.OperationalError:
            if attempt==2:return 'vacuum_failed'
            time.sleep(10)
    blobs=[]
    for f in (Path(db_path),Path(str(db_path)+'-journal')):
        if f.exists():blobs.append(f.read_bytes())
    found=any(sh and sh.encode() in blob for sh in shares for blob in blobs)
    return 'found' if found else 'clean'

def revoke_device(state_dir,role,device,reason,wait=REVOKE_WAIT):
    """Policy section 4. Permanent, per-server. One revoked server already blocks every new authentication,
    and with 3-of-3 judgment no approval can be formed after this server's revocation commits."""
    import getpass
    if not isinstance(reason,str) or not 1<=len(reason)<=200:raise SystemExit('reason must be 1-200 chars')
    db_path=state_dir/DB_NAME
    with closing(sqlite3.connect(db_path,timeout=10,isolation_level=None)) as db:
        db.execute('pragma busy_timeout=10000');db.execute('pragma secure_delete=ON')
        row=db.execute('select revoked_at,public_pem from devices where device=?',(device,)).fetchone()
        if not row:raise SystemExit('unknown_device')
        revoked_at=row[0] or int(time.time())
        try:fp=pub_fingerprint(row[1])
        except Exception:fp=None
        shares,counts,sids=_apply_revocation(db,device,revoked_at,reason,getpass.getuser(),'revoke-device')
        # wait for this server's running MPC of the device to stop (worker polls every 1 s)
        alive=_service_alive(state_dir)
        deadline=time.monotonic()+(wait if alive else 0)
        while True:
            running=[r[0] for r in db.execute("select session from sessions where device=? and state='RUNNING'",(device,))]
            if not running or time.monotonic()>=deadline:break
            time.sleep(0.5)
        for sid in sids:                          # leftover MPC input folders of this device
            d=state_dir/'inputs'/sid
            if d.exists() and sid not in running:shutil.rmtree(d,ignore_errors=True)
        residue=_vacuum_and_check(db,db_path,shares)
        shares.clear()
    if residue!='clean':result='RESIDUE_FOUND'
    elif running and alive:result='REVOKING_PENDING'
    elif not alive:result='SERVICE_NOT_RUNNING'
    else:result='REVOKED_ON_THIS_SERVER'
    body={'v':1,'purpose':'iris-device-revocation','role':role,'device':device,'fingerprint':fp,
          'revoked_at':revoked_at,'reason':reason,'templates_deleted':counts['templates_deleted'],
          'residue_check':residue,'result':result,'signed_at':int(time.time())}
    rec=signed(private_key(state_dir/'result.key.pem'),body)
    out=state_dir/'revocations';out.mkdir(exist_ok=True)
    f=out/f'{device}.json';f.write_text(json.dumps(rec,indent=1),encoding='utf-8');os.chmod(f,0o600)
    return result,{**counts,'running_sessions_left':running,'service_running':alive,'receipt_file':str(f),'receipt':rec}

def reapply_revocations(state_dir,role,folder):
    """After restoring a DB/VM: re-apply revocations from receipts signed by THIS server's own result key."""
    pub=public_key(state_dir/'result.key.pub.pem')
    done=[]
    with closing(sqlite3.connect(state_dir/DB_NAME,timeout=10,isolation_level=None)) as db:
        db.execute('pragma busy_timeout=10000');db.execute('pragma secure_delete=ON')
        for f in sorted(Path(folder).glob('*.json')):
            try:
                b=verified(json.loads(f.read_text(encoding='utf-8')),pub)
            except (ValueError,OSError):
                print('[SKIP] not signed by this server:',f.name);continue
            if b.get('purpose')!='iris-device-revocation' or b.get('role')!=role or not DEVICE_RE.fullmatch(str(b.get('device'))):
                print('[SKIP] wrong purpose/role:',f.name);continue
            shares,counts,_=_apply_revocation(db,b['device'],b['revoked_at'],b['reason'],'reapply','reapply-revocation')
            done.append((b['device'],counts['already_revoked_before']))
            shares.clear()
        db.execute('vacuum')
    return done

class Config:pass

EXIT_CLEANUP_FAILED=3      # systemd: RestartPreventExitStatus=3 -> stays stopped until an admin fixes it
HEARTBEAT='serve.heartbeat'

def _mpc_processes_using(path):
    """PIDs of running MP-SPDZ parties whose arguments point into `path` (Linux /proc; elsewhere [])."""
    found=[]
    proc=Path('/proc')
    if not proc.is_dir():return found
    needle=str(path)
    for d in proc.iterdir():
        if not d.name.isdigit() or int(d.name)==os.getpid():continue
        try:args=(d/'cmdline').read_bytes().split(b'\0')
        except OSError:continue
        text=[a.decode('utf-8','replace') for a in args if a]
        if any('sy-rep-ring-party' in a for a in text) and any(a.startswith(needle) for a in text):
            found.append(int(d.name))
    return found

def startup_cleanup(s):
    """V7 (B): before accepting requests, remove every leftover inputs/<session> directory. Those hold
    plaintext replicated shares if a previous run was killed mid-MPC. Fail closed (exit 3) if impossible."""
    inputs=s.state_dir/'inputs'
    if not os.environ.get('INVOCATION_ID'):
        print('[WARN] not started by systemd: leftover MPC child processes are not guaranteed to be stopped',flush=True)
    busy=_mpc_processes_using(inputs)
    if busy:
        print(f'[STARTUP CLEANUP FAILED] MPC processes still use {inputs}: pids {busy}',file=sys.stderr,flush=True)
        raise SystemExit(EXIT_CLEANUP_FAILED)
    if not inputs.exists():return 0
    errors=[]
    removed=0
    for child in sorted(inputs.iterdir()):
        try:
            if child.is_dir() and not child.is_symlink():shutil.rmtree(child)
            else:child.unlink()
            removed+=1
        except OSError as e:
            errors.append(f'{child}: {type(e).__name__} {e.strerror or ""}')
    left=[str(c) for c in inputs.iterdir()] if inputs.exists() else []
    if errors or left:
        for e in errors or left:
            print('[STARTUP CLEANUP FAILED]',e,file=sys.stderr,flush=True)
        raise SystemExit(EXIT_CLEANUP_FAILED)
    if removed:
        print(f'[STARTUP CLEANUP] removed {removed} leftover MPC input folder(s)',flush=True)
    return removed

SWEEP_EVERY_S=30
SWEEP_GRACE_S=5

def sweep_expired_shares(s,now=None):
    """2026-12-08 sec: a prepared session that can no longer run must not keep its share pair.
    /auth/reserve and /auth/run refuse once the nonce expired; /enroll/stage after the stage window."""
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
    """Lets the admin CLI (revoke-device) tell whether this service is running.
    Also sweeps dead prepared sessions (sweep_expired_shares) every SWEEP_EVERY_S."""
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

def serve(args):
    s=Config();s.role=args.role;s.root=Path(args.root).resolve()
    s.state_dir=Path(args.state).expanduser().resolve()/s.role
    s.state_dir.mkdir(parents=True,exist_ok=True)
    os.chmod(s.state_dir,0o700)
    s.db_path=s.state_dir/DB_NAME
    setup_db(s.db_path)
    s.key=private_key(s.state_dir/'result.key.pem')
    s.gcp_public=public_key(s.state_dir/'gcp_session.pub.pem')
    s.peers={r:public_key(s.state_dir/f'party_{r}.pub.pem') for r in 'ABC'}
    s.execution_lock=threading.Lock()
    s.reservation_guard=threading.Lock()
    s.reserved_sid=None;s.reserved_running=False;s.reserved_until=0.0
    s.proc_lock=threading.Lock(); s.current=None; s.cancelled=set()
    s.rate_lock=threading.Lock(); s.rate={}
    # A process restart never auto-replays incomplete sessions. Sign abort receipts.
    with dbconnect(s) as db:
        for row in db.execute("select * from sessions where state='RUNNING'").fetchall():
            rec=receipt_body(s,{'session':row['session'],'device':row['device'],
                'version':row['version'],'status':'ERROR','decision':None,
                'operation':'auth','message_hash':row['message_hash'],
                'program':'iris_final','source_sha256':hashlib.sha256((s.root/'Programs/Source/iris_final.mpc').read_bytes()).hexdigest() if (s.root/'Programs/Source/iris_final.mpc').exists() else None,'reason':'service_restarted','metrics':{},'completed_unix':int(time.time())})
            db.execute("update sessions set state=?,result=?,share_pair='',completed_at=?,decision=? where session=?",
                       ('ERROR',json.dumps(rec),rec['body']['completed_unix'],'ERROR',row['session']))
            out=s.state_dir/'outbox'
            out.mkdir(exist_ok=True)
            pending=out/(row['session']+'.json')
            pending.write_text(json.dumps({'receipt':rec}),encoding='utf-8')
            os.chmod(pending,0o600)
    startup_cleanup(s)
    threading.Thread(target=monitor_retries,args=(s,),daemon=True).start()
    threading.Thread(target=heartbeat,args=(s,),daemon=True).start()
    server=ThreadingHTTPServer((args.bind,args.port),Handler);server.cfg=s
    print(f'PARTY {s.role} listening {args.bind}:{args.port}; root={s.root}',flush=True)
    server.serve_forever()

def main():
    p=argparse.ArgumentParser()
    sub=p.add_subparsers(dest='cmd',required=True)
    for command in ('init','add-device','authorize-version','config-monitor','serve','status','revoke-device','reapply-revocations',
                    'issue-enroll-token','cancel-enroll-token','unlock-device'):
        ss=sub.add_parser(command)
        ss.add_argument('--role',required=True,choices=list('ABC'))
        ss.add_argument('--state',default='~/iris-secure-data')
        if command=='serve':
            ss.add_argument('--root',default='~/MP-SPDZ')
            ss.add_argument('--bind',required=True)
            ss.add_argument('--port',type=int,default=18811)
        if command=='config-monitor':
            ss.add_argument('--pc-ip',required=True)
            ss.add_argument('--port',type=int,default=18819)
        if command=='add-device':
            ss.add_argument('--device',required=True);ss.add_argument('--public',required=True)
            ss.add_argument('--version',type=int,default=1)
        if command=='authorize-version':
            ss.add_argument('--device',required=True);ss.add_argument('--version',type=int,required=True)
        if command=='issue-enroll-token':
            g=ss.add_mutually_exclusive_group(required=True)
            g.add_argument('--device');g.add_argument('--devices-file',help='text file, one device id per line')
            ss.add_argument('--days',type=int,default=30);ss.add_argument('--version',type=int,default=1)
            ss.add_argument('--replace',action='store_true',help='replace an unused token of the same device')
            ss.add_argument('--out',required=True,help='file to write the secrets to (mode 600); copy it to the provisioning PC, then delete it')
        if command=='cancel-enroll-token':
            ss.add_argument('--device',required=True)
        if command=='unlock-device':
            ss.add_argument('--device',required=True)
            ss.add_argument('--reason',required=True,help='short audit note, e.g. owner verified in person')
        if command=='reapply-revocations':
            ss.add_argument('--from',dest='source',required=True,help='folder with this server\'s signed revocation receipts')
        if command=='revoke-device':
            ss.add_argument('--device',required=True)
            ss.add_argument('--reason',required=True,help='short audit note, e.g. lost / stolen / retired')
            ss.add_argument('--yes',action='store_true',help='confirm: permanent, deletes this device\'s template shares on THIS server')
    a=p.parse_args()
    state=Path(a.state).expanduser().resolve()/a.role
    state.mkdir(parents=True,exist_ok=True);os.chmod(state,0o700)
    db_path=state/DB_NAME
    if a.cmd=='init':
        setup_db(db_path)
        key_path=state/'result.key.pem'
        if not key_path.exists():
            public=generate_key(key_path)
            print('RESULT PUBLIC KEY:',public)
        else:print('EXISTING KEY kept:',key_path)
        print('STATE:',state)
    elif a.cmd=='add-device':
        if not DEVICE_RE.fullmatch(a.device) or a.version<1:raise SystemExit('invalid_device_or_version')
        pub=Path(a.public).read_text();load_pub_text(pub)
        setup_db(db_path)
        with closing(sqlite3.connect(db_path)) as db, db:
            old=db.execute('select revoked_at from devices where device=?',(a.device,)).fetchone()
            if old:
                raise SystemExit('device_id_revoked_cannot_reuse' if old[0] is not None else 'device_already_registered')
            now=int(time.time())
            db.execute('insert into devices(device,public_pem,allowed_version,registered_at,updated_at) values(?,?,?,?,?)',
                       (a.device,pub,a.version,now,now))
            db.execute('insert into device_audit(ts,device,action,detail) values(?,?,?,?)',
                       (now,a.device,'add-device',json.dumps({'version':a.version,'fingerprint':pub_fingerprint(pub)})))
        print('REGISTERED DEVICE PUBLIC KEY:',a.device,'version:',a.version,'fingerprint:',pub_fingerprint(pub))
    elif a.cmd=='config-monitor':
        from ipaddress import ip_address,ip_network
        if ip_address(a.pc_ip) not in ip_network('100.64.0.0/10'):
            raise SystemExit('PC IP must be a Tailscale IPv4')
        out=state/'monitor.json'
        out.write_text(json.dumps({'ip':a.pc_ip,'port':a.port}))
        os.chmod(out,0o600)
        print('MONITOR CONFIGURED:',a.pc_ip,a.port)
    elif a.cmd=='authorize-version':
        if a.version<1:raise SystemExit('invalid_version')
        setup_db(db_path)
        with closing(sqlite3.connect(db_path)) as db, db:
            old=db.execute('select allowed_version,revoked_at from devices where device=?',(a.device,)).fetchone()
            if old and old[1] is not None:raise SystemExit('device_revoked')
            if not old or a.version<=old[0]:raise SystemExit('version_must_increase')
            db.execute('update devices set allowed_version=?, updated_at=? where device=?',(a.version,int(time.time()),a.device))
            db.execute('insert into device_audit(ts,device,action,detail) values(?,?,?,?)',
                       (int(time.time()),a.device,'authorize-version',json.dumps({'from':old[0],'to':a.version})))
        print('AUTHORIZED:',a.device,a.version)
    elif a.cmd=='unlock-device':
        if not 1<=len(a.reason)<=200:raise SystemExit('reason must be 1-200 chars')
        import getpass
        setup_db(db_path)
        with closing(sqlite3.connect(db_path)) as db, db:
            if not db.execute('select 1 from devices where device=?',(a.device,)).fetchone():raise SystemExit('unknown_device')
            db.execute('insert into device_audit(ts,device,action,detail) values(?,?,?,?)',
                       (int(time.time()),a.device,'auth_unlocked',json.dumps({'reason':a.reason,'by':getpass.getuser()})))
        print('UNLOCKED:',a.device,'on',a.role,'- unlock it on the other two servers too')
    elif a.cmd=='status':
        # Operator view (no shares, no keys): which device versions are enrolled/active here,
        # and enrollments that are still PREPARED or STAGED on this node.
        setup_db(db_path)
        with closing(sqlite3.connect(db_path)) as db:
            db.row_factory=sqlite3.Row
            out={'role':a.role,
                 'devices':[{k:x[k] for k in ('device','status','fingerprint','allowed_version','revoked_at','last_auth_at','last_auth_result')}
                            for x in device_rows(db)],
                 'templates':[dict(device=d,version=v,active=bool(x)) for d,v,x in db.execute('select device,version,active from templates')],
                 'enroll_in_progress':[dict(session=sid,device=d,version=v,state=st) for sid,d,v,st in db.execute(
                     "select session,device,version,state from sessions where operation='enroll' and state in ('PREPARED','STAGED')")]}
            out['enroll_tokens']=[dict(device=d,token_id=t,state=st,expires_at=e) for d,t,st,e in db.execute(
                'select device,token_id,state,expires_at from enroll_tokens order by device')]
            out['auth_locks']={d:auth_lock_reason(db,d,v) for d,v in db.execute(
                'select device,allowed_version from devices where revoked_at is null').fetchall()}
            out['audit_last_20']=[dict(ts=t,device=d,action=ac,detail=de) for t,d,ac,de in db.execute(
                'select ts,device,action,detail from device_audit order by id desc limit 20')]
        print(json.dumps(out,indent=1,ensure_ascii=False))
    elif a.cmd=='revoke-device':
        if not a.yes:
            raise SystemExit('revoke-device is permanent and deletes template shares on this server: add --yes')
        setup_db(db_path)
        result,info=revoke_device(state,a.role,a.device,a.reason)
        print(json.dumps({'result':result,**info},indent=1,ensure_ascii=False))
        print(f'[{result}] {a.device} on {a.role}. Revoke it on the other two servers too; '
              f'keep {info["receipt_file"]} on the admin PC.')
        raise SystemExit(REVOKE_CODES[result])
    elif a.cmd=='issue-enroll-token':
        setup_db(db_path)
        devices=[a.device] if a.device else [l.strip() for l in Path(a.devices_file).read_text(encoding='utf-8').splitlines() if l.strip()]
        out=Path(a.out)
        if out.exists():raise SystemExit(f'refusing to overwrite {out}')
        issued=[issue_enroll_token(db_path,d,a.days,a.version,a.replace) for d in devices]
        fd=os.open(str(out),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'w',encoding='utf-8') as f:
            json.dump({'purpose':'iris-enroll-secrets-v8','role':a.role,'tokens':issued},f,indent=1)
        print(f'ISSUED {len(issued)} one-time enrollment secret(s) for role {a.role} -> {out} (mode 600).')
        print('Copy this file to the provisioning PC, run make_provision.py, then delete it here and there.')
    elif a.cmd=='cancel-enroll-token':
        setup_db(db_path)
        print('CANCELLED' if cancel_enroll_token(db_path,a.device) else 'NO_ACTIVE_TOKEN',a.device)
    elif a.cmd=='reapply-revocations':
        setup_db(db_path)
        for dev,already in reapply_revocations(state,a.role,a.source):
            print('[REAPPLIED]' if not already else '[ALREADY REVOKED]',dev)
    else:
        a.root=str(Path(a.root).expanduser())
        serve(a)
if __name__=='__main__':main()
