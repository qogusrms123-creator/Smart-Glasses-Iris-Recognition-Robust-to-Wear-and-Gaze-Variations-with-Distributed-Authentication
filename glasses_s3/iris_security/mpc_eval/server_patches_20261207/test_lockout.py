"""2026-12-07 per-device attempt limits (FAKE MPC for the integration part)."""
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(Path(__file__).resolve().parent))
import party_node as pn
import test_integration as ti


class LockRule(unittest.TestCase):
    def setUp(self):
        self.dir=tempfile.TemporaryDirectory();self.db_path=Path(self.dir.name)/'s.sqlite3'
        pn.setup_db(self.db_path)
        self.db=sqlite3.connect(self.db_path);self.n=0;self.now=1_000_000
    def tearDown(self):
        self.db.close();self.dir.cleanup()
    def add(self,decision,t,version=1,device='d1'):
        self.n+=1
        self.db.execute("insert into sessions(session,device,version,operation,message_hash,share_pair,state,completed_at,decision) "
                        "values(?,?,?,'auth','h','',?,?,?)",('%032x'%self.n,device,version,'COMPLETE',t,decision))
    def lock(self,now=None,version=1):
        return pn.auth_lock_reason(self.db,'d1',version,self.now if now is None else now)

    def test_four_denies_not_locked_five_locked_then_expires(self):
        for i in range(4):self.add('DENY',self.now-50+i)
        self.assertIsNone(self.lock())
        self.add('DENY',self.now-10)
        self.assertTrue(self.lock().startswith('device_locked_retry_after_'))
        self.assertIsNone(self.lock(now=self.now-10+pn.AUTH_FAIL_LOCK_S))
    def test_accept_ends_streak_abort_neither_counts_nor_ends(self):
        for i in range(4):self.add('DENY',self.now-100+i)
        self.add('ACCEPT',self.now-90)
        for i in range(4):self.add('DENY',self.now-80+i)
        self.add('ABORT',self.now-70);self.add('ERROR',self.now-69)
        self.assertIsNone(self.lock())
        self.add('DENY',self.now-60)
        self.assertIsNotNone(self.lock())
    def test_ten_denies_need_admin_unlock(self):
        for i in range(10):self.add('DENY',self.now-10*pn.AUTH_FAIL_LOCK_S+i*pn.AUTH_FAIL_LOCK_S)
        self.assertEqual(self.lock(now=self.now+10**6),'device_locked_admin_unlock_required')
        self.db.execute("insert into device_audit(ts,device,action,detail) values(?,?,?,?)",(self.now+1,'d1','auth_unlocked','{}'))
        self.assertIsNone(self.lock(now=self.now+2))
    def test_new_version_and_other_device_start_fresh(self):
        for i in range(10):self.add('DENY',self.now-100+i)
        self.add('DENY',self.now-5,device='d2')
        self.assertIsNone(self.lock(version=2))


class LockLive(ti.Integrated):
    def auth(self,status_code):
        fake=self.root/'sy-rep-ring-party.x'
        text=fake.read_text()
        for c in ('MPC_STATUS_CODE=1','MPC_STATUS_CODE=0'):
            text=text.replace(c,'MPC_STATUS_CODE=%d'%status_code)
        fake.write_text(text);fake.chmod(0o755)
        return subprocess.run([sys.executable,str(ROOT/'glass_client.py'),'auth','--retries','1',
            '--private',str(self.base/'device.key.pem'),'--trust',str(self.trust),
            '--gcp','127.0.0.1','--coordinator-port',str(self.gcport),
            '--node-a','127.0.0.1','--node-b','127.0.0.1','--node-c','127.0.0.1',
            '--node-port-a',str(self.ports['A']),'--node-port-b',str(self.ports['B']),
            '--node-port-c',str(self.ports['C']),'--timeout','8'],capture_output=True,text=True,timeout=40)

    def test_five_denies_lock_then_unlock_on_all_three(self):
        self.glass('enroll')
        for _ in range(pn.AUTH_FAIL_LOCK):
            r=self.auth(0);self.assertEqual(r.returncode,1,r.stdout+r.stderr)
        r=self.auth(1)                                   # even a matching iris is refused while locked
        self.assertEqual(r.returncode,2,r.stdout);self.assertIn('device_locked_retry_after_',r.stdout)
        st=json.loads(self.cli('party_node.py','status','--role','A','--state',str(self.state)).stdout)
        self.assertTrue(st['auth_locks']['glass-test-01'].startswith('device_locked_retry_after_'))
        self.cli('party_node.py','unlock-device','--role','A','--state',str(self.state),'--device','glass-test-01','--reason','test')
        r=self.auth(1)                                   # B and C still refuse: one server is enough
        self.assertEqual(r.returncode,2,r.stdout)
        for role in 'BC':
            self.cli('party_node.py','unlock-device','--role',role,'--state',str(self.state),'--device','glass-test-01','--reason','test')
        r=self.auth(1)
        self.assertEqual(r.returncode,0,r.stdout+r.stderr);self.assertIn('FINAL ACCEPT',r.stdout)

    def test_device_rate_limit(self):
        self.glass('enroll')
        codes=[self.auth(1).returncode for _ in range(pn.AUTH_DEVICE_RATE)]
        self.assertEqual(codes,[0]*pn.AUTH_DEVICE_RATE)
        r=self.auth(1)
        self.assertEqual(r.returncode,2,r.stdout);self.assertIn('device_rate_limited',r.stdout)

if __name__=='__main__':unittest.main()
