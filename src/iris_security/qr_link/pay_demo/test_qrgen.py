"""Check qrgen.py against a quirc decoder built on this computer.

  cc -O2 -w -I../cam_scanner/components/quirc -o /tmp/qdec dec.c ../cam_scanner/components/quirc/*.c -lm
  python3 test_qrgen.py /tmp/qdec

dec.c reads a PGM file and prints "OK v<version> ecc<level> mask<mask> <text>" per decoded code.
Every text below is encoded at every level L/M/Q/H, rendered at 6 px per module with a 4-module
quiet zone, decoded, and compared.
"""
import os
import random
import string
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qrgen  # noqa: E402

QUIRC_ECC = {"M": 0, "L": 1, "H": 2, "Q": 3}


def render_pgm(mod, path, scale=6, quiet=4):
    n = len(mod) + 2 * quiet
    px = bytearray()
    for y in range(n * scale):
        my = y // scale - quiet
        for x in range(n * scale):
            mx = x // scale - quiet
            dark = 0 <= my < len(mod) and 0 <= mx < len(mod) and mod[my][mx]
            px.append(0 if dark else 255)
    with open(path, "wb") as f:
        f.write(b"P5 %d %d 255\n" % (n * scale, n * scale) + bytes(px))


def main(decoder):
    rnd = random.Random(7)
    texts = ["IRISPAY-AB12CD34", "HELLO WORLD", "enroll", "A", "https://example.com/pay?o=123",
             "결제 테스트", "".join(rnd.choice(string.ascii_uppercase + string.digits) for _ in range(60))]
    texts += ["".join(rnd.choice(string.printable[:94]) for _ in range(rnd.randint(1, 90))) for _ in range(40)]
    fails = total = 0
    versions = set()
    with tempfile.TemporaryDirectory() as d:
        for t in texts:
            for ecl in "LMQH":
                try:
                    mod = qrgen.encode(t, ecl)
                except ValueError:
                    continue
                total += 1
                ver = (len(mod) - 17) // 4
                versions.add(ver)
                p = os.path.join(d, "q.pgm")
                render_pgm(mod, p)
                out = subprocess.run([decoder, p], capture_output=True).stdout.decode("utf-8", "replace").strip()
                want = f"OK v{ver} ecc{QUIRC_ECC[ecl]} "
                if not (out.startswith(want) and out.split(" ", 4)[4] == t):
                    fails += 1
                    print("FAIL", ecl, ver, repr(t), "->", out)
    print(f"decoded {total - fails}/{total} codes, versions {sorted(versions)}")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
