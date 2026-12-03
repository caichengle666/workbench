"""极简二维码生成（纯标准库，2026-11-30）：给网易云扫码登录用，只支持字节模式、纠错等级 M、版本 1–10
（最多 213 字节，登录链接约 70–140 字节）。输出 PNG 的 data URL，前端直接 <img src>。

按 ISO/IEC 18004 的结构自己写：Reed–Solomon 纠错（GF(256)，本原多项式 0x11D）、定位/对齐/时序图形、
格式信息（BCH 0x537，掩码 0x5412）、版本信息（BCH 0x1F25，版本 ≥7）、8 种掩码按罚分选最小。
单测和第三方实现（只在测试机上装、不进依赖）逐模块比对，并用 OpenCV 解码回原文。
"""
import base64
import struct
import zlib

# 纠错等级 M：版本 -> (每块纠错码字数, [(块数, 每块数据码字数), …])
_M_BLOCKS = {
    1: (10, [(1, 16)]), 2: (16, [(1, 28)]), 3: (26, [(1, 44)]), 4: (18, [(2, 32)]), 5: (24, [(2, 43)]),
    6: (16, [(4, 27)]), 7: (18, [(4, 31)]), 8: (22, [(2, 38), (2, 39)]), 9: (22, [(3, 36), (2, 37)]),
    10: (26, [(4, 43), (1, 44)]),
}
_ECL_M_BITS = 0          # L=1 M=0 Q=3 H=2

# GF(256) 指数 / 对数表
_EXP = [0] * 512
_LOG = [0] * 256
_x = 1
for _i in range(255):
    _EXP[_i] = _x
    _LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _EXP[_i] = _EXP[_i - 255]


def _gf_mul(a, b):
    return 0 if a == 0 or b == 0 else _EXP[_LOG[a] + _LOG[b]]


def _rs_generator(n):
    g = [1]
    for i in range(n):
        nxt = [0] * (len(g) + 1)
        for j, c in enumerate(g):
            nxt[j] ^= c
            nxt[j + 1] ^= _gf_mul(c, _EXP[i])
        g = nxt
    return g


def _rs_remainder(data, n):
    gen = _rs_generator(n)
    rem = [0] * n
    for b in data:
        f = b ^ rem[0]
        rem = rem[1:] + [0]
        if f:
            for j in range(n):
                rem[j] ^= _gf_mul(gen[j + 1], f)
    return rem


def _capacity(ver):
    ec, groups = _M_BLOCKS[ver]
    return sum(c * d for c, d in groups)


def _size(ver):
    return ver * 4 + 17


def _align_positions(ver):
    if ver == 1:
        return []
    n = ver // 7 + 2
    step = (ver * 8 + n * 3 + 5) // (n * 4 - 4) * 2
    size = _size(ver)
    return [6] + sorted(size - 7 - i * step for i in range(n - 1))


def _bch(value, poly, bits):
    """value 左移 bits 位后对 poly 取余，拼回去。"""
    v = value << bits
    plen = poly.bit_length()
    while v.bit_length() >= plen:
        v ^= poly << (v.bit_length() - plen)
    return (value << bits) | v


def _codewords(data, ver):
    cap = _capacity(ver)
    count_bits = 8 if ver < 10 else 16
    bits = [0, 1, 0, 0]
    bits += [(len(data) >> i) & 1 for i in range(count_bits - 1, -1, -1)]
    for b in data:
        bits += [(b >> i) & 1 for i in range(7, -1, -1)]
    bits += [0] * min(4, cap * 8 - len(bits))
    bits += [0] * (-len(bits) % 8)
    cw = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = (0xEC, 0x11)
    i = 0
    while len(cw) < cap:
        cw.append(pad[i % 2])
        i += 1
    ec, groups = _M_BLOCKS[ver]
    blocks, pos = [], 0
    for cnt, dlen in groups:
        for _ in range(cnt):
            blocks.append(cw[pos:pos + dlen])
            pos += dlen
    eccs = [_rs_remainder(b, ec) for b in blocks]
    out = []
    for i in range(max(len(b) for b in blocks)):
        out += [b[i] for b in blocks if i < len(b)]
    for i in range(ec):
        out += [e[i] for e in eccs]
    return out


_MASKS = (
    lambda r, c: (r + c) % 2 == 0,
    lambda r, c: r % 2 == 0,
    lambda r, c: c % 3 == 0,
    lambda r, c: (r + c) % 3 == 0,
    lambda r, c: (r // 2 + c // 3) % 2 == 0,
    lambda r, c: (r * c) % 2 + (r * c) % 3 == 0,
    lambda r, c: ((r * c) % 2 + (r * c) % 3) % 2 == 0,
    lambda r, c: ((r + c) % 2 + (r * c) % 3) % 2 == 0,
)


class _Grid(object):
    def __init__(self, ver):
        self.ver = ver
        self.n = _size(ver)
        self.m = [[False] * self.n for _ in range(self.n)]
        self.fn = [[False] * self.n for _ in range(self.n)]      # 功能区（不放数据、不加掩码）

    def set(self, r, c, dark, fn=True):
        self.m[r][c] = bool(dark)
        if fn:
            self.fn[r][c] = True

    def draw_functions(self):
        n = self.n
        for i in range(n):                                     # 时序图形
            self.set(6, i, i % 2 == 0)
            self.set(i, 6, i % 2 == 0)
        for r0, c0 in ((0, 0), (0, n - 7), (n - 7, 0)):        # 定位图形 + 分隔符
            for dr in range(-1, 8):
                for dc in range(-1, 8):
                    r, c = r0 + dr, c0 + dc
                    if 0 <= r < n and 0 <= c < n:
                        d = max(abs(dr - 3), abs(dc - 3))
                        self.set(r, c, d != 2 and d != 4)
        al = _align_positions(self.ver)                         # 对齐图形
        for r in al:
            for c in al:
                if (r == 6 and c == 6) or (r == 6 and c == al[-1]) or (r == al[-1] and c == 6):
                    continue
                for dr in range(-2, 3):
                    for dc in range(-2, 3):
                        self.set(r + dr, c + dc, max(abs(dr), abs(dc)) != 1)
        self.draw_format(0)                                     # 先占位
        if self.ver >= 7:
            v = _bch(self.ver, 0x1F25, 12)
            for i in range(18):
                bit = (v >> i) & 1
                a, b = n - 11 + i % 3, i // 3
                self.set(a, b, bit)
                self.set(b, a, bit)

    def draw_format(self, mask):
        n = self.n
        v = _bch((_ECL_M_BITS << 3) | mask, 0x537, 10) ^ 0x5412
        bit = lambda i: (v >> i) & 1                           # noqa: E731
        for i in range(6):
            self.set(i, 8, bit(i))
        self.set(7, 8, bit(6))
        self.set(8, 8, bit(7))
        self.set(8, 7, bit(8))
        for i in range(9, 15):
            self.set(8, 14 - i, bit(i))
        for i in range(8):
            self.set(8, n - 1 - i, bit(i))
        for i in range(8, 15):
            self.set(n - 15 + i, 8, bit(i))
        self.set(n - 8, 8, True)                               # 固定的暗模块

    def place(self, cws):
        n = self.n
        bits = []
        for b in cws:
            bits += [(b >> i) & 1 for i in range(7, -1, -1)]
        i = 0
        right = n - 1
        while right >= 1:
            if right == 6:
                right = 5
            for vert in range(n):
                for j in range(2):
                    c = right - j
                    upward = ((right + 1) & 2) == 0
                    r = n - 1 - vert if upward else vert
                    if not self.fn[r][c]:
                        self.m[r][c] = bool(bits[i]) if i < len(bits) else False
                        i += 1
            right -= 2

    def apply_mask(self, mask):
        f = _MASKS[mask]
        for r in range(self.n):
            for c in range(self.n):
                if not self.fn[r][c] and f(r, c):
                    self.m[r][c] = not self.m[r][c]

    def penalty(self):
        n, m, score = self.n, self.m, 0
        for lines in (m, [list(col) for col in zip(*m)]):
            for row in lines:
                run, prev = 0, None
                for x in row:
                    if x == prev:
                        run += 1
                    else:
                        if run >= 5:
                            score += run - 2
                        run, prev = 1, x
                if run >= 5:
                    score += run - 2
                s = "".join("1" if x else "0" for x in row)
                for pat in ("10111010000", "00001011101"):
                    k = s.find(pat)
                    while k >= 0:
                        score += 40
                        k = s.find(pat, k + 1)
        for r in range(n - 1):
            for c in range(n - 1):
                if m[r][c] == m[r][c + 1] == m[r + 1][c] == m[r + 1][c + 1]:
                    score += 3
        dark = sum(sum(1 for x in row if x) for row in m)
        total = n * n
        k = abs(dark * 20 - total * 10) // total
        return score + k * 10


def matrix(text, mask=None):
    """-> (版本, 二维 bool 列表)。超过版本 10 的容量抛 ValueError。mask 只给测试固定用。"""
    data = text.encode("utf-8") if isinstance(text, str) else bytes(text)
    ver = None
    for v in range(1, 11):
        if 4 + (8 if v < 10 else 16) + len(data) * 8 <= _capacity(v) * 8:
            ver = v
            break
    if ver is None:
        raise ValueError("内容太长，二维码放不下")
    cws = _codewords(data, ver)
    best = None
    for k in ([mask] if mask is not None else range(8)):
        g = _Grid(ver)
        g.draw_functions()
        g.place(cws)
        g.apply_mask(k)
        g.draw_format(k)
        p = g.penalty()
        if best is None or p < best[0]:
            best = (p, g)
    return ver, best[1].m


def png(text, scale=6, border=4):
    _, m = matrix(text)
    n = len(m)
    size = (n + border * 2) * scale
    rows = []
    for y in range(size):
        r = y // scale - border
        line = bytearray(b"\x00")
        for x in range(size):
            c = x // scale - border
            dark = 0 <= r < n and 0 <= c < n and m[r][c]
            line.append(0 if dark else 255)
        rows.append(bytes(line))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b""))


def data_url(text):
    return "data:image/png;base64," + base64.b64encode(png(text)).decode("ascii")
