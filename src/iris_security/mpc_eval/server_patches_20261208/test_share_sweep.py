"""Logic test for patch_share_sweep.py: python3 test_share_sweep.py <patched party_node.py> <new temp .db path>"""
import ast, contextlib, sqlite3, sys, time, types
src = open(sys.argv[1]).read()
tree = ast.parse(src)
want = {"dbconnect", "sweep_expired_shares"}
parts = {}
for n in tree.body:
    if isinstance(n, ast.FunctionDef) and n.name in want:
        parts[n.name] = ast.get_source_segment(src, n)
    elif isinstance(n, ast.Assign) and any(getattr(t, "id", "") in ("SWEEP_GRACE_S", "ENROLL_STAGE_WINDOW") for t in n.targets):
        parts.setdefault("consts", []).append(ast.get_source_segment(src, n))
code = "\n".join(parts["consts"]) + "\n@contextlib.contextmanager\n" + parts["dbconnect"] + "\n" + parts["sweep_expired_shares"]
dbpath = sys.argv[2]
g = {"contextlib": contextlib, "sqlite3": sqlite3, "time": time}
exec(code, g)
db = sqlite3.connect(dbpath)
db.executescript("""create table sessions(session text primary key, device text, version int, operation text, message_hash text,
  share_pair text, state text, status_token_hash text, receipt text, result text, completed_at int, decision text, staged_at int);
create table nonces(session text primary key, digest text, nonce text, used int, expires int);""")
now = int(time.time())
rows = [("auth_dead", "auth", "PREPARED", now - 200), ("auth_live", "auth", "PREPARED", now + 60),
        ("auth_grace", "auth", "PREPARED", now - 2), ("auth_done", "auth", "COMPLETE", now - 500),
        ("enr_window", "enroll", "PREPARED", now - 600), ("enr_dead", "enroll", "PREPARED", now - 3700),
        ("enr_staged", "enroll", "STAGED", now - 9000)]
rows += [("auth_nononce", "auth", "PREPARED", None), ("enr_nononce", "enroll", "PREPARED", None),
         ("staged_nononce", "enroll", "STAGED", None)]
for sid, op, st, exp in rows:
    db.execute("insert into sessions(session,operation,state,share_pair) values(?,?,?,?)", (sid, op, st, "" if st == "COMPLETE" else "PAIR"))
    if exp is not None: db.execute("insert into nonces values(?,?,?,?,?)", (sid, "d", "n", 1, exp))
db.commit()
s = types.SimpleNamespace(db_path=dbpath)
print("swept (auth, enroll):", g["sweep_expired_shares"](s), "second run:", g["sweep_expired_shares"](s))
for r in db.execute("select session,state,share_pair<>'' from sessions order by session"):
    print(r)
