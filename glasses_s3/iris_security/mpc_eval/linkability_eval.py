"""Linkability of keyed rotation templates (C2, CASIA test), 2026-12-07. Uses the embedding cache
of cancelable_eval.py. Statistics only.

1. Cross-key score attack: same eye in service A (key a) vs service B (key b); AUC over 30 key pairs.
2. Similarity-profile attack: an attacker holding two whole template databases tries to match each
   eye in A to its eye in B by comparing each template's similarities to the other templates of the
   same database (inner products are preserved inside a database when ONE key serves everyone).
   Compared: one shared key per service vs one key per user (per device), the proposed setting.
"""
import csv, hashlib, json, sys
from pathlib import Path
import numpy as np
sys.path.insert(0, str(Path(__file__).resolve().parent))
from cancelable_eval import rotation, auc  # noqa: E402

cache, manifest, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
rows = list(csv.DictReader(open(manifest)))
split = [r for r in rows if r["split"] == "val"] + [r for r in rows if r["split"] == "test"]
emb = np.load(cache)["emb"]
test = [i for i, r in enumerate(split) if r["split"] == "test"]
enr = [i for i in test if split[i]["role"] == "enroll"]
qry = [i for i in test if split[i]["role"] == "query"]
eye_e = np.array([split[i]["eye_id"] for i in enr]); eye_q = np.array([split[i]["eye_id"] for i in qry])
same = eye_q[:, None] == eye_e[None, :]
key = lambda s: hashlib.sha256(s.encode()).digest()

aucs = []
for k in range(30):
    a = emb[enr] @ rotation(key(f"A{k}")).T
    b = emb[qry] @ rotation(key(f"B{k}")).T
    s = b @ a.T
    aucs.append(auc(s[same], s[~same]))
aucs = np.array(aucs)

# Similarity-profile attack. Service A holds one enrollment per eye, service B one query per eye.
first_q = {}
for j, i in enumerate(qry):
    first_q.setdefault(split[i]["eye_id"], j)
eyes = [e for e in eye_e if e in first_q]
ea = emb[[enr[list(eye_e).index(e)] for e in eyes]]
eb = emb[[qry[first_q[e]] for e in eyes]]
n = len(eyes)
anchor = np.arange(n)          # attacker matches by sorted similarity profile (no anchors needed)

def profile_attack(pa, pb):
    ga, gb = pa @ pa.T, pb @ pb.T
    np.fill_diagonal(ga, np.nan); np.fill_diagonal(gb, np.nan)
    fa = np.sort(np.nan_to_num(ga, nan=-9), axis=1)[:, ::-1][:, :50]
    fb = np.sort(np.nan_to_num(gb, nan=-9), axis=1)[:, ::-1][:, :50]
    d = ((fa[:, None, :] - fb[None, :, :]) ** 2).sum(-1)
    return float(np.mean(d.argmin(1) == anchor))

shared = profile_attack(ea @ rotation(key("svcA")).T, eb @ rotation(key("svcB")).T)
per_user_a = np.stack([rotation(key(f"userA{i}")) @ ea[i] for i in range(n)])
per_user_b = np.stack([rotation(key(f"userB{i}")) @ eb[i] for i in range(n)])
per_user = profile_attack(per_user_a, per_user_b)
res = {"cross_key_auc": {"mean": float(aucs.mean()), "min": float(aucs.min()), "max": float(aucs.max()),
                         "max_abs_dev_from_0.5": float(np.abs(aucs - .5).max()), "key_pairs": len(aucs)},
       "profile_attack_top1": {"eyes": n, "chance": 1 / n, "one_key_per_service": shared,
                               "one_key_per_user": per_user}}
out.write_text(json.dumps(res, indent=1)); print(json.dumps(res, indent=1))

# Repeats (added): per-user keys for the cross-key score attack, and 5 key sets for the profile attack.
pu = []
for k in range(10):
    a = np.stack([rotation(key(f"pA{k}-{i}")) @ ea[i] for i in range(n)])
    b = np.stack([rotation(key(f"pB{k}-{i}")) @ eb[i] for i in range(n)])
    s = b @ a.T
    m = np.eye(n, dtype=bool)
    pu.append(auc(s[m], s[~m]))
rep_shared = [profile_attack(ea @ rotation(key(f"sA{k}")).T, eb @ rotation(key(f"sB{k}")).T) for k in range(5)]
rep_user = [profile_attack(np.stack([rotation(key(f"uA{k}-{i}")) @ ea[i] for i in range(n)]),
                           np.stack([rotation(key(f"uB{k}-{i}")) @ eb[i] for i in range(n)])) for k in range(5)]
res["per_user_cross_key_auc"] = {"mean": float(np.mean(pu)), "min": float(np.min(pu)), "max": float(np.max(pu)), "runs": len(pu)}
res["profile_attack_top1"]["repeats"] = {"one_key_per_service": rep_shared, "one_key_per_user": rep_user}
out.write_text(json.dumps(res, indent=1)); print(json.dumps({k: res[k] for k in ("per_user_cross_key_auc",)}, indent=1), res["profile_attack_top1"]["repeats"])
