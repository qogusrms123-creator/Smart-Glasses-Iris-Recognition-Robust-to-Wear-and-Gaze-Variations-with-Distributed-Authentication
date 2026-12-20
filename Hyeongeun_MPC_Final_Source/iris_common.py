"""Canonical serialization, Ed25519 signatures, input format. Python >= 3.10."""
import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import struct
import time
from urllib.request import Request, urlopen

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

DIM=128
SCALE=1024
RING=1<<64
SESSION_RE=re.compile(r'^[0-9a-f]{32}$')
DEVICE_RE=re.compile(r'^[A-Za-z0-9_-]{1,48}$')
HEX64=re.compile(r'^[0-9a-f]{64}$')
NODES={"A":("192.0.2.1",18811),"B":("192.0.2.2",18811),"C":("192.0.2.3",18811)}
ROLE_PARTY={"A":0,"B":1,"C":2}
TICKET_TTL=120

def canonical(obj):
    return json.dumps(obj,sort_keys=True,separators=(',',':'),ensure_ascii=True,allow_nan=False).encode('ascii')

def sha(obj):
    return hashlib.sha256(canonical(obj)).hexdigest()

def b64(raw):
    return base64.b64encode(raw).decode('ascii')

def unb64(s,max_len=1<<20):
    if not isinstance(s,str) or len(s)>max_len*2:
        raise ValueError('invalid_base64')
    try:
        raw=base64.b64decode(s,validate=True)
    except Exception as e:
        raise ValueError('invalid_base64') from e
    if len(raw)>max_len:
        raise ValueError('oversized_blob')
    return raw

def generate_key(path):
    path=Path(path)
    if path.exists():
        raise FileExistsError(f'refusing to overwrite key {path}')
    path.parent.mkdir(parents=True,exist_ok=True)
    priv=Ed25519PrivateKey.generate()
    raw=priv.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption())
    fd=os.open(str(path),os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    with os.fdopen(fd,'wb') as f:
        f.write(raw)
    pub=path.with_suffix('.pub.pem')
    pub.write_bytes(priv.public_key().public_bytes(serialization.Encoding.PEM,serialization.PublicFormat.SubjectPublicKeyInfo))
    os.chmod(pub,0o644)
    return pub

def private_key(path):
    key=serialization.load_pem_private_key(Path(path).read_bytes(),password=None)
    if not isinstance(key,Ed25519PrivateKey):
        raise ValueError('expected_ed25519_private_key')
    return key

def public_key(path):
    key=serialization.load_pem_public_key(Path(path).read_bytes())
    if not isinstance(key,Ed25519PublicKey):
        raise ValueError('expected_ed25519_public_key')
    return key

def signed(key,body):
    return {'body':body,'sig':b64(key.sign(canonical(body)))}

def verified(envelope,pub):
    if not isinstance(envelope,dict) or set(envelope)!={'body','sig'} or not isinstance(envelope['body'],dict):
        raise ValueError('bad_envelope')
    try:
        signature=unb64(envelope['sig'],128)
        if len(signature)!=64: raise ValueError('bad_sig_length')
        pub.verify(signature,canonical(envelope['body']))
    except (InvalidSignature,ValueError,TypeError) as e:
        raise ValueError('bad_signature') from e
    return envelope['body']

def parse_ticket(ticket,pub,dev=None,operation=None):
    b=verified(ticket,pub)
    required={'v','purpose','session','device','version','operation','gcp_nonce','issued','expires'}
    if set(b)!=required or b['v']!=4 or b['purpose']!='iris-session-v4':
        raise ValueError('bad_ticket')
    if (not isinstance(b['device'],str) or not DEVICE_RE.fullmatch(b['device']) or
        not isinstance(b['session'],str) or not SESSION_RE.fullmatch(b['session']) or
        not isinstance(b['gcp_nonce'],str) or not HEX64.fullmatch(b['gcp_nonce'])):
        raise ValueError('bad_ticket_fields')
    if type(b['version']) is not int or b['version']<=0 or b['operation'] not in ('enroll','auth'):
        raise ValueError('bad_ticket_operation')
    if type(b['issued']) is not int or type(b['expires']) is not int or not 0<b['expires']-b['issued']<=TICKET_TTL:
        raise ValueError('bad_ticket_time')
    if b['issued']>time.time()+5 or b['expires']<=time.time():
        raise ValueError('expired_ticket')
    if dev is not None and b['device']!=dev: raise ValueError('wrong_device')
    if operation is not None and b['operation']!=operation: raise ValueError('wrong_operation')
    return b

def post(base,path,obj,timeout=12):
    req=Request(base+path,canonical(obj),{'Content-Type':'application/json'},method='POST')
    with urlopen(req,timeout=timeout) as res:
        data=res.read(128*1024)
        return json.loads(data)

def get(base,path,timeout=12,headers=None):
    req=Request(base+path,headers=headers or {},method='GET')
    with urlopen(req,timeout=timeout) as res:
        return json.loads(res.read(128*1024))

def share_vector(values):
    if len(values)!=DIM or any(type(x) is not int or not -SCALE<=x<=SCALE for x in values):
        raise ValueError('expected_128_Q10_ints_in_range')
    a=[secrets.randbits(64) for _ in range(DIM)]
    b=[secrets.randbits(64) for _ in range(DIM)]
    c=[(x-a[i]-b[i])%RING for i,x in enumerate(values)]
    # Client-side replicated additive shares. Two parties can reconstruct; one cannot.
    return {'A':[a,b],'B':[b,c],'C':[c,a]}

def encode_pair(pair):
    if not isinstance(pair,list) or len(pair)!=2 or any(len(v)!=DIM for v in pair):
        raise ValueError('invalid_share_pair')
    if any(type(x) is not int or x<0 or x>=RING for v in pair for x in v):
        raise ValueError('invalid_share_value')
    return b64(struct.pack('<%dQ'%(2*DIM),*(pair[0]+pair[1])))

def decode_pair(encoded):
    raw=unb64(encoded,3*DIM*8)
    if len(raw)!=2*DIM*8: raise ValueError('wrong_share_length')
    nums=list(struct.unpack('<%dQ'%(2*DIM),raw))
    return [nums[:DIM],nums[DIM:]]

def digest_pair(encoded):
    return hashlib.sha256(unb64(encoded,3*DIM*8)).hexdigest()

def ring_signed(x):
    return x if x<1<<63 else x-RING

def expected_demo(kind):
    if kind=='accept': return [128]*64+[0]*64
    if kind=='deny': return [0]*64+[128]*64
    raise ValueError('bad_demo_kind')


# Protocol v4: every 64-bit client share is split into two 32-bit limbs
# before MPC input, making exact replicated-overlap checks feasible in ring64.
def mpc_input_words(enrolled_pair, probe_pair, session_id):
    if not isinstance(session_id,str) or not SESSION_RE.fullmatch(session_id):
        raise ValueError('invalid_session_id')
    result=[]
    for pair in (enrolled_pair,probe_pair):
        if (not isinstance(pair,list) or len(pair)!=2 or
                any(len(x)!=DIM for x in pair)):
            raise ValueError('invalid_pair')
        for component in pair:
            if any(type(x) is not int or x<0 or x>=RING for x in component):
                raise ValueError('invalid_u64')
            result.extend(x & 0xffffffff for x in component)
            result.extend(x >> 32 for x in component)
    # 128-bit collision-resistant session binding (first 16 bytes of SHA-256).
    tag=hashlib.sha256(session_id.encode('ascii')).digest()[:16]
    result.extend(struct.unpack('<4I',tag))
    assert len(result)==8*DIM+4
    return result


def mpc_input_oracle(all_parties, session_ids):
    """Pure-Python audit oracle, NOT a substitute for MP-SPDZ circuit."""
    if set(all_parties)!=set('ABC') or set(session_ids)!=set('ABC'):
        raise ValueError('need_3_parties')
    vals={r:mpc_input_words(*all_parties[r],session_ids[r]) for r in 'ABC'}
    if len({tuple(v[-4:]) for v in vals.values()})!=1:
        return -1
    for typ in range(2):
        off=typ*4*DIM
        # component 0 and 1, each as a low half followed by a high half
        comp=lambda r,j: vals[r][off+j*2*DIM:off+(j+1)*2*DIM]
        for x,y in (('A','B'),('B','C'),('C','A')):
            if comp(x,1)!=comp(y,0):
                return -1
    ref=[(all_parties['A'][0][0][i]+all_parties['B'][0][0][i]+all_parties['C'][0][0][i])%RING for i in range(DIM)]
    probe=[(all_parties['A'][1][0][i]+all_parties['B'][1][0][i]+all_parties['C'][1][0][i])%RING for i in range(DIM)]
    signed_ref=[ring_signed(x) for x in ref]
    signed_probe=[ring_signed(x) for x in probe]
    # With well-formed 128-D Q10 client values there is no dot overflow.
    return int(sum(a*b for a,b in zip(signed_ref,signed_probe))>=719557)


# Protocol v5: each node inputs its two replicated components of E and P as full
# 64-bit values (MP-SPDZ -R 64 input files accept them directly; no 32-bit limbs),
# then a 128-bit session tag as two signed 64-bit words. Layout per node:
#   E.c0[128], E.c1[128], P.c0[128], P.c1[128], tag[2]  -> 4*DIM+2 integers
def _s64(x):
    x %= RING
    return x - RING if x >= (1 << 63) else x

def mpc_input_words_v5(enrolled_pair, probe_pair, session_id):
    if not isinstance(session_id, str) or not SESSION_RE.fullmatch(session_id):
        raise ValueError('invalid_session_id')
    out = []
    for pair in (enrolled_pair, probe_pair):
        if not isinstance(pair, list) or len(pair) != 2 or any(len(x) != DIM for x in pair):
            raise ValueError('invalid_pair')
        for component in pair:
            if any(type(x) is not int or x < 0 or x >= RING for x in component):
                raise ValueError('invalid_u64')
            out.extend(_s64(x) for x in component)
    out.extend(struct.unpack('<2q', hashlib.sha256(session_id.encode('ascii')).digest()[:16]))
    assert len(out) == 4 * DIM + 2
    return out

V5_NORM = 1 << 20
V5_NORM_LO, V5_NORM_HI = 1038090, 1059062      # 2^20 -1% / +1%  (same as iris_final.mpc v5)
V5_THRESHOLD = 719557

def mpc_input_oracle_v5(words_by_role, check_enrolled=True):
    """Pure-Python model of iris_final.mpc v5 (audit aid, NOT the MPC). Returns -1/0/1."""
    w = {r: [x % RING for x in words_by_role[r]] for r in 'ABC'}
    seg = lambda r, k: w[r][k * DIM:(k + 1) * DIM]          # k: 0 E.c0, 1 E.c1, 2 P.c0, 3 P.c1
    for base in (0, 2):
        for left, right in (('A', 'B'), ('B', 'C'), ('C', 'A')):
            if seg(left, base + 1) != seg(right, base):
                return -1
    if not (w['A'][-2:] == w['B'][-2:] == w['C'][-2:]):
        return -1
    vec = lambda base: [ring_signed((seg('A', base)[i] + seg('B', base)[i] + seg('C', base)[i]) % RING) for i in range(DIM)]
    E, P = vec(0), vec(2)
    def valid(v):
        return all(-SCALE <= x <= SCALE for x in v) and V5_NORM_LO <= sum(x * x for x in v) <= V5_NORM_HI
    if not valid(P) or (check_enrolled and not valid(E)):
        return -1
    return int(sum(a * b for a, b in zip(E, P)) >= V5_THRESHOLD)


# V6: possession-of-device-signature status token; binds role + session.
def status_token(device_signature, role, session):
    if role not in ROLE_PARTY or not isinstance(session,str) or not SESSION_RE.fullmatch(session):
        raise ValueError('invalid_status_context')
    raw=unb64(device_signature,128)
    if len(raw)!=64: raise ValueError('invalid_device_signature')
    return hashlib.sha256(b'iris-status-v6\0'+role.encode('ascii')+session.encode('ascii')+raw).hexdigest()


# V8: automatic first registration of a glass with per-server one-time enrollment secrets.
# The glass holds three independent secrets (one per server). It never sends them: it sends
# HMAC tags that bind the secret to the exact request (device id + public key + enrollment id).
# A relay (or a malicious server) that sees the tags cannot swap the public key or reuse them
# at another server.
REGISTER_PURPOSE='iris-device-register-v8'
REGISTER_TTL=600

def register_request(device,public_pem,enrollment_id,token_ids,version=1,issued=None):
    if not isinstance(device,str) or not DEVICE_RE.fullmatch(device):raise ValueError('bad_device')
    if not isinstance(enrollment_id,str) or not SESSION_RE.fullmatch(enrollment_id):raise ValueError('bad_enrollment_id')
    if set(token_ids)!=set('ABC') or not all(isinstance(t,str) and re.fullmatch(r'[0-9a-f]{16}',t) for t in token_ids.values()):
        raise ValueError('bad_token_ids')
    return {'v':8,'purpose':REGISTER_PURPOSE,'device':device,'public_key':public_pem,'enrollment_id':enrollment_id,
            'token_ids':dict(token_ids),'version':version,'issued':int(time.time()) if issued is None else issued}

def register_tag(secret_hex,role,request):
    if role not in ROLE_PARTY or not isinstance(secret_hex,str) or not HEX64.fullmatch(secret_hex):
        raise ValueError('bad_register_secret')
    return hmac.new(bytes.fromhex(secret_hex),b'iris-register-v8\0'+role.encode('ascii')+canonical(request),
                    hashlib.sha256).hexdigest()

def pub_fingerprint_pem(public_pem):
    raw=serialization.load_pem_public_key(public_pem.encode()).public_bytes(serialization.Encoding.Raw,serialization.PublicFormat.Raw)
    return hashlib.sha256(raw).hexdigest()


def safe_console():
    """Windows consoles/pipes often use cp949/cp1252: print what they can, never crash on a character."""
    import sys
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(errors='replace')
        except (AttributeError, ValueError):
            pass
