"""Minimal QR Code encoder: byte mode, error correction L/M, versions 1-10 (up to ~270 bytes), output as inline SVG.
Layout and tables follow ISO/IEC 18004; written here to avoid a dependency for one link."""
from __future__ import annotations

# version -> (total codewords, [ec codewords per block, blocks] for L, same for M)
_SPEC = {1: (26, (7, 1), (10, 1)), 2: (44, (10, 1), (16, 1)), 3: (70, (15, 1), (26, 1)), 4: (100, (20, 1), (18, 2)),
         5: (134, (26, 1), (24, 2)), 6: (172, (18, 2), (16, 4)), 7: (196, (20, 2), (18, 4)), 8: (242, (24, 2), (22, 4)),
         9: (292, (30, 2), (22, 5)), 10: (346, (18, 4), (26, 5))}
_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50]}
_ECC_BITS = {"L": 1, "M": 0}

_EXP, _LOG = [0] * 512, [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i], _LOG[_x] = _x, _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _mul(a: int, b: int) -> int:
    return _EXP[_LOG[a] + _LOG[b]] if a and b else 0


def rs_remainder(data: list[int], n: int) -> list[int]:
    gen = [1]
    for i in range(n):  # multiply by (x + a^i)
        nxt = [0] * (len(gen) + 1)
        for j, c in enumerate(gen):
            nxt[j] ^= c
            nxt[j + 1] ^= _mul(c, _EXP[i])
        gen = nxt
    rem = [0] * n
    for b in data:
        f = b ^ rem[0]
        rem = rem[1:] + [0]
        for i in range(n):
            rem[i] ^= _mul(gen[i + 1], f)
    return rem


def _fit(n: int, ecc: str) -> tuple[int, int, int, int]:
    """Smallest version holding n bytes -> (version, data codewords, ec per block, blocks)."""
    for ver, (total, *lv) in _SPEC.items():
        ec, nb = lv[0] if ecc == "L" else lv[1]
        ndata = total - ec * nb
        if 4 + (8 if ver < 10 else 16) + 8 * n <= ndata * 8:
            return ver, ndata, ec, nb
    raise ValueError("too long for a QR code")


def codewords(data: bytes, ver: int, ndata: int, ec: int, nb: int) -> list[int]:
    bits = "0100" + format(len(data), "08b" if ver < 10 else "016b") + "".join(f"{b:08b}" for b in data)
    bits += "0" * min(4, ndata * 8 - len(bits))
    bits += "0" * (-len(bits) % 8)
    cw = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    cw += [0xEC if i % 2 == 0 else 0x11 for i in range(ndata - len(cw))]
    short = nb - ndata % nb
    size, blocks, pos = ndata // nb, [], 0
    for i in range(nb):
        n = size + (i >= short)
        blocks.append(cw[pos:pos + n])
        pos += n
    ecs = [rs_remainder(b, ec) for b in blocks]
    out = [b[i] for i in range(size + 1) for b in blocks if i < len(b)]
    return out + [e[i] for i in range(ec) for e in ecs]


def format_bits(ecc: str, mask: int) -> int:
    d = (_ECC_BITS[ecc] << 3) | mask
    rem = d
    for _ in range(10):
        rem = (rem << 1) ^ ((rem >> 9) * 0x537)
    return ((d << 10) | rem) ^ 0x5412


_MASKS = [lambda x, y: (x + y) % 2 == 0, lambda x, y: y % 2 == 0, lambda x, y: x % 3 == 0, lambda x, y: (x + y) % 3 == 0,
          lambda x, y: (x // 3 + y // 2) % 2 == 0, lambda x, y: x * y % 2 + x * y % 3 == 0,
          lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0, lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0]


def _penalty(m: list[list[bool]]) -> int:
    n, p = len(m), 0
    lines = ["".join("1" if v else "0" for v in row) for row in m] + ["".join("1" if m[y][x] else "0" for y in range(n)) for x in range(n)]
    for s in lines:
        i = 0
        while i < n:
            j = i
            while j < n and s[j] == s[i]:
                j += 1
            p += j - i - 2 if j - i >= 5 else 0
            i = j
        for pat in ("00001011101", "10111010000"):
            k = s.find(pat)
            while k >= 0:
                p += 40
                k = s.find(pat, k + 1)
    p += 3 * sum(m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1] for y in range(n - 1) for x in range(n - 1))
    dark = sum(map(sum, m))
    return p + 10 * (-(-abs(dark * 20 - n * n * 10) // (n * n)) - 1)


def encode(text: str, ecc: str = "M") -> list[list[bool]]:
    """Module matrix (True = dark). ecc "M" falls back to "L" when the text doesn't fit."""
    data = text.encode()
    try:
        ver, ndata, ec, nb = _fit(len(data), ecc)
    except ValueError:
        if ecc != "M":
            raise
        ecc = "L"
        ver, ndata, ec, nb = _fit(len(data), ecc)
    n = ver * 4 + 17
    m = [[False] * n for _ in range(n)]
    fn = [[False] * n for _ in range(n)]

    def put(x: int, y: int, v: bool, g: list[list[bool]] = m) -> None:
        g[y][x], fn[y][x] = v, True

    for i in range(n):
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (n - 4, 3), (3, n - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                if 0 <= cx + dx < n and 0 <= cy + dy < n:
                    put(cx + dx, cy + dy, max(abs(dx), abs(dy)) not in (2, 4))
    al = _ALIGN[ver]
    for i, cy in enumerate(al):
        for j, cx in enumerate(al):
            if (i, j) in ((0, 0), (0, len(al) - 1), (len(al) - 1, 0)):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    put(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)
    if ver >= 7:
        rem = ver
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        bits = (ver << 12) | rem
        for i in range(18):
            put(n - 11 + i % 3, i // 3, bool(bits >> i & 1))
            put(i // 3, n - 11 + i % 3, bool(bits >> i & 1))

    def draw_format(mask: int, g: list[list[bool]] = m) -> None:
        b = format_bits(ecc, mask)
        bit = lambda i: bool(b >> i & 1)  # noqa: E731
        for i in range(6):
            put(8, i, bit(i), g)
        put(8, 7, bit(6), g), put(8, 8, bit(7), g), put(7, 8, bit(8), g)
        for i in range(9, 15):
            put(14 - i, 8, bit(i), g)
        for i in range(8):
            put(n - 1 - i, 8, bit(i), g)
        for i in range(8, 15):
            put(8, n - 15 + i, bit(i), g)
        put(8, n - 8, True, g)

    draw_format(0)  # reserve the format area before placing data
    bits = "".join(f"{c:08b}" for c in codewords(data, ver, ndata, ec, nb))
    i = 0
    for right in range(n - 1, 0, -2):
        right -= right <= 6  # skip the vertical timing column
        for vert in range(n):
            for j in range(2):
                x = right - j
                y = n - 1 - vert if (right + 1) & 2 == 0 else vert
                if not fn[y][x] and i < len(bits):
                    m[y][x] = bits[i] == "1"
                    i += 1
    best = None
    for mask, cond in enumerate(_MASKS):
        t = [row[:] for row in m]
        for y in range(n):
            for x in range(n):
                if not fn[y][x] and cond(x, y):
                    t[y][x] = not t[y][x]
        draw_format(mask, t)
        score = _penalty(t)
        if best is None or score < best[0]:
            best = (score, t)
    return best[1]  # type: ignore[index]


def svg(text: str, ecc: str = "M", border: int = 4) -> str:
    m = encode(text, ecc)
    n = len(m) + 2 * border
    d = []
    for y, row in enumerate(m):
        x = 0
        while x < len(row):
            if row[x]:
                w = 1
                while x + w < len(row) and row[x + w]:
                    w += 1
                d.append(f"M{x + border} {y + border}h{w}v1h-{w}z")
                x += w
            else:
                x += 1
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} {n}" shape-rendering="crispEdges" role="img" aria-label="QR code">'
            f'<rect width="{n}" height="{n}" fill="#fff"/><path d="{"".join(d)}" fill="#000"/></svg>')
