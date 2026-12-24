#!/usr/bin/env python3
"""The Cat Clearly Did Not Knock Over That Mug.

Draws one square 1024x1024 PNG to /output/entry.png (override with an
argv path or the ENTRY_OUTPUT env var, used by the tests).

Pure standard library: a small scanline rasterizer rendered at 2x and
box-downsampled for anti-aliasing, plus a minimal zlib/struct PNG writer.
No network, no third-party dependencies, deterministic output.
"""

import math
import os
import struct
import sys
import zlib

SIZE = 1024
SS = 2  # supersampling factor


def C(hexstr):
    h = hexstr.lstrip("#")
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def mix(a, b, t):
    return tuple(round(a[i] + (b[i] - a[i]) * t) for i in range(3))


# ---------------------------------------------------------------- canvas
class Canvas:
    def __init__(self, size=SIZE, ss=SS):
        self.size = size
        self.ss = ss
        self.w = size * ss
        self.h = size * ss
        self.buf = bytearray(self.w * self.h * 3)

    def _span(self, y, x0, x1, color):
        if y < 0 or y >= self.h:
            return
        x0 = max(0, int(round(x0)))
        x1 = min(self.w - 1, int(round(x1)))
        if x1 < x0:
            return
        row = y * self.w * 3
        n = x1 - x0 + 1
        self.buf[row + x0 * 3: row + (x1 + 1) * 3] = bytes(color) * n

    def rect(self, x0, y0, x1, y1, color):
        s = self.ss
        for y in range(int(y0 * s), int(y1 * s)):
            self._span(y, x0 * s, x1 * s - 1, color)

    def vgradient(self, x0, y0, x1, y1, top, bottom):
        s = self.ss
        rows = max(1, int((y1 - y0) * s))
        for i in range(rows):
            y = int(y0 * s) + i
            self._span(y, x0 * s, x1 * s - 1, mix(top, bottom, i / rows))

    def ellipse(self, cx, cy, rx, ry, color, rot=0.0):
        """Filled ellipse, rot in degrees."""
        s = self.ss
        cx, cy, rx, ry = cx * s, cy * s, rx * s, ry * s
        th = math.radians(rot)
        cos_t, sin_t = math.cos(th), math.sin(th)
        ext_x = math.sqrt((rx * cos_t) ** 2 + (ry * sin_t) ** 2)
        ext_y = math.sqrt((rx * sin_t) ** 2 + (ry * cos_t) ** 2)
        # Quadratic in x for each scanline: ((x')/rx)^2 + ((y')/ry)^2 = 1
        a = (cos_t / rx) ** 2 + (sin_t / ry) ** 2
        for y in range(int(cy - ext_y), int(cy + ext_y) + 1):
            dy = y - cy
            b = 2 * dy * sin_t * cos_t * (1 / rx ** 2 - 1 / ry ** 2)
            c = (dy * sin_t / rx) ** 2 + (dy * cos_t / ry) ** 2 - 1
            disc = b * b - 4 * a * c
            if disc < 0:
                continue
            root = math.sqrt(disc)
            self._span(y, cx + (-b - root) / (2 * a),
                       cx + (-b + root) / (2 * a), color)

    def circle(self, cx, cy, r, color):
        self.ellipse(cx, cy, r, r, color)

    def polygon(self, points, color):
        s = self.ss
        pts = [(x * s, y * s) for x, y in points]
        ys = [p[1] for p in pts]
        for y in range(int(min(ys)), int(max(ys)) + 1):
            nodes = []
            for i in range(len(pts)):
                x1, y1 = pts[i]
                x2, y2 = pts[(i + 1) % len(pts)]
                if (y1 <= y < y2) or (y2 <= y < y1):
                    nodes.append(x1 + (y - y1) * (x2 - x1) / (y2 - y1))
            nodes.sort()
            for i in range(0, len(nodes) - 1, 2):
                self._span(y, nodes[i], nodes[i + 1], color)

    def rounded_rect(self, x0, y0, x1, y1, r, color):
        self.rect(x0 + r, y0, x1 - r, y1, color)
        self.rect(x0, y0 + r, x1, y1 - r, color)
        for cx, cy in ((x0 + r, y0 + r), (x1 - r, y0 + r),
                       (x0 + r, y1 - r), (x1 - r, y1 - r)):
            self.circle(cx, cy, r, color)

    def stamp(self, cx, cy, r, color):
        self.circle(cx, cy, r, color)

    def thick_line(self, p0, p1, width, color):
        dist = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
        steps = max(2, int(dist / max(1.0, width * 0.25)))
        for i in range(steps + 1):
            t = i / steps
            self.stamp(p0[0] + (p1[0] - p0[0]) * t,
                       p0[1] + (p1[1] - p0[1]) * t, width / 2, color)

    def polyline(self, points, width, color):
        for a, b in zip(points, points[1:]):
            self.thick_line(a, b, width, color)

    def bezier(self, p0, p1, p2, p3, width, color):
        steps = 90
        prev = p0
        for i in range(1, steps + 1):
            t = i / steps
            mt = 1 - t
            x = (mt ** 3 * p0[0] + 3 * mt * mt * t * p1[0]
                 + 3 * mt * t * t * p2[0] + t ** 3 * p3[0])
            y = (mt ** 3 * p0[1] + 3 * mt * mt * t * p1[1]
                 + 3 * mt * t * t * p2[1] + t ** 3 * p3[1])
            self.thick_line(prev, (x, y), width, color)
            prev = (x, y)

    def arc(self, cx, cy, rx, ry, start_deg, end_deg, width, color, rot=0.0):
        th = math.radians(rot)
        cos_t, sin_t = math.cos(th), math.sin(th)
        steps = max(8, int(abs(end_deg - start_deg) / 2))
        prev = None
        for i in range(steps + 1):
            a = math.radians(start_deg + (end_deg - start_deg) * i / steps)
            ex, ey = rx * math.cos(a), ry * math.sin(a)
            p = (cx + ex * cos_t - ey * sin_t, cy + ex * sin_t + ey * cos_t)
            if prev is not None:
                self.thick_line(prev, p, width, color)
            prev = p

    def downsample(self):
        """Box-average SSxSS blocks -> (size, size, RGB bytes)."""
        s, w = self.ss, self.w
        out = bytearray(self.size * self.size * 3)
        src = self.buf
        area = s * s
        for y in range(self.size):
            for x in range(self.size):
                r = g = b = 0
                base = ((y * s) * w + x * s) * 3
                for dy in range(s):
                    row = base + dy * w * 3
                    for dx in range(s):
                        i = row + dx * 3
                        r += src[i]
                        g += src[i + 1]
                        b += src[i + 2]
                o = (y * self.size + x) * 3
                out[o] = r // area
                out[o + 1] = g // area
                out[o + 2] = b // area
        return bytes(out)


def write_png(path, size, rgb):
    raw = bytearray()
    stride = size * 3
    for y in range(size):
        raw.append(0)  # filter: none
        raw += rgb[y * stride:(y + 1) * stride]

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
           + chunk(b"IEND", b""))
    parent = os.path.dirname(os.path.abspath(path))
    os.makedirs(parent, exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(png)
    os.chmod(path, 0o644)
    return len(png)


# ---------------------------------------------------------------- palette
WALL_TOP, WALL_BOT = C("#F9E3C0"), C("#F2C894")
TILE = C("#E8B87E")
COUNTER, COUNTER_DK, COUNTER_LT = C("#A06A3B"), C("#7C4F27"), C("#B9834F")
SHADOW = C("#8A5A30")
CAT, CAT_DK, CAT_LT = C("#F09A3E"), C("#D97A26"), C("#F7B563")
CREAM = C("#FFF1DC")
PINK, PINK_DK = C("#F6A8BC"), C("#E56B8C")
INK = C("#33231A")
EYE_GREEN = C("#3E7C4F")
TEAL, TEAL_DK, TEAL_LT = C("#1F8A80"), C("#14665E"), C("#35A99C")
COFFEE, COFFEE_LT = C("#4A2A15"), C("#6E4222")
GOLD, GOLD_LT = C("#F5B921"), C("#FFE08A")
RED, RED_DK = C("#C94F42"), C("#A53A30")
WHITE = C("#FFFFFF")
LEAF, LEAF_DK = C("#4E9A51"), C("#35703A")
SKY = C("#BFE3EE")


def paw_print(cv, cx, cy, scale, rot, color):
    th = math.radians(rot)

    def place(dx, dy):
        return (cx + (dx * math.cos(th) - dy * math.sin(th)) * scale,
                cy + (dx * math.sin(th) + dy * math.cos(th)) * scale)

    px, py = place(0, 8)
    cv.ellipse(px, py, 17 * scale, 13 * scale, color, rot=rot)
    for dx, dy in ((-20, -8), (-7, -15), (7, -15), (20, -8)):
        px, py = place(dx, dy)
        cv.ellipse(px, py, 7 * scale, 9 * scale, color, rot=rot)


def draw(cv):
    # ---- kitchen backdrop ---------------------------------------------
    cv.vgradient(0, 0, SIZE, 648, WALL_TOP, WALL_BOT)
    for x in range(0, SIZE + 1, 128):          # faint wall tiles
        cv.rect(x, 0, x + 3, 648, TILE)
    for y in range(0, 649, 108):
        cv.rect(0, y, SIZE, y + 3, TILE)

    # window, upper right
    cv.rounded_rect(742, 56, 968, 300, 18, C("#8A5A30"))
    cv.rounded_rect(758, 72, 952, 284, 12, SKY)
    cv.circle(888, 132, 34, GOLD_LT)
    cv.ellipse(822, 150, 52, 22, WHITE)
    cv.ellipse(862, 138, 40, 20, WHITE)
    cv.rect(848, 72, 862, 284, C("#8A5A30"))
    cv.rect(758, 170, 952, 184, C("#8A5A30"))

    # hanging plant, upper left
    cv.thick_line((118, 0), (118, 74), 5, COUNTER_DK)
    cv.polygon([(78, 74), (158, 74), (144, 138), (92, 138)], RED)
    cv.rect(74, 66, 162, 86, RED_DK)
    for dx, dy, r, col in ((-34, -6, 30, LEAF), (0, -26, 36, LEAF_DK),
                           (36, -8, 30, LEAF), (-16, 14, 26, LEAF_DK),
                           (20, 16, 24, LEAF)):
        cv.circle(118 + dx, 66 + dy, r, col)

    # counter
    cv.rect(0, 648, SIZE, SIZE, COUNTER)
    cv.rect(0, 648, SIZE, 668, COUNTER_LT)
    cv.rect(0, 968, SIZE, SIZE, COUNTER_DK)
    for y in (742, 836, 924):
        cv.rect(0, y, SIZE, y + 4, COUNTER_DK)
    for x, y in ((140, 700), (560, 790), (880, 706), (300, 880)):
        cv.ellipse(x, y, 46, 7, COUNTER_DK)   # wood grain

    # untouched mug, far left background (the survivor)
    cv.ellipse(128, 652, 74, 14, SHADOW)
    cv.bezier((112, 520), (96, 492), (128, 470), (112, 442), 9, WHITE)
    cv.bezier((146, 520), (130, 492), (162, 470), (146, 442), 9, WHITE)
    cv.arc(182, 592, 30, 34, -80, 80, 15, RED_DK)
    cv.rounded_rect(78, 538, 184, 652, 16, RED)
    cv.ellipse(131, 540, 53, 13, RED_DK)
    cv.ellipse(131, 540, 44, 9, COFFEE)
    cv.rect(78, 578, 184, 596, CREAM)

    # ---- ground shadows -------------------------------------------------
    cv.ellipse(398, 916, 258, 44, SHADOW)     # under cat
    cv.ellipse(788, 872, 196, 38, SHADOW)     # under mug

    # ---- coffee puddle (drawn before mug/cat paws overlap it) -----------
    cv.ellipse(830, 908, 182, 60, COFFEE)
    cv.ellipse(712, 946, 98, 36, COFFEE)
    cv.ellipse(940, 856, 74, 30, COFFEE)
    cv.ellipse(796, 924, 86, 15, COFFEE_LT)
    cv.ellipse(724, 896, 40, 10, COFFEE_LT)
    cv.circle(590, 918, 13, COFFEE)           # stray drips
    cv.circle(966, 930, 16, COFFEE)
    cv.circle(1010, 884, 9, COFFEE)
    for bx, by, rot in ((636, 852, 30), (974, 796, -20), (700, 982, 55)):
        cv.ellipse(bx, by, 15, 10, COFFEE_LT, rot=rot)   # beans
        cv.thick_line((bx - 9, by), (bx + 9, by), 3, COFFEE)

    # ---- the cat ---------------------------------------------------------
    # haunches + body
    cv.ellipse(262, 800, 118, 128, CAT, rot=14)
    cv.ellipse(538, 800, 118, 128, CAT, rot=-14)
    cv.ellipse(400, 688, 208, 238, CAT)
    cv.ellipse(400, 730, 128, 178, CREAM)     # chest/belly
    for sx, sy, rot in ((238, 660, 24), (232, 736, 18),
                        (562, 660, -24), (568, 736, -18)):
        cv.ellipse(sx, sy, 44, 15, CAT_DK, rot=rot)      # side stripes

    # tail wrapped neatly around the front, cream tip tucked by the paws
    cv.bezier((218, 842), (138, 902), (196, 962), (352, 958), 50, CAT)
    cv.bezier((352, 958), (412, 956), (448, 950), (472, 940), 50, CAT)
    for tx, ty in ((196, 930), (262, 952), (332, 958)):
        cv.thick_line((tx, ty - 24), (tx + 8, ty + 24), 17, CAT_DK)
    cv.circle(472, 940, 25, CREAM)

    # front legs, paws placed neatly together: a picture of innocence
    for lx in (352, 416):
        cv.rounded_rect(lx, 646, lx + 56, 884, 26, CAT)
        cv.ellipse(lx + 28, 892, 40, 26, CREAM)          # paw
        for toe in (-14, 0, 14):
            cv.thick_line((lx + 28 + toe, 900), (lx + 28 + toe, 912),
                          4, CAT_DK)
    # ...except one paw is coffee-stained. Evidence.
    cv.ellipse(458, 900, 30, 17, COFFEE_LT)
    cv.ellipse(448, 892, 16, 9, COFFEE)

    # ears
    cv.polygon([(258, 300), (252, 128), (392, 218)], CAT)
    cv.polygon([(542, 300), (548, 128), (408, 218)], CAT)
    cv.polygon([(282, 272), (280, 176), (360, 226)], PINK)
    cv.polygon([(518, 272), (520, 176), (440, 226)], PINK)

    # head (big, round, butter-wouldn't-melt)
    cv.ellipse(400, 378, 196, 178, CAT)
    cv.ellipse(400, 462, 118, 82, CREAM)      # muzzle
    for sx, rot in ((352, -12), (400, 0), (448, 12)):    # forehead stripes
        cv.ellipse(sx, 238, 13, 34, CAT_DK, rot=rot)
    for sx, sy, rot in ((228, 420, 18), (572, 420, -18)):
        cv.ellipse(sx, sy, 38, 12, CAT_DK, rot=rot)      # cheek stripes

    # halo, slightly askew
    cv.arc(400, 138, 118, 30, 0, 360, 26, GOLD_LT, rot=-7)
    cv.arc(400, 138, 118, 30, 0, 360, 15, GOLD, rot=-7)

    # huge innocent eyes, locked on the viewer
    for ex in (322, 478):
        cv.ellipse(ex, 368, 52, 64, WHITE)
        cv.ellipse(ex, 362, 40, 52, EYE_GREEN)
        cv.ellipse(ex, 358, 24, 36, INK)      # dilated pupils
        cv.circle(ex - 13, 338, 11, WHITE)    # catchlights
        cv.circle(ex + 12, 380, 6, WHITE)
        cv.arc(ex, 300, 46, 26, 200, 340, 9, CAT_DK)     # raised brows

    # nose + tiny 'who, me?' mouth
    cv.polygon([(378, 438), (422, 438), (400, 464)], PINK_DK)
    cv.arc(382, 462, 19, 15, 15, 165, 7, INK)
    cv.arc(418, 462, 19, 15, 15, 165, 7, INK)
    cv.ellipse(282, 462, 34, 19, PINK)        # blush
    cv.ellipse(518, 462, 34, 19, PINK)

    # whiskers
    for sign in (-1, 1):
        for dy, tilt in ((-16, -22), (2, 0), (20, 22)):
            cv.thick_line((400 + sign * 92, 448 + dy),
                          (400 + sign * 226, 448 + dy + tilt), 6, WHITE)

    # ---- the victim: mug on its side, handle up --------------------------
    cv.arc(778, 700, 76, 62, 180, 360, 30, TEAL_DK)      # handle
    cv.arc(778, 700, 76, 62, 180, 360, 19, TEAL)
    cv.polygon([(700, 706), (852, 694), (852, 848), (700, 836)], TEAL)
    cv.ellipse(702, 771, 24, 66, TEAL_DK)                # base
    cv.ellipse(704, 771, 14, 50, TEAL)
    cv.polygon([(796, 698), (826, 696), (826, 846), (796, 844)], CREAM)
    cv.ellipse(852, 771, 40, 78, TEAL_DK)                # rim
    cv.ellipse(854, 771, 30, 66, COFFEE)                 # last of the coffee
    cv.ellipse(848, 724, 14, 30, COFFEE_LT)
    # last drips falling from the mouth of the mug
    cv.ellipse(890, 838, 9, 15, COFFEE)
    cv.ellipse(902, 878, 7, 12, COFFEE)

    # ---- the evidence: coffee paw-print trail, puddle -> cat -------------
    paw_print(cv, 636, 892, 1.0, -72, COFFEE)
    paw_print(cv, 582, 936, 0.92, -98, mix(COFFEE, COUNTER, 0.16))
    paw_print(cv, 528, 956, 0.85, -84, mix(COFFEE, COUNTER, 0.34))


def render(path):
    cv = Canvas()
    draw(cv)
    return write_png(path, SIZE, cv.downsample())


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    out = argv[0] if argv else os.environ.get("ENTRY_OUTPUT", "/output/entry.png")
    size = render(out)
    print(f"wrote {out} ({SIZE}x{SIZE}, {size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
