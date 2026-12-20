"""Small QR code encoder (ISO/IEC 18004), versions 1-9, byte or alphanumeric mode, levels L/M/Q/H.

Written for the payment demo so the bridge needs no extra package. The structure follows the
public-domain description in the standard (and the well-known layout of Project Nayuki's encoder).
Checked against the quirc decoder by test_qrgen.py.
"""

ALNUM = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ $%*+-./:"
# index 0 unused; versions 1..9
ECC_PER_BLOCK = {
    "L": [-1, 7, 10, 15, 20, 26, 18, 20, 24, 30],
    "M": [-1, 10, 16, 26, 18, 24, 16, 18, 22, 22],
    "Q": [-1, 13, 22, 18, 26, 18, 24, 18, 22, 20],
    "H": [-1, 17, 28, 22, 16, 22, 28, 26, 26, 24],
}
NUM_BLOCKS = {
    "L": [-1, 1, 1, 1, 1, 1, 2, 2, 2, 2],
    "M": [-1, 1, 1, 1, 2, 2, 4, 4, 4, 5],
    "Q": [-1, 1, 1, 2, 2, 4, 4, 6, 6, 8],
    "H": [-1, 1, 1, 2, 4, 4, 4, 5, 6, 8],
}
FORMAT_BITS = {"L": 1, "M": 0, "Q": 3, "H": 2}
MAX_VERSION = 9


def _raw_modules(ver):
    result = (16 * ver + 128) * ver + 64
    if ver >= 2:
        n = ver // 7 + 2
        result -= (25 * n - 10) * n - 55
        if ver >= 7:
            result -= 36
    return result


def _data_codewords(ver, ecl):
    return _raw_modules(ver) // 8 - ECC_PER_BLOCK[ecl][ver] * NUM_BLOCKS[ecl][ver]


def _gf_mul(x, y):
    z = 0
    for i in reversed(range(8)):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs_divisor(degree):
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _gf_mul(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _gf_mul(root, 0x02)
    return result


def _rs_remainder(data, divisor):
    result = [0] * len(divisor)
    for b in data:
        factor = b ^ result.pop(0)
        result.append(0)
        for i, coef in enumerate(divisor):
            result[i] ^= _gf_mul(coef, factor)
    return result


def _segment_bits(text):
    """(bits, mode name). Alphanumeric when every character allows it, otherwise UTF-8 bytes."""
    if text and all(c in ALNUM for c in text):
        bits = []
        for i in range(0, len(text) - 1, 2):
            v = ALNUM.index(text[i]) * 45 + ALNUM.index(text[i + 1])
            bits += [(v >> k) & 1 for k in reversed(range(11))]
        if len(text) % 2:
            v = ALNUM.index(text[-1])
            bits += [(v >> k) & 1 for k in reversed(range(6))]
        return bits, "alnum", len(text)
    data = text.encode("utf-8")
    bits = []
    for b in data:
        bits += [(b >> k) & 1 for k in reversed(range(8))]
    return bits, "byte", len(data)


def _bits_needed(mode, count, nbits, ver):
    cc = 9 if mode == "alnum" else 8   # character count bits for versions 1-9
    return 4 + cc + nbits


def encode(text, ecl="M", min_version=1):
    """Return a square list of lists of bools (True = dark), without the quiet zone."""
    ecl = ecl.upper()
    payload, mode, count = _segment_bits(text)
    for ver in range(min_version, MAX_VERSION + 1):
        cap = _data_codewords(ver, ecl) * 8
        if _bits_needed(mode, count, len(payload), ver) <= cap:
            break
    else:
        raise ValueError("text too long for versions 1-9")
    bits = [0, 0, 1, 0] if mode == "alnum" else [0, 1, 0, 0]
    cc = 9 if mode == "alnum" else 8
    bits += [(count >> k) & 1 for k in reversed(range(cc))]
    bits += payload
    bits += [0] * min(4, cap - len(bits))
    bits += [0] * (-len(bits) % 8)
    pad = 0xEC
    while len(bits) < cap:
        bits += [(pad >> k) & 1 for k in reversed(range(8))]
        pad ^= 0xEC ^ 0x11
    data = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    return _Builder(ver, ecl).build(data)


class _Builder:
    def __init__(self, ver, ecl):
        self.ver, self.ecl = ver, ecl
        self.size = ver * 4 + 17
        self.mod = [[False] * self.size for _ in range(self.size)]
        self.fn = [[False] * self.size for _ in range(self.size)]

    def _set(self, x, y, dark):
        self.mod[y][x] = dark
        self.fn[y][x] = True

    def _align_positions(self):
        if self.ver == 1:
            return []
        n = self.ver // 7 + 2
        step = (self.ver * 8 + n * 3 + 5) // (n * 4 - 4) * 2
        result = [self.size - 7 - i * step for i in range(n - 1)] + [6]
        return list(reversed(result))

    def _function_patterns(self):
        s = self.size
        for i in range(s):
            self._set(6, i, i % 2 == 0)
            self._set(i, 6, i % 2 == 0)
        for cx, cy in ((3, 3), (s - 4, 3), (3, s - 4)):
            for dy in range(-4, 5):
                for dx in range(-4, 5):
                    x, y = cx + dx, cy + dy
                    if 0 <= x < s and 0 <= y < s:
                        self._set(x, y, max(abs(dx), abs(dy)) not in (2, 4))
        pos = self._align_positions()
        last = len(pos) - 1
        for i, ax in enumerate(pos):
            for j, ay in enumerate(pos):
                if (i, j) in ((0, 0), (0, last), (last, 0)):
                    continue
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        self._set(ax + dx, ay + dy, max(abs(dx), abs(dy)) != 1)
        if self.ver >= 7:                   # version information, two 6x3 blocks
            rem = self.ver
            for _ in range(12):
                rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
            vbits = self.ver << 12 | rem
            for i in range(18):
                b = (vbits >> i) & 1 == 1
                a, c = self.size - 11 + i % 3, i // 3
                self._set(a, c, b)
                self._set(c, a, b)
        self._format_bits(0)   # reserve; real bits drawn after masking

    def _format_bits(self, mask):
        data = FORMAT_BITS[self.ecl] << 3 | mask
        rem = data
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits = (data << 10 | rem) ^ 0x5412
        bit = lambda i: (bits >> i) & 1 == 1
        s = self.size
        for i in range(6):
            self._set(8, i, bit(i))
        self._set(8, 7, bit(6))
        self._set(8, 8, bit(7))
        self._set(7, 8, bit(8))
        for i in range(9, 15):
            self._set(14 - i, 8, bit(i))
        for i in range(8):
            self._set(s - 1 - i, 8, bit(i))
        for i in range(8, 15):
            self._set(8, s - 15 + i, bit(i))
        self._set(8, s - 8, True)

    def _interleave(self, data):
        ver, ecl = self.ver, self.ecl
        nblocks, ecclen = NUM_BLOCKS[ecl][ver], ECC_PER_BLOCK[ecl][ver]
        raw = _raw_modules(ver) // 8
        nshort = nblocks - raw % nblocks
        shortlen = raw // nblocks
        div = _rs_divisor(ecclen)
        blocks, k = [], 0
        for i in range(nblocks):
            n = shortlen - ecclen + (0 if i < nshort else 1)
            dat = data[k:k + n]
            k += n
            ecc = _rs_remainder(dat, div)
            if i < nshort:
                dat = dat + [0]
            blocks.append(dat + ecc)
        out = []
        for i in range(len(blocks[0])):
            for j, blk in enumerate(blocks):
                if i != shortlen - ecclen or j >= nshort:
                    out.append(blk[i])
        return out

    def _draw_codewords(self, cw):
        s, i = self.size, 0
        total = len(cw) * 8
        for right in range(s - 1, 0, -2):
            if right <= 6:
                right -= 1
            for vert in range(s):
                for j in range(2):
                    x = right - j
                    upward = ((right + 1) & 2) == 0
                    y = s - 1 - vert if upward else vert
                    if not self.fn[y][x] and i < total:
                        self.mod[y][x] = (cw[i >> 3] >> (7 - (i & 7))) & 1 == 1
                        i += 1

    @staticmethod
    def _mask_bit(mask, x, y):
        return [
            (x + y) % 2 == 0, y % 2 == 0, x % 3 == 0, (x + y) % 3 == 0,
            (x // 3 + y // 2) % 2 == 0, x * y % 2 + x * y % 3 == 0,
            (x * y % 2 + x * y % 3) % 2 == 0, ((x + y) % 2 + x * y % 3) % 2 == 0,
        ][mask]

    def _apply_mask(self, mask):
        for y in range(self.size):
            for x in range(self.size):
                if not self.fn[y][x] and self._mask_bit(mask, x, y):
                    self.mod[y][x] = not self.mod[y][x]

    def _penalty(self):
        m, s, score = self.mod, self.size, 0
        lines = [m[y] for y in range(s)] + [[m[y][x] for y in range(s)] for x in range(s)]
        finder = [True, False, True, True, True, False, True]
        for line in lines:
            run, prev = 0, None
            for v in line:
                if v == prev:
                    run += 1
                else:
                    if run >= 5:
                        score += run - 2
                    run, prev = 1, v
            if run >= 5:
                score += run - 2
            for i in range(s - 6):
                if line[i:i + 7] == finder:
                    before = line[max(0, i - 4):i]
                    after = line[i + 7:i + 11]
                    if (len(before) == 4 and not any(before)) or (len(after) == 4 and not any(after)):
                        score += 40
        for y in range(s - 1):
            for x in range(s - 1):
                if m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                    score += 3
        dark = sum(sum(r) for r in m)
        total = s * s
        score += 10 * (abs(dark * 20 - total * 10) // total)
        return score

    def build(self, data):
        self._function_patterns()
        self._draw_codewords(self._interleave(data))
        best, best_score = 0, None
        for mask in range(8):
            self._apply_mask(mask)
            self._format_bits(mask)
            sc = self._penalty()
            if best_score is None or sc < best_score:
                best, best_score = mask, sc
            self._apply_mask(mask)          # XOR again = undo
        self._apply_mask(best)
        self._format_bits(best)
        self.mask = best
        return self.mod


def to_svg(modules, quiet=4):
    n = len(modules) + 2 * quiet
    parts = []
    for y, row in enumerate(modules):
        x = 0
        while x < len(row):
            if row[x]:
                start = x
                while x < len(row) and row[x]:
                    x += 1
                parts.append(f"M{start + quiet} {y + quiet}h{x - start}v1h-{x - start}z")
            else:
                x += 1
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} {n}" shape-rendering="crispEdges">'
            f'<rect width="{n}" height="{n}" fill="#fff"/><path d="{"".join(parts)}" fill="#000"/></svg>')
