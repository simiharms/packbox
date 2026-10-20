"""writes orderportal/templates/printroom_svg.html: the hand-drawn sketch of the print room for "Our workflow".

Hand-drawn look: every line is a slightly bowed stroke drawn twice with small random offsets and overshoot (seeded,
so the drawing is reproducible), bodies hatched, labels in a handwriting font stack. Colours come from CSS classes
(portal.css, .sketch ...), so the sketch follows the navy / light theme.

    python portal/tools/make_sketch.py
"""
from __future__ import annotations

import math
import random
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "orderportal" / "templates" / "printroom_svg.html"
rnd = random.Random(5600)
W, H = 1120, 700


def j(a=1.6):
    return rnd.uniform(-a, a)


def line(x1, y1, x2, y2, cls="ink", passes=2, bow=1.8):
    out = []
    for k in range(passes):
        L = math.hypot(x2 - x1, y2 - y1) or 1
        ox, oy = (x2 - x1) / L, (y2 - y1) / L
        over = rnd.uniform(1, 4)
        a = (x1 - ox * over + j(), y1 - oy * over + j())
        b = (x2 + ox * over + j(), y2 + oy * over + j())
        mx, my = (a[0] + b[0]) / 2 - oy * rnd.uniform(-bow, bow) * (1 + L / 300), (a[1] + b[1]) / 2 + ox * rnd.uniform(-bow, bow) * (1 + L / 300)
        out.append(f'<path class="{cls}{" thin" if k else ""}" d="M{a[0]:.1f} {a[1]:.1f} Q{mx:.1f} {my:.1f} {b[0]:.1f} {b[1]:.1f}"/>')
    return "\n".join(out)


def rect(x, y, w, h, cls="ink", fill=None, hatch=False, passes=2):
    out = []
    if fill:
        out.append(f'<path class="{fill}" d="M{x + j():.1f} {y + j():.1f} L{x + w + j():.1f} {y + j():.1f} '
                   f'L{x + w + j():.1f} {y + h + j():.1f} L{x + j():.1f} {y + h + j():.1f} Z"/>')
    if hatch:
        step = 11
        for t in range(int(-h), int(w), step):
            x1, y1 = x + max(t, 0), y + max(0, -t)
            x2 = x + min(t + h, w)
            y2 = y + min(h, w - t)
            if x2 > x1 + 3:
                out.append(f'<path class="hatch" d="M{x1 + j(.8):.1f} {y1 + j(.8):.1f} L{x2 + j(.8):.1f} {y2 + j(.8):.1f}"/>')
    for (a, b, c, d) in ((x, y, x + w, y), (x + w, y, x + w, y + h), (x + w, y + h, x, y + h), (x, y + h, x, y)):
        out.append(line(a, b, c, d, cls, passes))
    return "\n".join(out)


def circle(cx, cy, r, cls="ink"):
    pts = []
    n = 26
    s = rnd.uniform(0, 6.28)
    for k in range(n + 3):
        a = s + 2 * math.pi * k / n
        rr = r + j(1.2)
        pts.append(f"{cx + rr * math.cos(a):.1f} {cy + rr * math.sin(a):.1f}")
    return f'<path class="{cls}" d="M{pts[0]} L' + " L".join(pts[1:]) + '"/>'


def text(x, y, s, cls="", anchor="middle", rot=None):
    r = f' transform="rotate({rot} {x} {y})"' if rot else ""
    return f'<text x="{x}" y="{y}" text-anchor="{anchor}" class="{cls}"{r}>{s}</text>'


def num(n, x, y):
    return (f'<g class="num" aria-hidden="true"><circle cx="{x}" cy="{y}" r="15"/>'
            f'<text x="{x}" y="{y + 5}" text-anchor="middle">{n}</text></g>')


def build_unit(x, y, label, mat):
    cls = "fill-pa12" if mat == "PA12" else "fill-tpu"
    out = [rect(x, y, 86, 70, "ink", fill=cls)]
    out.append(rect(x + 14, y + 12, 58, 40, "ink thin", passes=1))           # the build chamber
    for cx in (x + 10, x + 76):                                             # wheels
        out.append(circle(cx, y + 80, 6))
    out.append(text(x + 43, y + 104, label, "small"))
    out.append(text(x + 43, y + 120, mat, f"small {mat.lower()}"))
    return "\n".join(out)


def main():
    S = []
    S.append(f'<svg class="sketch" viewBox="0 0 {W} {H}" role="img" aria-labelledby="sk-t sk-d" xmlns="http://www.w3.org/2000/svg">')
    S.append('<title id="sk-t">Sketch of our 3D printing room</title>')
    S.append('<desc id="sk-d">Top view of the print room: the office desk where orders are checked and packed with '
             'knapsack, one HP Jet Fusion 5600 printer, three build units (two for PA12, one for TPU) in the cooling '
             'bay, a processing station for PA12 and one for TPU, the quality desk and the shelf for ready parts. A '
             'dashed path with the numbers 1 to 9 shows the journey of an order.</desc>')
    S.append('<defs><marker id="arr" viewBox="0 0 10 10" refX="7" refY="5" markerWidth="7" markerHeight="7" '
             'orient="auto-start-reverse"><path class="arrowhead" d="M0 0 L10 5 L0 10 z"/></marker></defs>')
    # room
    S.append(rect(30, 30, W - 60, H - 60, "ink", passes=2))
    S.append(line(30, 30, W - 30, 30, "ink", 1))
    # door (bottom left) and window marks
    S.append(f'<path class="ink thin" d="M70 {H - 30} Q70 {H - 95} 130 {H - 95}"/>')
    S.append(text(100, H - 40, "door", "small"))
    S.append(text(W / 2, 62, "our print room (top view, not to scale)", "small"))
    # office desk with PC (knapsack)
    S.append(rect(60, 90, 220, 120, "ink", hatch=False))
    S.append(rect(90, 110, 70, 46, "ink thin", passes=1))                    # monitor
    S.append(line(125, 156, 125, 172, "ink thin", 1))
    S.append(rect(175, 120, 80, 30, "ink thin", passes=1))                   # keyboard
    S.append(text(170, 196, "office desk · PC with knapsack"))
    S.append(text(170, 232, "orders · check · packing", "small"))
    # printer
    S.append(rect(390, 110, 290, 190, "ink", hatch=True))
    S.append(rect(430, 150, 110, 110, "ink", fill="fill-pa12"))              # the build unit inside
    S.append(text(485, 205, "BU in", "small"))
    S.append(rect(570, 140, 80, 34, "ink thin", passes=1))                   # control screen
    S.append(text(535, 330, "HP Jet Fusion 5600", "big"))
    S.append(text(535, 352, "one printer for PA12 and TPU", "small"))
    # cooling bay with three build units
    S.append(rect(340, 410, 400, 170, "ink thin", passes=1))
    S.append(text(540, 432, "cooling bay · build units", "small"))
    S.append(build_unit(370, 450, "BU 1", "PA12"))
    S.append(build_unit(497, 450, "BU 2", "PA12"))
    S.append(build_unit(624, 450, "BU 3", "TPU"))
    # processing stations
    S.append(rect(800, 90, 260, 150, "ink", fill="fill-pa12"))
    S.append(rect(820, 110, 100, 70, "ink thin", passes=1))
    S.append(text(870, 152, "unpack", "small"))
    S.append(rect(940, 110, 100, 70, "ink thin", passes=1))
    S.append(text(990, 152, "bead blast", "small"))
    S.append(text(930, 214, "processing station PA12", "pa12"))
    S.append(text(930, 262, "dyeing · vapor smoothing", "small"))
    S.append(rect(800, 300, 260, 140, "ink", fill="fill-tpu"))
    S.append(rect(820, 320, 100, 66, "ink thin", passes=1))
    S.append(text(870, 360, "unpack", "small"))
    S.append(rect(940, 320, 100, 66, "ink thin", passes=1))
    S.append(text(990, 360, "clean", "small"))
    S.append(text(930, 420, "processing station TPU", "tpu"))
    S.append(text(930, 462, "vapor smoothing", "small"))
    # QM desk and shelf
    S.append(rect(800, 500, 150, 100, "ink"))
    S.append(circle(840, 540, 16))                                             # magnifier
    S.append(line(851, 552, 866, 568, "ink"))
    S.append(line(890, 530, 930, 575, "ink thin", 1))                         # caliper
    S.append(line(890, 530, 905, 527, "ink thin", 1))
    S.append(text(875, 625, "QM desk"))
    S.append(rect(980, 500, 80, 120, "ink"))
    for yy in (530, 560, 590):
        S.append(line(985, yy, 1055, yy, "ink thin", 1))
    S.append(text(1020, 645, "ready / ship", "small"))
    # journey path
    pts = [(170, 260), (330, 230), (390, 205), (372, 388), (765, 388), (800, 170), (800, 370), (875, 480), (1020, 480)]
    d = f"M{pts[0][0]} {pts[0][1]} " + " ".join(f"Q{(a[0] + b[0]) / 2 + j(14):.0f} {(a[1] + b[1]) / 2 + j(14):.0f} {b[0]} {b[1]}"
                                               for a, b in zip(pts, pts[1:]))
    S.append(f'<path class="path" d="M140 {H - 110} Q120 330 170 260" marker-end="url(#arr)"/>')
    S.append(f'<path class="path" d="{d}" marker-end="url(#arr)"/>')
    marks = [(1, 120, H - 130), (2, 300, 140), (3, 300, 255), (4, 375, 160), (5, 690, 120), (6, 760, 470),
             (7, 780, 260), (8, 790, 520), (9, 1085, 480)]
    for n, x, y in marks:
        S.append(num(n, x, y))
    S.append("</svg>")
    OUT.write_text("{# generated by portal/tools/make_sketch.py - edit the script, not this file #}\n" + "\n".join(S) + "\n")
    print("wrote", OUT)


if __name__ == "__main__":
    main()
