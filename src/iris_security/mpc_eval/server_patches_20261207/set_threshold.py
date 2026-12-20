"""Set the iris_final.mpc decision threshold and keep the release self-consistent.

usage: python3 set_threshold.py <iris-secure dir> [<MP-SPDZ root>]
Edits (string replacement, nothing else touched):
  <pkg>/Programs/Source/iris_final.mpc, <root>/Programs/Source/iris_final.mpc   THRESHOLD line
  <pkg>/iris_common.py                     plaintext oracle threshold (audit aid)
  <pkg>/verify_release.py                  pinned MPC source hash
  <pkg>/MANIFEST_SHA256.json               hashes of the three changed package files (in place)
"""
import hashlib
import sys
from pathlib import Path

OLD, NEW = 838861, 719557
OLD_LINE = b"THRESHOLD = 838861                  # demo: cosine ~0.8 (set from FAR/FRR evaluation)"
NEW_LINE = b"THRESHOLD = 719557                  # B4 C2: FAR 0.1% on CASIA val (keyed rotation + Q10), 2026-12-07"

pkg = Path(sys.argv[1]).expanduser()
root = Path(sys.argv[2]).expanduser() if len(sys.argv) > 2 else None
sha = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()


def replace(path, old, new, count):
    b = path.read_bytes()
    if b.count(old) != count:
        raise SystemExit(f"{path}: expected {count} x {old!r}, found {b.count(old)}")
    path.write_bytes(b.replace(old, new))


mpc = pkg / "Programs/Source/iris_final.mpc"
tracked = {"Programs/Source/iris_final.mpc": mpc, "iris_common.py": pkg / "iris_common.py",
           "verify_release.py": pkg / "verify_release.py"}
before = {k: sha(p) for k, p in tracked.items()}
old_mpc_sha = before["Programs/Source/iris_final.mpc"]
replace(mpc, OLD_LINE, NEW_LINE, 1)
if root:
    rmpc = root / "Programs/Source/iris_final.mpc"
    if sha(rmpc) != old_mpc_sha:
        raise SystemExit("installed source differs from package source; stop")
    rmpc.write_bytes(mpc.read_bytes())
replace(pkg / "iris_common.py", b"%d" % OLD, b"%d" % NEW, 2)
new_mpc_sha = sha(mpc)
replace(pkg / "verify_release.py", old_mpc_sha.encode(), new_mpc_sha.encode(), 1)
man = pkg / "MANIFEST_SHA256.json"
for k, p in tracked.items():
    replace(man, before[k].encode(), sha(p).encode(), 1)
print("MPC_SOURCE_SHA256", new_mpc_sha)
