#!/usr/bin/env python3
"""Windows reference emulator. ESP32-S3 integration must implement this signed wire protocol.

Exit codes (stable contract for callers; anything that is not 0 is NOT an approval):
    0  ACCEPT   - all 3 independently verified, signed COMPLETE/ACCEPT results (V7: 3-of-3)
                  (enroll / enroll-resume: the template is ACTIVE on all 3 servers)
    1  DENY     - all 3 independently verified, signed COMPLETE/DENY results (V7: 3-of-3)
    2  ABORT    - everything else: MPC abort (-1), missing/invalid/forged receipts, node
                  rejection, timeout, network error, incomplete enrollment, usage error.
"""
import argparse
import json
import random
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
from iris_common import *

EXIT_ACCEPT, EXIT_DENY, EXIT_ABORT = 0, 1, 2


class Abort(Exception):
    """Fail-closed termination; always mapped to exit code 2."""


def pins(path):
    root = Path(path)
    return {'GCP': public_key(root / 'gcp_session.pub.pem'),
            **{r: public_key(root / f'party_{r}.pub.pem') for r in 'ABC'}}


def call(role, base, path, obj, timeout=12):
    """POST and turn a node's HTTP error into a readable Abort (e.g. 'C:/auth/prepare:no_active_template')."""
    try:
        return post(base, path, obj, timeout=timeout)
    except HTTPError as e:
        try:
            detail = json.loads(e.read(4096)).get('error', e.reason)
        except Exception:
            detail = e.reason
        raise Abort(f'{role}:{path}:{detail}') from e


def verify_party_receipt(rec, role, pub, session, operation, status, msg_hash):
    b = verified(rec, pub)
    if not all((b.get('v') == 4, b.get('purpose') == 'iris-party-receipt', b.get('role') == role,
                b.get('session') == session, b.get('operation') == operation,
                b.get('status') == status, b.get('message_hash') == msg_hash)):
        raise Abort(f'invalid_{role}_{status}_receipt')
    return b


def node_urls(args):
    return {r: f'http://{args.node_ips[r]}:{args.node_ports[r]}' for r in 'ABC'}


def load_vectors(args):
    vectors = expected_demo('accept') if args.operation == 'enroll' else expected_demo(args.kind)
    if args.vector:
        vectors = json.loads(Path(args.vector).read_text(encoding='utf-8'))
    if not isinstance(vectors, list) or len(vectors) != DIM or any(type(i) is not int or abs(i) > SCALE for i in vectors):
        raise Abort('need_128_signed_Q10_integers_not_FP32')
    return vectors


def start_and_prepare(args, trusted, vectors):
    """Ticket -> 3 independent nonces -> one device signature -> PREPARED receipts from A, B, C."""
    ticket = call('GCP', f'http://{args.gcp}:{args.coordinator_port}', '/session/start',
                  {'device': args.device, 'version': args.version, 'operation': args.operation})['ticket']
    b = parse_ticket(ticket, trusted['GCP'], dev=args.device, operation=args.operation)
    sid = b['session']
    print('[SESSION]', sid, 'operation=', args.operation, flush=True)
    nodes = node_urls(args)
    nonces = {}
    for r in 'ABC':
        x = call(r, nodes[r], '/nonce', {'ticket': ticket})
        if x.get('role') != r or x.get('session') != sid or not HEX64.fullmatch(x.get('nonce', '')):
            raise Abort('invalid_' + r + '_challenge')
        nonces[r] = x['nonce']
    shares = share_vector(vectors)
    pairs = {r: encode_pair(shares[r]) for r in 'ABC'}
    msg = {'v': 4, 'purpose': 'iris-device-request-v4', 'session': sid, 'device': args.device,
           'version': args.version, 'operation': args.operation, 'ticket_hash': sha(ticket),
           'nonces': nonces, 'pair_hashes': {r: digest_pair(pairs[r]) for r in 'ABC'}}
    signature = b64(private_key(args.private).sign(canonical(msg)))
    receipts = {}
    for r in 'ABC':
        req = {'ticket': ticket, 'message': msg, 'device_signature': signature, 'pair': pairs[r]}
        ans = call(r, nodes[r], f'/{args.operation}/prepare', req)
        verify_party_receipt(ans['receipt'], r, trusted[r], sid, args.operation, 'PREPARED', sha(msg))
        receipts[r] = ans['receipt']
        print('[PREPARED]', r, flush=True)
    return sid, msg, receipts


class Busy(Exception):
    """Servers stayed busy for the whole reservation wait; retry with a NEW session."""


def cancel_all(args, sid, receipts):
    """Free every node this session touched (reserved or already running). Best effort."""
    nodes = node_urls(args)
    for r in 'ABC':
        try:
            call(r, nodes[r], '/auth/cancel', {'session': sid, 'receipts': receipts}, timeout=5)
        except Exception:
            pass


def reserve_nodes(args, trusted, sid, msg_hash, receipts):
    """Reserve ALL three engines before starting ANY of them.

    Partial reservations are released after a busy node; bounded, jittered
    retry avoids 3-cloud mixed-session MPC jobs and permanent local locks.
    """
    nodes=node_urls(args)
    deadline=time.monotonic()+min(args.reserve_wait,90)
    attempt=0
    while True:
        held=[]
        try:
            for role in 'ABC':
                ans=call(role,nodes[role],'/auth/reserve',{'session':sid,'receipts':receipts},timeout=5)
                verify_party_receipt(ans['receipt'],role,trusted[role],sid,'auth','RESERVED',msg_hash)
                held.append(role)
            print('[RESERVED] A B C; all nodes agreed on session',sid,flush=True)
            return
        except (Abort,HTTPError,URLError,TimeoutError,OSError,KeyError,ValueError) as exc:
            # Never leave a partial lease occupying a node until timeout if we can release it.
            for role in held:
                try:call(role,nodes[role],'/auth/release',{'session':sid,'receipts':receipts},timeout=3)
                except Exception:pass
            busy='mpc_busy' in str(exc)
            if attempt==0 and busy:
                print('[BUSY] another authentication is running; waiting for all 3 servers', flush=True)
            if time.monotonic()>=deadline:
                if busy:
                    raise Busy(str(exc)) from exc
                raise Abort('reservation_timeout_or_error:'+str(exc)) from exc
            attempt+=1
            time.sleep(min(1.5,0.2+0.2*attempt)+secrets.randbelow(100)/1000)


# ---------------------------------------------------------------- enrollment
# Two-phase:  stage (needs 3 PREPARED receipts)  ->  activate (needs 3 STAGED receipts).
# If staging does not reach all 3 servers nothing becomes active anywhere -> just enroll again.
# If activation is partial, `enroll-resume` finishes it at any time (no deadline).
def pending_file(args, sid):
    return Path(args.state_dir) / f'enroll-pending-{sid}.json'


def save_pending(args, sid, msg_hash, staged):
    """STAGED receipts are public data (no shares, no keys); kept so activation can be resumed."""
    p = pending_file(args, sid)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({'session': sid, 'device': args.device, 'version': args.version,
                             'message_hash': msg_hash, 'staged': staged}, indent=1), encoding='utf-8')
    return p


def enroll_step(args, trusted, sid, msg_hash, receipts, step, roles='ABC', attempts=3):
    """step 'stage' -> STAGED receipts, 'activate' -> ENROLLED receipts. Retries each node a few times."""
    want = {'stage': 'STAGED', 'activate': 'ENROLLED'}[step]
    nodes, done, failed = node_urls(args), {}, {}
    for r in roles:
        for k in range(attempts):
            try:
                ans = call(r, nodes[r], f'/enroll/{step}', {'session': sid, 'receipts': receipts})
                verify_party_receipt(ans['receipt'], r, trusted[r], sid, 'enroll', want, msg_hash)
                done[r] = ans['receipt']; failed.pop(r, None)
                print(f'[{want}]', r, flush=True)
                break
            except (Abort, URLError, TimeoutError, OSError, ValueError, KeyError) as e:
                failed[r] = str(e)
                if k + 1 < attempts:
                    time.sleep(min(8.0, args.retry_wait * (2 ** k)))
        if r in failed:
            print(f'[{step.upper()} FAILED]', r, failed[r], flush=True)
    return done, failed


def activate_and_report(args, trusted, sid, msg_hash, staged):
    p = save_pending(args, sid, msg_hash, staged)   # written BEFORE activating: survives a client crash
    _, failed = enroll_step(args, trusted, sid, msg_hash, staged, 'activate')
    if failed:
        print(f'[ENROLL INCOMPLETE] active on {",".join(r for r in "ABC" if r not in failed) or "none"}, '
              f'not on {",".join(sorted(failed))}. Authentication will ABORT until all 3 are active.')
        print(f'  finish any time (no deadline):  py -3 .\\glass_client.py enroll-resume --session {sid} '
              f'--private <key> --trust <trust> --state-dir "{args.state_dir}"')
        return EXIT_ABORT
    p.unlink(missing_ok=True)
    print('[ENROLLMENT OK] template active on all 3 servers, version', args.version)
    return EXIT_ACCEPT


def run_enroll(args, trusted):
    sid, msg, receipts = start_and_prepare(args, trusted, load_vectors(args))
    staged, failed = enroll_step(args, trusted, sid, sha(msg), receipts, 'stage')
    if failed:
        print(f'[ENROLL FAILED] staging did not reach {",".join(sorted(failed))}; nothing was activated on any '
              f'server. Run enroll again (same version) when all servers are reachable.')
        return EXIT_ABORT
    return activate_and_report(args, trusted, sid, sha(msg), staged)


def run_enroll_resume(args, trusted):
    if not args.session or not SESSION_RE.fullmatch(args.session):
        raise Abort('enroll-resume needs --session <32 hex>')
    p = pending_file(args, args.session)
    if not p.exists():
        raise Abort(f'no pending enrollment state: {p}')
    st = json.loads(p.read_text(encoding='utf-8'))
    if st['device'] != args.device or st['version'] != args.version:
        raise Abort('pending state is for device/version '
                    f'{st["device"]}/{st["version"]}, not {args.device}/{args.version}')
    for r in 'ABC':           # re-verify the stored receipts before re-using them
        verify_party_receipt(st['staged'][r], r, trusted[r], st['session'], 'enroll', 'STAGED', st['message_hash'])
    return activate_and_report(args, trusted, st['session'], st['message_hash'], st['staged'])


# ---------------------------------------------------------------- V8: automatic first registration
# The glass registers ITSELF with a provisioning file holding three one-time, per-server secrets.
# It sends only HMAC tags bound to (device, public key, enrollment id); each server checks its own tag
# and the device signature, then a 3-of-3 PREPARED -> REGISTERED commit (same pattern as iris enrollment).
def register_state_file(args, device):
    return Path(args.state_dir) / f'register-{device}.json'


def load_or_create_device_key(path):
    p = Path(path)
    if not p.exists():
        generate_key(p)                       # never overwrites an existing key
        print('[KEY] new Ed25519 device key created:', p, flush=True)
    key = private_key(p)
    pub = key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    return key, pub


def load_provision(path):
    prov = json.loads(Path(path).read_text(encoding='utf-8'))
    if prov.get('purpose') != 'iris-glass-provision-v8' or set(prov.get('tokens', {})) != set('ABC'):
        raise Abort('not a V8 provisioning file')
    if any(not prov['tokens'][r].get('secret') for r in 'ABC'):
        raise Abort('provisioning secrets already used (this glass is registered, or the file was wiped)')
    return prov


def register_step(args, trusted, step, payloads, eid, msg_hash, want, attempts=3):
    nodes, done, failed = node_urls(args), {}, {}
    for r in 'ABC':
        for k in range(attempts):
            try:
                ans = call(r, nodes[r], f'/device/register/{step}', payloads[r])
                verify_party_receipt(ans['receipt'], r, trusted[r], eid, 'device-register', want, msg_hash)
                done[r] = ans['receipt']; failed.pop(r, None)
                print(f'[{want}]', r, flush=True)
                break
            except (Abort, URLError, TimeoutError, OSError, ValueError, KeyError) as e:
                failed[r] = str(e)
                if 'registration_not_authorized' in str(e) or 'device_revoked' in str(e) or 'already' in str(e):
                    break                                   # permanent answers: do not retry
                if k + 1 < attempts:
                    time.sleep(min(8.0, args.retry_wait * (2 ** k)))
        if r in failed:
            print(f'[{step.upper()} FAILED]', r, failed[r], flush=True)
    return done, failed


def finish_registration(args, trusted, st):
    eid, mh = st['request']['enrollment_id'], st['message_hash']
    payload = {'enrollment_id': eid, 'receipts': st['prepared']}
    done, failed = register_step(args, trusted, 'activate', {r: payload for r in 'ABC'}, eid, mh, 'REGISTERED')
    if failed:
        print(f'[REGISTER INCOMPLETE] registered on {",".join(sorted(done)) or "none"}, not on {",".join(sorted(failed))}. '
              f'Authentication will ABORT until all 3 have it.')
        print(f'  finish any time:  py -3 .\\glass_client.py register-resume --device {st["request"]["device"]} '
              f'--private <key> --trust <trust> --state-dir "{args.state_dir}"')
        return EXIT_ABORT
    fp = pub_fingerprint_pem(st['request']['public_key'])
    args.last_registered = {'device': st['request']['device'], 'fingerprint': fp, 'receipts': done}   # V9 factory record
    print('[REGISTERED] device', st['request']['device'], 'on A, B and C. Public key fingerprint:', fp)
    print('  next: iris enrollment ->  py -3 .\\glass_client.py enroll --device', st['request']['device'], '--private <key> --trust <trust>')
    return EXIT_ACCEPT


def run_register(args, trusted):
    prov = load_provision(args.provision)
    key, pub = load_or_create_device_key(args.private)
    return register_core(args, trusted, prov, pub, lambda msg: key.sign(msg))


def register_core(args, trusted, prov, pub, sign):
    """V8 registration with any signer. sign(bytes) -> 64-byte Ed25519 signature over EXACTLY those bytes.
    Used with a local key file (emulator) or a real glass over USB (factory_usb.py), where the glass
    checks the request before signing. The request is saved before sending so retries reuse it."""
    device = prov['device']
    sf = register_state_file(args, device)
    if sf.exists():
        st = json.loads(sf.read_text(encoding='utf-8'))
        if st['request']['public_key'] != pub:
            raise Abort(f'pending registration in {sf} was made with another key; use that key or remove the file')
        print('[RESUME] same registration request as before:', st['request']['enrollment_id'], flush=True)
    else:
        req = register_request(device, pub, secrets.token_hex(16), {r: prov['tokens'][r]['token_id'] for r in 'ABC'},
                               version=prov.get('version', 1))
        st = {'request': req, 'message_hash': sha(req), 'prepared': {}}
        sf.parent.mkdir(parents=True, exist_ok=True)
        sf.write_text(json.dumps(st, indent=1), encoding='utf-8')   # before sending: retries reuse the SAME request
    req = st['request']
    raw_sig = sign(canonical(req))
    load_public_pem(pub).verify(raw_sig, canonical(req))           # fail here, not at the servers
    sig = b64(raw_sig)
    payloads = {r: {'request': req, 'tag': register_tag(prov['tokens'][r]['secret'], r, req), 'device_signature': sig}
                for r in 'ABC'}
    done, failed = register_step(args, trusted, 'prepare', payloads, req['enrollment_id'], st['message_hash'], 'PREPARED')
    st['prepared'].update(done)
    sf.write_text(json.dumps(st, indent=1), encoding='utf-8')
    if failed:
        print(f'[REGISTER FAILED] not prepared on {",".join(sorted(failed))}; nothing was registered anywhere. '
              f'Run the same register command again when all servers are reachable.')
        return EXIT_ABORT
    code = finish_registration(args, trusted, st)
    if code == EXIT_ACCEPT:
        wipe_provision(args.provision)
        sf.unlink(missing_ok=True)
    return code


def load_public_pem(pem):
    k = serialization.load_pem_public_key(pem.encode('ascii'))
    if not isinstance(k, Ed25519PublicKey):
        raise Abort('expected an Ed25519 public key')
    return k


def wipe_provision(path):
    """The secrets are single-use; once registered they are removed from the provisioning file."""
    p = Path(path)
    prov = json.loads(p.read_text(encoding='utf-8'))
    for r in 'ABC':
        prov['tokens'][r].pop('secret', None)
    prov['used_at'] = int(time.time())
    p.write_text(json.dumps(prov, indent=1), encoding='utf-8')


def run_register_resume(args, trusted):
    sf = register_state_file(args, args.device)
    if not sf.exists():
        raise Abort(f'no pending registration for {args.device}: {sf}')
    st = json.loads(sf.read_text(encoding='utf-8'))
    if set(st.get('prepared', {})) != set('ABC'):
        raise Abort('registration was not prepared on all 3 servers; run register again with the provisioning file')
    for r in 'ABC':
        verify_party_receipt(st['prepared'][r], r, trusted[r], st['request']['enrollment_id'], 'device-register',
                             'PREPARED', st['message_hash'])
    code = finish_registration(args, trusted, st)
    if code == EXIT_ACCEPT:
        sf.unlink(missing_ok=True)
        if args.provision and Path(args.provision).exists():
            wipe_provision(args.provision)
    return code


# ---------------------------------------------------------------- authentication
def run_auth(args, trusted):
    vectors = load_vectors(args)
    for attempt in range(1, args.retries + 1):
        sid, msg, receipts = start_and_prepare(args, trusted, vectors)   # fresh session every attempt
        try:
            reserve_nodes(args, trusted, sid, sha(msg), receipts)
        except Busy as e:
            cancel_all(args, sid, receipts)
            if attempt == args.retries:
                raise Abort(f'mpc_busy after {args.retries} sessions: {e}')
            wait = min(30.0, args.retry_wait * (2 ** (attempt - 1))) * random.uniform(0.5, 1.5)
            print(f'[BUSY] retry {attempt + 1}/{args.retries} in {wait:.1f}s with a new session', flush=True)
            time.sleep(wait)
            continue
        return collect_results(args, trusted, sid, msg, receipts)


def collect_results(args, trusted, sid, msg, receipts):
    local_mpc = Path(__file__).resolve().parent / 'Programs/Source/iris_final.mpc'
    expected_mpc_sha = hashlib.sha256(local_mpc.read_bytes()).hexdigest()
    nodes = node_urls(args)
    # Ed25519 is deterministic: reproduce the original device request signature.
    original_signature=b64(private_key(args.private).sign(canonical(msg)))
    tokens={r:status_token(original_signature,r,sid) for r in 'ABC'}
    started = []
    try:
        for r in 'ABC':
            ans = call(r, nodes[r], '/auth/run', {'session': sid, 'receipts': receipts})
            if ans.get('status') != 'RUNNING':
                raise Abort('run_rejected_' + r)
            started.append(r)
            print('[MPC STARTED]', r, flush=True)
    except Exception:
        # A, B started but C did not: stop them now instead of letting them wait up to the MPC timeout.
        print('[CANCEL] start failed after', ','.join(started) or 'none', '- cancelling this session on all servers', flush=True)
        cancel_all(args, sid, receipts)
        raise
    deadline = time.monotonic() + args.timeout
    results = {}
    while time.monotonic() < deadline:
        for r in 'ABC':
            if r in results:
                continue
            try:
                status = get(nodes[r], '/status/' + sid, timeout=6,
                             headers={'Authorization':'Bearer '+tokens[r]})
            except (HTTPError, URLError, TimeoutError, OSError):
                continue
            if status.get('status') in ('COMPLETE', 'ERROR', 'ABORT'):
                rec = status.get('receipt')
                if not rec:
                    raise Abort('unsigned_terminal_result_' + r)
                body = verified(rec, trusted[r])
                if (body.get('v') != 4 or body.get('purpose') != 'iris-party-receipt' or
                        body.get('role') != r or body.get('session') != sid or body.get('device') != args.device or
                        body.get('version') != args.version or body.get('operation') != 'auth' or
                        body.get('message_hash') != sha(msg) or body.get('program') != 'iris_final' or
                        body.get('source_sha256') != expected_mpc_sha or
                        body.get('status') != status['status']):
                    raise Abort('invalid_signed_result_' + r)
                results[r] = body
                print('[RECEIPT]', r, body['status'], body.get('decision'), flush=True)
        if len(results) == 3 or any(v['status'] != 'COMPLETE' for v in results.values()):
            break                       # all in, or already decided: any non-COMPLETE receipt means ABORT
        time.sleep(1.5)
    return judge_3of3(results)


def judge_3of3(results):
    """V7 final judgment: ACCEPT / DENY only when A, B and C ALL signed the same COMPLETE decision.
    (The MPC itself needs all three servers, so 3-of-3 only gives up tolerance of a receipt lost
    after the computation; in exchange one revoked server is enough to stop any approval.)"""
    if any(v['status'] != 'COMPLETE' for v in results.values()):
        print('[ABORT] a server reported failure:', {r: (v['status'], v.get('reason')) for r, v in sorted(results.items())})
        return EXIT_ABORT
    if len(results) != 3:
        print('[ABORT] incomplete: received', len(results), 'of 3 signed receipts', sorted(results))
        return EXIT_ABORT
    decisions = {v.get('decision') for v in results.values()}
    if decisions == {'ACCEPT'}:
        print('[FINAL ACCEPT] 3-of-3 independently verified signed results')
        return EXIT_ACCEPT
    if decisions == {'DENY'}:
        print('[FINAL DENY] 3-of-3 independently verified signed results')
        return EXIT_DENY
    print('[ABORT] decision mismatch between servers (possible tampering or server fault):',
          {r: v.get('decision') for r, v in sorted(results.items())})
    return EXIT_ABORT


def main():
    safe_console()
    p = argparse.ArgumentParser(description='IRIS-MPC glass client. Exit: 0 ACCEPT, 1 DENY, 2 ABORT.')
    p.add_argument('operation', choices=['register', 'register-resume', 'enroll', 'auth', 'enroll-resume'])
    p.add_argument('--device', default='glass-test-01')
    p.add_argument('--version', type=int, default=1)
    p.add_argument('--kind', choices=['accept', 'deny'], default='accept', help='Demo probe vector for auth')
    p.add_argument('--vector', help='Optional JSON file with exactly 128 signed Q10 ints')
    p.add_argument('--private', required=True, help='Ed25519 device private key, always local to client')
    p.add_argument('--trust', default='trust', help='Pinned GCP + 3 party public keys directory')
    p.add_argument('--state-dir', default=str(Path.home() / 'IrisMPCClient' / 'pending'),
                   help='Pending-enrollment receipts (public data, no shares/keys)')
    p.add_argument('--session', help='Session id for enroll-resume')
    p.add_argument('--provision', help='V8: provisioning file with the three one-time enrollment secrets (register)')
    p.add_argument('--gcp', default='192.0.2.1')
    p.add_argument('--coordinator-port', type=int, default=18810)
    p.add_argument('--node-a', default='192.0.2.1')
    p.add_argument('--node-b', default='192.0.2.2')
    p.add_argument('--node-c', default='192.0.2.3')
    p.add_argument('--node-port-a', type=int, default=18811)
    p.add_argument('--node-port-b', type=int, default=18811)
    p.add_argument('--node-port-c', type=int, default=18811)
    p.add_argument('--timeout', type=int, default=660)
    p.add_argument('--reserve-wait', type=int, default=25,
                   help='Seconds to retry all-party reservation per session; max 90')
    p.add_argument('--retries', type=int, default=4,
                   help='New sessions to try when servers stay busy for the whole reserve wait')
    p.add_argument('--retry-wait', type=float, default=3.0, help='base back-off seconds between sessions')
    a = p.parse_args()
    a.node_ips = {'A': a.node_a, 'B': a.node_b, 'C': a.node_c}
    a.node_ports = {'A': a.node_port_a, 'B': a.node_port_b, 'C': a.node_port_c}
    try:
        trusted = pins(a.trust)
        if a.operation == 'register' and not a.provision:
            raise Abort('register needs --provision <file made by make_provision.py>')
        op = {'register': run_register, 'register-resume': run_register_resume,
              'enroll': run_enroll, 'auth': run_auth, 'enroll-resume': run_enroll_resume}[a.operation]
        code = op(a, trusted)
    except KeyboardInterrupt:
        print('[ABORT] interrupted'); code = EXIT_ABORT
    except Exception as e:          # fail closed: never let an error look like DENY (1) or ACCEPT (0)
        print(f'[ABORT] {type(e).__name__}: {e}'); code = EXIT_ABORT
    raise SystemExit(code)


if __name__ == '__main__':
    main()
