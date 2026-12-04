#!/usr/bin/env python3
"""Generate shanhai.svg, the line-drawn 山水 behind the NAS access pages.

A 千里江山-style landscape in ink line: far ranges fading into a cloud sea, the 昆仑 massif
(the NAS) with a waterfall, a foreground cliff with pines and a pavilion, and still water.
Every colour is a CSS variable from login.css, so one file serves 墨夜 and 宣纸.
Run: python gen_shanhai.py   (deterministic output)
"""
from __future__ import annotations

import math
from pathlib import Path
import random

W, H = 1600, 1000
WATER = 846
rng = random.Random(20261202)
defs: list[str] = []
out: list[str] = []
add = out.append


def f(v: float) -> str:
    return str(round(v))


def g(v: float) -> str:
    s = f"{v:.1f}"
    return s[:-2] if s.endswith(".0") else s


def smooth(points, fmt=f) -> str:
    """Catmull-Rom through points, emitted as cubic Béziers."""
    p = [points[0], *points, points[-1]]
    d = [f"M{fmt(points[0][0])} {fmt(points[0][1])}"]
    for i in range(1, len(points)):
        p0, p1, p2, p3 = p[i - 1], p[i], p[i + 1], p[i + 2]
        c1 = (p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6)
        c2 = (p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6)
        d.append(f"C{fmt(c1[0])} {fmt(c1[1])} {fmt(c2[0])} {fmt(c2[1])} {fmt(p2[0])} {fmt(p2[1])}")
    return "".join(d)


def spiral(cx, cy, r, turns=1.2, start=0.0, direction=1, steps=18):
    res = []
    for k in range(steps + 1):
        t = k / steps
        a = start + direction * t * turns * 2 * math.pi
        rr = r * (1 - 0.78 * t)
        res.append((cx + rr * math.cos(a), cy + rr * math.sin(a)))
    return res


# ------------------------------------------------------------------ symbols
curls = [smooth(spiral(cx, cy, r, 1.3, math.pi / 2, d, 24), g)
         for cx, cy, r, d in ((0, -12, 13, 1), (27, -21, 18, -1), (55, -10, 12, 1))]
defs.append('<symbol id="cl" overflow="visible">'
            '<path class="puff" d="M-14 2C-16-18 2-30 20-36C38-46 62-38 66-22C76-20 82-10 78 2Z"/>'
            f'<path d="{"".join(curls)}M-14 2C12 4 48 4 82 1C92-1 98 4 92 8'
            'M-14 2C-44 0-70 7-104 3C-84 10-66 13-56 12"/></symbol>')

# 松: a leaning trunk with flat, layered needle canopies (trunk base at the origin)
TIERS = ((-8, -94, 30), (16, -110, 36), (-28, -74, 24), (30, -82, 22), (2, -126, 22))


def tier(cx, cy, w, bumps):
    """A flat, scalloped needle cloud, the way 白描 draws pine canopies."""
    d = f"M{cx - w} {cy}"
    for k in range(bumps):
        x0 = cx - w + 2 * w * k / bumps
        x1 = cx - w + 2 * w * (k + 1) / bumps
        d += f"Q{g((x0 + x1) / 2)} {g(cy - 9 - 3 * math.sin(math.pi * (k + .5) / bumps))} {g(x1)} {cy}"
    return d + f"C{g(cx + w * .5)} {cy + 5} {g(cx - w * .5)} {cy + 5} {cx - w} {cy}Z"


pine_tiers = "".join(tier(cx, cy, w, max(3, w // 9)) for cx, cy, w in TIERS)
inner = "".join(f"M{g(cx - w * .6)} {cy + 1}C{g(cx - w * .2)} {cy - 3} {g(cx + w * .2)} {cy - 3} {g(cx + w * .6)} {cy + 1}"
                for cx, cy, w in TIERS)
defs.append('<symbol id="pn" overflow="visible">'
            '<path d="M-4 0C-2-30-12-60 0-92C6-104 8-114 2-126M4 0C6-30-4-60 7-92M-2-58C-14-64-22-68-28-74'
            'M4-80C14-82 24-82 30-82M5-98C10-102 14-106 16-110"/>'
            f'<path class="canopy" d="{pine_tiers}"/><path d="{pine_tiers}{inner}"/></symbol>')

defs.append('<radialGradient id="glow"><stop offset="0" class="glow-a"/><stop offset="1" class="glow-b"/></radialGradient>')
# washes: colours come from CSS (stop-color), so both themes share these
defs.append('<linearGradient id="gsky" x1="0" y1="0" x2="0" y2="1"><stop offset="0" class="sky-a"/>'
            '<stop offset=".62" class="sky-b"/><stop offset="1" class="sky-c"/></linearGradient>')
defs.append('<linearGradient id="gnear" gradientUnits="userSpaceOnUse" x1="0" y1="250" x2="0" y2="846">'
            '<stop offset="0" class="near-a"/><stop offset=".55" class="near-b"/><stop offset="1" class="near-c"/></linearGradient>')
defs.append('<linearGradient id="gcliff" gradientUnits="userSpaceOnUse" x1="0" y1="560" x2="0" y2="856">'
            '<stop offset="0" class="near-a"/><stop offset="1" class="near-c"/></linearGradient>')
defs.append('<linearGradient id="gwater" gradientUnits="userSpaceOnUse" x1="0" y1="846" x2="0" y2="1000">'
            '<stop offset="0" class="water-a"/><stop offset="1" class="water-b"/></linearGradient>')

# ------------------------------------------------------------------ sky
SUN = (560, 250)
add(f'<rect class="skyfill" x="-20" y="-20" width="{W + 40}" height="{H + 40}"/>')
add('<g class="sky">')
add(f'<circle class="halo" cx="{SUN[0]}" cy="{SUN[1]}" r="260" fill="url(#glow)"/>')
add(f'<circle class="ln faint dash" cx="{SUN[0]}" cy="{SUN[1]}" r="176"/>')
add(f'<circle class="orb" cx="{SUN[0]}" cy="{SUN[1]}" r="128"/>')
add(f'<circle class="ln sun draw" pathLength="1" cx="{SUN[0]}" cy="{SUN[1]}" r="128"/>')
star = []
for _ in range(40):
    x, y = rng.uniform(16, W - 16), rng.uniform(14, 380)
    if math.dist((x, y), SUN) < 230:
        continue
    star.append(f'<circle cx="{f(x)}" cy="{f(y)}" r="{g(rng.uniform(.6, 1.4))}"/>')
add('<g class="stars">' + "".join(star) + "</g>")
for x, y, s in ((180, 150, 1.0), (1270, 120, .8), (960, 300, .6), (1470, 330, .85)):
    add(f'<use class="ln cloud" href="#cl" transform="translate({x} {y}) scale({s})"/>')
add("</g>")


# ------------------------------------------------------------------ mountains
def ridge_fn(base, peaks, wobble, seed):
    r = random.Random(seed)
    ph = [r.uniform(0, 6.3) for _ in range(3)]

    def y(x):
        h = 0.0
        for c, a, w, *skew in peaks:
            k = skew[0] if skew else 1.0
            d = (x - c) / (w * (k if x > c else 1 / k))
            h = max(h, a * math.exp(-d * d))
        n = (math.sin(x / 31 + ph[0]) * .5 + math.sin(x / 11 + ph[1]) * .25 + math.sin(x / 67 + ph[2])) * wobble
        return base - h - n * (0.3 + min(h, 300) / 300)
    return y


def range_of(cls, base, peaks, wobble, seed, strata=3, cun=0, x0=-20, x1=W + 20, step=8, draw=True):
    y = ridge_fn(base, peaks, wobble, seed)
    line = smooth([(x, y(x)) for x in range(x0, x1 + 1, step)])
    r = random.Random(seed + 1)
    add(f'<g class="{cls}">')
    add(f'<path class="fill" d="{line}L{x1} {H}L{x0} {H}Z"/>')
    anim = ' draw" pathLength="1' if draw else ""
    add(f'<path class="ln ridge{anim}" d="{line}"/>')
    for k in range(1, strata + 1):
        frac = 1 - k / (strata + 1.4)
        seg, segs = [], []
        for x in range(x0, x1 + 1, step * 3):
            h = (base - y(x)) * frac
            if h > 40:
                seg.append((x, base - h + k * 4 + r.uniform(-2, 2)))
                continue
            if len(seg) > 3:
                segs.append(seg)
            seg = []
        if len(seg) > 3:
            segs.append(seg)
        for s in segs:
            add(f'<path class="ln strata" stroke-dasharray="{r.randint(40, 110)} {r.randint(10, 26)} '
                f'{r.randint(12, 40)} {r.randint(8, 18)}" d="{smooth(s)}"/>')
    if cun:
        # 披麻皴: lines shadowing the visible ridge, shorter as they go deeper; short hatching hangs off them
        strokes = []
        for c, a, w, *_ in peaks:
            if a < cun:
                continue
            sx = min(range(int(c) - 10, int(c) + 11), key=y)
            for side in (-1, 1):
                for v in range(4):
                    off = 9 + v * 15
                    span = w * (1.15 - v * .2)
                    pl = [(sx + side * u, y(sx + side * u) + off + u * .05) for u in range(4 + v * 10, int(span), 6)]
                    if len(pl) < 4:
                        continue
                    strokes.append(smooth(pl))
                    for _ in range(2 + (v < 2)):
                        u = r.uniform(.25, .9) * span
                        px, py = sx + side * u, y(sx + side * u) + off + u * .05 + 3
                        ln = r.uniform(8, 18)
                        strokes.append(f"M{f(px)} {f(py)}l{f(side * ln * .35)} {f(ln)}")
        add(f'<path class="ln cun" d="{"".join(strokes)}"/>')
    add("</g>")
    return y


def cloud_sea(cls, top, amp, seed, x0=-40, x1=W + 40):
    """云海: a rolling band of cloud with curling crests that hides the feet of the ranges behind it."""
    r = random.Random(seed)
    crest, curls_, x = [], [], x0
    while x < x1:
        wdt = r.uniform(110, 210)
        hgt = amp * r.uniform(.5, 1)
        crest += [(x + wdt * k / 6, top - hgt * math.sin(k / 6 * math.pi) ** .8) for k in range(7)]
        cx, cy = x + wdt * .5, top - hgt * .45
        d = 1 if r.random() < .5 else -1
        curls_.append(smooth(spiral(cx, cy, hgt * .42, 1.2, math.pi / 2 * d, d, 16)))
        x += wdt * r.uniform(.78, .92)
    crest.sort()
    keep = [crest[0]]
    for p in crest[1:]:
        if p[0] - keep[-1][0] >= 14:
            keep.append(p)
            continue
        if p[1] < keep[-1][1]:
            keep[-1] = p
    line = smooth(keep)
    add(f'<g class="{cls}">')
    add(f'<path class="fill" d="{line}L{x1} {H}L{x0} {H}Z"/>')
    add(f'<path class="ln cloudline" d="{line}"/>')
    add(f'<path class="ln faint" d="{"".join(curls_)}"/>')
    add("</g>")


range_of("far3", 520, [(250, 70, 120), (700, 60, 150), (1050, 85, 160), (1420, 80, 140)], 5, 10, strata=0,
         draw=False)
range_of("far2", 590, [(110, 120, 140), (420, 100, 130, 1.3), (980, 140, 180), (1290, 170, 150, .8),
                       (1560, 110, 130)], 7, 11, strata=1)
cloud_sea("clouds far", 574, 24, 21)
range_of("far1", 690, [(40, 160, 110), (300, 130, 120, 1.2), (860, 130, 140), (1160, 200, 140, .8),
                       (1460, 170, 120)], 9, 12, strata=2)
add('<g class="fog"><path class="ln mist m1" d="M-40 646H380M480 650H1160M1260 644H1700"/></g>')
cloud_sea("clouds", 700, 30, 22)

# 昆仑: a broad clustered massif, the tallest summit slightly left of centre
ky = range_of("near", WATER, [(566, 590, 92, 1.1), (476, 480, 78), (664, 470, 84, 1.2), (392, 340, 108),
                              (770, 360, 104, .9), (250, 230, 140), (940, 230, 120), (1150, 190, 170),
                              (1390, 170, 150), (1575, 220, 120)], 12, 13, strata=5, cun=420)

# 瀑布: a waterfall from the cleft between the summit and its eastern shoulder
fx = 618
ftop = ky(fx) + 60
falls = "".join(smooth([(fx + o + math.sin(t / 2 + o) * 1.4, ftop + t * 16) for t in range(12)]) for o in (-5, 0, 5))
add(f'<path class="fallbg" d="M{fx - 8} {f(ftop)}H{fx + 8}V{f(ftop + 176)}H{fx - 8}Z"/>')
add(f'<path class="ln fall" d="{falls}"/>')
add(f'<path class="ln faint" d="M{fx - 30} {f(ftop + 184)}c10-8 20-8 30 0c10-8 20-8 30 0'
    f'M{fx - 20} {f(ftop + 194)}c8-6 14-6 20 0c6-6 14-6 20 0"/>')
add('<g class="fog"><path class="ln mist m2" d="M-40 772H240M330 776H880M960 770H1290M1370 774H1700"/></g>')

# 前景崖: the cliff in the left foreground with pines and a pavilion on its ledge
cy_ = range_of("cliff", WATER + 10, [(70, 270, 90, 1.2), (200, 170, 60)], 6, 31, strata=3, cun=160,
               x0=-20, x1=330, step=6)
for px, sc, rot in ((120, .8, 8), (166, .6, -6), (34, .7, -4)):
    add(f'<use class="ln pine" href="#pn" transform="translate({px} {f(cy_(px) + 4)}) rotate({rot}) scale({sc})"/>')
pvx = 240
add(f'<g class="ln pavilion" transform="translate({pvx} {f(cy_(pvx) + 2)})">'
    '<path class="roof" d="M-32-30C-20-32-12-37 0-46C12-37 20-32 32-30L24-26H-24Z"/>'
    '<path d="M-32-30C-20-32-12-37 0-46C12-37 20-32 32-30L36-34M-32-30L-36-34M-24-26H24M0-46V-52'
    'M-17-26V0M17-26V0M-21-9H21M-21-5H21M-26 0H26"/></g>')

# ------------------------------------------------------------------ water
add('<g class="water">')
add(f'<path class="watermass" d="M-20 {WATER}H{W + 20}V{H + 10}H-20Z"/>')
add(f'<path class="ln shore" d="M-20 {WATER}H{W + 20}"/>')
ripples = []
r = random.Random(51)
y = WATER + 8
while y < H:
    x = r.uniform(-40, 0)
    while x < W:
        ln = r.uniform(18, 90) * (1 + (y - WATER) / 160)
        if r.random() < .62:
            ripples.append(f"M{f(x)} {f(y)}h{f(ln)}")
        x += ln + r.uniform(14, 60)
    y += max(5, 15 - (y - WATER) / 14)
add(f'<path class="ln ripple" d="{"".join(ripples)}"/>')
# the summit's reflection, broken by the water
refl = "".join(f"M{f(566 - w)} {f(WATER + 12 + k * 11)}h{f(w * 2 * r.uniform(.5, .9))}"
               for k, w in enumerate((60, 50, 38, 28, 20, 12)))
add(f'<path class="ln faint" d="{refl}"/>')
add("</g>")

svg = (f'<svg class="shanhai" viewBox="0 0 {W} {H}" preserveAspectRatio="xMidYMid slice" '
       'xmlns="http://www.w3.org/2000/svg" focusable="false">'
       f'<defs>{"".join(defs)}</defs>{"".join(out)}</svg>')
target = Path(__file__).with_name("shanhai.svg")
target.write_text(svg + "\n", encoding="utf-8")
print(f"wrote {target.name}: {len(svg) / 1024:.1f} KiB")
