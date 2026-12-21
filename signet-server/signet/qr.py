"""QR 코드(모델 2, 바이트 모드, 오류 정정 M)를 만든다. OTP 를 켤 때 화면에 띄울 그림에만 쓴다.

표준 라이브러리만 쓰려고 직접 만든다. 버전 1~12(213바이트)까지 된다. 반환은 0/1 문자열의 줄들이다.
"""

# 버전 → (블록마다 오류 정정 코드워드 수, [(블록 수, 블록의 데이터 코드워드 수), …])
BLOCKS = {1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]), 4: (18, [(2, 32)]), 5: (24, [(2, 43)]),
          6: (16, [(4, 27)]), 7: (18, [(4, 31)]), 8: (22, [(2, 38), (2, 39)]), 9: (22, [(3, 36), (2, 37)]),
          10: (26, [(4, 43), (1, 44)]), 11: (30, [(1, 50), (4, 51)]), 12: (22, [(6, 36), (2, 37)])}
ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42],
         9: [6, 26, 46], 10: [6, 28, 50], 11: [6, 30, 54], 12: [6, 32, 58]}
MASKS = (lambda x, y: (x + y) % 2 == 0, lambda x, y: y % 2 == 0, lambda x, y: x % 3 == 0,
         lambda x, y: (x + y) % 3 == 0, lambda x, y: (x // 3 + y // 2) % 2 == 0,
         lambda x, y: x * y % 2 + x * y % 3 == 0, lambda x, y: (x * y % 2 + x * y % 3) % 2 == 0,
         lambda x, y: ((x + y) % 2 + x * y % 3) % 2 == 0)


def _mul(a, b):
    """GF(2^8), 다항식 0x11D."""
    z = 0
    for i in range(7, -1, -1):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((b >> i) & 1) * a
    return z


def _ec(data, n):
    """리드 솔로몬 오류 정정 코드워드 n개."""
    gen = [0] * (n - 1) + [1]
    root = 1
    for _ in range(n):
        for j in range(n):
            gen[j] = _mul(gen[j], root)
            if j + 1 < n:
                gen[j] ^= gen[j + 1]
        root = _mul(root, 2)
    rem = [0] * n
    for b in data:
        f = b ^ rem.pop(0)
        rem.append(0)
        rem = [r ^ _mul(g, f) for r, g in zip(rem, gen)]
    return rem


def _codewords(data, ver):
    ecn, groups = BLOCKS[ver]
    cap = sum(n * k for n, k in groups)
    bits = [0, 1, 0, 0] + [(len(data) >> i) & 1 for i in range((8 if ver < 10 else 16) - 1, -1, -1)]
    for b in data:
        bits += [(b >> i) & 1 for i in range(7, -1, -1)]
    bits += [0] * min(4, cap * 8 - len(bits))
    bits += [0] * (-len(bits) % 8)
    cw = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    cw += [(0xEC, 0x11)[i % 2] for i in range(cap - len(cw))]
    blocks, at = [], 0
    for n, k in groups:
        for _ in range(n):
            blocks.append((cw[at:at + k], _ec(cw[at:at + k], ecn)))
            at += k
    out = []
    for i in range(max(k for _, k in groups)):
        out += [d[i] for d, _ in blocks if i < len(d)]
    for i in range(ecn):
        out += [e[i] for _, e in blocks]
    return out


def _penalty(m):
    size, score = len(m), 0
    lines = m + [list(col) for col in zip(*m)]
    for line in lines:
        run = 1
        for i in range(1, size + 1):
            if i < size and line[i] == line[i - 1]:
                run += 1
            else:
                if run >= 5:
                    score += run - 2
                run = 1
        s = "".join(map(str, line))
        score += 40 * (s.count("10111010000") + s.count("00001011101"))
    for y in range(size - 1):
        for x in range(size - 1):
            if m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                score += 3
    dark = sum(map(sum, m))
    return score + 10 * (abs(dark * 20 - size * size * 10) // (size * size))


def make(text):
    data = text.encode("utf-8")
    ver = next((v for v in sorted(BLOCKS) if len(data) + (2 if v < 10 else 3) <= sum(n * k for n, k in BLOCKS[v][1])), None)
    if ver is None:
        raise ValueError("QR 코드에 담기에는 너무 길다")
    size = ver * 4 + 17
    m = [[0] * size for _ in range(size)]
    fn = [[False] * size for _ in range(size)]

    def put(x, y, dark):
        m[y][x], fn[y][x] = int(bool(dark)), True

    for i in range(size):
        put(6, i, i % 2 == 0)
        put(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                if 0 <= cx + dx < size and 0 <= cy + dy < size:
                    put(cx + dx, cy + dy, max(abs(dx), abs(dy)) not in (2, 4))
    pos = ALIGN[ver]
    for i, cy in enumerate(pos):
        for j, cx in enumerate(pos):
            if (i, j) in ((0, 0), (0, len(pos) - 1), (len(pos) - 1, 0)):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    put(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)

    def fmt(mask):
        d = mask                       # 오류 정정 M 은 00
        rem = d
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits = ((d << 10) | rem) ^ 0x5412
        b = lambda i: (bits >> i) & 1  # noqa: E731
        for i in range(6):
            put(8, i, b(i))
        put(8, 7, b(6)), put(8, 8, b(7)), put(7, 8, b(8))
        for i in range(9, 15):
            put(14 - i, 8, b(i))
        for i in range(8):
            put(size - 1 - i, 8, b(i))
        for i in range(8, 15):
            put(8, size - 15 + i, b(i))
        put(8, size - 8, 1)

    fmt(0)
    if ver >= 7:
        rem = ver
        for _ in range(12):
            rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
        bits = (ver << 12) | rem
        for i in range(18):
            a, b = size - 11 + i % 3, i // 3
            put(a, b, (bits >> i) & 1), put(b, a, (bits >> i) & 1)

    cw = _codewords(data, ver)
    i, right = 0, size - 1
    while right >= 1:
        if right == 6:
            right = 5
        for vert in range(size):
            for j in range(2):
                x = right - j
                y = size - 1 - vert if ((right + 1) & 2) == 0 else vert
                if not fn[y][x] and i < len(cw) * 8:
                    m[y][x] = (cw[i >> 3] >> (7 - (i & 7))) & 1
                    i += 1
        right -= 2

    best = None
    for k, f in enumerate(MASKS):
        t = [[m[y][x] ^ int(not fn[y][x] and f(x, y)) for x in range(size)] for y in range(size)]
        keep, m2 = m, t
        m = m2
        fmt(k)
        cand = [row[:] for row in m]
        m = keep
        p = _penalty(cand)
        if best is None or p < best[0]:
            best = (p, cand)
    return ["".join(map(str, row)) for row in best[1]]
