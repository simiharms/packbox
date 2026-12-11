"""
knapsack_report - the PDF reports of a packed build (knapsack 7).

    write_report_pdf(summary, placed, unplaced, templates, settings, path, audit=None, title=None, meta=None) -> path
    write_part_report_pdf(summary, placed, unplaced, templates, settings, path, audit=None, title=None, parts=None)
    write_measure_csv(summary, placed, unplaced, templates, settings, path, title=None, parts=None)
    (the consumer reports: knapsack_report_consumer.write_consumer_reports)

A4 portrait, matplotlib only (Agg canvas + PdfPages, no pyplot state). The build report for the operator, in this order:
  overview         the build ID, key numbers, the iso view coloured by consumer (code letters, textures for consumers
                   9-24) with the numbered issue markers best seen from this side, the consumer legend, copies not
                   placed and the contents with the print range of the unpacking set
  issues           the top and front views with their markers (height ticks for fused-area jumps), overflow views and
                   zoomed crops of crowded spots, then the numbered issue list (knapsack_report_marks: every issue
                   with a position has one numbered marker with an arrow; severity colours FAIL / WARN / CHECK)
  unpacking        the nested copies in the engine's take-apart order: a picture with the way out, the host chain, the
                   direction in the box and in the host's own frame; the small-parts cage and its contents
  fused area       area per height against the knapsack default limits (HP gives no number; K24) with the numbered
                   spots of the height issues and a strip of the front view under the chart (where the parts sit)
  sorting          one checklist page per consumer, then the unassigned files: picture, part, volume, size, height
  checklists       range, quantity, a tick box per copy, cavity / cage hints (print for unpacking)
  technical pages  setup (with the values knapsack 7 fixes) and the build views by consumer, parts (consumer code,
                   volume, tilt, the packer's turn about Z, rule terms), families, nested parts, print-risk areas,
                   rule audit, rule hierarchy and conflicts, holistic layout, pre-slice checklist
The logo slot (logo_path: meta['logo'], KNAPSACK_LOGO, ~/.knapsack7/branding/logo.png, <app>/branding/logo.png) is
in every page header and on the overview; without a logo the header names the company (meta['company']) if set.

The part reports (write_part_report_pdf, <stem>_parts.pdf) are a second PDF for the shop floor: a cover with the part
types and the coordinate frame, then one section per part type - where each copy is (top and front view of the build
with this part's copies numbered, a table of centres, ranges and layers, the operator's tilt), the settings used
(quantity, grouping, orientation), the warnings that concern the part per copy (audit rows by their 'copies' list,
print-risk terms, close gaps, nesting, jumps in its height range) and a measurement sheet (designed L / W / H along the
build axis, hole diameters, datum distances, an empty box per copy). write_measure_csv writes the same rows as
<stem>_measure.csv.

Every key the engine adds to the summary is optional: a missing key gives "-" or a note, never an error. The report
also works for empty jobs, unplaced-only jobs and jobs restored from disk (summary only). A section of the build
report that fails anyway is replaced by a short note on its page (and logged), so the rest of the report is still
written. (The consumer reports never do that: a failing consumer report is dropped, knapsack_report_consumer.)

The build views come from a small z-buffer rasteriser (numpy) instead of mplot3d: correct occlusion between parts,
outlines and creases like the app's edge mode, and one image per view instead of one vector path per triangle.
"""
from __future__ import annotations

import logging
import math
import os
import re
import time
import warnings
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import matplotlib
from matplotlib.figure import Figure
from matplotlib.backends.backend_pdf import PdfPages
from matplotlib.font_manager import FontProperties, findfont
from matplotlib.patches import FancyBboxPatch, Rectangle
from matplotlib.textpath import TextToPath
from scipy.spatial.transform import Rotation as Rot

import knapsack_rules as rb
from knapsack_geom import area_profile

log = logging.getLogger("knapsack.report")

# =========================================================================== look (tokens of web/style.css)
INK, MUTED, LINE, GRID, CHIP = "#1d2330", "#6b7280", "#e3e5ea", "#e9ebef", "#eef0f4"
ACCENT, ACCENT_SOFT, SERIES_BASE = "#0b7bd8", "#e6f2fc", "#7c8594"
OK, OK_SOFT, WARN, WARN_SOFT = "#15803d", "#e3f6ea", "#b45309", "#fef3e2"
FAIL, FAIL_SOFT = "#b91c1c", "#fde8e8"              # the app has no "failed" state; the report needs one
AMBIG, AMBIG_SOFT = "#6d28d9", "#efe9fd"
FLOOR_RGB = (0.937, 0.945, 0.957)                   # build platform in the views
UNASSIGNED_HEX = "#9b9b9b"                          # consumer colour of a file without a readable name (--consumer-none)
CAGE_RGB = (0.78, 0.80, 0.84)                       # the small-parts cage keeps a neutral colour in consumer views
STATUS_STYLE = {"PASS": (OK, OK_SOFT), "WARN": (WARN, WARN_SOFT), "FAIL": (FAIL, FAIL_SOFT),
                "ERROR": ("#7f1d1d", FAIL_SOFT), "AMBIG": (AMBIG, AMBIG_SOFT), "INFO": (MUTED, CHIP)}
STATUS_RANK = {"ERROR": 5, "FAIL": 4, "WARN": 3, "AMBIG": 2, "PASS": 1, "INFO": 0}
FONT_FAMILIES = ("Inter", "Segoe UI", "Roboto", "Helvetica Neue", "Helvetica", "Arial", "Liberation Sans", "DejaVu Sans")

# =========================================================================== page geometry (mm, y downwards)
PAGE_W, PAGE_H = 210.0, 297.0
MX = 16.0                                           # left / right margin
CW = PAGE_W - 2 * MX                                # content width
TOP, BOTTOM = 25.0, 279.0                           # content area
PT = 25.4 / 72.0                                    # mm per point
VIEW_DPI = 190                                      # build views (rendered at 2x and averaged down)
LAYER_MM = 0.08                                     # MJF layer thickness, for the build-time hint (knapsack default)
ONSET_MM, ONSET_X = 3.0, 1.0                        # start / finish small: first / last 3 mm <= 1 x the reference area


# =========================================================================== small helpers
def _taper_window(v, span):
    """an engine jump violation at the build's onset or end: kind 'taper', or (older engines, which pad the profile
    with empty powder) a k mm window whose centre lies within k/2 of the first or last fused slice. span = (bottom of
    the first, top of the last fused slice, slice height) or None."""
    kind = str(v.get("kind", "")).lower()
    if kind == "taper":
        return True
    if span is None or kind not in ("1mm", "5mm"):
        return False
    z0, z1, dz = span
    h = (1.0 if kind == "1mm" else 5.0) / 2.0
    return v["z_mm"] < z0 + h - dz / 2 or v["z_mm"] > z1 - h - dz / 2


def _num(v):
    """float or None (also for strings like "12.5", inf / nan -> None)"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _f(v, nd=1, unit="", none="-"):
    x = _num(v)
    if x is None:
        return none
    s = f"{x:,.{nd}f}".replace(",", " ")
    return f"{s} {unit}".rstrip() if unit else s


def _pct(v, nd=1, none="-"):
    x = _num(v)
    return none if x is None else f"{100 * x:.{nd}f} %"


def _relax_searched(summ):
    """a relaxed search ran (summary relaxed_search steps): a step given up at the run-time target (stopped_by: its
    decode did not end, its layout was dropped) searched nothing to the end, as the audit's relax_tol counts it"""
    steps = _d(summ, "relaxed_search", "steps")
    return isinstance(steps, list) and any(isinstance(x, dict) and not x.get("stopped_by") for x in steps)


def _d(obj, *keys, default=None):
    """nested dict lookup that never raises"""
    for k in keys:
        if isinstance(obj, dict):
            obj = obj.get(k)
        elif isinstance(obj, (list, tuple)) and isinstance(k, int) and -len(obj) <= k < len(obj):
            obj = obj[k]
        else:
            return default
        if obj is None:
            return default
    return obj


def _rgb(c, fallback=(0.6, 0.62, 0.66)):
    """'#rrggbb', [r, g, b] (0..1 or 0..255) -> (r, g, b) floats"""
    try:
        if isinstance(c, str):
            s = c.strip().lstrip("#")
            if len(s) == 3:
                s = "".join(ch * 2 for ch in s)
            return tuple(int(s[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
        v = [float(x) for x in list(c)[:3]]
        if len(v) == 3:
            return tuple(x / 255.0 for x in v) if max(v) > 1.0 else tuple(v)
    except (TypeError, ValueError):
        pass
    return fallback


def _short_list(names, n=6):
    names = [str(x) for x in names]
    return ", ".join(names[:n]) + (f" (+{len(names) - n})" if len(names) > n else "")


def _vec(v, nd=2):
    try:
        return "[" + ", ".join(f"{float(x):.{nd}g}" for x in v) + "]"
    except (TypeError, ValueError):
        return str(v)


# =========================================================================== typography
class _Type:
    """font choice (the app's system-ui stack where available) and text measurement for wrapping"""

    def __init__(self):
        self.family = "DejaVu Sans"
        for fam in FONT_FAMILIES:
            try:
                findfont(FontProperties(family=fam), fallback_to_default=False)
                self.family = fam
                break
            except Exception:
                continue
        path = findfont(FontProperties(family=self.family))
        # a second family for the glyphs the first one lacks (Inter has no ✕): matplotlib falls back per glyph
        self.families = [self.family] + (["DejaVu Sans"] if self.family != "DejaVu Sans" else [])
        self.fonttype = 42 if path.lower().endswith((".ttf", ".ttc")) else 3   # CFF (.otf) fonts embed as Type 3
        self.semibold = "semibold"
        try:                                            # families without a semibold face use bold
            findfont(FontProperties(family=self.family, weight="semibold"), fallback_to_default=False)
            if findfont(FontProperties(family=self.family, weight="semibold")) == path:
                self.semibold = "bold"
        except Exception:
            self.semibold = "bold"
        self._tp = TextToPath()
        self._props = {}
        self._w = {}

    def prop(self, size, weight="normal"):
        k = (size, weight)
        if k not in self._props:
            self._props[k] = FontProperties(family=self.family, size=size, weight=weight)
        return self._props[k]

    def width(self, s, size, weight="normal"):
        """width of a string in mm"""
        k = (s, size, weight)
        w = self._w.get(k)
        if w is None:
            try:
                with warnings.catch_warnings():         # a glyph of the fallback family (✕) is measured in the first
                    warnings.simplefilter("ignore")
                    w = self._tp.get_text_width_height_descent(s, self.prop(size, weight), ismath=False)[0] * PT
            except Exception:
                w = 0.55 * size * PT * len(s)
            self._w[k] = w
        return w

    def wrap(self, text, width, size, weight="normal"):
        """greedy word wrap to a width in mm; words longer than a line are broken"""
        out = []
        sp = self.width(" ", size, weight)
        for para in str(text).split("\n"):
            words = para.split(" ")
            line, lw = "", 0.0
            for w in words:
                ww = self.width(w, size, weight)
                if ww > width:                          # break a long token (file names, ids)
                    if line:
                        out.append(line); line, lw = "", 0.0
                    chunk = ""
                    for ch in w:
                        if self.width(chunk + ch, size, weight) > width and chunk:
                            out.append(chunk); chunk = ""
                        chunk += ch
                    line, lw = chunk, self.width(chunk, size, weight)
                    continue
                if line and lw + sp + ww > width:
                    out.append(line); line, lw = w, ww
                else:
                    line, lw = (line + " " + w, lw + sp + ww) if line else (w, ww)
            out.append(line)
        return out


# =========================================================================== pages and flow
class _Page:
    def __init__(self, doc, title=None, kicker=None):
        self.doc, self.ty = doc, doc.ty
        self.fig = Figure(figsize=(PAGE_W / 25.4, PAGE_H / 25.4))
        ax = self.ax = self.fig.add_axes([0, 0, 1, 1])
        ax.set_xlim(0, PAGE_W); ax.set_ylim(PAGE_H, 0); ax.set_axis_off()
        self.y = TOP
        if title:
            self.heading(title, kicker)

    # ---- primitives (mm, y downwards, text on its baseline)
    def text(self, x, y, s, size=8.0, weight="normal", color=INK, ha="left", va="baseline", **kw):
        return self.ax.text(x, y, str(s), fontsize=size, fontweight=weight, color=color, ha=ha, va=va,
                            parse_math=False, fontfamily=self.ty.families, **kw)

    def para(self, x, y, width, s, size=8.0, weight="normal", color=INK, lh=1.38, max_lines=None):
        """wrapped text from baseline y; returns the y below the last line"""
        lines = self.ty.wrap(s, width, size, weight)
        if max_lines and len(lines) > max_lines:
            lines = lines[:max_lines]
            lines[-1] = lines[-1].rstrip() + " ..."
        step = size * PT * lh
        for i, ln in enumerate(lines):
            self.text(x, y + i * step, ln, size, weight, color)
        return y + len(lines) * step

    def intro(self, s, size=7.6, color=MUTED, gap=2.5):
        """paragraph across the content width from the cursor; moves the cursor below it"""
        self.y = self.para(MX, self.y + size * PT, CW, s, size, color=color) + gap

    def rect(self, x, y, w, h, fc="none", ec="none", lw=0.6, r=0.0, z=0):
        if r > 0:
            p = FancyBboxPatch((x, y), w, h, boxstyle=f"round,pad=0,rounding_size={r}", fc=fc, ec=ec, lw=lw, zorder=z)
        else:
            p = Rectangle((x, y), w, h, fc=fc, ec=ec, lw=lw, zorder=z)
        self.ax.add_patch(p)
        return p

    def hline(self, x0, x1, y, color=LINE, lw=0.6):
        self.ax.plot([x0, x1], [y, y], color=color, lw=lw, solid_capstyle="butt")

    def axes(self, x, y, w, h):
        """a matplotlib Axes on the rectangle (mm) - for charts and images"""
        return self.fig.add_axes([x / PAGE_W, 1 - (y + h) / PAGE_H, w / PAGE_W, h / PAGE_H])

    # ---- building blocks
    def heading(self, title, kicker=None):
        self.doc.log.append(str(title))
        if kicker:
            self.text(MX, self.y + 2.0, kicker.upper(), 7.0, self.ty.semibold, ACCENT)
            self.y += 4.5
        self.text(MX, self.y + 6.0, title, 17, "bold", INK)
        self.y += 12.0

    def h2(self, title, note=None):
        self.doc.log.append(str(title))
        self.y += 2.5
        self.text(MX, self.y + 3.2, title, 10.5, "bold", INK)
        if note:
            self.text(MX + self.ty.width(title, 10.5, "bold") + 3.0, self.y + 3.2, note, 7.2, "normal", MUTED)
        self.y += 6.5

    def badge(self, x, y, s, status=None, fg=None, bg=None, size=6.4):
        """status pill with its word (colour is never the only channel); (x, y) = left baseline; returns width"""
        fg0, bg0 = STATUS_STYLE.get(str(status).upper(), (MUTED, CHIP))
        fg, bg = fg or fg0, bg or bg0
        w = self.ty.width(s, size, self.ty.semibold) + 3.2
        h = size * PT * 1.55
        self.rect(x, y - h * 0.74, w, h, fc=bg, r=h / 2.2, z=1)
        self.text(x + 1.6, y, s, size, self.ty.semibold, fg, zorder=2)
        return w

    def swatch(self, x, y, rgb, s=2.6):
        self.rect(x, y - s * 0.85, s, s, fc=rgb, ec=(0, 0, 0, 0.18), lw=0.4, r=0.5, z=1)

    def note_box(self, s, status="INFO", size=7.6):
        fg, bg = STATUS_STYLE.get(status, (MUTED, CHIP))
        lines = self.ty.wrap(s, CW - 8, size)
        h = len(lines) * size * PT * 1.38 + 4.6
        self.rect(MX, self.y, CW, h, fc=bg, r=1.6)
        self.rect(MX, self.y, 1.1, h, fc=fg)
        self.para(MX + 4.0, self.y + 2.3 + size * PT, CW - 8, s, size, color=INK)
        self.y += h + 3.0


class _Doc:
    def __init__(self, job_name, footer_left, label="build report", logo=None, company=None):
        self.ty = _Type()
        self.label = label                              # header: 'knapsack  ·  <label>' (or the company name)
        self.pages = []
        self.job_name = job_name
        self.footer_left = footer_left
        self.toc = []                                   # (section, page index)
        self.cont = None
        self.log = []                                   # page titles and headings, in order (tests, diagnostics)
        self.logo = _logo_image(logo)                   # RGBA array or None (logo_path)
        self.company = str(company or "").strip()
        self.placeholder = os.environ.get("KNAPSACK_LOGO_PLACEHOLDER") == "1" and self.logo is None

    def page(self, title=None, kicker=None, section=None, flow=0.0):
        """a new page with its heading; with flow > 0 the section starts on the current page instead when that page
        still has flow mm of room (short sections do not leave half-empty pages)"""
        if flow > 0 and self.pages and not getattr(self.cur, "closed", False) and self.cur.y + 14.0 + flow <= BOTTOM:
            p = self.cur
            p.y += 8.0
            p.heading(title, kicker)
            if section:
                self.toc.append((section, len(self.pages)))
            self.cont = (title, kicker)
            return p
        p = _Page(self, title, kicker)
        self.pages.append(p)
        if section:
            self.toc.append((section, len(self.pages)))
        self.cont = (title, kicker)
        return p

    @property
    def cur(self):
        return self.pages[-1]

    def need(self, h):
        """room for h mm on the current page, else a continuation page; True when a new page was started"""
        if self.cur.y + h <= BOTTOM:
            return False
        title, kicker = self.cont or ("", None)
        p = _Page(self, (title or "") + " (continued)", kicker)
        self.pages.append(p)
        return True

    def draw_logo(self, page, x, y, h, max_w=45.0, align="left"):
        """the logo h mm high at (x, y) (top-left, or top-right with align 'right'), width by its aspect ratio up to
        max_w; the dashed placeholder with KNAPSACK_LOGO_PLACEHOLDER=1; returns the width drawn (0 without a logo)"""
        if self.logo is not None:
            ih, iw = self.logo.shape[:2]
            w = min(h * iw / max(ih, 1), max_w)
            hh = w * ih / max(iw, 1)
            x0 = x - w if align == "right" else x
            ax = page.axes(x0, y + (h - hh) / 2, w, hh)
            ax.imshow(self.logo, interpolation="antialiased", aspect="auto")
            ax.set_axis_off()
            return w
        if self.placeholder:
            w = min(3.2 * h, max_w)
            x0 = x - w if align == "right" else x
            page.rect(x0, y, w, h, ec=MUTED, lw=0.5, r=min(1.5, h / 4), z=2).set_linestyle((0, (2, 1.5)))
            page.text(x0 + w / 2, y + h / 2 + 1.0, "LOGO", 6.0, "normal", MUTED, ha="center")
            return w
        return 0.0

    def finish(self):
        n = len(self.pages)
        for i, p in enumerate(self.pages, 1):
            p.hline(MX, PAGE_W - MX, 15.0, LINE, 0.6)
            lw = self.draw_logo(p, MX, 4.5, 7.0)
            lx = MX + (lw + 4.0 if lw else 0.0)
            label = getattr(p, "label", None) or self.label
            if self.company and not lw:
                p.text(lx, 12.0, self.company, 7.0, self.ty.semibold, MUTED)
                p.text(lx + self.ty.width(self.company, 7.0, self.ty.semibold), 12.0, f"  ·  {label}", 7.0, "normal", MUTED)
            else:
                p.text(lx, 12.0, f"knapsack  ·  {label}", 7.0, self.ty.semibold, MUTED)
            right = getattr(p, "right", None) or self.job_name        # a page may name more (a checklist: the date)
            nm = right if self.ty.width(right, 7.0) < 110 else self.ty.wrap(right, 105, 7.0)[0] + " ..."
            p.text(PAGE_W - MX, 12.0, nm, 7.0, "normal", MUTED, ha="right")
            p.hline(MX, PAGE_W - MX, 284.5, LINE, 0.6)
            p.text(MX, 289.0, self.footer_left, 6.6, "normal", MUTED)
            p.text(PAGE_W - MX, 289.0, f"Page {i} of {n}", 6.6, self.ty.semibold, MUTED, ha="right")


# =========================================================================== tables
class _Col:
    def __init__(self, key, label, w, align="left", size=None, weight="normal", color=INK):
        self.key, self.label, self.w, self.align = key, label, w, align
        self.size, self.weight, self.color = size, weight, color


def _cell_parts(v):
    """cell value -> dict(text, color, weight, status, swatch)"""
    if isinstance(v, dict):
        return v
    return {"text": "" if v is None else str(v)}


def table(doc, cols, rows, size=7.0, zebra=False, header=True, pad=1.35, tail=0.0):
    """paginated table on the current page flow. A row is a dict {col key: value or cell dict}; row options:
    _bg (fill), _span (key whose cell spans to the right end), _rule (separator colour), _top (extra space).
    tail: room (mm) of what follows the table (a legend): the last row keeps it on its page."""
    ty = doc.ty
    lh = size * PT * 1.36

    def draw_header():
        p = doc.cur
        x = MX
        for c in cols:
            tx = x + (c.w - 1.0 if c.align == "right" else 1.0)
            p.text(tx, p.y + 3.0, c.label, size - 0.6, ty.semibold, MUTED, ha="right" if c.align == "right" else "left")
            x += c.w
        p.y += 4.6
        p.hline(MX, MX + sum(c.w for c in cols), p.y, INK, 0.5)
        p.y += 0.4

    if header:
        doc.need(4.6 + 2 * lh + 2 * pad)
        draw_header()
    for k, row in enumerate(rows):
        span = row.get("_span")
        cells = []
        x = MX
        for i, c in enumerate(cols):
            cp = _cell_parts(row.get(c.key))
            w = c.w
            if span == c.key:
                w = sum(cc.w for cc in cols[i:])
            sz = cp.get("size") or c.size or size
            wt = cp.get("weight") or c.weight
            inner = w - 2.0 - (3.6 if cp.get("swatch") is not None else 0.0)
            if cp.get("status"):
                inner -= ty.width(cp["status"], size - 0.6, ty.semibold) + 4.6
            lines = ty.wrap(cp.get("text", ""), max(inner, 4.0), sz, wt) if cp.get("text", "") != "" else []
            cells.append((c, cp, x, w, lines, sz, wt, "left" if span == c.key else c.align))
            x += w
            if span == c.key:
                break
        n = max([len(cl[4]) for cl in cells] + [1])
        h = n * lh + 2 * pad + row.get("_top", 0.0)
        if doc.need(h + (tail if k == len(rows) - 1 else 0.0)) and header:
            draw_header()
        p = doc.cur
        y0 = p.y + row.get("_top", 0.0)
        if row.get("_bg") or (zebra and k % 2 == 1):
            p.rect(MX, y0, sum(c.w for c in cols), h - row.get("_top", 0.0), fc=row.get("_bg") or "#f7f8fa")
        for c, cp, x, w, lines, sz, wt, align in cells:
            tx = x + 1.0
            base = y0 + pad + sz * PT * 0.98
            if cp.get("swatch") is not None:
                p.swatch(tx, base, cp["swatch"])
                tx += 3.6
            if cp.get("status"):
                tx += p.badge(tx, base, cp["status"], cp["status"], size=size - 0.6) + 1.4
            if "tick" in cp:
                _tick(p, x + (w - 3.4) / 2, base, cp["tick"])
            for j, ln in enumerate(lines):
                if align == "right":
                    p.text(x + w - 1.0, base + j * lh, ln, sz, wt, cp.get("color", c.color), ha="right")
                else:
                    p.text(tx, base + j * lh, ln, sz, wt, cp.get("color", c.color))
        p.y = y0 + h - row.get("_top", 0.0)
        p.hline(MX, MX + sum(c.w for c in cols), p.y, row.get("_rule", LINE), 0.4)


def kv_list(page, x, y, w, items, size=7.8, key_w=34.0):
    """two-column key / value list; returns the y below it"""
    lh = size * PT * 1.38
    for k, v in items:
        lines = page.ty.wrap(str(v), w - key_w, size)
        page.text(x, y + size * PT, k, size, "normal", MUTED)
        for j, ln in enumerate(lines):
            page.text(x + key_w, y + size * PT + j * lh, ln, size, "normal", INK)
        y += max(1, len(lines)) * lh + 1.6
    return y


def tile(page, x, y, w, h, label, value, sub=None, status=None, status_text=None):
    page.rect(x, y, w, h, fc="#f7f8fa", ec=LINE, lw=0.5, r=1.8)
    page.text(x + 3.0, y + 5.0, label, 6.8, page.ty.semibold, MUTED)
    vs = 15.0 if page.ty.width(str(value), 15.0, "bold") < w - 6 else 11.5
    page.text(x + 3.0, y + 13.2, value, vs, "bold", INK)
    yy = y + 18.4
    if status_text:
        page.badge(x + 3.0, yy, status_text, status, size=6.0)
        yy += 4.0
    if sub:
        page.para(x + 3.0, yy, w - 6.0, sub, 6.3, color=MUTED, max_lines=2)


def _style_axes(ax, size=6.6):
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(LINE); ax.spines[s].set_linewidth(0.6)
    ax.tick_params(colors=MUTED, labelsize=size, length=2.5, width=0.6)
    ax.grid(True, color=GRID, lw=0.5)
    ax.set_axisbelow(True)
    ax.set_facecolor("none")


# =========================================================================== the job, normalised
class _Cfg:
    """build settings from a Settings object, a dict or summary['settings'] (in that order)"""

    def __init__(self, settings, summary):
        st = _d(summary, "settings", default={})
        d = dict(st) if isinstance(st, dict) else {}        # a malformed summary['settings'] is no settings
        if isinstance(settings, dict):
            d.update(settings)
            settings = None
        self.obj, self.d = settings, d

    def get(self, key, default=None):
        v = getattr(self.obj, key, None) if self.obj is not None else None
        if v is None:
            v = self.d.get(key)
        return default if v is None else v

    def ns(self):
        """an object for the rule-book functions (they read settings attributes)"""
        if self.obj is not None:
            return self.obj
        return SimpleNamespace(**self.d)


class _Job:
    def __init__(self, summary, placed, unplaced, templates, settings, title, path, by="parts"):
        self.s = summary if isinstance(summary, dict) else {}
        self.by = by                                    # the views' colours: 'parts' (part types) or 'consumer'
        self.cfg = _Cfg(settings, self.s)
        self.sns = self.cfg.ns()
        self.placed = [p for p in (placed or []) if hasattr(p, "template") and hasattr(p, "R")]
        tl = [t for t in (templates or []) if hasattr(t, "name")]
        for p in self.placed:
            if all(p.template is not t for t in tl):
                tl.append(p.template)
        self.templates = tl
        self.unplaced = []                              # names
        for u in unplaced or []:
            if isinstance(u, (tuple, list)) and len(u) == 2 and hasattr(u[0], "name"):
                self.unplaced.append(f"{u[0].name}_{u[1]}")
            elif isinstance(u, str):
                self.unplaced.append(u)
        if not self.unplaced and not unplaced:
            self.unplaced = [str(x) for x in (self.s.get("unplaced") or [])]
        self.unplaced_t = [u for u in (unplaced or []) if isinstance(u, (tuple, list)) and len(u) == 2
                           and hasattr(u[0], "name")]
        name = title or self.s.get("name") or self.s.get("title") or self.s.get("job")
        self.name = str(name) if name else Path(str(path)).stem
        box = self.cfg.get("box", (380.0, 284.0, 380.0))
        try:
            self.box = tuple(float(x) for x in box)[:3]
            if len(self.box) != 3:
                raise ValueError
        except (TypeError, ValueError):
            self.box = (380.0, 284.0, 380.0)
        self.is_cage = lambda t: str(getattr(t, "source", "")) == "(generated cage)"
        self._consumers()
        self._colors()
        # counts
        n_cage = sum(1 for p in self.placed if self.is_cage(p.template))
        self.n_placed = int(_num(self.s.get("placed")) or (len(self.placed) - n_cage)) if (self.s.get("placed") is not None or self.placed) else 0
        req = _num(self.s.get("requested"))
        if req is None:
            req = sum(int(getattr(t, "qty", 0) or 0) for t in self.templates if not self.is_cage(t)) or (self.n_placed + len(self.unplaced))
        self.n_req = int(req)
        hi = [float(p.hi[2]) for p in self.placed if getattr(p, "hi", None) is not None]
        self.height = _num(self.s.get("used_height_mm"))
        if self.height is None:
            self.height = max(hi) if hi else 0.0
        self.density = _num(_d(self.s, "density", "used"))
        if self.density is None and self.placed and self.height > 0:
            vol = sum(abs(float(p.template.mesh.volume)) for p in self.placed)
            self.density = vol / (self.box[0] * self.box[1] * self.height)
        self.min_gap = _num(self.s.get("min_gap_mm"))
        self.J = _num(_d(self.s, "objective", "J"))
        self.profile = self._profile()
        self.jumps = self._jumps()

    # ---- consumers (knapsack 7): from the file names, never from t.info
    def _consumers(self):
        """the consumer table (summary 'consumers' of knapsack_v7.enrich_summary, else knapsack_consumers.consumer_table
        of the templates' file names) and the consumer row of every template (the Unassigned row for a file without a
        readable name, None for the cage)"""
        rows = self.s.get("consumers") if isinstance(self.s.get("consumers"), list) else None
        rows = [r for r in rows or [] if isinstance(r, dict)]
        every = list(self.templates) + [t for t, _ in self.unplaced_t if all(t is not x for x in self.templates)]
        if not rows:
            try:
                import knapsack_consumers as kc
                rows = kc.consumer_table([(t.name, Path(str(getattr(t, "source", "") or t.name)).name)
                                          for t in every if not self.is_cage(t)])
            except Exception as e:
                log.debug("consumer table: %s", e)
                rows = []
        self.consumers = rows
        self.cons_by_key = {r.get("key"): r for r in rows}
        self._cons_rank = {r.get("key"): k for k, r in enumerate(rows)}
        tsum = {str(e.get("name")): e for e in self.s.get("templates") or [] if isinstance(e, dict)}
        self._tsum = tsum
        self._ckey, self._fname = {}, {}
        for t in every:
            self._key_of(t)

    def _key_of(self, t):
        if self.is_cage(t):
            return None
        f = None
        try:
            import knapsack_names as kn
            f = kn.consumer_of(t)
        except Exception:
            f = None
        if f is not None and getattr(t, "source", None):
            self._ckey[id(t)] = f.consumer_key if f.recognised else None
        else:                                           # a summary-only path: the summary's templates
            self._ckey[id(t)] = (self._tsum.get(t.name) or {}).get("consumer")
        self._fname[id(t)] = f
        return self._ckey[id(t)]

    def consumer_key(self, t):
        """the consumer key of a template ('anna muster|100001'), None for Unassigned and for the cage"""
        if t is None or self.is_cage(t):
            return None
        if id(t) not in self._ckey:
            return self._key_of(t)
        return self._ckey.get(id(t))

    def consumer_row(self, t):
        """the consumer table row of a template (None for the cage, or when the table has no row for it)"""
        if t is None or self.is_cage(t):
            return None
        return self.cons_by_key.get(self.consumer_key(t))

    def code_of(self, t):
        r = self.consumer_row(t)
        return r.get("code", "–") if r else ("" if t is not None and self.is_cage(t) else "–")

    def code_rank(self, key):
        """sort rank of a consumer key: the table's order, Unassigned after the named, build-level last"""
        if key == "build":
            return 10 ** 6
        return self._cons_rank.get(key, 10 ** 5)

    def part_label(self, t):
        """what the reports call a part type: the part name of its file name (knapsack_names part_label; for a
        name-like file that could not be read only the safe end of it), the template name without a file name"""
        if t is None:
            return "?"
        if self.is_cage(t):
            return "small-parts cage"
        f = self._fname.get(id(t))
        if f is not None and getattr(t, "source", None):
            lab = f.part_label
            suffix = t.name[len(f.stem):] if f.stem and t.name.startswith(f.stem) and t.name != f.stem else ""
            return (lab + suffix) if lab else t.name
        return t.name

    def label_of(self, p):
        """a copy as the operator report names it: consumer code, part label and copy number ('A bracket 2')"""
        if p is None:
            return "?"
        t = p.template
        code = self.code_of(t)
        return f"{code} {self.part_label(t)} {p.copy}".strip() if code else f"{self.part_label(t)} {p.copy}"

    def texture_of(self, t):
        r = self.consumer_row(t)
        return int(r.get("texture") or 0) if r else 0

    # ---- colours: the app's colours first (summary['templates'] / summary['colors']), else template_colors; the
    # build report colours by consumer (knapsack 7: the consumer table's colour, Unassigned grey, the cage its own)
    def _colors(self):
        self.color = {}
        by_name = {}
        for e in self.s.get("templates") or []:
            if isinstance(e, dict) and e.get("name") and e.get("color") is not None:
                by_name[str(e["name"])] = _rgb(e["color"])
        for k, v in (self.s.get("colors") or {}).items() if isinstance(self.s.get("colors"), dict) else []:
            by_name.setdefault(str(k), _rgb(v))
        palette = _palette()
        for i, t in enumerate(self.templates):
            self.color[id(t)] = by_name.get(t.name, palette[i % len(palette)])
        self.color_by_name = dict(by_name)
        for t in self.templates:
            self.color_by_name.setdefault(t.name, self.color[id(t)])
        if self.by == "consumer":
            for t in self.templates:
                if self.is_cage(t):
                    self.color[id(t)] = by_name.get(t.name, CAGE_RGB)
                    continue
                r = self.consumer_row(t)
                self.color[id(t)] = _rgb(r.get("color")) if r and r.get("color") else _rgb(UNASSIGNED_HEX)
                self.color_by_name[t.name] = self.color[id(t)]

    def color_of(self, t):
        if id(t) not in self.color and self.by == "consumer" and t is not None and not self.is_cage(t):
            r = self.consumer_row(t)
            return _rgb(r.get("color")) if r and r.get("color") else _rgb(UNASSIGNED_HEX)
        return self.color.get(id(t), (0.6, 0.62, 0.66))

    # ---- fused area per height: the engine's profile, else computed from the placements
    def _profile(self):
        cs = self.s.get("cross_section") if isinstance(self.s.get("cross_section"), dict) else {}
        dz = _num(cs.get("dz_mm")) or 1.0
        after = cs.get("after") or cs.get("before")
        if after:
            A = np.array([_num(x) or 0.0 for x in after], float) * 100.0          # cm² -> mm²
            before = np.array([_num(x) or 0.0 for x in cs["before"]], float) * 100.0 if cs.get("before") and cs.get("after") else None
            # the cross-section optimizer: before = the layout after packing, after = the final one
            return dict(dz=dz, A=A, before=before, source="engine", before_label=cs.get("before_label") or "after packing",
                        after_label=cs.get("after_label") or "final")
        if not self.placed:
            return None
        dz, fine = 1.0, 0.25
        nz = int(math.ceil(self.box[2] / dz))
        A = np.zeros(nz)
        cache = {}
        for p in self.placed:
            key = (id(p.template), np.round(np.asarray(p.R, float), 4).tobytes())
            if key not in cache:
                try:
                    cache[key] = area_profile(p.template.mesh, np.asarray(p.R, float), fine)
                except Exception:
                    cache[key] = np.zeros(0)
            prof = cache[key]
            zs = (np.arange(nz) + 0.5) * dz - float(p.lo[2])
            j = np.floor(zs / fine).astype(int)
            ok = (j >= 0) & (j < len(prof))
            A[ok] += prof[j[ok]]
        return dict(dz=dz, A=A, before=None, source="report")

    def jump_limits(self):
        """(L1, L5, PX) of P-JUMPS (K24, knapsack defaults - HP gives no number): the engine's report, else the
        settings jump_1mm (+0.10 in the Fast profile), jump_5mm, peak_x"""
        eng = self.s.get("jumps") if isinstance(self.s.get("jumps"), dict) else {}
        fast = str(self.cfg.get("print_profile", "balanced")).lower() == "fast"
        L1 = _num(eng.get("limit_1mm")) or (_num(self.cfg.get("jump_1mm")) or 0.40) + (0.10 if fast else 0.0)
        L5 = _num(eng.get("limit_5mm")) or _num(self.cfg.get("jump_5mm")) or 0.25
        PX = _num(eng.get("limit_peak")) or _num(self.cfg.get("peak_x")) or 1.5
        return L1, L5, PX

    def area_ref(self):
        """reference area of the job in mm2 (the parts' volume over the compact height of the engine's pre-pack:
        summary jumps / scarcity area_ref_cm2), None if not reported (then the mean of the profile)"""
        for key in ("jumps", "scarcity"):
            v = _num(_d(self.s, key, "area_ref_cm2"))
            if v:
                return 100.0 * v
        return None

    def area_peak(self):
        """mm2: the reference of peaks, start and finish (summary jumps / scarcity area_peak_cm2: the larger of the
        reference area and the density target's middle per layer, knapsack 6.3 of 2026-12-07), None if not reported
        (a job packed before: the reference area)"""
        for key in ("jumps", "scarcity"):
            v = _num(_d(self.s, key, "area_peak_cm2"))
            if v:
                return 100.0 * v
        return None

    def _jumps(self):
        """P-JUMPS check of the profile the chart shows, with the rule book's definition (knapsack_audit.profile_jumps,
        which uses knapsack_core.REL_FLOOR like the engine): jumps within 1 mm / 5 mm inside the build (relative to
        the larger area, at least REL_FLOOR x the reference area), peaks (> PX x the reference area), start / finish
        (the first / last 3 mm above 1 x the reference area), near-zero gaps. The windows that reach into the empty
        powder below / above the build are no jumps (the start / finish terms judge them). So tiles, markers and the
        checklist agree with the curves. The engine's windows there (kind 'taper', or in older engines plain 1mm /
        5mm windows touching the first or last fused slice) are kept apart in 'taper'. Without a profile (or without
        knapsack_audit) the engine's figures are used."""
        L1, L5, PX = self.jump_limits()
        eng = self.s.get("jumps") if isinstance(self.s.get("jumps"), dict) else None
        out = dict(limit_1mm=L1, limit_5mm=L5, limit_peak=PX, limit_end=ONSET_X, source="report", rel=None, taper=[],
                   gaps=[], A_ref=self.area_ref(), A_pk=self.area_peak())
        pr = self.profile
        viol, span, m = [], None, None
        if pr is not None and len(pr["A"]) and pr["A"].max() > 0:
            try:
                from knapsack_audit import profile_jumps
                m = profile_jumps(pr["A"], out["A_ref"], L1, L5, PX, dz=pr["dz"], A_pk=out["A_pk"])
            except Exception as e:
                log.debug("jump check of the profile: %s", e)
        if m is not None:
            dz = pr["dz"]
            gaps = [(m["z0"] + run[0] * dz, m["z0"] + (run[-1] + 1) * dz) for run in m["gaps"]]
            viol = list(m["viol"])
            span = (m["z0"], m["z1"], dz)                # bottom of the first, top of the last fused slice
            out.update(rel={"1mm": m["r1"], "5mm": m["r5"]}, gaps=gaps, A_ref=m["A_ref"], A_pk=m.get("A_pk"), span=span[:2], ok=not viol,
                       max_rel_1mm=m["max1"], max_rel_5mm=m["max5"], peak=m["peak"], onset=m["onset"], finish=m["finish"])
        ev, ev_in = [], (eng or {}).get("violations")
        for v in ev_in if isinstance(ev_in, (list, tuple)) else []:
            if isinstance(v, dict) and _num(v.get("z_mm")) is not None:
                e = dict(z_mm=_num(v.get("z_mm")), kind=str(v.get("kind", "")), value=v.get("value"), limit=v.get("limit"))
                (out["taper"] if _taper_window(e, span) else ev).append(e)
        if span is None and eng:                        # no profile to measure: the engine's interior figures
            out["source"] = "engine"
            for k in ("max_rel_1mm", "max_rel_5mm"):
                x = _num(eng.get(k + "_interior"))
                out[k] = x if x is not None else _num(eng.get(k))
            out.update(peak=_num(eng.get("peak_max")), onset=_num(eng.get("onset_max")), finish=_num(eng.get("finish_max")))
            viol = ev
            ok = eng.get("ok_interior", eng.get("ok") if not out["taper"] else None)
            out["ok"] = bool(ok) if ok is not None else not ev
        elif span is None:
            out["ok"] = True
        out["violations"] = sorted(viol, key=lambda v: v["z_mm"])
        return out

    # ---- build settings that several pages use
    def gap_required(self):
        """the build gap, never below 3 mm (K13); every material alike (v4: no TPU gap, K31)"""
        return max(_num(self.cfg.get("gap", 5.0)) or 5.0, 3.0)

    def gap_stats(self):
        """gaps from the placements' nearest distances (the engine's final check, p.gap), each part against its own
        requirement as the audit's INV-gap does: parts outside the small-parts cage their engine requirement (part
        gap, dense gap; never below 3 mm, K13), the cage contents the cage gap. The cage itself is skipped (its
        nearest distance is to its own contents); the parts outside measure their distance to it.
        dict(min_out, min_cage, worst margin) or None when the placements carry no distances."""
        out, cage, worst = [], [], None
        for p in self.placed:
            d = _num(getattr(p, "gap", None))
            if d is None or not np.isfinite(d) or self.is_cage(p.template):
                continue
            if (p.template.info or {}).get("in_cage"):
                req = _num(self.cfg.get("cage_gap", 3.0)) or 3.0
                cage.append(d)
            else:
                req = max(_num(getattr(p, "gap_req", None)) or self.gap_required(), 3.0)
                out.append(d)
            m = d - req
            worst = m if worst is None else min(worst, m)
        if worst is None:
            return None
        return dict(min_out=min(out) if out else None, min_cage=min(cage) if cage else None, worst=worst)

    def density_target(self):
        """(lo, hi, source) of K5 (dense / mechanical jobs: HP56 p16, p19), measured as SmartStream does (HPSS: the
        occupied share of the build volume up to the highest part)"""
        used = list({id(p.template): p.template for p in self.placed}.values()) or self.templates
        dense = any((t.info or {}).get("dense") for t in used)
        mech = False
        for t in used:
            try:
                mech |= rb.part_shares(t, self.sns)["mechanical"] >= 0.5
            except Exception:
                pass
        return (0.08, 0.10, "HP56 p16, p19") if (dense or mech) else (0.08, 0.12, "HP56 p5")

    def relaxed(self):
        """parts whose copies took a relaxed orientation (summary relaxed_orientation: they fit in no orientation
        within the quality tolerance of the rule-book best)"""
        r = self.s.get("relaxed_orientation")
        return [str(x) for x in r] if isinstance(r, (list, tuple)) else []

    def printer(self):
        for name, dims in rb.BOX_PRESETS.items():
            if np.allclose(dims, self.box, atol=0.5):
                return re.sub(r"\s*\(.*\)$", "", name)
        return "custom box"


def _palette():
    try:
        import knapsack_core as pc                       # lazy: knapsack_core may import this module
        return list(pc.PALETTE)
    except Exception:
        return [(0.40, 0.45, 0.55), (0.85, 0.85, 0.80), (0.30, 0.55, 0.85), (0.95, 0.60, 0.20), (0.45, 0.70, 0.40),
                (0.75, 0.35, 0.40), (0.55, 0.40, 0.70), (0.90, 0.80, 0.30), (0.35, 0.70, 0.70), (0.60, 0.50, 0.40)]


def _jconst():
    """the tier constants of J (knapsack_core: OBJ_W unplaced, L1_UNIT, RELAX_J, SOFT_CAP) for the report's texts"""
    c = dict(unplaced=1000.0, level=500.0, orient=200.0, relaxed=200.0, relax_j=10.0, soft_cap=150.0)
    try:
        import knapsack_core as pc                       # lazy: knapsack_core may import this module
        c.update(unplaced=float(pc.OBJ_W["unplaced"]), relax_j=float(pc.RELAX_J), soft_cap=float(pc.SOFT_CAP),
                 **{k: float(v) for k, v in pc.L1_UNIT.items() if k in c})
    except Exception:
        pass
    return c


# =========================================================================== build views (z-buffer rasteriser)
class _Camera:
    """orthographic camera; elevation / azimuth in degrees as in mplot3d (azimuth -55: seen from the front right)"""

    def __init__(self, elev, azim):
        el, az = math.radians(elev), math.radians(azim)
        self.c = np.array([math.cos(el) * math.cos(az), math.cos(el) * math.sin(az), math.sin(el)])  # to the camera
        if abs(self.c[2]) > 0.999:
            self.r, self.u = np.array([1.0, 0, 0]), np.array([0, 1.0, 0])
        else:
            d = -self.c
            r = np.cross(d, [0, 0, 1.0]); self.r = r / np.linalg.norm(r)
            self.u = np.cross(self.r, d)
        light = self.c + 0.65 * self.u - 0.45 * self.r      # key light from the upper left of the viewer
        self.light = light / np.linalg.norm(light)

    def project(self, P):
        P = np.asarray(P, float)
        return P @ self.r, P @ self.u, P @ self.c


def _box_edges(lo, hi):
    x0, y0, z0 = lo; x1, y1, z1 = hi
    c = [(x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0), (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)]
    e = [(0, 1), (1, 2), (2, 3), (3, 0), (4, 5), (5, 6), (6, 7), (7, 4), (0, 4), (1, 5), (2, 6), (3, 7)]
    return [(np.array(c[a]), np.array(c[b])) for a, b in e]


def _bucket(n):
    return np.where(n <= 2, n, 2 ** np.ceil(np.log2(np.maximum(n, 1))).astype(int))


def _rasterize(Tx, Ty, D, gid, W, H, zbuf, gbuf, max_cand=1_500_000):
    """depth test of triangles (pixel coordinates Tx, Ty (n,3), depth D (n,3), bigger = nearer) into the flat
    buffers zbuf / gbuf. Pixel (i, j) has its centre at (i + 0.5, j + 0.5)."""
    def merge(pix, dep, g):
        dep = dep.astype(np.float32)
        np.maximum.at(zbuf, pix, dep)
        win = dep >= zbuf[pix]
        gbuf[pix[win]] = g[win]

    x0, x1, x2 = Tx[:, 0], Tx[:, 1], Tx[:, 2]
    y0, y1, y2 = Ty[:, 0], Ty[:, 1], Ty[:, 2]
    den = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
    keep = np.abs(den) > 1e-9                           # edge-on triangles are covered by their neighbours
    i0 = np.ceil(Tx.min(1) - 0.5).astype(np.int64); i1 = np.floor(Tx.max(1) - 0.5).astype(np.int64)
    j0 = np.ceil(Ty.min(1) - 0.5).astype(np.int64); j1 = np.floor(Ty.max(1) - 0.5).astype(np.int64)
    tiny = keep & ((i1 < i0) | (j1 < j0))               # covers no pixel centre: its centroid pixel
    if tiny.any():
        ci = np.floor(Tx[tiny].mean(1)).astype(np.int64); cj = np.floor(Ty[tiny].mean(1)).astype(np.int64)
        ok = (ci >= 0) & (ci < W) & (cj >= 0) & (cj < H)
        merge(cj[ok] * W + ci[ok], D[tiny].mean(1)[ok], gid[tiny][ok])
    i0 = np.maximum(i0, 0); i1 = np.minimum(i1, W - 1); j0 = np.maximum(j0, 0); j1 = np.minimum(j1, H - 1)
    bw, bh = i1 - i0 + 1, j1 - j0 + 1
    big = keep & ~tiny & (bw > 0) & (bh > 0)
    if not big.any():
        return
    BW, BH = _bucket(bw), _bucket(bh)
    key = BW * 100_003 + BH
    sel_all = np.flatnonzero(big)
    for kk in np.unique(key[sel_all]):
        sel = sel_all[key[sel_all] == kk]
        bw_, bh_ = int(BW[sel[0]]), int(BH[sel[0]])
        ox = np.tile(np.arange(bw_), bh_); oy = np.repeat(np.arange(bh_), bw_)
        step = max(1, max_cand // (bw_ * bh_))
        for s0 in range(0, len(sel), step):
            t = sel[s0:s0 + step]
            px = i0[t][:, None] + ox[None, :]
            py = j0[t][:, None] + oy[None, :]
            valid = (px <= i1[t][:, None]) & (py <= j1[t][:, None])
            fx, fy = px + 0.5, py + 0.5
            dn = den[t][:, None]
            l0 = ((y1[t] - y2[t])[:, None] * (fx - x2[t][:, None]) + (x2[t] - x1[t])[:, None] * (fy - y2[t][:, None])) / dn
            l1 = ((y2[t] - y0[t])[:, None] * (fx - x2[t][:, None]) + (x0[t] - x2[t])[:, None] * (fy - y2[t][:, None])) / dn
            l2 = 1.0 - l0 - l1
            ins = valid & (l0 >= -1e-6) & (l1 >= -1e-6) & (l2 >= -1e-6)
            if not ins.any():
                continue
            dep = l0 * D[t, 0][:, None] + l1 * D[t, 1][:, None] + l2 * D[t, 2][:, None]
            g = np.broadcast_to(gid[t][:, None], ins.shape)
            merge((py * W + px)[ins], dep[ins], g[ins])


def render_view(items, box, cam, px, ss=2, walls=None, floor=True, keep=False, view_box=None, item_textures=None):
    """shaded orthographic view of placed parts. items: [(mesh, R, t, rgb)] with rgb one colour or one per face (n, 3),
    px: scene mm per output pixel; floor: draw the build platform (views from above). Returns dict(img (H, W, 3) float, extent (x0, x1, y0, y1) in screen mm, lines [(xs, ys, visible)]).
    keep: also the supersampled per-pixel item index cid (-1 nothing, -2 floor), shade and the outline / crease masks,
    so one rendering is recoloured per part type (recolor) instead of rasterised again. view_box: the box whose
    corners set the image extent (default box; a lower one crops the empty height of a front view). item_textures:
    the texture tier of each item (0 none, 1 stripes at 45°, 2 at 135°: the consumer textures of knapsack_consumers),
    9 px stripes of 3 px at the output resolution, 0.62 x the shaded colour."""
    X, Y, Z = box
    VX, VY, VZ = view_box if view_box is not None else box
    corners = np.array([[x, y, z] for x in (0, VX) for y in (0, VY) for z in (0, VZ)], float)
    sx, sy, _ = cam.project(corners)
    m = 0.03 * max(np.ptp(sx), np.ptp(sy))
    xa, xb, ya, yb = sx.min() - m, sx.max() + m, sy.min() - m, sy.max() + m
    W = max(8, int(math.ceil((xb - xa) / px))); H = max(8, int(math.ceil((yb - ya) / px)))
    xb, ya = xa + W * px, yb - H * px
    Ws, Hs, ps = W * ss, H * ss, px / ss
    zbuf = np.full(Ws * Hs, -np.inf, np.float32)
    gbuf = np.full(Ws * Hs, -1, np.int64)
    offs, Rs, tmpl_of, normals, rgbs = [], [], [], {}, []
    tris, n0 = [], 0
    for k, (mesh, R, t, rgb) in enumerate(items):
        R = np.asarray(R, float); t = np.asarray(t, float)
        V = np.asarray(mesh.vertices, float) @ R.T + t
        F = np.asarray(mesh.faces)
        Nw = np.asarray(mesh.face_normals, float) @ R.T
        sel = np.arange(len(F))
        try:                                            # closed, consistently wound meshes: no back faces
            if mesh.is_watertight and mesh.is_winding_consistent and float(mesh.volume) > 0:
                sel = np.flatnonzero(Nw @ cam.c > -1e-6)
        except Exception:
            pass
        vx, vy, vd = cam.project(V)
        Tx = ((vx - xa) / ps)[F[sel]]; Ty = ((yb - vy) / ps)[F[sel]]; Dd = vd[F[sel]]
        offs.append(n0); Rs.append(R); rgbs.append(rgb)
        key = id(mesh)
        if key not in normals:
            normals[key] = np.asarray(mesh.face_normals, np.float32)
        tmpl_of.append(key)
        tris.append((Tx, Ty, Dd, n0 + sel))
        n0 += len(F)
        if sum(len(x[3]) for x in tris) > 250_000 or k == len(items) - 1:
            _rasterize(np.vstack([x[0] for x in tris]), np.vstack([x[1] for x in tris]), np.vstack([x[2] for x in tris]),
                       np.concatenate([x[3] for x in tris]), Ws, Hs, zbuf, gbuf)
            tris = []
    img = np.ones((Hs * Ws, 3), np.float32)
    cid = np.full(Hs * Ws, -1, np.int64)
    hit = np.flatnonzero(gbuf >= 0)
    nrm = np.zeros((Hs * Ws, 3), np.float32)
    shd = np.ones(Hs * Ws, np.float32) if keep else None
    if len(hit):
        offs_a = np.asarray(offs)
        cp = np.searchsorted(offs_a, gbuf[hit], "right") - 1
        face = gbuf[hit] - offs_a[cp]
        cid[hit] = cp
        order = np.argsort(cp, kind="stable")
        bounds = np.searchsorted(cp[order], np.arange(len(items) + 1))
        for k in range(len(items)):
            idx = order[bounds[k]:bounds[k + 1]]
            if not len(idx):
                continue
            n = normals[tmpl_of[k]][face[idx]] @ Rs[k].T.astype(np.float32)
            n *= np.where(n @ cam.c.astype(np.float32) < 0, -1.0, 1.0).astype(np.float32)[:, None]   # two-sided
            nrm[hit[idx]] = n
            lam = np.clip(n @ cam.light.astype(np.float32), 0, 1)
            shade = (0.40 + 0.60 * lam)[:, None]
            if keep:
                shd[hit[idx]] = shade[:, 0]
            col = np.asarray(rgbs[k], np.float32)
            col = col[face[idx]] if col.ndim == 2 else col[None, :]
            img[hit[idx]] = np.clip(col * shade * 0.94 + 0.06, 0, 1)
        if item_textures is not None:
            tier = np.asarray(list(item_textures) + [0] * (len(items) - len(list(item_textures))), int)[cp]
            if (tier > 0).any():
                jj, ii = np.divmod(hit, Ws)
                P_, W_ = 9 * ss, 3 * ss
                stripe = ((tier == 1) & (((ii + jj) % P_) < W_)) | ((tier == 2) & (((ii - jj) % P_) < W_))
                img[hit[stripe]] *= 0.62
    # the build platform (seen from above)
    if floor and cam.c[2] > 0.05:
        jj, ii = np.divmod(np.flatnonzero(cid == -1), Ws)
        fx = xa + (ii + 0.5) * ps; fy = yb - (jj + 0.5) * ps
        s = -(fx * cam.r[2] + fy * cam.u[2]) / cam.c[2]
        wx = fx * cam.r[0] + fy * cam.u[0] + s * cam.c[0]
        wy = fx * cam.r[1] + fy * cam.u[1] + s * cam.c[1]
        on = (wx >= 0) & (wx <= X) & (wy >= 0) & (wy <= Y)
        flat = jj[on] * Ws + ii[on]
        cid[flat] = -2
        img[flat] = FLOOR_RGB
    # outlines (part boundaries, depth steps) and creases, like the app's edge mode
    cid2, z2, n2 = cid.reshape(Hs, Ws), zbuf.reshape(Hs, Ws), nrm.reshape(Hs, Ws, 3)
    part = cid2 >= 0
    outline = np.zeros((Hs, Ws), bool); crease = np.zeros((Hs, Ws), bool)
    thr = max(2.0, 6 * ps)
    for a_, b_ in (((slice(None), slice(None, -1)), (slice(None), slice(1, None))),
                   ((slice(None, -1), slice(None)), (slice(1, None), slice(None)))):
        ca, cb = cid2[a_], cid2[b_]
        pa, pb = part[a_], part[b_]
        diff = (ca != cb) & (pa | pb)
        same = (ca == cb) & pa
        with np.errstate(invalid="ignore"):
            dz = np.abs(z2[a_] - z2[b_])
        step = same & (dz > thr)
        edge = diff | step
        outline[a_] |= edge & pa
        outline[b_] |= edge & pb
        dot = (n2[a_] * n2[b_]).sum(-1)
        crease[a_] |= same & ~step & (dot < 0.77)        # > ~40 deg between neighbouring pixels
    ink = np.array(_rgb(INK), np.float32)
    im = img.reshape(Hs, Ws, 3)
    im[crease] = im[crease] * 0.55 + ink * 0.45
    im[outline] = im[outline] * 0.22 + ink * 0.78
    im = im.reshape(H, ss, W, ss, 3).mean(axis=(1, 3))
    # box (and wall clearance) edges, split into the visible and hidden runs
    lines = []
    edges = [(a, b, "box") for a, b in _box_edges((0, 0, 0), (X, Y, Z))]
    if walls is not None:
        wxy, wz, wt = walls
        edges += [(a, b, "wall") for a, b in _box_edges((wxy, wxy, wz), (X - wxy, Y - wxy, Z - wt))]
    for a, b, kind in edges:
        P = a[None, :] + np.linspace(0, 1, 160)[:, None] * (b - a)[None, :]
        ex, ey, ed = cam.project(P)
        ii = np.clip(((ex - xa) / ps).astype(int), 0, Ws - 1); jj = np.clip(((yb - ey) / ps).astype(int), 0, Hs - 1)
        zz = z2[jj, ii]; cc = cid2[jj, ii]
        vis = (cc < 0) | (ed >= zz - 1.0)
        lines.append((ex, ey, vis, kind))
    out = dict(img=np.clip(im, 0, 1), extent=(xa, xb, ya, yb), lines=lines, px=px)
    if keep:
        out.update(ss=ss, cid=cid2.astype(np.int32), shade=shd.reshape(Hs, Ws), outline=outline, crease=crease)
    return out


def recolor(view, colors, strong=None, floor_rgb=FLOOR_RGB):
    """the image of a render_view(keep=True) result with other item colours: colors (n items, 3), strong (bool per
    item: full outlines; the others get faint ones, for the parts in the background of a locator view)"""
    cid, ss = view["cid"], view["ss"]
    Hs, Ws = cid.shape
    col = np.asarray(colors, np.float32).reshape(-1, 3)
    st = np.ones(len(col), bool) if strong is None else np.asarray(strong, bool)
    im = np.ones((Hs, Ws, 3), np.float32)
    part = cid >= 0
    im[cid == -2] = floor_rgb
    k = cid[part]
    im[part] = np.clip(col[k] * view["shade"][part][:, None] * 0.94 + 0.06, 0, 1)
    ink = np.array(_rgb(INK), np.float32)
    w_cr = np.where(part, np.where(st[np.maximum(cid, 0)], 0.45, 0.12), 0.0)[..., None]
    w_ol = np.where(part, np.where(st[np.maximum(cid, 0)], 0.78, 0.30), 0.0)[..., None]
    cr, ol = view["crease"][..., None], view["outline"][..., None]
    im = np.where(cr, im * (1 - w_cr) + ink * w_cr, im)
    im = np.where(ol, im * (1 - w_ol) + ink * w_ol, im)
    H, W = Hs // ss, Ws // ss
    return np.clip(im.reshape(H, ss, W, ss, 3).mean(axis=(1, 3)), 0, 1)


def item_centres(view, n):
    """(centre in screen mm (n, 2), visible supersampled pixels (n,)) of each item of a render_view(keep=True) result"""
    cid, ss = view["cid"], view["ss"]
    xa, xb, ya, yb = view["extent"]
    ps = view["px"] / ss
    jj, ii = np.nonzero(cid >= 0)
    k = cid[jj, ii]
    cnt = np.bincount(k, minlength=n)[:n].astype(float)
    sx = np.bincount(k, ii + 0.5, minlength=n)[:n]
    sy = np.bincount(k, jj + 0.5, minlength=n)[:n]
    with np.errstate(invalid="ignore", divide="ignore"):
        c = np.stack([xa + sx / cnt * ps, yb - sy / cnt * ps], 1)
    return c, cnt


def view_rect(view, x, y, w, h, crop=None):
    """(ix, iy, iw, ih): where draw_view puts the view (or its crop (sx0, sx1, sy0, sy1), screen mm) in the rectangle"""
    xa, xb, ya, yb = crop if crop is not None else view["extent"]
    sc = min(w / (xb - xa), h / (yb - ya))
    iw, ih = (xb - xa) * sc, (yb - ya) * sc
    return x + (w - iw) / 2, y + (h - ih) / 2, iw, ih


def draw_view(page, x, y, w, h, view, caption=None, used_h=None, box=None, cam=None, crop=None):
    """place a rendered view centred in the rectangle (mm) with its box lines; returns the image rect. crop: a part of
    the view (sx0, sx1, sy0, sy1 in screen mm) scaled to the rectangle instead of the whole view"""
    xa, xb, ya, yb = crop if crop is not None else view["extent"]
    sc = min(w / (xb - xa), h / (yb - ya))
    iw, ih = (xb - xa) * sc, (yb - ya) * sc
    ix, iy = x + (w - iw) / 2, y + (h - ih) / 2
    ax = page.axes(ix, iy, iw, ih)
    img, ext = view["img"], view["extent"]
    if crop is not None:                                # embed only the cropped pixels (a zoomed crop of a big view)
        X0, X1, Y0, Y1 = ext
        H, W = img.shape[:2]
        pw = (X1 - X0) / W
        c0, c1 = max(int(math.floor((xa - X0) / pw)) - 1, 0), min(int(math.ceil((xb - X0) / pw)) + 1, W)
        r0, r1 = max(int(math.floor((Y1 - yb) / pw)) - 1, 0), min(int(math.ceil((Y1 - ya) / pw)) + 1, H)
        if c1 > c0 and r1 > r0:
            img, ext = img[r0:r1, c0:c1], (X0 + c0 * pw, X0 + c1 * pw, Y1 - r1 * pw, Y1 - r0 * pw)
    ax.imshow(img, extent=ext, interpolation="none", origin="upper", zorder=0)
    for ex, ey, vis, kind in view["lines"]:
        col_v = "#8a93a3" if kind == "box" else "#b9c0cb"
        lw = 0.7 if kind == "box" else 0.45
        runs = np.split(np.arange(len(ex)), np.flatnonzero(np.diff(vis.astype(int)) != 0) + 1)
        for r in runs:
            if len(r) < 2 and not (len(r) == 1 and r[0] > 0):
                continue
            rr = np.r_[max(r[0] - 1, 0), r] if r[0] > 0 else r
            if vis[r[0]]:
                ax.plot(ex[rr], ey[rr], color=col_v, lw=lw, solid_capstyle="round", zorder=2,
                        ls="-" if kind == "box" else (0, (3, 2)))
            elif kind == "box":
                ax.plot(ex[rr], ey[rr], color=col_v, lw=0.4, alpha=0.35, zorder=2)
    if used_h is not None and box is not None and cam is not None and used_h > 0:
        X = box[0]
        ex, ey, _ = cam.project(np.array([[0, 0, used_h], [X, 0, used_h]]))
        ax.plot(ex, ey, color=ACCENT, lw=0.9, zorder=3)
        ax.text(ex[1] + 0.012 * (xb - xa), ey[1], f"{used_h:.0f} mm", color=ACCENT, fontsize=6.4, va="center",
                ha="left", fontfamily=page.ty.family, parse_math=False, zorder=3, clip_on=False)
    ax.set_xlim(xa, xb); ax.set_ylim(ya, yb); ax.set_axis_off()
    if caption:
        page.text(x + w / 2, iy + ih + 3.6, caption, 6.8, "normal", MUTED, ha="center")
    return ix, iy, iw, ih


def _views(job):
    """iso, top and front renderings (cached on the job), with the per-pixel item index (keep=True: the issue anchors
    and their visibility); in the build report coloured by consumer with the consumers' textures"""
    if getattr(job, "_views_cache", None) is not None:
        return job._views_cache
    items = [(p.template.mesh, p.R, p.t, job.color_of(p.template)) for p in job.placed]
    tex = [job.texture_of(p.template) for p in job.placed] if getattr(job, "by", "parts") == "consumer" else None
    X, Y, Z = job.box
    walls = (float(job.cfg.get("wall_xy", 10.0) or 0), float(job.cfg.get("wall_z", 10.0) or 0),
             float(job.cfg.get("wall_top", job.cfg.get("wall_z", 10.0)) or 0))
    out = {}
    specs = {"iso": (_Camera(24, -55), CW, 118.0), "top": (_Camera(90, -90), 86.0, 70.0), "front": (_Camera(0, -90), 86.0, 70.0)}
    for k, (cam, w_mm, h_mm) in specs.items():
        vb = iso_box(job) if k == "iso" else (X, Y, Z)
        corners = np.array([[x, y, z] for x in (0, vb[0]) for y in (0, vb[1]) for z in (0, vb[2])], float)
        sx, sy, _ = cam.project(corners)
        px = max(np.ptp(sx) * 1.06 / (w_mm / 25.4 * VIEW_DPI), np.ptp(sy) * 1.06 / (h_mm / 25.4 * VIEW_DPI))
        t0 = time.time()
        out[k] = render_view(items, job.box, cam, px, ss=2, walls=walls, keep=True, item_textures=tex, view_box=vb)
        out[k]["cam"] = cam
        out[k]["cut_z"] = float(vb[2]) if vb[2] < Z - 1e-6 else None
        out[k]["time"] = time.time() - t0
    job._views_cache = out
    return out


def iso_box(job):
    """the box the build report's iso view is framed on: the whole box, or - when the build fills less than about
    half of its height - the box cut above the build, so the parts and their issue markers are drawn larger (the
    captions name the cut)"""
    X, Y, Z = job.box
    zc = max((job.height or 0.0) * 1.12 + 8.0, 0.30 * X)
    return (X, Y, zc) if job.placed and zc < 0.6 * Z else (X, Y, Z)


def _cut_text(view, box):
    """' · the box is shown up to 154 of its 380 mm' for a view framed on a cut box, else ''"""
    z = (view or {}).get("cut_z")
    return f"  ·  the box is shown up to {z:.0f} of its {box[2]:g} mm (the build is lower)" if z else ""


# =========================================================================== part terms (largest rule terms)
def _copy_terms(job, budget_s=8.0):
    """{id(placement): (penalty, [(rule, term, contribution)], exact)}: the rule-book penalty of the placed orientation
    (knapsack_rules.hp_penalty) and its largest weighted terms. The slow O-XSEC term depends on the Z direction only and
    is computed once per part and direction while the time budget lasts (exact = False after that)."""
    out, cache, xs, t0 = {}, {}, {}, time.time()
    for p in job.placed:
        t = p.template
        if job.is_cage(t) or not t.info:
            continue
        R = np.asarray(p.R, float)
        key = (id(t), np.round(R, 3).tobytes())
        if key not in cache:
            try:
                prio = rb.part_weights(t, job.sns)
                tot, terms = rb.hp_penalty(t, R, prio)
                exact = True
                if prio.get("xsec", 0.0) > 0:
                    zk = (id(t), np.round(R[2], 3).tobytes())
                    if zk not in xs and time.time() - t0 < budget_s:
                        xs[zk] = rb.xsec_term(t, R, prio)
                    if zk in xs:
                        terms["xsec"] = round(float(xs[zk]), 3)
                        tot += prio["xsec"] * xs[zk]
                    else:
                        exact = False
                ex = [(rule, term, c) for term, rule, v, w, c in rb.explain_terms(terms, prio) if c >= 0.01]
                cache[key] = (tot, ex, exact)
            except Exception as e:
                log.debug("terms of %s: %s", t.name, e)
                cache[key] = (None, [], False)
        out[id(p)] = cache[key]
    return out


def _part_settings(job, t):
    """the part's own settings in knapsack 7: the quantity, the grouping and the orientation (set by the operator in
    the part dialog; the packer turns the part about Z only)"""
    r = getattr(t, "rules", None) or {}
    out = [f"qty {int(getattr(t, 'qty', 0) or 0)}"]
    try:
        g = rb.part_grouping(t, job.sns)
        out.append(f"{g}" + ("" if r.get("grouping") in ("grouped", "scattered") else " (build)"))
    except Exception:
        pass
    out.append("orientation: operator, Z turns only")
    return out


# =========================================================================== pages
# =========================================================================== knapsack 7: logo, build meta
LOGO_HEADER_H, LOGO_COVER_H = 7.0, 14.0             # mm: the header slot and the overview's / cover's slot


def logo_path(meta=None):
    """the report logo (spec 5.12), the first that exists of: meta['logo'] (app or command line --logo), the environment
    variable KNAPSACK_LOGO, ~/.knapsack7/branding/logo.png, <app folder>/branding/logo.png; None without one. A PNG
    with a transparent background, at least 1200 px wide (the header slot is 7 mm high)."""
    cands = [(meta or {}).get("logo"), os.environ.get("KNAPSACK_LOGO"),
             Path.home() / ".knapsack7" / "branding" / "logo.png", Path(__file__).resolve().parent / "branding" / "logo.png"]
    for c in cands:
        if c and Path(str(c)).is_file():
            return Path(str(c))
    return None


_LOGO_CACHE = {}


def _logo_image(path):
    """the logo as an image array (PNG or JPEG through matplotlib), None when there is none or it cannot be read"""
    if not path:
        return None
    key = str(path)
    if key not in _LOGO_CACHE:
        try:
            import matplotlib.image as mpimg
            _LOGO_CACHE[key] = mpimg.imread(key)
        except Exception as e:
            log.warning("logo %s cannot be read: %s", path, e)
            _LOGO_CACHE[key] = None
    return _LOGO_CACHE[key]


def _packed_text(job, with_time=True):
    """'10 Dec 2026 14:32' of summary build.packed_at (knapsack_v7.enrich_summary), else now"""
    s = _d(job.s, "build", "packed_at")
    try:
        dt = datetime.fromisoformat(str(s)) if s else datetime.now()
    except ValueError:
        dt = datetime.now()
    return dt.strftime("%d %b %Y %H:%M" if with_time else "%d %b %Y")


def _build_info(job):
    """the build's identity for headers and covers: id, printer, material label, profile label, version"""
    b = job.s.get("build") if isinstance(job.s.get("build"), dict) else {}
    meta = getattr(job, "meta", None) or {}
    material = str(job.cfg.get("material", "PA12")).upper()
    prof = str(job.cfg.get("print_profile", "balanced")).lower()
    try:
        import knapsack_core as pc
        version = str(b.get("version") or pc.__version__)
    except Exception:
        version = str(b.get("version") or "?")
    return dict(id=str(meta.get("build_id") or b.get("id") or job.name), printer=meta.get("printer") or b.get("printer")
                or job.printer(), material=b.get("material_label") or rb.MATERIALS.get(material, material),
                profile=rb.PRINT_PROFILES.get(prof, prof), version=version)


def _marks_mod():
    import knapsack_report_marks as krm             # lazy: the marks module imports this one
    return krm


def _sev_cell(sev, doc, size=None):
    krm = _marks_mod()
    d = {"text": f"{krm.SEV_ICON.get(sev, '')} {krm.SEV_WORD.get(sev, sev)}", "color": krm.SEV_COLOR.get(sev, MUTED),
         "weight": doc.ty.semibold}
    if size:
        d["size"] = size
    return d


def consumer_swatch(page, x, y, rgb, tier, s=3.6):
    """a consumer swatch: the colour with its texture (45° or 135° stripes in a darker step), y = text baseline"""
    from matplotlib.patches import Rectangle as _R
    rgb = _rgb(rgb)
    dark = tuple(0.62 * c for c in rgb)
    y0 = y - s * 0.85
    page.ax.add_patch(_R((x, y0), s, s, fc=rgb, ec=dark if tier else (0, 0, 0, 0.25), lw=0.0 if tier else 0.4,
                         hatch={1: "////", 2: "\\\\\\\\"}.get(int(tier or 0)), zorder=2))
    page.ax.add_patch(_R((x, y0), s, s, fc="none", ec=(0, 0, 0, 0.35), lw=0.4, zorder=3))


def _copies_of(job, t):
    return sorted([p for p in job.placed if p.template is t], key=lambda q: q.copy)


def _cons_counts(job):
    """{consumer key: (part types, copies placed)} over the placed copies (the cage left out)"""
    out = {}
    for t in job.templates:
        if job.is_cage(t):
            continue
        n = sum(1 for p in job.placed if p.template is t)
        k = job.consumer_key(t)
        a, b = out.get(k, (0, 0))
        out[k] = (a + (1 if n or any(u is t for u, _ in job.unplaced_t) else 0), b + n)
    return out


# =========================================================================== knapsack 7: views with markers
RAIL_PAD = 7.0                                      # mm beside a marked image for its margin rails


def _marked_main(doc, p, job, views, marks, key, x, y, w, h, caption=None, zoom_h=None):
    """view `key` drawn in the slot with its issue markers: the view's images are planned on the image rect
    (knapsack_report_marks.place_view), the main image and its markers drawn, the locator rectangles of its zoomed
    crops drawn on it; the overflow and zoom images wait in marks['pending'] for the issue pages. zoom_h: the height
    of its zoomed crops at most (default ZOOM_MAX_H). Returns the rect."""
    krm = _marks_mod()
    v = views[key]
    rect = view_rect(v, x + RAIL_PAD, y, w - 2 * RAIL_PAD, h)
    ix, iy, iw, ih = draw_view(p, *rect, v)
    xa, xb, ya, yb = v["extent"]
    sc = iw / (xb - xa)
    to_page = lambda sx, sy: (ix + (sx - xa) * sc, iy + (yb - sy) * sc)
    iss = [i for i in marks["issues"] if i.get("view_key") == key and i.get("screen") is not None]
    anchors = [to_page(*i["screen"]) for i in iss]
    cid, ps = v.get("cid"), v["px"] / v.get("ss", 1)

    def on_part(x_, y_):                                # does a part show at this point of the image (page mm)
        r, c = int((y_ - iy) / sc / ps), int((x_ - ix) / sc / ps)
        return bool(0 <= r < cid.shape[0] and 0 <= c < cid.shape[1] and cid[r, c] >= 0)
    imgs = krm.place_view((ix, iy, iw, ih), anchors, zoom_max_h=zoom_h or ZOOM_MAX_H,
                          on_part=on_part if cid is not None else None)
    for img in imgs:
        name = krm.image_name(key, img)
        for k in img["idx"]:
            iss[k]["image"] = name if iss[k]["visible"] else "hidden"
    ov = krm.overlay(p)
    if key == "front":                                  # height issues: a short dashed tick at their height
        for i in marks["issues"]:
            if i["kind"] == "height":
                ex, ey, _ = v["cam"].project(np.array([[0.0, 0.0, i["z_mm"]], [0.08 * job.box[0], 0.0, i["z_mm"]]]))
                (x0, y0), (x1, y1) = to_page(ex[0], ey[0]), to_page(ex[1], ey[1])
                ov.plot([x0, x1], [y0, y1], color=krm.SEV_COLOR.get(i["severity"], WARN), lw=0.9, ls=(0, (2, 1.2)),
                        zorder=6)
    for box, ks in _locator_groups([img for img in imgs[1:] if img["kind"] == "zoom"]):
        bx0, by0, bx1, by1 = box
        ov.add_patch(Rectangle((bx0, by0), bx1 - bx0, by1 - by0, fc="none", ec=INK, lw=0.6, ls=(0, (2.5, 1.5)),
                               zorder=7))
        ov.text(bx0 + 0.8, by0 - 0.8, f"zoom {_num_ranges(ks)}", fontsize=6.0, color=INK, fontweight="bold",
                fontfamily=doc.ty.families, zorder=7)
    drawn = krm.draw_markers(p, imgs[0], iss, ix, iy, ov=ov)
    marks["drawn"].setdefault(key, []).append(drawn)
    marks["pending"][key] = dict(view=v, rect=(ix, iy, iw, ih), images=imgs[1:], issues=iss)
    if caption:
        p.text(x + w / 2, iy + ih + 3.6, caption, 6.8, "normal", MUTED, ha="center")
    return ix, iy, iw, ih


ZOOM_MAX_H = 92.0                                   # mm: a zoomed crop's height at most (two fit one page)


def _locator_groups(zooms):
    """[(rect, [zoom numbers])]: the locator rectangles of the zoomed crops on the full view, crops that overlap by
    more than half of the smaller one drawn as one rectangle (their union) with all their numbers"""
    groups = []
    area = lambda b: max(b[2] - b[0], 0.0) * max(b[3] - b[1], 0.0)
    for img in zooms:
        b = img["crop"]
        for g in groups:
            gb = g[0]
            ov = area((max(b[0], gb[0]), max(b[1], gb[1]), min(b[2], gb[2]), min(b[3], gb[3])))
            if ov > 0.5 * min(area(b), area(gb)):
                g[0] = (min(b[0], gb[0]), min(b[1], gb[1]), max(b[2], gb[2]), max(b[3], gb[3]))
                g[1].append(img["k"])
                break
        else:
            groups.append([tuple(b), [img["k"]]])
    return [(tuple(g[0]), g[1]) for g in groups]


def _marked_extra(doc, job, marks, key, here=False):
    """the overflow views and zoomed crops of view `key` (spec 5.5), each on the flow with its title. here: only those
    that still fit on the current page, in order (the overview's free room); the others stay for the issue pages"""
    krm = _marks_mod()
    pend = marks["pending"].get(key)
    if not pend or not pend["images"]:
        return
    v, (ix, iy, iw, ih), iss = pend["view"], pend["rect"], pend["issues"]
    xa, xb, ya, yb = v["extent"]
    sc = iw / (xb - xa)
    label = {"iso": "ISO VIEW", "top": "TOP VIEW", "front": "FRONT VIEW"}[key]
    while pend["images"]:
        img = pend["images"][0]
        w, h = img["size"]
        if here and doc.cur.y + h + 11.0 > BOTTOM:
            return
        pend["images"].pop(0)
        nums = sorted(iss[k]["n"] for k in img["idx"])
        rng_ = f"issue{'s' if len(nums) > 1 else ''} {_num_ranges(nums)}"
        title = f"{label} (continued): {rng_}" if img["kind"] == "overflow" else f"{label} (zoom {img['k']}): {rng_}"
        doc.need(h + 11.0)
        p = doc.cur
        p.text(MX, p.y + 3.4, title, 7.4, doc.ty.semibold, INK)
        x0, y0 = MX + (CW - w) / 2, p.y + 6.0
        if img["kind"] == "zoom":
            bx0, by0, bx1, by1 = img["crop"]
            crop = (xa + (bx0 - ix) / sc, xa + (bx1 - ix) / sc, yb - (by1 - iy) / sc, yb - (by0 - iy) / sc)
            p.rect(x0, y0, w, h, fc="white", ec=LINE, lw=0.5, z=0)
            draw_view(p, x0, y0, w, h, v, crop=crop)
        else:
            draw_view(p, x0, y0, w, h, v)
        drawn = krm.draw_markers(p, img, iss, x0, y0)
        marks["drawn"].setdefault(key, []).append(drawn)
        p.y = y0 + h + 5.0


def _num_ranges(nums):
    out, run = [], []
    for n in sorted(nums):
        if run and n == run[-1] + 1:
            run.append(n)
        else:
            if run:
                out.append(f"{run[0]}-{run[-1]}" if len(run) > 2 else ", ".join(map(str, run)))
            run = [n]
    if run:
        out.append(f"{run[0]}-{run[-1]}" if len(run) > 2 else ", ".join(map(str, run)))
    return ", ".join(out)


# =========================================================================== knapsack 7: overview (page 1)
def page_overview(doc, job, views, marks):
    """P1 (spec 5.2): the build ID, the key numbers, the iso view coloured by consumer with the numbered issue markers
    best seen from this side, the consumer legend, the copies not placed and the contents with the print range"""
    krm = _marks_mod()
    p = doc.page()
    doc.log.append("Overview")
    doc.toc.append(("Overview", 1))
    bi = _build_info(job)
    p.y = 22.0
    p.text(MX, p.y + 3.0, "BUILD REPORT", 7.4, doc.ty.semibold, ACCENT)
    lw = doc.draw_logo(p, PAGE_W - MX, 20.0, LOGO_COVER_H, align="right")
    tw_max = CW - (lw + 6.0 if lw else 0.0)
    lines = doc.ty.wrap(bi["id"], tw_max, 24, "bold")[:2]
    y = p.y + 14.0
    for ln in lines:
        p.text(MX, y, ln, 24, "bold", INK)
        y += 9.6
    sub = (f"Packed {_packed_text(job)}  ·  {bi['printer']}  ·  {bi['material']}  ·  {bi['profile']}  ·  "
           f"knapsack {bi['version']}")
    p.y = p.para(MX, y - 2.0, CW, sub, 8.6, color=MUTED) + 3.0
    # key numbers
    iss = marks["issues"]
    n_fail = sum(1 for i in iss if i["severity"] in ("FAIL", "ERROR"))
    n_warn = sum(1 for i in iss if i["severity"] == "WARN")
    n_chk = sum(1 for i in iss if i["severity"] == "AMBIG")
    named = [r for r in job.consumers if r.get("key") is not None]
    unassigned = next((r for r in job.consumers if r.get("key") is None), None)
    all_in = job.n_req > 0 and job.n_placed >= job.n_req and not job.unplaced
    lo, hi, src = job.density_target()
    d = job.density
    tw, gx, th = (CW - 4 * 3.0) / 5, 3.0, 27.0
    tiles = [("Copies", f"{job.n_placed} / {job.n_req}", None if job.n_req == 0 else ("PASS" if all_in else "FAIL"),
              None if job.n_req == 0 else ("all placed" if all_in else f"{len(job.unplaced)} not placed"), None),
             ("Build", _f(job.height, 0, "mm") if job.placed or job.height else "-", None, None,
              f"of {job.box[2]:g} mm box height"),
             ("Density", _pct(d), None, None, f"target {100 * lo:.0f}-{100 * hi:.0f} % ({src})"),
             ("Consumers", str(len(named)), None, None, "+ unassigned files" if unassigned else "from the file names"),
             ("Issues", f"✕ {n_fail}  ▲ {n_warn}" + (f"  ? {n_chk}" if n_chk else ""),
              "FAIL" if n_fail else ("WARN" if n_warn or n_chk else "PASS"), "FAIL · WARN" + (" · CHECK" if n_chk else ""),
              "numbered on the views; list on page 2")]
    for i, (lab, val, st, stt, sub_) in enumerate(tiles):
        tile(p, MX + i * (tw + gx), p.y, tw, th, lab, val, sub_, st, stt)
    p.y += th + 5.0
    # the iso view with its markers and the consumer legend: beside the view, or - a low build is framed on the box
    # cut above it and drawn over the whole width - in columns under it
    ytop = p.y
    iso = views.get("iso") if views else None
    wide = False
    if iso is not None:
        xa, xb, ya, yb = iso["extent"]
        wide = (xb - xa) / max(yb - ya, 1e-9) >= 1.45
    vw, vh = (CW + 8.0, 104.0) if wide else (122.0, 104.0)
    rows = named + ([unassigned] if unassigned else [])
    nop = [r for r in rows if r.get("copies_placed") == 0 and r.get("key") is not None]
    if iso is not None:
        img_h = (vw - 2 * RAIL_PAD) * (yb - ya) / (xb - xa)     # the slot no higher than the image and the legend
        vh = min(110.0, img_h) if wide else min(104.0, max(img_h, 30.0 + 7.6 * min(len(rows), 10)))
        # the room left on this page under the legend, the notes and the contents: the zoomed crops are made to
        # fit it when it is worth a picture, so a crowded build has markers on page 1 as well
        below = (12.0 + 7.6 * math.ceil(min(len(rows), 9) / 3) + 6.0 if wide else 9.0) + 17.0 \
            + 12.0 * ((1 if job.unplaced_t or job.unplaced else 0) + (1 if nop else 0))
        room = BOTTOM - (ytop + vh + below) - 12.0
        _marked_main(doc, p, job, views, marks, "iso", MX - 4.0, ytop, vw, vh,
                     zoom_h=min(ZOOM_MAX_H, room) if room >= 50.0 else None)
        more = list(marks["pending"].get("iso", {}).get("images") or [])
        cap = ("ISO VIEW, coloured by consumer  ·  issues best seen from this side"
               + ("  ·  crowded spots: zoomed views (dashed frames)" if more else "") + _cut_text(iso, job.box))
        yc = p.para(MX, ytop + vh + 3.4, CW if wide else vw - 6.0, cap, 6.4, color=MUTED)
    else:
        p.rect(MX, ytop, vw - 6, vh, fc="#f7f8fa", r=2)
        p.text(MX + vw / 2, ytop + vh / 2, "no placed parts to show", 8, "normal", MUTED, ha="center")
        yc = ytop + vh + 3.4
    counts = _cons_counts(job)
    note = None
    try:
        import knapsack_consumers as kc
        note = kc.legend_note(job.consumers)
    except Exception:
        pass

    def cons_row(r, x, y, w):
        tyn, ncp = counts.get(r.get("key"), (0, 0))
        consumer_swatch(p, x, y, r.get("color"), r.get("texture", 0))
        p.text(x + 5.0, y, r.get("code", "–"), 7.4, "bold", INK)
        nm = r.get("display") if r.get("key") is not None else "Unassigned"
        nm_l = doc.ty.wrap(nm, w - 11.0, 7.2)
        p.text(x + 10.5, y, nm_l[0] + (" ..." if len(nm_l) > 1 else ""), 7.2, "normal", INK)
        p.text(x + 10.5, y + 3.3, f"{tyn} type{'' if tyn == 1 else 's'} · {ncp} cop{'y' if ncp == 1 else 'ies'}",
               6.4, "normal", MUTED)

    if wide:
        ncol, cwid = 3, CW / 3
        yy = yc + 3.0
        p.text(MX, yy, "Consumers", 9.0, "bold", INK)
        x_m = krm.legend_markers(p, MX + 30.0, yy, size=6.2)
        p.text(x_m + 2.0, yy, "Numbers = issue list, page 2", 6.4, "normal", MUTED)
        yy += 5.6
        room = 3 * ncol
        for k, r in enumerate(rows[:room]):
            cons_row(r, MX + (k % ncol) * cwid, yy + (k // ncol) * 7.6, cwid - 3.0)
        yy += ((min(len(rows), room) + ncol - 1) // ncol) * 7.6
        if len(rows) > room:
            p.text(MX, yy, f"+ {len(rows) - room} more: the sorting checklists list every consumer.", 6.4, "normal", MUTED)
            yy += 4.0
        if note:
            yy = p.para(MX, yy, CW, note, 6.2, color=WARN) + 1.0
        p.y = yy
    else:
        lx, lwid = MX + vw + 2.0, CW - vw - 2.0
        yy = ytop + 3.0
        p.text(lx, yy, "Consumers", 9.0, "bold", INK)
        yy += 5.2
        room = int((vh - 26.0) // 7.6)
        for r in rows[:room]:
            cons_row(r, lx, yy, lwid)
            yy += 7.6
        if len(rows) > room:
            p.para(lx, yy, lwid, f"+ {len(rows) - room} more: the sorting checklists list every consumer.", 6.4,
                   color=MUTED)
            yy += 6.0
        if note:
            yy = p.para(lx, yy, lwid, note, 6.2, color=WARN) + 1.0
        yy = max(yy + 2.0, ytop + vh - 16.0)
        krm.legend_markers(p, lx, yy, size=6.2) if lwid > 60 else _legend_markers_stacked(p, lx, yy)
        p.text(lx, yy + 14.0, "Numbers = issue list, page 2", 6.4, "normal", MUTED)
        p.y = max(ytop + vh + 7.0, yc + 1.0)
    # not placed
    if job.unplaced_t:
        per = {}
        for t, c in job.unplaced_t:
            per[id(t)] = (t, per.get(id(t), (t, 0))[1] + 1)
        txt = ", ".join(f"{job.code_of(t)} {job.part_label(t)} ×{n}" for t, n in per.values())
        p.note_box(f"Not placed: {len(job.unplaced_t)} cop{'y' if len(job.unplaced_t) == 1 else 'ies'} ({txt}).", "FAIL")
    elif job.unplaced:
        p.note_box(f"Not placed: {len(job.unplaced)} copies ({_short_list(job.unplaced, 12)}).", "FAIL")
    if nop:
        p.note_box("No copy placed, so no consumer report: " + ", ".join(f"{r.get('code')} {r.get('display')}" for r in nop)
                   + ".", "FAIL")
    doc.toc_y = p.y + 1.0
    p.y += 17.0                                         # the contents (filled in at the end, overview_contents)
    if views and "iso" in views:                        # the iso view's zoomed crops that fit here: markers on page 1
        _marked_extra(doc, job, marks, "iso", here=True)
    p.closed = True
    return p


def _legend_markers_stacked(p, x, y):
    from matplotlib.patches import Circle
    krm = _marks_mod()
    p.text(x, y, "Markers", 6.2, p.ty.semibold, MUTED)
    xx = x
    for k, (sev, lab) in enumerate((("FAIL", "FAIL"), ("WARN", "WARN"), ("AMBIG", "CHECK"), (None, "inside the build"))):
        yy = y + 3.6 + (k // 2) * 3.6
        xx = x + (k % 2) * 22.0
        col = krm.SEV_COLOR.get(sev or "WARN")
        p.ax.add_patch(Circle((xx + 1.2, yy - 0.9), 1.2, fc="white" if sev is None else col,
                              ec=MUTED if sev is None else INK, lw=0.5, zorder=3))
        p.text(xx + 3.2, yy, lab, 6.2, "normal", INK)


def overview_contents(doc):
    """the overview's contents line with page ranges and the print range of the unpacking set (unpacking page and
    sorting checklists), once the page numbers are known"""
    p = doc.pages[0]
    y = getattr(doc, "toc_y", None)
    if y is None:
        return
    starts = {}
    for name, pg in doc.toc:
        starts.setdefault(name, pg)
    order = [("Overview", "Overview"), ("Issues", "Issues"), ("Unpacking", "Unpacking"),
             ("Fused area per height", "Fused area"), ("Sorting checklists", "Sorting checklists"),
             ("Build views", "Technical pages")]
    have = [(k, lab, starts[k]) for k, lab in order if k in starts]
    n = len(doc.pages)
    parts, rng = [], {}
    for j, (k, lab, pg) in enumerate(have):
        end = (have[j + 1][2] - 1) if j + 1 < len(have) else n
        rng[k] = (pg, end)
        pgs = f"p{pg}" if end <= pg else f"p{pg}-{end}"
        parts.append(f"{j + 1} {lab} {pgs}")
    txt = "  ·  ".join(parts)
    pr = []
    if "Unpacking" in rng:
        a, b = rng["Unpacking"]
        pr.append(f"{a}" if a == b else f"{a}-{b}")
    if "Sorting checklists" in rng:
        a, b = rng["Sorting checklists"]
        pr.append(f"{a}" if a == b else f"{a}-{b}")
    if y + 12.0 > BOTTOM:
        return
    p.text(MX, y + 3.0, "Contents", 9.0, "bold")
    yy = p.para(MX + 18.0, y + 3.0, CW - 18.0, txt, 7.2, color=INK)
    if pr:
        p.para(MX + 18.0, yy + 0.4, CW - 18.0, f"Print page{'s' if len(pr) > 1 or '-' in pr[0] else ''} "
               f"{' and '.join(pr)} for unpacking (the unpacking list and the sorting checklists).", 7.0,
               color=MUTED)


# =========================================================================== knapsack 7: issues (page 2...)
def page_issue_list(doc, job, views, marks):
    """P2 (spec 5.2): the top and front views with their markers (height ticks for fused-area jumps), the overflow and
    zoomed views, then the numbered issue list"""
    krm = _marks_mod()
    p = doc.page("Issues", "Build", section="Issues")
    p.intro("Every issue of the build, numbered as the markers on the views (iso view on page 1). Severity: ✕ FAIL (a "
            "hard rule broken), ▲ WARN (a rule not met), ? CHECK (the guides leave it open). Issues of the whole build "
            "and copies not placed have no marker. Consumer colours as on page 1; the markers' colour is the severity.",
            size=7.0)
    if views:
        y0 = p.y
        _marked_main(doc, p, job, views, marks, "top", MX - 4.0, y0, CW / 2 + 4.0, 74.0, caption="TOP VIEW (X right, Y up)")
        _marked_main(doc, p, job, views, marks, "front", MX + CW / 2, y0, CW / 2 + 4.0, 74.0,
                     caption="FRONT VIEW (X right, Z up)")
        p.y = y0 + 74.0 + 7.0
        for key in ("iso", "top", "front"):
            _marked_extra(doc, job, marks, key)
    iss = marks["issues"]
    doc.need(20)
    doc.cur.h2("Issue list", f"{len(iss)} issue{'s' if len(iss) != 1 else ''}" if iss else "none")
    if not iss:
        doc.cur.note_box("No issue of status FAIL, WARN, CHECK or ERROR in this build.", "PASS")
    else:
        cols = [_Col("n", "#", 7, "right", weight="bold"), _Col("sev", "Sev.", 15), _Col("c", "Consumer", 27),
                _Col("part", "Part · copies", 29), _Col("w", "Where x, y, z", 20), _Col("v", "View", 13),
                _Col("r", "Rule", 21, weight=doc.ty.semibold), _Col("what", "What / action", 46)]
        rows = []
        for i in iss:
            rows.append(dict(n=str(i["n"]), sev=_sev_cell(i["severity"], doc), c=_issue_consumer(job, i),
                             part=_issue_part(job, i), w=_issue_where(i), v=_issue_view(i), r=i["rule"],
                             what=(i["what"] + (f": {i['action']}" if i.get("action") else ""))))
        tail = _legend_h(doc, "Issues of status INFO and PASS are on the Rule audit page.", 6.6)
        table(doc, cols, rows, size=6.6, tail=tail)
    _legend(doc, "Issues of status INFO and PASS are on the Rule audit page. Where: the arrow's point in the box frame "
                 "(mm from the front-left corner of the build floor). View: the image that marks it ('hidden': inside "
                 "the build, a hollow marker on the iso view).", 6.6)


def _issue_consumer(job, i):
    if i["kind"] in ("height",) or i.get("consumer") == "build":
        return {"text": "—", "color": MUTED}
    keys = [k for k in (i.get("consumers") or [i.get("consumer")])]
    rows = [job.cons_by_key.get(k) for k in keys]
    codes = [r.get("code", "–") if r else "–" for r in rows]
    if len(set(codes)) > 1:
        return " / ".join(codes)
    r = rows[0] if rows else None
    if r is None or r.get("key") is None:
        return "– Unassigned"
    return f"{r.get('code')} {r.get('display')}"


def _issue_part(job, i):
    by = {p.name: p for p in job.placed}
    if i["kind"] == "pair" and i.get("pair"):
        a, b = (by.get(x) for x in i["pair"])
        la = f"{job.part_label(a.template)} {a.copy}" if a is not None else i["pair"][0]
        lb = f"{job.part_label(b.template)} {b.copy}" if b is not None else i["pair"][1]
        return f"{la} / {lb}"
    if i["kind"] == "height":
        return "build"
    t = next((x for x in job.templates if x.name == i.get("template")), None)
    if t is None:
        return "build" if not i.get("template") else str(i["template"])
    nums = sorted(int(by[c].copy) for c in i.get("copies") or [] if c in by)
    if i["kind"] == "unplaced":
        nums_u = sorted(int(str(c).rsplit("_", 1)[1]) for c in i.get("copies") or [] if str(c).rsplit("_", 1)[-1].isdigit())
        return f"{job.part_label(t)} · cop{'y' if len(nums_u) == 1 else 'ies'} {', '.join(map(str, nums_u))}"
    n_all = len(_copies_of(job, t))
    cp = (f"all {n_all}" if nums and len(nums) == n_all and n_all > 1 else
          f"cop{'y' if len(nums) == 1 else 'ies'} {', '.join(map(str, nums))}") if nums else ""
    return f"{job.part_label(t)}" + (f" · {cp}" if cp else "")


def _issue_where(i):
    if i["kind"] == "height" and i.get("z_mm") is not None:
        return f"z {i['z_mm']:.0f}"
    a = i.get("anchor_mm")
    if a is None:
        return {"text": "—", "color": MUTED}
    return f"{a[0]:.0f}, {a[1]:.0f}, {a[2]:.0f}"


def _issue_view(i):
    if i.get("anchor_mm") is None and i["kind"] != "height":
        return {"text": "—", "color": MUTED}
    if not i.get("visible"):
        return {"text": "hidden", "color": MUTED}
    return i.get("image") or i.get("view") or "—"


# =========================================================================== knapsack 7: unpacking (spec 5.8)
UNPACK_TW, UNPACK_TH = 34.0, 30.0
UNPACK_MAX_THUMBS = 40                              # pictures on the unpacking page: at most this many ...
UNPACK_BUDGET_S = 10.0                              # ... within this time; the rows after them are text only


def _unpacking(job):
    """summary['unpacking'] (knapsack_v7.enrich_summary), else built here from the summary's nesting rows"""
    u = job.s.get("unpacking")
    if isinstance(u, dict):
        return u
    try:
        import knapsack_v7 as v7
        return v7.unpacking(job.s, job.placed, job.consumer_key)
    except Exception as e:
        log.debug("unpacking: %s", e)
        return dict(nested=[], cage=dict(present=False), removed=[], order_ok=True)


def _thumb_cam(d):
    """the camera that shows a way out longest: iso front right, iso back right, top, front"""
    d = np.asarray(d, float)
    cams = [_Camera(24, -55), _Camera(24, 35), _Camera(90, -90), _Camera(0, -90)]
    return max(cams, key=lambda c: float(np.linalg.norm(d - (d @ c.c) * c.c)))


def unpack_thumb(job, host, guest, row, w=UNPACK_TW, h=UNPACK_TH):
    """the picture of one nested copy: the host lightened (its colour 55 % towards white), the nested copy in full
    colour with its texture, and the way out (anchor -> exit) in screen mm. Returns (view, (anchor, exit) screen) or
    None"""
    d = row.get("dir_box")
    if d is None:
        return None
    pts = []
    for q in (host, guest):
        pts.append(np.asarray(q.template.mesh.vertices, float) @ np.asarray(q.R, float).T + np.asarray(q.t, float))
    a = np.asarray(row.get("anchor_mm") or (pts[1].min(0) + pts[1].max(0)) / 2, float)
    e = np.asarray(row.get("exit_mm") or a + 30.0 * np.asarray(d, float), float)
    allp = np.vstack(pts + [a[None, :], e[None, :]])
    lo = allp.min(0)
    box = tuple(float(x) for x in np.maximum(allp.max(0) - lo, 1.0))
    cam = _thumb_cam(d)
    hc = np.asarray(job.color_of(host.template), float)
    items = [(host.template.mesh, host.R, np.asarray(host.t, float) - lo, tuple(0.45 * hc + 0.55)),
             (guest.template.mesh, guest.R, np.asarray(guest.t, float) - lo, job.color_of(guest.template))]
    corners = np.array([[x, y, z] for x in (0, box[0]) for y in (0, box[1]) for z in (0, box[2])], float)
    sx, sy, _ = cam.project(corners)
    px = max(np.ptp(sx) * 1.06 / (w / 25.4 * VIEW_DPI), np.ptp(sy) * 1.06 / (h / 25.4 * VIEW_DPI), 1e-3)
    tex = [0, job.texture_of(guest.template)]
    v = render_view(items, box, cam, px, ss=2, floor=False, item_textures=tex, keep=True)
    g = render_view(items[1:], box, cam, px, ss=2, floor=False, item_textures=tex[1:], keep=True)
    ss = v["ss"]
    H, W = v["img"].shape[:2]
    alone = (g["cid"] >= 0).reshape(H, ss, W, ss).any(axis=(1, 3))
    shown = (v["cid"] == 1).reshape(H, ss, W, ss).any(axis=(1, 3))
    xray = alone & ~shown                               # where the host hides the nested copy: drawn through it
    img = np.array(v["img"])
    img[xray] = 0.70 * g["img"][xray] + 0.30 * img[xray]
    edge = xray & ~(np.roll(xray, 1, 0) & np.roll(xray, -1, 0) & np.roll(xray, 1, 1) & np.roll(xray, -1, 1))
    img[edge] = img[edge] * 0.35 + np.array(_rgb(INK)) * 0.65
    v = dict(img=img, extent=v["extent"], lines=[], px=v["px"])
    (ax_, ay_, _), (ex_, ey_, _) = cam.project((a - lo)[None, :]), cam.project((e - lo)[None, :])
    return v, ((float(ax_[0]), float(ay_[0])), (float(ex_[0]), float(ey_[0])))


def page_unpacking(doc, job, marks):
    """P4 (spec 5.8): the nested copies in the engine's verified take-apart order, each with its host chain, a picture
    with the way out and the direction in the box and in the host's own frame; the small-parts cage and its contents"""
    krm = _marks_mod()
    p = doc.page("Unpacking", "Unpacking", section="Unpacking")
    p.text(MX + CW, p.y - 6.0, "take the parts out in this order", 7.2, doc.ty.semibold, MUTED, ha="right")
    u = _unpacking(job)
    by = {q.name: q for q in job.placed}
    nested = [r for r in u.get("nested") or [] if isinstance(r, dict)]
    nest_iss = {}
    for i in marks["issues"]:
        if i.get("rule") == "P-NEST" or i.get("nested"):
            for c in i.get("copies") or []:
                nest_iss.setdefault(c, []).append(i["n"])
    if not nested:
        p.intro("No part lies in a cavity of another part in this build: take the parts out in any order.", size=7.4,
                color=INK)
    else:
        p.intro("A nested copy lies in an open cavity of another part (its host). Take it out along its way out before "
                "you blast or rinse the host; the way out is checked by the engine with the meshes and keeps the part "
                "gap. The direction is given in the box (+Z is up) and in the host's own CAD frame, which stays right "
                "once the host lies on the bench. Pictures: the host lightened, the nested copy in full colour (drawn "
                "through the host where the host hides it), the arrow its way out.", size=6.8)
    t0 = time.time()
    for k, r in enumerate(nested):
        host, guest = by.get(str(r.get("host"))), by.get(str(r.get("copy")))
        lab = lambda q, nm: (f"{job.part_label(q.template)} ({job.code_of(q.template)}) · copy {q.copy}" if q is not None
                             else str(nm))
        chain = [lab(by.get(c), c) for c in r.get("chain") or []]
        lines = [f"lies in: {chain[0]}" + "".join(f" → which lies in: {c}" for c in chain[1:]) if chain else
                 f"lies in: {lab(host, r.get('host'))}"]
        way = f"way out: {r.get('dir_text') or _dir_text(r.get('direction'))}"
        if _num(r.get("path_mm")) is not None:
            way += f" · {float(r['path_mm']):.0f} mm"
        if r.get("dir_host_text") and host is not None:
            way += " · " + str(r["dir_host_text"]).replace("the host's", f"the {job.part_label(host.template)}'s")
        lines.append(way)
        if _num(r.get("clearance_mm")) is not None:
            lines.append(f"distance on the way {float(r['clearance_mm']):.1f} mm (at least {_f(r.get('required_mm'), 1)} mm)")
        wl = [ln2 for ln in lines for ln2 in doc.ty.wrap(ln, CW - UNPACK_TW - 16.0, 7.0)]
        h = max(UNPACK_TH + 3.0, 8.0 + len(wl) * 7.0 * PT * 1.4)
        doc.need(h)
        p = doc.cur
        y0 = p.y
        p.text(MX + 2.0, y0 + 5.0, str(r.get("step", k + 1)), 11.0, "bold", INK)
        tx = MX + 9.0
        if host is not None and guest is not None and k < UNPACK_MAX_THUMBS and time.time() - t0 < UNPACK_BUDGET_S:
            try:
                th = unpack_thumb(job, host, guest, r)
            except Exception:
                log.exception("unpacking picture of %s", r.get("copy"))
                th = None
            if th is not None:
                v, (a_s, e_s) = th
                p.rect(tx, y0, UNPACK_TW, UNPACK_TH, fc="white", ec=LINE, lw=0.5, r=1.2)
                ix, iy, iw, ih = draw_view(p, tx + 0.8, y0 + 0.8, UNPACK_TW - 1.6, UNPACK_TH - 1.6, v)
                xa, xb, ya, yb = v["extent"]
                sc = iw / (xb - xa)
                tp = lambda q: (ix + (q[0] - xa) * sc, iy + (yb - q[1]) * sc)
                import matplotlib.patheffects as pe
                ov = krm.overlay(p)
                ov.annotate("", xy=tp(e_s), xytext=tp(a_s), zorder=8,
                            arrowprops=dict(arrowstyle="-|>,head_length=0.5,head_width=0.25", lw=0.9, color=INK,
                                            mutation_scale=10, shrinkA=0, shrinkB=0,
                                            path_effects=[pe.Stroke(linewidth=2.2, foreground="white"), pe.Normal()]))
        x1 = tx + UNPACK_TW + 4.0
        g = f"{lab(guest, r.get('copy'))}"
        p.text(x1, y0 + 4.0, g, 8.4, "bold", INK)
        if guest is not None:
            consumer_swatch(p, x1 + doc.ty.width(g, 8.4, "bold") + 2.0, y0 + 4.0, job.color_of(guest.template),
                            job.texture_of(guest.template), s=3.0)
        nums = sorted(set(nest_iss.get(str(r.get("copy")), []) + nest_iss.get(str(r.get("host")), [])))
        xb_ = MX + CW
        for n in nums[::-1]:
            iss = next(i for i in marks["issues"] if i["n"] == n)
            krm.draw_marker(krm.overlay(p), doc.ty, xb_ - krm.MARK_R, y0 + 2.6, n, iss["severity"])
            xb_ -= 2 * krm.MARK_R + 1.5
        yy = y0 + 4.0 + 7.0 * PT * 1.6
        for ln in wl:
            p.text(x1, yy, ln, 7.0, "normal", INK)
            yy += 7.0 * PT * 1.4
        p.y = y0 + h
        p.hline(MX, MX + CW, p.y - 1.2, LINE, 0.4)
    if not u.get("order_ok", True):
        doc.need(12)
        doc.cur.note_box("The engine could not confirm that the whole layout comes apart part by part in this order: "
                         "check the nested parts before you unpack.", "FAIL", size=7.2)
    if u.get("removed"):
        doc.need(12)
        doc.cur.note_box("Left out: could not be taken out of the parts around them: "
                         + ", ".join(str(x) for x in u["removed"]), "FAIL", size=7.2)
    # the small-parts cage
    cage = u.get("cage") if isinstance(u.get("cage"), dict) else {}
    if cage.get("present"):
        doc.need(22)
        p = doc.cur
        p.h2("Small-parts cage")
        sz = cage.get("size_mm") or []
        an = cage.get("anchor_mm") or []
        where = ""
        if len(an) >= 2:
            fx = "left" if an[0] < job.box[0] / 3 else ("right" if an[0] > 2 * job.box[0] / 3 else "middle")
            fy = "front" if an[1] < job.box[1] / 2 else "back"
            where = f" at x {an[0]:.0f}, y {an[1]:.0f} ({fy} {fx}" + (", floor)" if len(an) > 2 and an[2] < 40 else ")")
        p.text(MX, p.y + 3.0, f"{' x '.join(f'{float(x):.0f}' for x in sz)} mm{where}" if sz else "in the build", 7.6,
               "normal", INK)
        p.y += 5.0
        per = {}
        for c in cage.get("contents") or []:
            q = by.get(str(c.get("copy")))
            if q is None:
                continue
            k_ = (job.code_of(q.template), job.part_label(q.template))
            per[k_] = per.get(k_, 0) + 1
        txt = " · ".join(f"{code} {nm} ×{n}" for (code, nm), n in sorted(per.items()))
        p.y = p.para(MX, p.y + 3.0, CW, f"open the cage and take out: {txt}" if txt else "the cage holds no part", 7.4,
                     color=INK) + 2.0


# =========================================================================== knapsack 7: sorting checklists (5.10)
CHECK_ROWS, CHECK_ROW_H, CHECK_PIC = 12, 17.0, 14.0
THUMBS_BUDGET_S = 20.0                              # checklist pictures of one report; then a box glyph
CHECK_BOX, CHECK_BOX_GAP, CHECK_BOXES_LINE = 3.0, 0.45, 8
_THUMBS = {}                                        # (id(mesh), faces, rounded R, colour, tier) -> (mesh, image)
_THUMBS_MAX = 400


def _thumb_key(t, R, rgb, tier=0, size=CHECK_PIC):
    return (id(t.mesh), len(t.mesh.faces), np.round(np.asarray(R, float), 3).tobytes(),
            tuple(round(float(c), 3) for c in _rgb(rgb)), int(tier or 0), float(size))


def _thumb_cached(t, R, rgb, tier=0, size=CHECK_PIC):
    hit = _THUMBS.get(_thumb_key(t, R, rgb, tier, size))
    return hit is not None and hit[0] is t.mesh


def part_thumb(t, R, rgb, tier=0, size=CHECK_PIC):
    """the part alone in orientation R, iso camera from the front right, in rgb with its texture tier: a render_view
    result (no lines), cached across the build report and the consumer reports by template mesh and rounded R"""
    R = np.asarray(R, float)
    key = _thumb_key(t, R, rgb, tier, size)
    hit = _THUMBS.get(key)
    if hit is not None and hit[0] is t.mesh:
        return hit[1]
    V = np.asarray(t.mesh.vertices, float) @ R.T
    lo = V.min(0)
    box = tuple(float(x) for x in np.maximum(V.max(0) - lo, 1e-3))
    cam = _Camera(24, -55)
    corners = np.array([[x, y, z] for x in (0, box[0]) for y in (0, box[1]) for z in (0, box[2])], float)
    sx, sy, _ = cam.project(corners)
    px = max(np.ptp(sx), np.ptp(sy)) * 1.06 / (size / 25.4 * VIEW_DPI)
    v = render_view([(t.mesh, R, -lo, _rgb(rgb))], box, cam, max(px, 1e-3), ss=2, floor=False,
                    item_textures=[int(tier or 0)])
    v["lines"] = []
    if len(_THUMBS) >= _THUMBS_MAX:
        _THUMBS.pop(next(iter(_THUMBS)))
    _THUMBS[key] = (t.mesh, v)
    return v


def _consumer_parts(job, key):
    """the part types of one consumer (key; None = Unassigned) in name order: [dict(t, cps, unpl)]"""
    out = []
    for t in job.templates:
        if job.is_cage(t) or job.consumer_key(t) != key:
            continue
        cps = _copies_of(job, t)
        unpl = sorted(c for u, c in job.unplaced_t if u is t)
        if cps or unpl:
            out.append(dict(t=t, cps=cps, unpl=unpl))
    out.sort(key=lambda e: (job.part_label(e["t"]).casefold(), e["t"].name))
    return out


def page_sorting(doc, job, marks):
    """P5 (spec 5.10): one page per consumer, then the unassigned files: a picture, the part, its volume, size and
    height range, the quantity, one tick box per copy and where to find the copies (cavity -> unpacking step, cage).
    Two columns of up to 12 part types: 24 fit on one page; more continue on the next."""
    u = _unpacking(job)
    step = {str(r.get("copy")): r.get("step") for r in u.get("nested") or [] if isinstance(r, dict)}
    caged = {str(c.get("copy")) for c in (u.get("cage") or {}).get("contents") or [] if isinstance(c, dict)}
    rows = [r for r in job.consumers if r.get("key") is not None] + \
           [r for r in job.consumers if r.get("key") is None]
    first = True
    doc.thumb_t0 = time.time()
    for r in rows:
        ents = _consumer_parts(job, r.get("key"))
        if not ents:
            continue
        for k0 in range(0, len(ents), 2 * CHECK_ROWS):
            chunk = ents[k0:k0 + 2 * CHECK_ROWS]
            disp = r.get("display") if r.get("key") is not None else "Unassigned files"
            p = doc.page(disp if k0 == 0 else f"{disp} (checklist continues)", "Sorting checklist  ·  print for unpacking",
                         section="Sorting checklists" if first else None)
            p.label = "sorting checklist"
            p.right = f"{job.name}  ·  {_packed_text(job, with_time=False)}"
            first = False
            _checklist_head(doc, p, job, r, ents)
            y0 = p.y
            colw = (CW - 4.0) / 2
            for j, e in enumerate(chunk):
                col, row_ = divmod(j, CHECK_ROWS)
                _checklist_row(doc, p, job, e, MX + col * (colw + 4.0), y0 + row_ * CHECK_ROW_H, colw, step, caged)
            p.y = y0 + min(len(chunk), CHECK_ROWS) * CHECK_ROW_H + 3.0
            if k0 + 2 * CHECK_ROWS >= len(ents):
                miss = [(e["t"], len(e["unpl"])) for e in ents if e["unpl"]]
                if miss:
                    p.text(MX, p.y + 3.0, "NOT IN THIS BUILD:  " + "   ".join(f"{job.part_label(t)} ×{n}  (not placed)"
                                                                           for t, n in miss), 7.4, "bold", FAIL)
                    p.y += 6.0
                y = max(p.y + 4.0, BOTTOM - 10.0)
                for i, (lab, w_) in enumerate((("Notes", 62.0), ("Sorted by", 40.0), ("Checked by", 40.0), ("Date", 28.0))):
                    x = MX + sum((62.0, 40.0, 40.0, 28.0)[:i]) + 2.6 * i
                    p.text(x, y, lab, 6.8, "normal", MUTED)
                    p.hline(x + doc.ty.width(lab, 6.8) + 1.5, x + w_, y + 0.6, INK, 0.5)


def _checklist_head(doc, p, job, r, ents):
    n_cp = sum(len(e["cps"]) for e in ents)
    vols = sorted({v for v in (_vol_of(job, e["t"]) for e in ents) if v})
    consumer_swatch(p, MX, p.y + 3.0, r.get("color"), r.get("texture", 0), s=4.0)
    p.text(MX + 5.6, p.y + 3.0, r.get("code", "–"), 10.0, "bold", INK)
    txt = f"{n_cp} cop{'y' if n_cp == 1 else 'ies'} of {len(ents)} part{'' if len(ents) == 1 else 's'}"
    if vols:
        txt += "  ·  volume " + ", ".join(vols[:6]) + (" ..." if len(vols) > 6 else "")
    p.text(MX + CW, p.y + 3.0, txt, 7.6, "normal", INK, ha="right")
    p.y += 6.5
    p.hline(MX, MX + CW, p.y, INK, 0.5)
    p.y += 1.5


def _vol_of(job, t):
    f = job._fname.get(id(t)) if hasattr(job, "_fname") else None
    return f.volume if f is not None and f.recognised else None


def _checklist_row(doc, p, job, e, x, y, w, step, caged):
    t, cps = e["t"], e["cps"]
    ty = doc.ty
    p.rect(x, y + 0.6, w, CHECK_ROW_H - 1.2, fc="#f9fafb", ec=LINE, lw=0.4, r=1.0)
    cached = cps and _thumb_cached(t, cps[0].R, job.color_of(t), job.texture_of(t))
    if cps and (cached or time.time() - getattr(doc, "thumb_t0", time.time()) < THUMBS_BUDGET_S):
        try:
            v = part_thumb(t, cps[0].R, job.color_of(t), job.texture_of(t))
            draw_view(p, x + 1.2, y + 1.5, CHECK_PIC, CHECK_PIC, v)
        except Exception:
            log.exception("checklist picture of %s", t.name)
    elif cps:                                           # past the time budget: a box glyph in the part's colour
        consumer_swatch(p, x + 4.0, y + 12.0, job.color_of(t), job.texture_of(t), s=8.0)
    tx = x + CHECK_PIC + 3.0
    lab = job.part_label(t)
    vol = _vol_of(job, t)
    lw_ = w - CHECK_PIC - 3.0 - 9.0 - CHECK_BOXES_LINE * (CHECK_BOX + CHECK_BOX_GAP) - 1.0
    ll = ty.wrap(lab, lw_, 7.6, "bold")
    p.text(tx, y + 4.6, ll[0] + (" ..." if len(ll) > 1 else ""), 7.6, "bold", INK)
    if vol:
        p.text(tx, y + 8.0, vol, 6.4, "normal", MUTED)
    d = (t.info or {}).get("dims") or []
    size = "×".join(f"{float(x_):.0f}" for x_ in d[:3]) if len(d) >= 3 else "-"
    if cps:
        zl = min(float(_bounds(q)[0][2]) for q in cps)
        zh = max(float(_bounds(q)[1][2]) for q in cps)
        size += f" · z {zl:.0f}–{zh:.0f}"
    p.text(tx, y + 11.2, size, 6.4, "normal", INK)
    hints = []
    nest = sorted({step[q.name] for q in cps if q.name in step and step[q.name] is not None})
    n_nest = sum(1 for q in cps if q.name in step)
    if n_nest:
        hints.append(f"{n_nest} in a cavity → unpacking step {', '.join(map(str, nest))}")
    n_cage = sum(1 for q in cps if q.name in caged)
    if n_cage:
        hints.append("in small-parts cage" if n_cage == len(cps) else f"{n_cage} in small-parts cage")
    if hints:
        hl = ty.wrap("; ".join(hints), w - CHECK_PIC - 4.0, 6.0)
        p.text(tx, y + 14.4, hl[0] + (" ..." if len(hl) > 1 else ""), 6.0, ty.semibold, ACCENT)
    bx = x + w - CHECK_BOXES_LINE * (CHECK_BOX + CHECK_BOX_GAP) - 0.6
    p.text(bx - 1.6, y + 5.0, f"×{len(cps)}", 8.4, "bold", INK, ha="right")
    n = len(cps)
    if n > 2 * CHECK_BOXES_LINE:
        p.text(bx, y + 5.0, f"__ / {n}", 8.4, "normal", INK)
        p.text(bx, y + 9.0, "count the copies", 5.8, "normal", MUTED)
    else:
        for k in range(n):
            r_, c_ = divmod(k, CHECK_BOXES_LINE)
            p.rect(bx + c_ * (CHECK_BOX + CHECK_BOX_GAP), y + 2.4 + r_ * (CHECK_BOX + 1.0), CHECK_BOX, CHECK_BOX,
                   fc="white", ec=INK, lw=0.5, r=0.35, z=2)


def _setup_items(job):
    """the Setup list (moved from the 6.x cover to the technical part): printer, material, profile, gaps, walls, cage,
    cavities, run time and the values knapsack 7 fixes"""
    prof = str(job.cfg.get("print_profile", "balanced")).lower()
    sc = job.s.get("scarcity") if isinstance(job.s.get("scarcity"), dict) else {}
    wt = job.cfg.get("wall_top", job.cfg.get("wall_z"))
    try:
        import knapsack_v7 as v7
        pinned = v7.pinned_text(job.sns)
    except Exception:
        pinned = ("Orientation: set by the operator; the packer turns parts about Z only. Goal mix and quality are "
                  "fixed in knapsack 7.")
    cage = job.cfg.get("cage_small", True)
    nest = job.cfg.get("nest_cavities", True)
    return [("Printer", _build_info(job)["printer"]),
            ("Material", rb.MATERIALS.get(str(job.cfg.get("material", "PA12")).upper(), str(job.cfg.get("material", "PA12")))),
            ("Print profile", rb.PRINT_PROFILES.get(prof, prof)),
            ("Packed with", _engine_text(job.s)),
            ("Rule book", f"{rb.RULEBOOK_VERSION}, HP documents only (HP56 first)"),
            ("Fixed in knapsack 7", pinned),
            ("Grouping (default)", str(job.cfg.get("grouping", "scattered")) + _stagger_text(job.cfg)),
            ("Floor rule", str(job.cfg.get("floor_mode", "auto")) + _scarcity_text(sc, job.cfg)),
            ("Gaps", f"{_f(job.gap_required(), 1)} mm, dense parts {_f(job.cfg.get('dense_gap'), 1)} mm"),
            ("Walls / floor / top", f"{_f(job.cfg.get('wall_xy'), 1)} / {_f(job.cfg.get('wall_z'), 1)} / {_f(wt, 1)} mm"),
            ("Small-parts cage", (f"on, parts below {_f(job.cfg.get('cage_volume', 1.0), 1)} cm³, gap "
                                  f"{_f(job.cfg.get('cage_gap', 3.0), 1)} mm") if cage else "off"),
            ("Parts in cavities", (f"on, openings from {_f(job.cfg.get('nest_min_cavity_mm', 15.0), 0)} mm") if nest
             else "off"),
            ("Run time", _f(job.s.get("runtime_s"), 1, "s") + f"  ({_budgets_text(job.cfg)})")]


def consumer_legend(doc, p, job, x, y, w, size=7.0):
    """one row per consumer: swatch with its texture, code, name, part types and copies; returns the y below"""
    counts = _cons_counts(job)
    rows = [r for r in job.consumers if r.get("key") is not None] + [r for r in job.consumers if r.get("key") is None]
    colw = (w - 4.0) / 2
    for k, r in enumerate(rows):
        cx = x + (k % 2) * (colw + 4.0)
        cy = y + (k // 2) * (size * PT * 1.9)
        tyn, ncp = counts.get(r.get("key"), (0, 0))
        consumer_swatch(p, cx, cy, r.get("color"), r.get("texture", 0), s=3.2)
        p.text(cx + 4.4, cy, r.get("code", "–"), size, "bold", INK)
        nm = r.get("display") if r.get("key") is not None else "Unassigned (no consumer in the file name)"
        lab = doc.ty.wrap(f"{nm}  ·  {tyn} type{'' if tyn == 1 else 's'}, {ncp} cop{'y' if ncp == 1 else 'ies'}",
                          colw - 10.0, size)
        p.text(cx + 9.5, cy, lab[0] + (" ..." if len(lab) > 1 else ""), size, "normal", INK)
    return y + ((len(rows) + 1) // 2) * size * PT * 1.9


def page_views(doc, job, views):
    p = doc.page("Build views", "Technical pages", section="Build views", flow=0.0 if job.placed else 60.0)
    X, Y, Z = job.box
    items = _setup_items(job)
    p.h2("Setup")
    p.y = kv_list(p, MX, p.y + 1.0, CW, items, size=7.2, key_w=34.0) + 2.0
    doc.need(60)
    p = doc.cur
    p.intro(f"Orthographic views of the box ({X:g} × {Y:g} × {Z:g} mm), every part in its consumer's colour (stripes "
            f"for consumers 9-24; the code letters identify them). Dashed: the wall, floor and ceiling clearances. Blue "
            f"in the front view: the build height ({_f(job.height, 1)} mm).")
    if not views:
        p.note_box("There are no placed parts to show." if not job.placed else "The views could not be rendered.", "INFO")
        return
    doc.need(112.0)
    p = doc.cur
    iw, ih = view_rect(views["iso"], MX, p.y, CW, 106.0)[2:]
    draw_view(p, MX, p.y, CW, ih, views["iso"], "isometric (front right)" + _cut_text(views["iso"], job.box))
    p.y += ih + 7.0
    doc.need(86.0)
    p = doc.cur
    draw_view(p, MX, p.y, 87.0, 74.0, views["top"], "top (X right, Y up)")
    draw_view(p, MX + CW - 87.0, p.y, 87.0, 74.0, views["front"], "front (X right, Z up)", used_h=job.height,
              box=job.box, cam=views["front"]["cam"])
    p.y += 81.0
    n = len(job.consumers)
    doc.need(6.0 + ((n + 1) // 2) * 7.0 * PT * 1.9)
    p = doc.cur
    p.y = consumer_legend(doc, p, job, MX, p.y + 3.0, CW) + 2.0
    cage = [q for q in job.placed if job.is_cage(q.template)]
    if cage:
        p.swatch(MX, p.y + 2.0, job.color_of(cage[0].template))
        p.text(MX + 3.8, p.y + 2.0, "small-parts cage (its contents in their consumers' colours)", 6.8, "normal", MUTED)
        p.y += 4.0


def page_profile(doc, job, marks=None):
    """the fused area per height (P-JUMPS) with the numbered spots of the build report's height issues on the area
    chart and a strip of the front view under it that shares its height axis (where the parts sit at a jump)"""
    p = doc.page("Fused area per height", "Build", section="Fused area per height", flow=0.0 if job.placed else 60.0)
    hi_iss = [i for i in (marks or {}).get("issues", []) if i.get("kind") == "height" and i.get("n")]
    jm, pr = job.jumps, job.profile
    L1, L5, PX = jm["limit_1mm"], jm["limit_5mm"], jm["limit_peak"]
    fast = str(job.cfg.get("print_profile", "balanced")).lower() == "fast"
    p.intro(f"The fused area per layer should change gradually, have no peaks, and the build should start and finish "
            f"with small areas (HP56 p5-6 Fig 2, HP17). HP gives no numbers; knapsack defaults, adjustable (K24): at most "
            f"{100 * L1:.0f} % within 1 mm{' (Fast profile: +10 %)' if fast else ''}, {100 * L5:.0f} % over 5 mm, no layer "
            f"above {PX:g} x the reference area, the first and last {ONSET_MM:g} mm at most {ONSET_X:g} x, no near-zero gaps. "
            f"The reference area is the parts' volume over the compact build height"
            + (f" ({jm['A_ref'] / 100:.1f} cm²)" if jm.get("A_ref") else "") + "; changes are relative to the larger area, "
            "at least the reference. The jump from the empty powder below and above the build is no jump: the start and "
            "finish limits judge it."
            + (f" Peaks, start and finish are judged against {jm['A_pk'] / 100:.1f} cm², the area per layer at the middle of "
               "your density target: this build is sparser, and a good profile is a continuous one, not the smallest "
               "areas (knapsack 6.3)." if jm.get("A_pk") and jm.get("A_ref") and jm["A_pk"] > jm["A_ref"] + 1e-6 else ""),
            gap=3.5)
    if pr is None or not len(pr["A"]) or pr["A"].max() <= 0:
        p.note_box("No fused-area profile: the job has no placed parts.", "INFO")
        return
    nv = [v for v in jm["violations"] if v["kind"] != "gap"]
    ng = [v for v in jm["violations"] if v["kind"] == "gap"]
    tw = (CW - 5 * 3.0) / 6
    m1, m5 = jm.get("max_rel_1mm"), jm.get("max_rel_5mm")
    pk, on, fi = jm.get("peak"), jm.get("onset"), jm.get("finish")
    jud = lambda v, lim: None if v is None else ("PASS" if v <= lim + 1e-9 else "WARN")
    xs = lambda v: "-" if v is None else f"{v:.2f}×"
    a_pk = jm.get("A_pk") if jm.get("A_pk") and jm.get("A_ref") and jm["A_pk"] > jm["A_ref"] + 1e-6 else None
    pk_ref = "target area" if a_pk else "reference"
    tiles = [("Change in 1 mm", _pct(m1, 0), jud(m1, L1), f"limit {100 * L1:.0f} %"),
             ("Change over 5 mm", _pct(m5, 0), jud(m5, L5), f"limit {100 * L5:.0f} %"),
             ("Peak layer", xs(pk), jud(pk, PX), f"limit {PX:g}× {pk_ref}"),
             (f"Start ({ONSET_MM:g} mm)", xs(on), jud(on, ONSET_X), f"limit {ONSET_X:g}× {pk_ref}"),
             (f"Finish ({ONSET_MM:g} mm)", xs(fi), jud(fi, ONSET_X), f"limit {ONSET_X:g}× {pk_ref}"),
             ("Near-zero gaps", str(len(ng)), "PASS" if not ng else "WARN", "> 5 mm below 2 %")]
    for i, (lab, val, st, sub) in enumerate(tiles):
        tile(p, MX + i * (tw + 3.0), p.y, tw, 27.0, lab, val, sub, st, None if st is None else ("ok" if st == "PASS" else "check"))
    p.y += 35.0                                         # the legend sits above the area chart
    A, dz = pr["A"], pr["dz"]
    z = (np.arange(len(A)) + 0.5) * dz
    top = max(job.height or 0.0, float(z[np.flatnonzero(A > 0)[-1]]) + dz if (A > 0).any() else 0.0)
    xmax = max(10.0, top * 1.04)
    # three panels sharing the height axis: area, change within 1 mm, change over 5 mm
    aw = CW - 22.0
    y_area = p.y
    ax = p.axes(MX + 12.0, p.y, aw, 47.0)
    _style_axes(ax)
    if pr.get("before") is not None and len(pr["before"]):
        zb = (np.arange(len(pr["before"])) + 0.5) * dz
        ax.plot(zb, pr["before"] / 100.0, color="#aab1bd", lw=1.0, label=pr.get("before_label") or "after packing")
    ax.fill_between(z, A / 100.0, color=ACCENT, alpha=0.10, lw=0)
    ax.plot(z, A / 100.0, color=ACCENT, lw=1.5, label=(pr.get("after_label") or "final") if pr.get("before") is not None else "fused area",
            solid_joinstyle="round")
    for z0, z1 in jm.get("gaps", []):
        ax.axvspan(z0, z1, color=WARN, alpha=0.12, lw=0)
    aref = jm.get("A_ref")
    if aref:                                            # reference area, peak limit; start / finish bands at 1x
        ax.axhline(aref / 100.0, color=MUTED, lw=0.7, ls=(0, (3, 2)), label="reference area")
        ax.axhline(PX * (a_pk or aref) / 100.0, color=FAIL, lw=0.7, ls=(0, (3, 2)), alpha=0.7,
                   label=f"peak limit {PX:g}×" + (" target area" if a_pk else ""))
        span = jm.get("span")
        if span:
            for a0 in (span[0], span[1] - ONSET_MM):
                ax.axvspan(a0, a0 + ONSET_MM, color=SERIES_BASE, alpha=0.10, lw=0)
    for v in nv:
        k = int(np.clip(round(v["z_mm"] / dz - 0.5), 0, len(A) - 1))
        ax.plot([v["z_mm"]], [A[k] / 100.0], "o", ms=4.5, color=FAIL if v["kind"] in ("1mm", "5mm") else WARN,
                mec="white", mew=1.2, zorder=4)
    ax.set_xlim(0, xmax); ax.set_ylim(bottom=0, top=max(float(A.max()), PX * (a_pk or aref or 0.0)) / 100.0 * 1.12)
    ax.set_ylabel("fused area [cm²]", fontsize=6.8, color=MUTED)
    ax.tick_params(labelbottom=False)
    if pr.get("before") is not None or nv or aref:
        handles, labels = ax.get_legend_handles_labels()
        from matplotlib.lines import Line2D
        if any(v["kind"] in ("1mm", "5mm") for v in nv):
            handles.append(Line2D([], [], ls="none", marker="o", ms=4.5, color=FAIL, mec="white", mew=1.2))
            labels.append("jump")
        if any(v["kind"] not in ("1mm", "5mm") for v in nv):
            handles.append(Line2D([], [], ls="none", marker="o", ms=4.5, color=WARN, mec="white", mew=1.2))
            labels.append("peak / start / finish")
        ax.legend(handles, labels, loc="lower right", bbox_to_anchor=(1.0, 1.0), ncol=3, frameon=False,
                  handlelength=1.6, borderaxespad=0.2, prop=doc.ty.prop(6.4))
    if hi_iss:                                          # the numbered spots of the height issues, at their worst violation
        krm = _marks_mod()
        (x0a, x1a), (y0a, y1a) = ax.get_xlim(), ax.get_ylim()
        to_pg = lambda zz, aa: (MX + 12.0 + (zz - x0a) / (x1a - x0a) * aw, y_area + 47.0 - (aa - y0a) / (y1a - y0a) * 47.0)
        pts = [to_pg(i["z_mm"], A[int(np.clip(round(i["z_mm"] / dz - 0.5), 0, len(A) - 1))] / 100.0) for i in hi_iss]
        labs = krm.layout_markers((MX + 12.0, y_area, aw, 47.0), pts)
        ov = krm.overlay(p)
        for i, lab in zip(hi_iss, labs):
            ax.axvline(i["z_mm"], color=krm.SEV_COLOR.get(i["severity"], WARN), lw=0.6, ls=(0, (2, 1.5)), zorder=1)
            krm.draw_marker(ov, doc.ty, lab["x"], lab["y"], i["n"], i["severity"], ax=lab["ax"], ay=lab["ay"])
        marks.setdefault("drawn", {}).setdefault("chart", []).append([i["n"] for i in hi_iss])
    p.y += 49.0
    fv = ((marks or {}).get("views") or {}).get("front")
    if fv is not None and hi_iss:                       # where-strip: the front view, z running left to right
        img = fv["img"]
        xa_, xb_, ya_, yb_ = fv["extent"]
        H_ = img.shape[0]
        pxv = (yb_ - ya_) / H_
        r_top, r_bot = int(np.clip((yb_ - xmax) / pxv, 0, H_)), int(np.clip(yb_ / pxv, 0, H_))
        if r_bot - r_top > 2:
            strip = np.rot90(img[r_top:r_bot], -1)
            axs = p.axes(MX + 12.0, p.y, aw, 14.0)
            axs.imshow(strip, extent=(yb_ - r_bot * pxv, yb_ - r_top * pxv, 0, 1), aspect="auto",
                       interpolation="antialiased")
            axs.set_xlim(0, xmax); axs.set_ylim(0, 1); axs.set_axis_off()
            for i in hi_iss:
                axs.axvline(i["z_mm"], color=_marks_mod().SEV_COLOR.get(i["severity"], WARN), lw=0.8, ls=(0, (2, 1.5)))
            p.text(MX + 11.0, p.y + 6.0, "where", 6.2, doc.ty.semibold, MUTED, ha="right")
            p.text(MX + 11.0, p.y + 9.0, "(front)", 5.8, "normal", MUTED, ha="right")
            p.y += 16.0
    rel = jm.get("rel") or {}
    for kind, lim, lab in (("1mm", L1, "within 1 mm"), ("5mm", L5, "over 5 mm")):
        ax2 = p.axes(MX + 12.0, p.y, aw, 21.0)
        _style_axes(ax2)
        zz, rr = rel.get(kind, (np.zeros(0), np.zeros(0)))
        if len(rr):
            ax2.plot(zz, 100 * rr, color=INK, lw=0.9, solid_joinstyle="round")
            ax2.fill_between(zz, 100 * lim, 100 * rr, where=rr > lim, color=FAIL, alpha=0.25, lw=0, interpolate=True)
        ax2.axhline(100 * lim, color=FAIL, lw=0.8)
        ax2.text(1.012, 100 * lim, f"{100 * lim:.0f} %", color=FAIL, fontsize=6.2, ha="left", va="center",
                 transform=ax2.get_yaxis_transform(), clip_on=False, fontfamily=doc.ty.family, parse_math=False)
        ymax = max(100 * lim * 1.6, 100 * float(rr.max()) * 1.08 if len(rr) else 0)
        ax2.set_xlim(0, xmax); ax2.set_ylim(0, min(ymax, 105))
        ax2.set_ylabel(f"{lab.split()[-2]} mm [%]", fontsize=6.4, color=MUTED)    # change within 1 mm / over 5 mm
        if kind == "1mm":
            ax2.tick_params(labelbottom=False)
        p.y += 23.0
    ax2.set_xlabel("build height [mm]", fontsize=6.8, color=MUTED, labelpad=2)
    p.y += 8.0
    src = "the engine" if jm["source"] == "engine" else "this report from the profile shown"
    if jm.get("taper"):
        zs = sorted({_f(v["z_mm"], 1) for v in jm["taper"]}, key=float)
        src += (f"; the engine's {len(jm['taper'])} window(s) from the empty powder at the start / end of the build "
                f"(z {', '.join(zs[:4])} mm) are no jumps - the start and finish limits judge them")
    lay = A / (job.box[0] * job.box[1])
    mid = (z >= 0.2 * top) & (z <= 0.8 * top)
    if top > 0 and mid.any():
        p.intro(f"Layer density in the middle 60 % of the height (K25: as even as possible, HP56 Fig 2d; HP gives no "
                f"band): {100 * lay[mid].min():.1f}-{100 * lay[mid].max():.1f} %, mean {100 * lay[mid].mean():.1f} % of the "
                f"platform area. Shaded: the first and last {ONSET_MM:g} mm; the lower panels show the relative change "
                f"within 1 mm and over 5 mm. Violations found by {src}.", size=7.0)
    cs = job.s.get("cross_section") if isinstance(job.s.get("cross_section"), dict) else {}
    mb, ma = cs.get("metrics_before"), cs.get("metrics_after")
    if isinstance(ma, dict):
        doc.need(30)
        doc.cur.h2("Cross-section optimizer", "P-JUMPS, HP56 p6" + ("" if cs.get("enabled", True) else "  (off)"))
        # one row per stage, one column per metric (compact: the violations list below gets the room)
        metrics = (("max_jump_cm2", "Largest layer jump", "cm²"), ("peak_cm2", "Peak fused area", "cm²"),
                   ("rss_jumps_cm2", "All jumps (RSS)", "cm²"), ("critical_height_mm", "Critical height", "mm"))
        cols = [_Col("k", "", 26)] + [_Col(key, lab, 28, "right") for key, lab, _ in metrics] + [_Col("n", "Moves", 40)]
        mrows = []
        for lab, m in ((cs.get("before_label") or "after packing", mb), (cs.get("after_label") or "final", ma)):
            row = dict(k={"text": lab, "weight": doc.ty.semibold})
            for key, _, unit in metrics:
                row[key] = _f(_d(m, key), 1, unit) if isinstance(m, dict) else "-"
            mrows.append(row)
        moves = cs.get("moves")
        if cs.get("reverted"):                   # the engine undid the pass: the final layout has none of its moves
            mrows[-1]["n"] = "reverted (no move kept)"
        elif isinstance(moves, dict):
            mrows[-1]["n"] = f"{sum(int(_num(v) or 0) for v in moves.values())}: " + ", ".join(f"{k} {v}" for k, v in moves.items())
        table(doc, cols, mrows, size=6.8, pad=1.0)
    if nv or ng:
        # four violations per row: the issue number, height, check, value / limit
        cols = []
        for g in range(4):
            cols += [_Col(f"n{g}", "#", 5.0, "right", weight="bold"), _Col(f"z{g}", "Height", 10.5, "right",
                                                                            weight=doc.ty.semibold),
                     _Col(f"k{g}", "Check", 12.5), _Col(f"v{g}", "Value / limit", 16.5, "right", color=MUTED)]
        num_of = {}
        for i in hi_iss:
            for zc in i.get("cluster") or [i["z_mm"]]:
                num_of[round(float(zc), 3)] = str(i["n"])
        # as many as fit on the page; beyond that the worst ones by value / limit, listed by height
        doc.need(26)                                    # the heading and the first rows on one page
        viol = list(jm["violations"])
        room = BOTTOM - doc.cur.y - 9.0 - 5.0
        fit = max(3, int(room // (6.6 * PT * 1.36 + 2.0))) * 4
        if len(viol) > fit:
            sev = lambda v: (_num(v.get("value")) or 0.0) / max(_num(v.get("limit")) or 1.0, 1e-9)
            keep = sorted(sorted(range(len(viol)), key=lambda i: -sev(viol[i]))[:fit])
            viol = [viol[i] for i in keep]
        cells = []
        for v in viol:
            kind = str(v["kind"]).lower()
            val, lim = _num(v["value"]), _num(v["limit"])
            nn = num_of.get(round(float(v["z_mm"]), 3), "")
            if "gap" in kind:
                cells.append((nn, _f(v["z_mm"], 1), "zero gap", f"{_f(v['value'], 1)} mm"))
            elif kind in ("peak", "onset", "finish"):           # ratios to the reference area
                lab = {"peak": "peak", "onset": "start", "finish": "finish"}[kind]
                cells.append((nn, _f(v["z_mm"], 1), lab, ("-" if val is None else f"{val:.2f}×") + " / "
                              + ("-" if lim is None else f"{lim:g}×")))
            else:
                lab = "over 5 mm" if "5" in kind else "in 1 mm"
                fmt = lambda x: "-" if x is None else (f"{100 * x:.0f} %" if x <= 5 else f"{x:.2f}")
                cells.append((nn, _f(v["z_mm"], 1), lab, f"{fmt(val)} / {fmt(lim)}"))
        rows = []
        for i in range(0, len(cells), 4):
            row = {}
            for g, (nt, zt, kt, vt) in enumerate(cells[i:i + 4]):
                row.update({f"n{g}": nt, f"z{g}": zt, f"k{g}": kt, f"v{g}": vt})
            rows.append(row)
        n_all = len(jm["violations"])
        doc.cur.h2("Violations", f"{n_all} found" + (f", the {len(viol)} largest (value / limit) listed" if len(viol) < n_all else ""))
        table(doc, cols, rows, size=6.6, pad=1.0)


def _tilt(R):
    """knapsack_v7.tilt_of of a rotation, None when knapsack_v7 cannot be imported"""
    try:
        import knapsack_v7 as v7
        return v7.tilt_of(R)
    except Exception:
        return None


def _tilt_short(tl):
    """a tilt readout in one short line: '27.0° · CAD +Z → +Y', '0.0° · as imported', '90.0° · CAD +Y up'"""
    if not tl:
        return "-"
    t = float(tl["tilt_deg"])
    if t < 0.05:
        return "0.0° · as imported"
    if t > 179.95:
        return "180.0° · upside down"
    if tl.get("lean_to"):
        return f"{t:.1f}° · CAD {tl['axis_up']} → {tl['lean_to']}"
    return f"{t:.1f}° · CAD {tl['axis_up']} up"


def _spin(job, q):
    """the packer's turn about Z of a copy (knapsack_v7.spin_deg against the operator's rotation), degrees"""
    try:
        import knapsack_v7 as v7
        return v7.spin_deg(q.R, rb.base_rotation(getattr(q.template, "rules", None)))
    except Exception:
        return None


def page_parts(doc, job, terms):
    p = doc.page("Parts", "Technical pages", section="Parts", flow=0.0 if job.placed or job.templates else 60.0)
    p.intro("One block per part type with its consumer (code), then every copy: the volume number, the tilt the "
            "operator set (the angle between the part's CAD +Z and the build's up axis), the packer's turn about Z, "
            "the centre x, y, the Z range, the rule-book penalty recomputed on the copy's pose and its largest "
            "weighted terms (rule ids as in the rule audit). Copy labels carry the consumer code (A3 = consumer A, "
            "copy 3).")
    cols = [_Col("part", "Part / copy", 36), _Col("vol", "Volume", 19), _Col("tilt", "Tilt", 12, "right"),
            _Col("spin", "Z turn", 12, "right"), _Col("pos", "Centre x, y [mm]", 23, "right"),
            _Col("z", "Z range [mm]", 21, "right"), _Col("pen", "HP penalty", 14, "right"),
            _Col("terms", "Largest terms (rule, weighted)", 41)]
    by_t = {}
    for q in job.placed:
        by_t.setdefault(id(q.template), []).append(q)
    unpl = {}
    for t, c in job.unplaced_t:
        unpl.setdefault(id(t), []).append(c)
    rows, n_inexact = [], 0
    ts = list(job.templates) + [t for t, _ in job.unplaced_t if all(t is not x for x in job.templates)]
    ts = list({id(t): t for t in ts}.values())
    ts.sort(key=lambda t: (job.code_rank(job.consumer_key(t)) if not job.is_cage(t) else 10 ** 7,
                           job.part_label(t).casefold()))
    if not ts and isinstance(job.s.get("per_part"), list):
        for d in (d for d in job.s["per_part"] if isinstance(d, dict)):
            rows.append(dict(part={"text": str(d.get("name", "?")), "weight": "bold",
                                   "swatch": job.color_by_name.get(str(d.get("name")), (0.6, 0.62, 0.66))},
                             vol={"text": f"placed {d.get('placed', '?')} / {d.get('requested', '?')}  ·  "
                                          f"(details need the placed parts; restored job)", "color": MUTED},
                             _span="vol", _bg="#f4f5f8", _top=1.2))
    for t in ts:
        cps = sorted(by_t.get(id(t), []), key=lambda q: q.copy)
        cage = job.is_cage(t)
        req = int(getattr(t, "qty", 0) or 0)
        code = job.code_of(t)
        if cage:
            head = f"generated protection cage for the small parts (B-CAGE)  ·  {_vec(_d(job.s, 'cage', 'size_mm') or [], 4)} mm"
        else:
            cls = ", ".join((t.info or {}).get("classes") or []) or "no special class"
            st = _part_settings(job, t)
            in_cage = " · in the cage" if (t.info or {}).get("in_cage") else ""
            row_c = job.consumer_row(t)
            who = (f"{row_c.get('display')}" if row_c and row_c.get("key") is not None else "unassigned")
            head = f"{who}  ·  placed {len(cps)} / {req}{in_cage}  ·  {cls}" + (f"  ·  {'; '.join(st)}" if st else "")
        rows.append(dict(part={"text": (f"{code} " if code else "") + job.part_label(t), "weight": "bold",
                               "swatch": job.color_of(t)},
                         vol={"text": head, "color": INK}, _span="vol", _bg="#f4f5f8", _top=1.2))
        f = job._fname.get(id(t)) if not cage else None
        vol = f.volume if f is not None and f.recognised else "-"
        for q in cps:
            c = 0.5 * (np.asarray(q.lo, float) + np.asarray(q.hi, float))
            pen, ex, exact = terms.get(id(q), (None, [], True))
            tl = _tilt(q.R)
            sp = _spin(job, q)
            rows.append(dict(part={"text": f"{code}{q.copy}" if code else f"#{q.copy}", "color": MUTED},
                             vol={"text": vol, "color": MUTED},
                             tilt=f"{tl['tilt_deg']:.1f}°" if tl else "-",
                             spin=f"{sp:.0f}°" if sp is not None else "-",
                             pos=f"{c[0]:.1f}, {c[1]:.1f}", z=f"{float(q.lo[2]):.1f} - {float(q.hi[2]):.1f}",
                             pen=_f(pen, 2) + ("" if exact or pen is None else "*"),
                             terms=", ".join(f"{rule or term} {cv:.2f}" for rule, term, cv in ex[:3]) or
                             ("-" if not cage else "")))
            n_inexact += 0 if exact or pen is None else 1
        for c in sorted(unpl.get(id(t), [])):
            rows.append(dict(part={"text": f"{code}{c}" if code else f"#{c}", "color": MUTED},
                             vol={"text": "not placed", "status": "FAIL"}, _span="vol"))
    if not rows:
        p.note_box("No parts in this job.", "INFO")
    else:
        table(doc, cols, rows, size=6.8)
        if n_inexact:
            doc.need(6)
            doc.cur.intro(f"* without the cross-section term O-XSEC ({n_inexact} copies; its time budget ran out).",
                          size=6.6)
        doc.need(8)
        doc.cur.intro("Orientation: set by the operator for every part (knapsack 7); the packer only turns parts about "
                      "Z, which never changes the tilt. The rule terms judge the operator's orientation and the "
                      "packer's turn together.", size=6.6)
    page_groups(doc, job)
    page_nesting(doc, job)


def _families(job):
    """grouped families: the engine's summary['groups'], else measured here from the placements"""
    g = [f for f in job.s.get("groups") or [] if isinstance(f, dict)] if isinstance(job.s.get("groups"), list) else []
    if g:
        return g, "engine"
    out = []
    for t in job.templates:
        cps = [q for q in job.placed if q.template is t]
        if len(cps) < 2 or job.is_cage(t):
            continue
        try:
            grouping = rb.part_grouping(t, job.sns)
        except Exception:
            grouping = "-"
        same = all(np.allclose(np.asarray(q.R)[2], np.asarray(cps[0].R)[2], atol=1e-3) for q in cps)
        # base levels (UNDEFINED_TERMS 'level'): one plane - bottoms split where two neighbours differ by more than 1 mm;
        # with a stagger band (setting group_stagger; a job without it: one plane) a level holds the bottoms up to the
        # band - at most the copy height - above its lowest
        base = np.array([float(q.lo[2]) for q in cps])
        g = job.cfg.get("group_stagger")
        g = float(g) if isinstance(g, (int, float)) and not isinstance(g, bool) else 0.0
        band = max(1.0, min(g, min(float(q.hi[2] - q.lo[2]) for q in cps)))
        o = np.argsort(base)
        lab = np.zeros(len(base), int)
        if band <= 1.0 + 1e-9:
            lab[o] = np.r_[0, np.cumsum(np.diff(base[o]) > 1.0)]
        else:
            k, b0 = -1, None
            for j in o:
                if b0 is None or base[j] > b0 + band + 1e-6:
                    k, b0 = k + 1, float(base[j])
                lab[j] = k
        mid = np.array([(np.asarray(q.lo, float) + np.asarray(q.hi, float)) / 2.0 for q in cps])
        iu = np.triu_indices(len(cps), 1)
        dm = np.abs(mid[:, None, :2] - mid[None, :, :2])[iu]
        out.append(dict(template=t.name, grouping=grouping, members=len(cps), orientation_same=same,
                        base_mm=round(float(base.min()), 1),
                        levels_mm=[round(float(base[lab == k].min() if band > 1.0 + 1e-9 else np.median(base[lab == k])), 1)
                                   for k in range(int(lab.max()) + 1)],
                        per_level=np.bincount(lab).tolist(), aligned=int((dm < 3.0).sum())))
    return out, "report"


def _family_check(job, f):
    """(ok, problems) of a grouped family: the levels as the rule audit's U-GROUP level row judges them (a further level
    only when the copies fit on no lower one), else against the engine's levels_needed (level_quota), else one level;
    no aligned pairs; one orientation up to Z spins"""
    name = str(f.get("template", "?"))
    lv = [x for x in (_num(z) for z in (f.get("levels_mm") if isinstance(f.get("levels_mm"), (list, tuple)) else []))
          if x is not None]
    row = next((r for r in getattr(job, "audit_rows", None) or [] if r.get("rule") == "U-GROUP"
                and str(r.get("part")) == f"{name}: level"), None)
    need = _num(f.get("levels_needed"))
    bad = []
    if row is not None and str(row.get("status", "")).upper() in ("PASS", "WARN", "FAIL"):
        if str(row["status"]).upper() != "PASS":
            bad.append(f"{len(lv)} levels" if len(lv) > 1 else "level")
    elif len(lv) > (int(need) if need is not None else 1):
        bad.append(f"{len(lv)} levels" + (f", {int(need)} needed" if need is not None else ""))
    if _num(f.get("aligned")):
        bad.append(f"{_f(f.get('aligned'), 0)} aligned")
    if f.get("orientation_same") is False:
        bad.append("orientations differ")
    return not bad, bad


def page_groups(doc, job):
    fams, src = _families(job)
    count = lambda f: len(f["members"]) if isinstance(f.get("members"), list) else (_num(f.get("members")) or 0)
    fams = [f for f in fams if isinstance(f, dict) and count(f) >= 2]          # families: two copies or more
    if not fams:
        return
    doc.need(52)
    doc.cur.h2("Families of identical parts", "U-GROUP, P-NOARRAY" + ("" if src == "engine" else "  ·  measured by the report"))
    g = job.cfg.get("group_stagger")
    g = float(g) if isinstance(g, (int, float)) and not isinstance(g, bool) else 0.0
    plane = (f"with their bottoms staggered within {g:g} mm (one level: up to {g:g} mm above its lowest bottom; USER "
             "2026-12-07)" if g > 1.0 else "with their bottoms in one plane (within 1 mm)")
    doc.cur.intro(f"Grouped copies lie side by side {plane} and share the orientation "
                  "up to a rotation about Z; a further level only when the copies fit on no lower level (the rule audit's "
                  "U-GROUP row), with a similar number of copies per level, and no two copies on a common x or y line "
                  "(aligned: pairs x axes with centres within 3 mm; HP56 p17, USER 2026-10-17). Scattered copies fill gaps "
                  "anywhere and are listed for information.",
                  size=6.8)
    cols = [_Col("t", "Part", 42), _Col("g", "Grouping", 19), _Col("m", "Copies", 12, "right"),
            _Col("o", "Same orientation", 19), _Col("l", "Base levels [mm]", 36, "right"),
            _Col("n", "Copies per level", 22, "right"), _Col("a", "Aligned", 14, "right"), _Col("s", "", 14)]
    rows, rel = [], set(job.relaxed())
    for f in fams:
        if not isinstance(f, dict):
            continue
        lv = [x for x in (_num(z) for z in (f.get("levels_mm") if isinstance(f.get("levels_mm"), (list, tuple)) else []))
              if x is not None]
        per = f.get("per_level") if isinstance(f.get("per_level"), (list, tuple)) else None
        al = _num(f.get("aligned"))
        osame = f.get("orientation_same")
        grouped = str(f.get("grouping")) == "grouped"
        if not grouped:
            st = {"text": "-", "color": MUTED}
        else:
            st = {"text": "", "status": "PASS" if _family_check(job, f)[0] else "WARN"}
        name = str(f.get("template", "?"))
        tt = next((x for x in job.templates if x.name == name), None)
        shown = (f"{job.code_of(tt)} {job.part_label(tt)}".strip() if tt is not None and hasattr(job, "code_of") else name)
        rows.append(dict(t={"text": shown + ("  (relaxed)" if name in rel else ""),
                            "swatch": job.color_of(tt) if tt is not None else job.color_by_name.get(name)},
                         g=str(f.get("grouping", "-")), m=str(f.get("members", "-")) if not isinstance(f.get("members"), list)
                         else str(len(f["members"])),
                         o="-" if osame is None else ("yes" if osame else "no"),
                         l=", ".join(f"{z:.1f}" for z in lv[:4]) + (" ..." if len(lv) > 4 else "") if lv else _f(f.get("base_mm"), 1),
                         n=" / ".join(str(x) for x in per[:5]) + (" ..." if len(per) > 5 else "") if per and grouped else "-",
                         a=_f(al, 0) if grouped else "-", s=st))
    table(doc, cols, rows)
    doc.cur.y += 4.0


def _dir_text(d):
    """an extraction direction as text: +Z, -X+Y, or the unit vector when it is not a lattice direction"""
    try:
        v = [float(x) for x in d]
    except Exception:
        return "-"
    n = max(abs(x) for x in v) or 1.0
    u = [x / n for x in v]
    if all(abs(abs(x) - round(abs(x))) < 1e-3 for x in u):
        s = "".join(("+" if x > 0 else "-") + a for a, x in zip("XYZ", u) if abs(x) > 0.5)
        return s or "-"
    return "(" + ", ".join(f"{x:.2f}" for x in v) + ")"


def page_nesting(doc, job):
    """P-NEST: the copies that lie in the cavity of another part (summary 'nesting'), each with its host, the direction
    it comes out and the smallest distance to the host along that path"""
    rows_s = job.s.get("nesting")
    chk = job.s.get("nest_check") if isinstance(job.s.get("nest_check"), dict) else {}
    rows_s = rows_s if isinstance(rows_s, list) else []
    if not rows_s and not chk.get("removed"):
        return
    doc.need(40)
    doc.cur.h2("Nested parts", "P-NEST  ·  USER 2026-10-19, L0")
    doc.cur.intro("These copies lie in an open cavity or recess of a larger part (at least half of their surface inside "
                  "its convex hull). Each one can be taken out of its host after unpacking along a straight path that "
                  "keeps the part gap (checked exactly with the meshes, every sample of the path at least the gap + "
                  "0.1 mm); take the nested parts out before you blast or rinse the host. Closed cavities and cavities "
                  f"behind openings narrower than "
                  f"{_f(_num(chk.get('min_cavity_mm')) or job.cfg.get('nest_min_cavity_mm', 15.0), 0)} mm are never "
                  f"used." if chk else
                  "These copies lie in an open cavity or recess of a larger part and can be taken out along the given "
                  "direction.", size=6.8)
    cols = [_Col("c", "Copy", 48), _Col("h", "Lies in", 48), _Col("d", "Take out towards", 28),
            _Col("k", "Distance on the way [mm]", 34, "right"), _Col("p", "Path [mm]", 20, "right")]
    rows = []
    by_name = {q.name: q for q in job.placed}
    for r in rows_s:
        if not isinstance(r, dict):
            continue
        copy, host = str(r.get("copy", "?")), str(r.get("host", "?"))
        cl, rq = _num(r.get("clearance_mm")), _num(r.get("required_mm"))
        ok = r.get("direction") is not None and (cl is None or rq is None or cl >= rq - 0.01)
        qc, qh = by_name.get(copy), by_name.get(host)
        rows.append(dict(c={"text": job.label_of(qc) if qc is not None else copy,
                            "swatch": job.color_of(qc.template) if qc is not None else job.color_by_name.get(copy.rsplit("_", 1)[0])},
                         h={"text": job.label_of(qh) if qh is not None else host,
                            "swatch": job.color_of(qh.template) if qh is not None else job.color_by_name.get(host.rsplit("_", 1)[0])},
                         d={"text": _dir_text(r.get("direction")) if r.get("direction") is not None else "none",
                            "color": INK if ok else FAIL},
                         k=(f"{cl:.1f} (>= {rq:g})" if cl is not None and rq is not None else _f(cl, 1)),
                         p=_f(r.get("path_mm"), 0)))
    if rows:
        table(doc, cols, rows)
    if chk.get("removed"):
        doc.cur.note_box("Left out because they could not be taken out of the parts around them: "
                         + ", ".join(str(x) for x in chk["removed"]), status="FAIL", size=7.0)
    doc.cur.y += 4.0


# =========================================================================== print-risk areas (coloured part views)
# hp_penalty terms whose problem sits on faces (coloured in the views); the other terms concern the whole part
FACE_TERMS = ("stair", "top", "first", "bleed", "thinwall", "smallup", "cyl", "faces", "tiger")
ISSUE_BASE = (0.80, 0.80, 0.78)                     # neutral faces (knapsack_rules.issue_colors default)
ISSUE_VW, ISSUE_VH = 36.0, 33.0                     # one part view (mm)
PART_TERM_MIN = 0.1                                 # weighted contribution from which a part-level term is listed


def _issue_views(mesh, R, rgb, azim=-55.0, below_azim=None):
    """the part in orientation R seen from above and from below (bottom faces carry most problems); azim / below_azim:
    the cameras' azimuths (the build report: both from the front right)"""
    V = np.asarray(mesh.vertices, float) @ np.asarray(R, float).T
    lo = V.min(0)
    box = tuple(float(x) for x in np.maximum(V.max(0) - lo, 1e-3))
    out = {}
    below = _Camera(-24, azim if below_azim is None else below_azim)
    light = below.c - 0.35 * below.u - 0.45 * below.r     # lit from below as well: the bottom faces matter here
    below.light = light / np.linalg.norm(light)
    for k, cam in (("above", _Camera(24, azim)), ("below", below)):
        corners = np.array([[x, y, z] for x in (0, box[0]) for y in (0, box[1]) for z in (0, box[2])], float)
        sx, sy, _ = cam.project(corners)
        px = max(np.ptp(sx) * 1.06 / (ISSUE_VW / 25.4 * VIEW_DPI), np.ptp(sy) * 1.06 / (ISSUE_VH / 25.4 * VIEW_DPI), 1e-3)
        v = render_view([(mesh, R, -lo, rgb)], box, cam, px, ss=2, floor=False)
        v["lines"] = []
        out[k] = v
    return out


def _part_issues(job, terms, budget_s=25.0):
    """one entry per placed part type: the face problems of its first copy's orientation (knapsack_rules.issue_map),
    the part-level terms (explain_terms, via _copy_terms) and the two coloured views while the time budget lasts"""
    t0 = time.time()
    by_t = {}
    for q in job.placed:
        if not job.is_cage(q.template):
            by_t.setdefault(id(q.template), []).append(q)
    out = []
    for t in job.templates:
        cps = sorted(by_t.get(id(t), []), key=lambda q: q.copy)
        if not cps or getattr(t, "mesh", None) is None:
            continue
        poses = {}                                      # knapsack 7: copies differ by the packer's Z turn (tiger)
        for q in cps:
            poses.setdefault(np.round(np.asarray(q.R, float), 3).tobytes(), []).append(q)
        for group in list(poses.values())[:PART_ISSUE_POSES]:
            out.append(_part_issue(job, terms, t, cps, group, t0, budget_s, len(poses)))
    return out


PART_ISSUE_POSES = 3                                # print-risk entries per part type: its first distinct poses


def _part_issue(job, terms, t, cps, group, t0, budget_s, n_poses):
    """the print-risk entry of the copies `group` of part type t (one pose): the face problems (issue_map), the
    part-level terms and the two coloured views while the time budget lasts"""
    q = group[0]
    R = np.asarray(q.R, float)
    e = dict(t=t, q=q, R=R, copies=len(cps), issues=[], part=[], views=None, note=None, group=group,
             n_poses=n_poses, n_dirs=len({np.round(np.asarray(c.R, float)[2], 2).tobytes() for c in cps}))
    im = None
    try:
        im = rb.issue_map(t, R, job.sns, rb.part_weights(t, job.sns))
        e["issues"] = sorted((d for d in im["issues"] if d["faces"] > 0), key=lambda d: -d["share"])
    except Exception as ex:
        log.exception("issue map of %s failed", t.name)
        e["note"] = f"The face problems could not be computed: {type(ex).__name__}: {ex}"
    e["pen"], ex_terms, e["exact"] = terms.get(id(q), (None, [], True))
    e["part"] = [(rule, term, c) for rule, term, c in ex_terms if term not in FACE_TERMS and c >= PART_TERM_MIN]
    if im is not None and e["issues"]:
        if time.time() - t0 < budget_s:
            try:
                e["views"] = _issue_views(t.mesh, R, rb.issue_colors(im["mask"], base=ISSUE_BASE))
            except Exception as ex:
                log.exception("issue view of %s failed", t.name)
                e["note"] = f"The view could not be rendered: {type(ex).__name__}: {ex}"
        else:
            e["note"] = "View not rendered: the report's time budget for part views ran out."
    return e


def _share(s):
    s = 100.0 * float(s)
    return "< 0.1 %" if s < 0.1 else f"{s:.1f} %"


def _issue_block(doc, job, e):
    """one part: name line, the two views on the left, the problems (colour, area share, rule, fix) on the right"""
    ty = doc.ty
    lx = MX + 2 * ISSUE_VW + 6.0                       # legend column
    lw = MX + CW - lx
    s1, s2 = 7.2, 6.6
    l1, l2 = s1 * PT * 1.38, s2 * PT * 1.36
    # measure the legend
    rows = []
    for d in e["issues"]:
        fix = ty.wrap("Fix: " + d.get("fix", ""), lw - 4.0, s2)
        rows.append(("issue", d, fix))
    part = []
    for rule, term, c in e["part"]:
        title = (rb.RULE_BY_ID.get(rule) or {}).get("title", term)
        part.append((rule or term, ty.wrap(title, lw - 34.0, s2), c))
    note = ty.wrap(e["note"], lw, s2) if e["note"] else []
    h_leg = sum(l1 + len(f) * l2 + 1.4 for _, _, f in rows)
    if part:
        h_leg += l1 + 1.0 + sum(max(1, len(w)) * l2 + 0.8 for _, w, _ in part)
    h_leg += len(note) * l2 + (2.0 if note else 0.0)
    h_views = ISSUE_VH + 6.0 if e["views"] else 0.0
    h = 7.5 + max(h_views, h_leg, 8.0) + 3.0
    doc.need(h)
    p = doc.cur
    y0 = p.y
    # name line
    t = e["t"]
    p.swatch(MX, y0 + 4.0, job.color_of(t), 3.0)
    tname = (f"{job.code_of(t)} " if job.code_of(t) else "") + job.part_label(t)
    p.text(MX + 4.6, y0 + 4.0, tname, 8.6, "bold", INK)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        eu = [0.0 if abs(x) < 0.05 else x for x in Rot.from_matrix(e["R"]).as_euler("xyz", degrees=True)]
    grp = e.get("group") or [e["q"]]
    nums = ", ".join(str(c.copy) for c in grp[:6]) + (" ..." if len(grp) > 6 else "")
    tl = _tilt(e["R"])
    sub = (f"cop{'y' if len(grp) == 1 else 'ies'} {nums} of {e['copies']}"
           + (f"  ·  tilt {tl['tilt_deg']:.1f}°" if tl else f"  ·  orientation {eu[0]:.0f}, {eu[1]:.0f}, {eu[2]:.0f}°"))
    if e.get("n_poses", 1) > 1:
        sub += f"  ·  one of {e['n_poses']} poses (turns about Z)"
    if e["pen"] is not None:
        sub += f"  ·  HP penalty {_f(e['pen'], 2)}" + ("" if e.get("exact", True) else "*")
    p.text(MX + 4.6 + ty.width(tname, 8.6, "bold") + 3.0, y0 + 4.0, sub, 6.8, "normal", MUTED)
    y = y0 + 7.5
    # views
    if e["views"]:
        for i, k in enumerate(("above", "below")):
            x = MX + i * (ISSUE_VW + 2.0)
            p.rect(x, y, ISSUE_VW, ISSUE_VH, fc="white", ec=LINE, lw=0.5, r=1.4)
            draw_view(p, x + 1.0, y + 1.0, ISSUE_VW - 2.0, ISSUE_VH - 2.0, e["views"][k])
            p.text(x + ISSUE_VW / 2, y + ISSUE_VH + 3.4, f"from {k}", 6.6, "normal", MUTED, ha="center")
    elif not e["issues"]:
        p.para(MX, y + 4.0, 2 * ISSUE_VW, "no face problems in this orientation", s2, color=MUTED)
    # legend
    yy = y + 1.0
    for _, d, fix in rows:
        col = d.get("color", "#888888")
        p.swatch(lx, yy + s1 * PT, _rgb(col), 2.8)
        p.text(lx + 4.2, yy + s1 * PT, d.get("label", d.get("key", "?")), s1, ty.semibold, INK)
        p.text(lx + 4.2 + ty.width(d.get("label", ""), s1, ty.semibold) + 2.0, yy + s1 * PT, d.get("rule", ""), s2 - 0.2,
               "normal", MUTED)
        p.text(MX + CW, yy + s1 * PT, f"{_share(d['share'])} of the area", s2, ty.semibold, INK, ha="right")
        yy += l1
        for ln in fix:
            p.text(lx + 4.2, yy + s2 * PT * 0.9, ln, s2, "normal", MUTED)
            yy += l2
        yy += 1.4
    if part:
        yy += 0.6
        p.text(lx, yy + s2 * PT, "Whole part (no face)", s2, ty.semibold, MUTED)
        p.text(MX + CW, yy + s2 * PT, "weighted penalty", s2 - 0.4, "normal", MUTED, ha="right")
        yy += l1 + 0.4
        for rule, wl, c in part:
            p.text(lx + 4.2, yy + s2 * PT * 0.9, rule, s2, ty.semibold, INK)
            for j, ln in enumerate(wl):
                p.text(lx + 22.0, yy + s2 * PT * 0.9 + j * l2, ln, s2, "normal", INK)
            p.text(MX + CW, yy + s2 * PT * 0.9, f"{c:.2f}", s2, "normal", INK, ha="right")
            yy += max(1, len(wl)) * l2 + 0.8
    if note:
        yy += 1.0
        for ln in note:
            p.text(lx, yy + s2 * PT * 0.9, ln, s2, "normal", WARN)
            yy += l2
    p.y = y0 + h
    p.hline(MX, MX + CW, p.y - 1.5, LINE, 0.4)


def page_issues(doc, job, issues):
    p = doc.page("Print-risk areas", "Technical pages", section="Print-risk areas", flow=0.0 if issues else 60.0)
    p.intro("Each part type in the pose of its copies (up to three poses when the packer turned copies differently about "
            "Z), seen from above and from below. Faces are coloured "
            "by the problem they get when printed this way (knapsack_rules.issue_map: the thresholds of the rule-book "
            "penalty), grey faces are fine; a face with several problems takes the colour that comes first in the key. "
            "Problems of the whole part (warpage, cross-section changes, height, ...) have no face and are listed with "
            "their weighted penalty.")
    # key: every problem the rule book colours, in precedence order
    x, y = MX, p.y + 2.5
    for key in rb.ISSUE_PRECEDENCE:
        d = rb.ISSUES[rb.ISSUE_BIT[key]]
        w = 4.2 + doc.ty.width(d["label"], 6.8) + 5.0
        if x + w > MX + CW:
            x, y = MX, y + 4.2
        p.swatch(x, y, _rgb(d["color"]), 2.6)
        p.text(x + 3.6, y, d["label"], 6.8, "normal", INK)
        x += w
    w = 4.2 + doc.ty.width("no problem", 6.8) + 5.0
    if x + w > MX + CW:
        x, y = MX, y + 4.2
    p.swatch(x, y, ISSUE_BASE, 2.6)
    p.text(x + 3.6, y, "no problem", 6.8, "normal", MUTED)
    p.y = y + 5.0
    if not issues:
        p.note_box("No placed parts: the print risks are shown for the parts in their build orientation.", "INFO")
        return
    shown = [e for e in issues if e["issues"] or e["part"] or e["note"]]
    clean = list(dict.fromkeys(f"{job.code_of(e['t'])} {job.part_label(e['t'])}".strip() for e in issues
                               if not (e["issues"] or e["part"] or e["note"])))
    p.hline(MX, MX + CW, p.y, INK, 0.5)
    p.y += 1.5
    for e in shown:
        _issue_block(doc, job, e)
    if clean:
        doc.need(8)
        doc.cur.intro(f"No print risks on {_short_list(clean, 12)} (no coloured face, no part-level term of "
                      f"{PART_TERM_MIN:g} or more).", size=7.0, color=INK)


def _audit_rows(audit, summary, placed, unplaced, templates, settings):
    if isinstance(audit, (list, tuple)):                  # rows of audit_rows keep the text of their origin
        return [r for r in audit if isinstance(r, dict)], getattr(audit, "how", None) or "given to the report"
    if not placed and not unplaced:
        return None, "the audit needs the packed parts (this report was made from a summary only)"
    try:
        import knapsack_audit
    except Exception as e:
        return None, f"knapsack_audit is not available ({type(e).__name__}: {e})"
    try:
        return [r for r in knapsack_audit.audit(summary, placed, unplaced, templates, settings) if isinstance(r, dict)], \
            "knapsack_audit.audit"
    except Exception as e:
        log.exception("knapsack_audit.audit failed")
        return None, f"knapsack_audit.audit failed: {type(e).__name__}: {e}"


def _invariant_title(rid):
    """title of an audit invariant (knapsack_audit.INVARIANTS: INV-*, ORI-*, JUMPS, GROUP, ...) or '' """
    try:
        import knapsack_audit
        t = str(knapsack_audit.title_of(rid) or "")
        return t if len(t) <= 110 else t[:110].rsplit(" ", 1)[0] + " ..."     # cut between words, and say so
    except Exception:
        return ""


V7_HIDDEN_NA = ("U-FACE", "U-HOLES", "U-LOAD", "U-CRIT")     # per-part keys knapsack 7 dropped: always 'not applicable'


def page_audit(doc, job, rows, how):
    p = doc.page("Rule audit", "Technical pages", section="Rule audit", flow=60.0)
    if rows is not None:
        rows = [r for r in rows if not (str(r.get("rule")) in V7_HIDDEN_NA and str(r.get("status", "")).upper() == "INFO")]
    if rows is None:
        p.intro("Every rule of the rule book is checked against the packed build by knapsack_audit (statuses PASS, WARN, "
                "FAIL, AMBIG, INFO, ERROR).", gap=3.5)
        p.note_box(f"The rule audit was not run: {how}.", "INFO")
        return
    counts = {}
    for r in rows:
        s = str(r.get("status", "INFO")).upper()
        counts[s] = counts.get(s, 0) + 1
    p.intro(f"{len(rows)} checks ({how}). One or more rows per rule of the rule book plus build invariants; AMBIG marks a "
            f"rule whose sources contradict or leave the outcome open.", gap=1.5)
    x = MX
    for s in ("PASS", "WARN", "FAIL", "AMBIG", "ERROR", "INFO"):
        w = p.badge(x, p.y + 3.0, f"{s}  {counts.get(s, 0)}", s, size=7.4)
        x += w + 2.5
    p.y += 8.0
    # per rule: worst status, counts, sources
    order = [r["id"] for r in rb.RULES]
    by = {}
    for r in rows:
        by.setdefault(str(r.get("rule", "?")), []).append(r)
    ids = [i for i in order if i in by] + sorted(i for i in by if i not in order)
    p.h2("By rule")
    cols = [_Col("id", "Rule", 25, weight=doc.ty.semibold), _Col("title", "Title", 66), _Col("res", "Result", 19),
            _Col("n", "Rows", 28), _Col("src", "Sources", 40, color=MUTED)]
    trs = []
    for i in ids:
        rs = by[i]
        worst = max((str(r.get("status", "INFO")).upper() for r in rs), key=lambda s: STATUS_RANK.get(s, 0))
        cnt = {}
        for r in rs:
            s = str(r.get("status", "INFO")).upper(); cnt[s] = cnt.get(s, 0) + 1
        rule = rb.RULE_BY_ID.get(i)
        src = ", ".join(rule["sources"][:3]) if rule else ", ".join(sorted({str(r.get("source")) for r in rs if r.get("source")}))
        trs.append(dict(id=i, title=rule["title"] if rule else _invariant_title(i) or (rs[0].get("note") or "")[:90],
                        res={"text": "", "status": worst},
                        n=", ".join(f"{v} {k}" for k, v in sorted(cnt.items(), key=lambda kv: -STATUS_RANK.get(kv[0], 0))),
                        src=src))
    table(doc, cols, trs, size=6.6)
    bad = [r for r in rows if str(r.get("status", "")).upper() in ("FAIL", "ERROR", "WARN", "AMBIG")]
    if bad:
        bad.sort(key=lambda r: (-STATUS_RANK.get(str(r.get("status", "")).upper(), 0), str(r.get("rule"))))
        doc.need(30)
        doc.cur.h2("Findings", f"{len(bad)} rows with FAIL, ERROR, WARN or AMBIG")
        cols = [_Col("st", "Status", 17), _Col("rule", "Rule", 22, weight=doc.ty.semibold), _Col("part", "Part", 30),
                _Col("val", "Value", 24), _Col("exp", "Expected", 24), _Col("note", "Note", 61)]
        frs = []
        for r in bad:
            def fv(v):
                if isinstance(v, float):
                    return _f(v, 3 if abs(v) < 10 else 1)
                return "" if v is None else str(v)
            frs.append(dict(st={"text": "", "status": str(r.get("status")).upper()}, rule=str(r.get("rule", "")),
                            part=fv(r.get("part")), val=fv(r.get("value")), exp=fv(r.get("expected")),
                            note=fv(r.get("note")) + (f"  [{r.get('source')}]" if r.get("source") else "")))
        table(doc, cols, frs, size=6.5)


# ---- conflicts that concern a job (when the engine does not report conflicts_applied)
def _relevant_conflicts(job):
    used = list({id(q.template): q.template for q in job.placed}.values()) or [t for t in job.templates]
    used = [t for t in used if not job.is_cage(t)]
    info = lambda k: [t.name for t in used if (t.info or {}).get(k)]
    roles = lambda r: [t.name for t in used if any(isinstance(f, dict) and f.get("role") == r
                                                   for f in ((t.rules or {}).get("faces") or []))]
    material = str(job.cfg.get("material", "PA12")).upper()
    shares = {}
    for t in used:
        try:
            shares[t.name] = rb.part_shares(t, job.sns)
        except Exception:
            shares[t.name] = {"look": 0, "accuracy": 0, "mechanical": 0}
    look = [t.name for t in used if shares[t.name]["look"] >= 0.5 or (t.rules or {}).get("faces") or (t.rules or {}).get("cosmetic")]
    try:
        grouped = [t.name for t in used if rb.part_grouping(t, job.sns) == "grouped" and int(getattr(t, "qty", 1) or 1) > 1]
    except Exception:
        grouped = []
    thin = [t.name for t in used if ((t.info or {}).get("thin_share") or 0) >= 0.05]
    centre = [t.name for t in used if (t.rules or {}).get("critical") or (t.info or {}).get("warp_prone")
              or (t.info or {}).get("dense") or ((t.info or {}).get("thin_share") or 0) >= 0.05]
    cyl = [t.name for t in used if (t.info or {}).get("cylindrical") or ((t.info or {}).get("holes") or 0) > 0
           or (t.rules or {}).get("holes_critical")]
    small_plate = [t.name for t in used if (t.info or {}).get("plate") and not (t.info or {}).get("big")]
    every = [t.name for t in used]
    rel = {
        "K1": info("flat_panel") or info("plate"), "K2": info("long_thin"), "K3": every, "K4": roles("text_embossed"),
        "K5": every, "K6": grouped, "K7": every, "K8": look, "K10": info("dense"), "K11": info("dense"),
        "K13": every, "K14": every, "K15": every, "K16": centre if len(centre) > 1 else [],
        "K17": small_plate + [n for n in thin if n not in small_plate], "K18": cyl, "K19": grouped,
        "K20": [n for n in info("long_thin") if n in cyl or (next((t for t in used if t.name == n), None).rules or {}).get("load_axis")],
        "K21": every, "K23": look if material == "PA12W" else [], "K24": every, "K25": every, "K27": every,
        "K30": info("dense"), "K31": every if material == "TPU" else [], "K35": every,
        "K36": grouped if float(job.cfg.get("group_stagger") or 0) > 1.0 else [],
    }
    return {k: v for k, v in rel.items() if v and k in rb.CONFLICT_BY_ID}


def page_rules(doc, job):
    p = doc.page("Rule hierarchy and conflicts", "Technical pages", section="Hierarchy and conflicts", flow=110.0)
    mode = "hp"                                         # rule book 4: one resolution per conflict
    p.intro(f"Rule book {rb.RULEBOOK_VERSION}: HP documents and HP partners only - the official 5600 guide (HP56) first, "
            f"other HP / HP-partner documents only where HP56 is silent; knapsack defaults (PB) where HP gives no number. "
            f"When two rules pull a part in different directions the higher level wins; within L2 / L3 the part's goal mix "
            f"weights the terms.", gap=3.0)
    # hierarchy ladder
    by_level = {}
    for r in rb.RULES:
        by_level.setdefault(int(r["level"]), []).append(r["id"])
    for lv in sorted(rb.LEVELS):
        lab = rb.LEVELS[lv]
        ids = ", ".join(by_level.get(lv, [])) or "-"
        lines = doc.ty.wrap(ids, CW - 80.0, 6.6)
        lab_h = len(doc.ty.wrap(lab, 60.0, 7.2, doc.ty.semibold)) * 7.2 * PT * 1.38
        h = max(9.0, 4.0 + len(lines) * 6.6 * PT * 1.36 + 2.5, lab_h + 4.0)
        doc.need(h + 1)
        p = doc.cur
        hl = lv == 2
        p.rect(MX, p.y, CW, h, fc=ACCENT_SOFT if hl else "#f7f8fa", r=1.4)
        p.rect(MX + 2.5, p.y + h / 2 - 2.6, 9.0, 5.2, fc=INK if lv <= 1 else (ACCENT if hl else SERIES_BASE), r=1.0)
        p.text(MX + 7.0, p.y + h / 2 + 1.0, f"L{lv}", 7.0, "bold", "white", ha="center")
        p.para(MX + 14.0, p.y + (h - lab_h) / 2 + 7.2 * PT * 0.95, 60.0, lab, 7.2, doc.ty.semibold)   # centred
        for j, ln in enumerate(lines):
            p.text(MX + 77.0, p.y + 4.4 + j * 6.6 * PT * 1.36, ln, 6.6, "normal", MUTED)
        p.y += h + 1.2
    p.text(MX + CW, p.y + 2.6, "higher rows win", 6.4, "normal", MUTED, ha="right")
    p.y += 5.0
    # conflicts
    ca = job.s.get("conflicts_applied")
    rows = []
    if isinstance(ca, list):
        src = "conflicts the engine applied to this job"
        for c in ca:
            if not isinstance(c, dict) or not c.get("id"):
                continue
            k = rb.CONFLICT_BY_ID.get(str(c["id"]))
            parts = c.get("parts")
            parts = _short_list(parts, 8) if isinstance(parts, (list, tuple)) else ("" if parts is None else str(parts))
            rows.append((str(c["id"]), k, c.get("resolution"), parts))
        others = []
    else:
        src = "conflicts that concern the parts of this job (the engine did not report conflicts_applied)"
        rel = _relevant_conflicts(job)
        for k in rb.CONFLICTS:
            if k["id"] in rel:
                rows.append((k["id"], k, None, _short_list(rel[k["id"]], 4) if len(rel[k["id"]]) < len(job.templates) or
                             len(job.templates) <= 2 else "all parts"))
        others = [k["id"] for k in rb.CONFLICTS if k["id"] not in rel]
    doc.need(30)
    doc.cur.h2("Conflicts", src)
    cols = [_Col("id", "", 10, weight="bold"), _Col("t", "Conflict", 48), _Col("r", "Resolution", 86), _Col("p", "Parts", 34)]
    trs = []
    for cid, k, given, parts in rows:
        # schema of rule book 4: resolution = {"hp": text}; the engine's own text when it reports one
        res = (k or {}).get("resolution", {})
        txt = given if isinstance(given, str) and given else ((res.get(mode) or "") if isinstance(res, dict) else str(res))
        trs.append(dict(id=cid, t=(k or {}).get("title", "unknown conflict (not in rule book " + rb.RULEBOOK_VERSION + ")"),
                        r=txt, p=parts or "-"))
    if trs:
        table(doc, cols, trs, size=6.6)
    else:
        doc.cur.note_box("No conflict applies to this job.", "INFO")
    if others:
        doc.need(10)
        doc.cur.y += 2.0
        doc.cur.y = doc.cur.para(MX, doc.cur.y + 3.0, CW, "Not relevant for this job: " + ", ".join(others) + ".", 6.8, color=MUTED)


def _step_xy(x, y):
    """points of a step line (value held until the next sample)"""
    x = np.asarray(x, float); y = np.asarray(y, float)
    if len(x) < 2:
        return x, y
    xs = np.repeat(x, 2)[1:]; ys = np.repeat(y, 2)[:-1]
    return xs, ys


def _tiers(job):
    """the tiered J of the summary (knapsack_core.objective: J = J0 + J1 + Js), or None for an engine before the
    tiers. objective.terms are contributions to J (they add up to J: 'unplaced' = J0, 'quality' and 'group' hold their
    J1 units, the continuous terms their share of Js); objective.terms_raw the same terms uncompressed. Returns dict(J0, J1, Js, r, cap, J1q, J1g, soft {term: its share of Js}, raw {term: as it
    enters r}, items [what makes up J1])."""
    obj = job.s.get("objective") if isinstance(job.s.get("objective"), dict) else {}
    tr = obj.get("tiers")
    if not isinstance(tr, dict):
        return None
    J0, J1, Js = (_num(tr.get(k)) for k in ("J0", "J1", "Js"))
    if J0 is None or J1 is None or Js is None:
        return None
    c = _jconst()
    jt = tr.get("J1_terms") if isinstance(tr.get("J1_terms"), dict) else {}
    j1 = {k: _num(jt.get(k)) or 0.0 for k in ("quality", "group")}
    num = lambda d: {str(k): _num(v) for k, v in d.items() if _num(v) is not None} if isinstance(d, dict) else {}
    soft = {k: max(0.0, v - j1.get(k, 0.0)) for k, v in num(obj.get("terms")).items() if k != "unplaced"}
    raw = {k: max(0.0, v - j1.get(k, 0.0)) for k, v in num(obj.get("terms_raw")).items() if k != "unplaced"}
    items, lv_units = [], 0.0
    for f in [f for f in job.s.get("groups") or [] if isinstance(f, dict)] if isinstance(job.s.get("groups"), list) else []:
        need, lv = _num(f.get("levels_needed")), f.get("levels_mm")
        if str(f.get("grouping")) != "grouped" or need is None or not isinstance(lv, (list, tuple)) or len(lv) <= need:
            continue
        u = c["level"] * (len(lv) - need)
        lv_units += u
        items.append(f"{f.get('template', '?')}: {len(lv)} levels where {need:.0f} are needed (+{u:.0f})")
    if j1["group"] - lv_units > 0.5:
        items.append(f"grouped copies outside their family's up axis (+{j1['group'] - lv_units:.0f})")
    if j1["quality"] > 0.5:
        rel = job.relaxed()
        items.append("copies in a relaxed orientation" + (f" of {_short_list(rel, 4)}" if rel else "")
                     + f" (+{j1['quality']:.1f})")
    return dict(J0=J0, J1=J1, Js=Js, r=_num(tr.get("r")), cap=_num(tr.get("soft_cap")) or c["soft_cap"],
                J1q=j1["quality"], J1g=j1["group"], soft=soft, raw=raw, items=items, c=c)


def _term_bars(doc, p, ks, vals, notes, h):
    """horizontal bars of J terms from p.y (labels left, value and a muted note right of each bar)"""
    ax = p.axes(MX + 26.0, p.y, CW - 30.0, h)
    y = np.arange(len(ks))[::-1]
    ax.barh(y, vals, height=0.55, color=ACCENT, lw=0)
    ax.set_yticks(y); ax.set_yticklabels(ks, fontsize=6.8, color=INK, fontfamily=doc.ty.family)
    top = max(float(vals.max()) if len(vals) else 0.0, 1e-6)
    for yy, v, n in zip(y, vals, notes):
        ax.text(v + top * 0.015, yy, f"{v:.2f}" + (f"   {n}" if n else ""), va="center", fontsize=6.2, color=MUTED,
                fontfamily=doc.ty.family)
    _style_axes(ax); ax.grid(axis="y", visible=False)
    ax.set_xlim(0, top * (1.32 if any(notes) else 1.15))
    ax.spines["left"].set_visible(False); ax.tick_params(axis="y", length=0)


def page_optimizer(doc, job):
    tiers = _tiers(job)                                 # the tiles, the text and the bars stay on one page
    p = doc.page("Holistic layout", "Technical pages", section="Holistic layout", flow=150.0 if tiers else 90.0)
    p.intro("How the layout was judged and searched: the holistic objective J (DESIGN 3.4, lower is better), the global "
            "optimizer (parallel tempering over part order and orientations, a relaxed search for copies that fit in no "
            "locked orientation, then compaction, the level merge of grouped families, the cross-section optimizer and, "
            "in floor mode 'always', the settle pass) and the scarcity of the build volume that scales the floor rule "
            "(P-FLOOR, K7).")
    obj = job.s.get("objective") if isinstance(job.s.get("objective"), dict) else None
    opt = job.s.get("optimizer") if isinstance(job.s.get("optimizer"), dict) else None
    sc = job.s.get("scarcity") if isinstance(job.s.get("scarcity"), dict) else None
    # ---- objective
    p.h2("Objective", ("J = J0 + J1 + Js" if tiers else None) if obj else "not reported by the engine")
    terms = {k: _num(v) for k, v in obj["terms"].items() if _num(v) is not None} \
        if obj and isinstance(obj.get("terms"), dict) else {}
    if tiers:
        c, T = tiers["c"], tiers
        jg = _num(opt.get("J_greedy")) if opt else None
        jf = (_num(opt.get("J_final")) if opt else None) or _num(obj.get("J"))
        n_un = int(round(T["J0"] / c["unplaced"])) if c["unplaced"] else 0
        j1_sub = (f"grouped families {T['J1g']:.0f} · relaxed copies {T['J1q']:.0f}" if T["J1"] > 0
                  else "every grouping and orientation requirement met")
        tiles = [("Objective J", _f(obj.get("J"), 2),
                  (f"greedy {jg:.2f} → final {jf:.2f}" if jg is not None and jf is not None else "lower is better")),
                 ("J0 · fit (L0)", _f(T["J0"], 0),
                  f"{n_un} part{'' if n_un == 1 else 's'} not placed × {c['unplaced']:g}" if n_un else "every part placed"),
                 ("J1 · your requirements (L1)", _f(T["J1"], 0), j1_sub),
                 ("Js · soft block (L2-L5)", _f(T["Js"], 2),
                  f"r = {_f(T['r'], 1)}, always below {T['cap']:g}")]
        tw, gx, th = (CW - 3 * 3.0) / 4, 3.0, 27.0
        for i, (lab, val, sub_) in enumerate(tiles):
            tile(p, MX + i * (tw + gx), p.y, tw, th, lab, val, sub_)
        p.y += th + 3.0
        p.intro(f"J ranks layouts by the rule hierarchy. J0: {c['unplaced']:g} per part that did not fit. J1: your part "
                f"requirements in whole units - {c['level']:g} per base level of a grouped family beyond the levels it "
                f"needs, {c['orient']:g} per grouped copy outside the family's up axis, {c['relaxed']:g} + "
                f"{c['relax_j']:g} per unit of penalty above the lock for each copy in a relaxed orientation. Js: the "
                f"continuous terms add up to r and are compressed to {T['cap']:g} r / ({T['cap']:g} + r), always below "
                f"{T['cap']:g}: no soft term can pay for a J1 unit or a part, and the soft terms still trade among "
                f"themselves as in their plain sum. Every stage compares layouts by (copies not placed, J), so fitting "
                f"every part comes first.", size=6.6)
        if T["items"]:
            p.intro(f"J1 of this layout ({T['J1']:.0f}): " + "; ".join(T["items"]) + ".", size=6.6, color=INK)
        ks = sorted(T["soft"], key=lambda k: -T["soft"][k])
        if ks and T["Js"] > 0:
            doc.need(12.0 + 5.2 * len(ks))
            p = doc.cur
            p.text(MX, p.y + 3.0, "Soft block Js by term: each term's contribution to J (they add up to Js); raw = the "
                   "term as it enters r (terms_raw: before the soft cap)", 6.6, "normal", MUTED)
            p.y += 5.0
            h = 6.0 + 5.2 * len(ks)
            _term_bars(doc, p, ks, np.array([T["soft"][k] for k in ks]),
                       [f"raw {T['raw'][k]:.1f}" if k in T["raw"] else "" for k in ks], h)
            p.y += h + 6.0                              # room for the axis labels
    elif terms:                                         # an engine before the tiered J: the terms add up to J
        p.text(MX, p.y + 3.0, "Terms of J (they add up to J)", 6.6, "normal", MUTED)
        p.y += 5.0
        ks = sorted(terms, key=lambda k: -terms[k])
        h = 6.0 + 5.2 * len(ks)
        ax = p.axes(MX + 26.0, p.y, 110.0, h)
        y = np.arange(len(ks))[::-1]
        vals = np.array([terms[k] for k in ks])
        ax.barh(y, vals, height=0.55, color=ACCENT, lw=0)
        ax.set_yticks(y); ax.set_yticklabels(ks, fontsize=6.8, color=INK, fontfamily=doc.ty.family)
        for yy, v in zip(y, vals):
            ax.text(v + vals.max() * 0.015, yy, f"{v:.2f}", va="center", fontsize=6.2, color=MUTED, fontfamily=doc.ty.family)
        _style_axes(ax); ax.grid(axis="y", visible=False)
        ax.set_xlim(0, max(vals.max() * 1.15, 1e-6))
        ax.spines["left"].set_visible(False); ax.tick_params(axis="y", length=0)
        x0 = MX + 142.0
        p.text(x0, p.y + 5.0, "J", 7.0, doc.ty.semibold, MUTED)
        p.text(x0, p.y + 13.0, _f(obj.get("J"), 2), 15, "bold")
        if opt and _num(opt.get("J_greedy")) is not None:
            jg, jf = _num(opt.get("J_greedy")), _num(opt.get("J_final")) or _num(obj.get("J"))
            p.para(x0, p.y + 18.0, 36.0, f"greedy {jg:.2f}" + (f" → final {jf:.2f} ({100 * (jf - jg) / jg:+.0f} %)"
                                                               if jf is not None and jg else ""), 6.6, color=MUTED)
        p.y += h + 6.0                                  # room for the axis labels
    elif obj and _num(obj.get("J")) is not None:
        p.text(MX, p.y + 4.0, f"J = {_f(obj.get('J'), 2)}", 9, "bold")
        p.y += 8.0
    # ---- optimizer convergence (+ the finish line and the winner's provenance: up to four lines of 6.8 pt)
    fin = " ".join(x for x in ((_finish_text(opt), _provenance_text(opt)) if opt else ()) if x)
    doc.need(70 + (16.0 if fin else 0.0))
    p = doc.cur
    p.h2("Optimizer convergence", None if opt else "the global optimizer did not run or was not reported")
    if opt:
        info = [("Method", str(opt.get("method", "-"))), ("Chains", str(opt.get("chains", "-"))),
                ("Evaluations", _f(opt.get("evaluations"), 0)), ("Run time", _f(opt.get("runtime_s"), 1, "s")),
                ("J greedy / final", f"{_f(opt.get('J_greedy'), 2)} / {_f(opt.get('J_final'), 2)}")]
        x = MX
        for k, v in info:
            p.text(x, p.y + 3.0, k, 6.6, "normal", MUTED)
            p.text(x, p.y + 7.4, v, 8.2, doc.ty.semibold, INK)
            x += CW / len(info)
        p.y += 11.0
        if fin:
            p.y = p.para(MX, p.y + 3.0, CW, fin, 6.8, color=MUTED) + 1.0
        tr = [r for r in (opt.get("trace") or []) if isinstance(r, (list, tuple)) and len(r) >= 2
              and _num(r[0]) is not None and _num(r[1]) is not None]
        if len(tr) >= 1:
            t_ = np.array([_num(r[0]) for r in tr]); J_ = np.array([_num(r[1]) for r in tr])
            H_ = np.array([(_num(r[2]) if len(r) > 2 and _num(r[2]) is not None else np.nan) for r in tr])
            P_ = np.array([(_num(r[3]) if len(r) > 3 and _num(r[3]) is not None else np.nan) for r in tr])
            tc = [(_num(r[0]), _num(r[1])) for r in (opt.get("trace_coarse") or [])
                  if isinstance(r, (list, tuple)) and len(r) >= 2 and _num(r[0]) is not None and _num(r[1]) is not None]
            panels = [("best J (full resolution)", J_, ACCENT, "{:.1f}"), ("build height [mm]", H_, INK, "{:.0f}")]
            if np.isfinite(P_).any() and np.nanmax(P_) != np.nanmin(P_):
                panels.append(("parts placed", P_, INK, "{:.0f}"))
            pw = (CW - 12.0 - 8.0 * (len(panels) - 1)) / len(panels)
            for i, (lab, v, col, fmt) in enumerate(panels):
                ax = p.axes(MX + 10.0 + i * (pw + 8.0), p.y + 2.0, pw, 38.0)
                _style_axes(ax)
                ok = np.isfinite(v)
                if i == 0 and tc:                      # the search itself: best J of the coarse decoder per round
                    xs, ys = _step_xy(np.array([r[0] for r in tc]), np.array([r[1] for r in tc]))
                    ax.plot(xs, ys, color=MUTED, lw=0.9, ls=(0, (2, 1.5)), solid_joinstyle="round")
                    ax.text(0.98, 0.94, "dashed: search (coarse decoder J)", transform=ax.transAxes, ha="right",
                            va="top", fontsize=5.6, color=MUTED, fontfamily=doc.ty.family)
                if ok.any():
                    xs, ys = _step_xy(t_[ok], v[ok])
                    ax.plot(xs, ys, color=col, lw=1.3, solid_joinstyle="round")
                    ax.plot([t_[ok][-1]], [v[ok][-1]], "o", ms=4, color=col, mec="white", mew=1.0)
                    ax.annotate(fmt.format(v[ok][-1]), (t_[ok][-1], v[ok][-1]), xytext=(-3, 5), textcoords="offset points",
                                ha="right", fontsize=6.2, color=INK, fontfamily=doc.ty.family)
                ax.set_title(lab, fontsize=7.0, color=INK, loc="left", fontfamily=doc.ty.family, pad=3)
                ax.set_xlabel("time [s]", fontsize=6.4, color=MUTED)
                ax.margins(x=0.03, y=0.15)
            p.y += 48.0
        else:
            p.para(MX, p.y + 3.0, CW, "No convergence trace was recorded.", 7.4, color=MUTED)
            p.y += 7.0
    # ---- scarcity
    doc.need(40)
    p = doc.cur
    p.h2("Scarcity of the build volume", "P-FLOOR, USER 2026-10-17" if sc else "not reported by the engine")
    if sc:
        s = _num(sc.get("s"))
        x0, w = MX + 4.0, 100.0
        smax = max(1.2, (s or 0) * 1.05)
        yb = p.y + 5.0
        for a, b, col, lab in ((0, 0.4, OK_SOFT, "relaxed"), (0.4, 0.8, "#f1f2f5", "transition"), (0.8, smax, WARN_SOFT, "scarce")):
            p.rect(x0 + w * a / smax, yb, w * (b - a) / smax, 5.0, fc=col)
            p.text(x0 + w * (a + b) / 2 / smax, yb + 9.0, lab, 6.2, "normal", MUTED, ha="center")
        for v in (0.0, 0.4, 0.8, 1.0):
            p.text(x0 + w * v / smax, yb - 1.2, f"{v:g}", 5.8, "normal", MUTED, ha="center")
        if s is not None:
            xs = x0 + w * min(s, smax) / smax
            p.ax.plot([xs, xs], [yb - 0.8, yb + 5.8], color=INK, lw=1.4)
            p.text(xs, yb + 13.5, f"s = {s:.2f}", 7.0, "bold", INK, ha="center")
        items = [("s = H_min / H_usable", _f(sc.get("s"), 2)), ("sc (0 relaxed - 1 scarce)", _f(sc.get("sc"), 2)),
                 ("Floor mode", str(sc.get("mode", job.cfg.get("floor_mode", "auto")))),
                 ("H_min (compact pre-pack)", _f(sc.get("H_min_mm"), 1, "mm")), ("H_usable", _f(sc.get("H_usable_mm"), 1, "mm")),
                 ("Floor weight", _f(sc.get("floor_weight"), 2)), ("Height allowance", _allowance_text(sc)),
                 ("Reference area (P-JUMPS)", _f(sc.get("area_ref_cm2"), 1, "cm²"))]
        yk = kv_list(p, MX + 112.0, p.y, CW - 112.0, items, size=7.0, key_w=38.0)
        p.y = max(yk, yb + 18.0) + 2.0
    # ---- stage results
    comp = job.s.get("compaction") if isinstance(job.s.get("compaction"), dict) else None
    tm = job.s.get("timing") if isinstance(job.s.get("timing"), dict) else None
    mg = job.s.get("merge") if isinstance(job.s.get("merge"), dict) else None
    rx = job.s.get("relaxed_search") if isinstance(job.s.get("relaxed_search"), dict) else None
    stg = [x for x in (obj or {}).get("stages") or [] if isinstance(x, dict) and _num(x.get("J")) is not None] \
        if isinstance((obj or {}).get("stages"), list) else []
    if comp or tm or mg or rx or stg:
        doc.need(30)
        doc.cur.h2("Stages")
        rows = []
        if stg:
            rows.append(dict(k="J after each stage", v=" → ".join(f"{x.get('stage', '?')} {_num(x['J']):.1f}" for x in stg),
                             _span="v"))
        if rx:
            steps = [x for x in rx.get("steps") or [] if isinstance(x, dict)] if isinstance(rx.get("steps"), list) else []
            lu = rx.get("locked_unplaced") if isinstance(rx.get("locked_unplaced"), dict) else {}
            rows.append(dict(k="relaxed search", v="; ".join(
                f"tolerance {_f(x.get('delta'), 2)} from the {x.get('start') or 'greedy'}: "
                + (f"given up ({x.get('stopped_by')}: its decode did not end by the run-time target)" if x.get("stopped_by")
                   else f"{x.get('unplaced_before', '-')} → {x.get('unplaced_after', '-')} copies left over, "
                   + ("kept" if x.get("kept") else "not kept")) for x in steps) or "-",
                n=("locked orientations left over: " + ", ".join(f"{k} {v}" for k, v in lu.items() if _num(v)))
                if any(_num(v) for v in lu.values()) else ""))
        if comp:
            rows.append(dict(k="compaction", v=f"height {_f(comp.get('height_before_mm'), 1)} → {_f(comp.get('height_after_mm'), 1)} mm, "
                                               f"placed {comp.get('placed_before', '-')} → {comp.get('placed_after', '-')}, "
                                               f"{_f(comp.get('runtime_s'), 1)} s",
                             n=", ".join(f"{k} {v}" for k, v in (comp.get("moves") or {}).items()) if isinstance(comp.get("moves"), dict) else ""))
        if mg:
            rows.append(dict(k="level merge", v=(f"{_f(mg.get('merges'), 0)} merges, {_f(mg.get('moves'), 0)} grouped copies "
                                                 f"re-placed, {_f(mg.get('tried'), 0)} joint placements tried, "
                                                 f"{_f(mg.get('runtime_s'), 1)} s") if _num(mg.get("families"))
                             else "no grouped family had more levels than it needs",
                             n=f"families with more levels than needed: {_f(mg.get('families'), 0)}"
                             if _num(mg.get("families")) else ""))
        if tm:
            rows.append(dict(k="run time per stage", v=", ".join(f"{k} {v}" + ("" if str(k).endswith("_n") else " s")
                                                                 for k, v in tm.items()), n=""))
        table(doc, [_Col("k", "", 34, weight=doc.ty.semibold), _Col("v", "", 92), _Col("n", "", 52, color=MUTED)], rows,
              header=False, size=6.8)


# =========================================================================== pre-slice checklist (HP guide)
# (item, source): what to confirm before slicing, from the HP guide for the 5600 (HP56 pages as in knapsack_rules) and
# the HP / HP-partner documents of the rule book; PB = knapsack's own check (no HP statement)
CHECKLIST = [
    ("Every requested copy placed", "PB"),
    ("Meshes closed (no open edges, no flipped normals)", "PB"),
    ("Material as packed (TPU: not covered by HP56)", "HP56, FAM-TPU"),
    ("Print profile chosen for the parts (Balanced / Standard / Fast)", "HP56 p14-16"),
    ("Inside the build volume; >= 10 mm from the side walls, away from the 10-15 mm edge", "HP56 p39, p28 Fig 25"),
    ("Part-to-part gap >= 5 mm, never below 3 mm; dense parts >= 10 mm", "HP56 p5, p16; HPDG"),
    ("Packing density 8-12 % (dense / mechanical 8-10 %), not above 20 %", "HP56 p5, p16, p19; HPSS"),
    ("Visible and datum faces down, debossed text up, embossed down; a set load axis in XY", "HP56 p7-8 Fig 4, p24; U-LOAD (your requirement)"),
    ("No stair-stepping: up-facing faces >= 20-25 deg, down-facing >= 10-15 deg, or flat", "HP56 p7, p24"),
    ("Each part starts and finishes with a small area", "HP56 p7, p28-29 Fig 27"),
    ("Fused area even over the height: no drastic changes, no peaks, small start and finish", "HP56 p5-6 Fig 2, HP17"),
    ("Identical parts: one orientation (Z spins), similar number per level, shuffled XY", "HP56 p11, p17"),
    ("Critical, warpage-prone and dense parts centred and low", "HP56 p11-12, p14, p17"),
    ("Cooling: natural (+50 % for warpage-prone), fast only for mechanical; 'Extract' profile", "HP56 p9, p15, p19-20, p43"),
    ("Small fragile parts (< 3 mm) in a protection cage", "HP56 p37"),
    ("Environment 20-30 deg C, 50-70 % RH (PA12); powder and fresh ratio as specified", "HP56 p4, p33-35"),
    ("Build height and estimated build time reviewed", "PB"),
    ("Job name, batch and operator entered", "PB"),
]


def _checklist(job, terms):
    """knapsack's answer to every CHECKLIST item: (status, evidence); status PASS / FAIL / WARN, or None = the operator
    ticks it. Items that the rule audit judges take its worst status when the rows are known (job.audit_rows)."""
    s, cfg = job.s, job.cfg
    material = str(cfg.get("material", "PA12")).upper()
    X, Y, Z = job.box
    rows = getattr(job, "audit_rows", None) or []

    def audit_status(rules):
        """worst audit status of the rows of the given rules (INFO rows ignored), with their counts; None if none"""
        rs = [str(r.get("status", "")).upper() for r in rows if r.get("rule") in rules]
        rs = [x for x in rs if x in ("PASS", "WARN", "FAIL", "ERROR", "AMBIG")]
        if not rs:
            return None, ""
        worst = max(rs, key=lambda x: STATUS_RANK.get(x, 0))
        cnt = {x: rs.count(x) for x in ("FAIL", "ERROR", "WARN", "AMBIG", "PASS") if x in rs}
        return ("WARN" if worst == "AMBIG" else worst), ", ".join(f"{n} {x}" for x, n in cnt.items())
    # rule-book terms of the placed orientations (one evaluation per part and orientation)
    raw, cache = {}, {}
    for p in job.placed:
        t = p.template
        if job.is_cage(t) or not t.info:
            continue
        key = (id(t), np.round(np.asarray(p.R, float), 3).tobytes())
        if key not in cache:
            try:
                cache[key] = rb.hp_penalty(t, np.asarray(p.R, float), rb.part_weights(t, job.sns))[1]
            except Exception:
                cache[key] = None
        raw[id(p)] = cache[key]
    out = []
    # 1 quantities
    if job.n_req == 0:
        out.append((None, "no parts in this job"))
    elif job.unplaced:
        out.append(("FAIL", f"{job.n_placed} of {job.n_req} placed; not placed: {_short_list(job.unplaced, 5)}"))
    else:
        pp = [d for d in (s.get("per_part") if isinstance(s.get("per_part"), list) else []) if isinstance(d, dict)]
        detail = ", ".join(f"{d.get('name')} {d.get('placed')}/{d.get('requested')}" for d in pp[:4])
        out.append(("PASS", f"all {job.n_req} copies placed" + (f" ({detail}{' ...' if len(pp) > 4 else ''})" if detail else "")))
    # 2 mesh errors
    open_ = [t.name for t in job.templates if (t.info or {}).get("watertight") is False and not job.is_cage(t)]
    out.append(("WARN" if open_ else None, f"open meshes: {_short_list(open_, 4)} - repair before slicing" if open_ else
                "knapsack found closed meshes; confirm in the slicer's mesh check"))
    # 3 material, 4 print profile
    out.append((None, f"packed for {rb.MATERIALS.get(material, material)}"
                + (" (Forward AM TPU01 for the horizontal sections, K31)" if material == "TPU" else "")))
    prof = str(cfg.get("print_profile", "balanced")).lower()
    out.append((None, f"packed for the {rb.PRINT_PROFILES.get(prof, prof)} profile (stair limits "
                      f"{'/'.join(f'{a:g}' for a in rb.stair_limits(material, prof))} deg)"))
    # 5 inside the build volume and the wall clearances
    env = s.get("envelope_mm")
    lo = hi = None
    if job.placed:
        lo = np.min([np.asarray(p.lo, float) for p in job.placed], axis=0)
        hi = np.max([np.asarray(p.hi, float) for p in job.placed], axis=0)
    elif isinstance(env, list) and len(env) == 2:
        try:
            lo, hi = np.asarray(env[0], float), np.asarray(env[1], float)
        except (TypeError, ValueError):
            lo = hi = None
    if lo is None:
        out.append((None, "no placed parts"))
    else:
        inside = bool(np.all(lo >= -1e-6) and np.all(hi <= np.array(job.box) + 1e-6))
        dw = float(min(lo[0], lo[1], X - hi[0], Y - hi[1])); df = float(lo[2]); dt = float(Z - hi[2])
        st = "FAIL" if not inside else ("PASS" if dw >= 10 - 0.01 else "WARN")
        out.append((st, f"envelope {lo[0]:.1f}-{hi[0]:.1f} × {lo[1]:.1f}-{hi[1]:.1f} × {lo[2]:.1f}-{hi[2]:.1f} mm in "
                        f"{X:g} × {Y:g} × {Z:g} mm; walls {dw:.1f} mm, floor {df:.1f} mm, ceiling {dt:.1f} mm (settings "
                        f"{_f(cfg.get('wall_xy'), 0)} / {_f(cfg.get('wall_z'), 0)} / {_f(cfg.get('wall_top', cfg.get('wall_z')), 0)} "
                        f"mm; floor and ceiling are knapsack defaults)"))
    # 6 clearances
    gs = job.gap_stats()
    if gs is not None:                                  # per part against its own requirement, cage pairs apart
        g = job.gap_required()
        mo, mc, pair = gs["min_out"], gs["min_cage"], s.get("closest_pair")
        st = "FAIL" if gs["worst"] < -0.01 else ("WARN" if mo is not None and mo < 5.0 - 0.01 else "PASS")
        txt = (f"min gap {mo:.2f} mm between parts (exact mesh distance; build setting {g:g} mm, HP56 5 mm)"
               if mo is not None else "all parts in the small-parts cage")
        if mo is not None and job.min_gap is not None and abs(job.min_gap - mo) < 1e-6 and isinstance(pair, (list, tuple)) and len(pair) == 2:
            txt += f" between {pair[0]} and {pair[1]}"
        if mc is not None:
            txt += f"; small-parts cage {mc:.2f} mm (cage gap {_f(cfg.get('cage_gap', 3.0), 1)} mm)"
        if gs["worst"] < -0.01:
            txt += f"; {-gs['worst']:.2f} mm short of a part's own requirement"
        out.append((st, txt))
    elif job.min_gap is None or not np.isfinite(job.min_gap):
        out.append((None if not job.placed or len(job.placed) < 2 else "WARN", "fewer than two parts" if len(job.placed) < 2 else "min gap not reported"))
    else:
        g = job.gap_required()
        st = "PASS" if job.min_gap >= max(5.0, g) - 0.01 else ("WARN" if job.min_gap >= 3.0 - 0.01 else "FAIL")
        pair = s.get("closest_pair")
        out.append((st, f"min gap {job.min_gap:.2f} mm (exact mesh distance; build setting {g:g} mm, HP56 5 mm, never below 3 mm)"
                        + (f" between {pair[0]} and {pair[1]}" if isinstance(pair, (list, tuple)) and len(pair) == 2 else "")))
    # 7 density
    d = job.density
    lo_t, hi_t, src = job.density_target()
    if d is None:
        out.append((None, "density not known"))
    else:
        st = "WARN" if d > 0.20 else ("PASS" if lo_t <= d <= hi_t else None)
        out.append((st, f"{100 * d:.1f} % of the build volume up to the highest part (HPSS); target {100 * lo_t:.0f}-"
                        f"{100 * hi_t:.0f} % ({src})" + ("; below: advice only, the volume is not scarce" if d < lo_t else "")))
    # 8 face roles, load axis
    bad_f, bad_l, n_f, n_l = [], [], 0, 0
    for p in job.placed:
        r = p.template.rules or {}
        tm = raw.get(id(p))
        if tm is None:
            continue
        if r.get("faces") or r.get("cosmetic"):
            n_f += 1
            if tm.get("faces", 0) > 0.25:
                bad_f.append(p.name)
        if r.get("load_axis"):
            n_l += 1
            if tm.get("load", 0) > 0.18:                # more than ~10 deg out of the XY plane
                bad_l.append(p.name)
    parts_ = [f"face roles on {n_f} copies" + (f", off for {_short_list(bad_f, 3)}" if bad_f else " as set")
              if n_f else "no face roles set (cosmetic faces not known to knapsack)"]
    if n_l:
        parts_.append(f"load axis on {n_l} copies" + (f", out of XY for {_short_list(bad_l, 3)}" if bad_l else " in XY"))
    out.append(("WARN" if bad_f or bad_l else ("PASS" if n_f or n_l else None), "; ".join(parts_)))
    # 9 stair-stepping, 10 first / last area of each part (O-STAIR / O-FIRST / O-LAST terms, the audit's thresholds)
    tm_all = [(p, raw.get(id(p))) for p in job.placed if raw.get(id(p)) is not None]
    if not tm_all:
        out.append((None, "no placed parts")); out.append((None, "no placed parts"))
    else:
        area = lambda p: float(getattr(p.template.mesh, "area", 1.0) or 1.0)
        tot = sum(area(p) for p, _ in tm_all)
        share = sum(area(p) * tm["stair"] for p, tm in tm_all) / max(tot, 1e-9)
        steps = sorted({p.template.name for p, tm in tm_all if tm["stair"] > 0.05})
        st, cnt = audit_status(("ORI-lock",))
        rel = job.relaxed()
        out.append(("WARN" if steps else "PASS", f"stair-stepping (O-STAIR) {100 * share:.1f} % of the placed surface"
                    + (f"; above 5 % on {_short_list(steps, 3)}" if steps else "")
                    + (f"; orientation lock: {cnt}" if cnt else "") + (f"; relaxed: {_short_list(rel, 3)}" if rel else "")))
        ends = sorted({p.template.name for p, tm in tm_all if tm["first"] > 0.08 or tm["last"] > 0.08})
        out.append(("WARN" if ends else "PASS", f"large first / last area (> 8 % of the surface): {_short_list(ends, 3)}"
                    if ends else "every part starts and finishes with a small area (first / last area <= 8 %)"))
    # 11 fused area of the build
    jm = job.jumps
    if job.profile is None:
        out.append((None, "no profile"))
    else:
        nv = [v for v in jm["violations"] if v["kind"] in ("1mm", "5mm")]
        ne = [v for v in jm["violations"] if v["kind"] in ("peak", "onset", "finish")]
        ng = [v for v in jm["violations"] if v["kind"] == "gap"]
        fx = lambda v: "-" if v is None else f"{v:.2f}×"
        out.append(("PASS" if not (nv or ne or ng) else "WARN",
                    f"largest change {_pct(jm.get('max_rel_1mm'), 0)} in 1 mm (limit {100 * jm['limit_1mm']:.0f} %), "
                    f"{_pct(jm.get('max_rel_5mm'), 0)} over 5 mm (limit {100 * jm['limit_5mm']:.0f} %); peak "
                    f"{fx(jm.get('peak'))}, start {fx(jm.get('onset'))}, finish {fx(jm.get('finish'))} of the reference area "
                    f"(limits {jm['limit_peak']:g}× / {ONSET_X:g}×); {len(ng)} near-zero gaps"))
    # 12 identical parts
    fams = [f for f in _families(job)[0] if str(f.get("grouping")) == "grouped"]
    if not fams:
        out.append((None, "no grouped family of identical parts"))
    else:
        bad = [f"{f.get('template')} ({', '.join(why)})" for f in fams for ok, why in [_family_check(job, f)] if not ok]
        st, cnt = audit_status(("U-GROUP", "P-NOARRAY"))
        fam_n = f"{len(fams)} grouped famil{'y' if len(fams) == 1 else 'ies'}"
        out.append(("WARN" if bad or st in ("WARN", "FAIL") else "PASS",
                    (f"check {_short_list(bad, 3)}" if bad else f"{fam_n}: levels as needed, shuffled")
                    + (f"; audit: {cnt}" if cnt else "")))
    # 13 centre and low
    st, cnt = audit_status(("U-CRIT", "P-CENTER", "P-LOW"))
    out.append((st, f"rule audit U-CRIT / P-CENTER / P-LOW: {cnt}" if cnt else "no part asks for the centre or low"
                if rows else "see the rule audit"))
    # 14 cooling
    adv = [str(a) for a in (s.get("advice") if isinstance(s.get("advice"), list) else [])]
    cool = next((re.sub(r"\s*\[[^\]]+\]\s*$", "", a) for a in adv if a.startswith(("Cooling:", "CONFLICT cooling"))), None)
    out.append(("WARN" if cool and cool.startswith("CONFLICT") else None, cool or "see the process advice"))
    # 15 small parts cage
    cage = s.get("cage") if isinstance(s.get("cage"), dict) else None
    small = [t.name for t in job.templates if not job.is_cage(t) and _num((t.info or {}).get("volume_cm3")) is not None
             and _num((t.info or {}).get("volume_cm3")) < (_num(cfg.get("cage_volume", 1.0)) or 1.0)]
    if cage:
        out.append(("PASS", f"{cage.get('parts', '?')} small parts in a printed cage {_vec(cage.get('size_mm') or [], 1)} mm"))
    elif small:
        out.append(("WARN", f"small parts loose in the powder: {_short_list(small, 3)} (cage off)"))
    else:
        out.append((None, f"no part below {_f(cfg.get('cage_volume', 1.0), 1)} cm³"))
    # 16 environment
    out.append((None, "PA12: 20-30 °C, 50-70 % RH (HP56 p4); powder quality and fresh ratio as specified (HP56 p33-35)"))
    # 17 build height and time
    h = job.height or 0.0
    out.append((None, f"build height {h:.0f} mm ≈ {h / LAYER_MM:.0f} layers of {LAYER_MM:g} mm" if h else "no build height"))
    # 18 job name
    out.append((None, f"knapsack job: {job.name}"))
    return out


def _tick(page, x, y, status):
    """tick box (y = baseline of the row text): empty for the operator, check / cross / ! filled by knapsack"""
    s = 3.4
    y0 = y - 2.7
    if status is None:
        page.rect(x, y0, s, s, fc="white", ec=INK, lw=0.6, r=0.4)
        return
    fg, bg = STATUS_STYLE.get(status, (MUTED, CHIP))
    page.rect(x, y0, s, s, fc=bg, ec=fg, lw=0.6, r=0.4)
    if status == "PASS":
        page.ax.plot([x + 0.7, x + 1.45, x + 2.75], [y0 + 1.8, y0 + 2.6, y0 + 0.8], color=fg, lw=1.0,
                     solid_capstyle="round", solid_joinstyle="round")
    elif status in ("FAIL", "ERROR"):
        page.ax.plot([x + 0.8, x + 2.6], [y0 + 0.8, y0 + 2.6], color=fg, lw=1.0, solid_capstyle="round")
        page.ax.plot([x + 0.8, x + 2.6], [y0 + 2.6, y0 + 0.8], color=fg, lw=1.0, solid_capstyle="round")
    else:
        page.text(x + s / 2, y0 + 2.75, "!", 6.4, "bold", fg, ha="center")


def page_checklist(doc, job, terms):
    p = doc.page("Process advice and pre-slice checklist", "Technical pages", section="Advice and pre-slice checklist")
    adv = job.s.get("advice")
    if not isinstance(adv, list):
        try:
            adv = rb.process_advice(job.templates, job.placed, job.sns, job.density)
        except Exception:
            adv = []
    p.h2("Process advice", "HP56")
    if not adv:
        p.para(MX, p.y + 2.0, CW, "No advice (no placed parts).", 7.4, color=MUTED)
        p.y += 6.0
    for a in adv:
        a = str(a)
        m = re.search(r"\s*\[([^\]]+)\]\s*$", a)
        src = m.group(1) if m else None
        body = a[:m.start()] if m else a
        conflict = body.startswith("CONFLICT")
        lines = doc.ty.wrap(body + (f"   {src}" if src else ""), CW - 8.0, 7.4)
        h = len(lines) * 7.4 * PT * 1.36 + 1.8
        doc.need(h)
        p = doc.cur
        p.rect(MX + 0.6, p.y + 1.2, 1.4, 1.4, fc=WARN if conflict else SERIES_BASE, r=0.7)
        yy = p.y + 7.4 * PT
        for j, ln in enumerate(lines):
            if src and j == len(lines) - 1 and ln.endswith(src):
                head = ln[:-len(src)].rstrip()
                p.text(MX + 4.0, yy, head, 7.4, "normal", INK)
                p.text(MX + 4.0 + doc.ty.width(head + "   ", 7.4), yy, src, 6.6, "normal", MUTED)
            else:
                p.text(MX + 4.0, yy, ln, 7.4, "normal", INK)
            yy += 7.4 * PT * 1.36
        p.y += h
    doc.need(50)
    p = doc.cur
    p.h2("Pre-slice checklist", "HP guide (HP56 pages)  ·  filled in by knapsack where it knows the answer; tick the rest")
    items = _checklist(job, terms)
    cols = [_Col("n", "#", 6, "right"), _Col("item", "Check item", 60), _Col("src", "Source", 22, color=MUTED),
            _Col("pb", "knapsack", 80), _Col("box", "", 10)]
    rows = [dict(n=str(i), item=label, src=src, pb={"text": ev, "color": INK if st else MUTED}, box={"tick": st})
            for i, ((label, src), (st, ev)) in enumerate(zip(CHECKLIST, items), 1)]
    table(doc, cols, rows, size=6.6, pad=1.1)
    doc.need(17)
    p = doc.cur
    p.y += 3.0
    for i, lab in enumerate(("Operator", "Date", "Signature")):
        x = MX + i * (CW / 3)
        p.hline(x, x + CW / 3 - 8.0, p.y + 10.0, INK, 0.5)
        p.text(x, p.y + 13.5, lab, 6.8, "normal", MUTED)
    p.y += 16.0


# =========================================================================== per-part report (knapsack 6)
# One section per part type for the shop floor: where each copy is in the build unit, the settings it was packed with,
# the faces picked for special treatment and how each copy holds them, everything that could go wrong, and a
# measurement form (designed values, an empty box per copy). Built from the same toolkit as the build report.
MEASURE_TOL_MM, MEASURE_TOL_REL = 0.3, 0.003        # knapsack default tolerance: +-max(0.3 mm, 0.3 %), not HP's
GAP_CLOSE_MM = 0.5                                  # a copy this close to its gap requirement gets a warning
MEASURE_COPIES = 6                                  # measured columns per table (more copies: a further table)
BLANK_ROWS = 6                                      # empty rows for the inspector's own features
MEASURE_KEEP = 2                                    # rows of the last table that stay with the sign-off lines
GREY_RGB = (0.86, 0.87, 0.89)                       # the other parts in a locator view
LOC_W = (CW - 6.0) / 2                              # one locator view (top / front), mm


class _Rows(list):
    """audit rows with the text the build report's audit page shows for their origin"""
    how = "knapsack_audit.audit"


def audit_rows(summary, placed, unplaced, templates, settings):
    """knapsack_audit.audit once for both reports (the app caches it per job): _Rows, or None when the audit cannot
    run (the reports then say why)"""
    rows, how = _audit_rows(None, summary, placed, unplaced, templates, settings)
    if rows is None:
        return None
    out = _Rows(rows)
    out.how = how
    return out


def _axis_name(v, tol_deg=1.0):
    """the build axis a direction lies along: 'X', 'Z', or 'X 12°' when it is off by more than tol_deg"""
    v = np.asarray(v, float)
    n = float(np.linalg.norm(v))
    if n < 1e-12:
        return "-"
    i = int(np.argmax(np.abs(v)))
    off = math.degrees(math.acos(min(1.0, abs(float(v[i])) / n)))
    return "XYZ"[i] + ("" if off <= tol_deg else f" {off:.0f}°")


def _axes_text(t, R):
    """which part axis lies along which build axis: 'long axis along X, thin axis up'"""
    info = t.info or {}
    try:
        ax = {k: R @ np.asarray(info[f"_{k}_axis"], float) for k in ("long", "mid", "thin")}
    except Exception:
        return "-"
    up = max(ax, key=lambda k: abs(ax[k][2]))
    a = math.degrees(math.acos(min(1.0, abs(float(ax[up][2])))))           # the most vertical axis from vertical
    nm = _axis_name(ax["long"])
    along = f"along {nm}" if len(nm) == 1 else f"{nm.split()[1]} from {nm.split()[0]}"     # 'along X' / '22° from X'
    if a <= 1.0:
        return "long axis up (standing)" if up == "long" else f"long axis {along}, {up} axis up"
    return f"long axis {along}" + ("" if up == "long" else f", {up} axis {a:.0f}° from up")


def _euler(R):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        e = Rot.from_matrix(np.asarray(R, float)).as_euler("xyz", degrees=True)
    return [0.0 if abs(x) < 0.05 else float(x) for x in e]


def _tol(v):
    return max(MEASURE_TOL_MM, MEASURE_TOL_REL * abs(float(v)))


def _lims(job):
    """(up, down) stair limits of the material and profile (HP56 p24)"""
    return rb.stair_limits(job.cfg.get("material", "PA12"), job.cfg.get("print_profile", "balanced"))


def _holes(t):
    """[dict(axis, radius_mm, count, source)]: the part's holes (info _holes, else measured on the mesh), one row per
    diameter and axis direction; source 'brep' (the STEP's cylinder, exact) or 'mesh' (fitted on the facets)"""
    info = t.info or {}
    hs = info.get("_holes")
    if hs is None:
        try:
            faces = []
            rb._mesh_cylinder_axes(t.mesh, holes=faces)
            hs = rb.merge_holes(faces)
        except Exception:
            hs = []
    out = []
    for h in hs:
        try:
            ax, r = np.asarray(h["axis"], float), float(h["radius_mm"])
        except Exception:
            continue
        for o in out:
            if abs(o["axis"] @ ax) > 0.985 and abs(o["radius_mm"] - r) <= max(0.01, 0.002 * r):
                o["count"] += 1
                break
        else:
            out.append(dict(axis=ax / (np.linalg.norm(ax) + 1e-12), radius_mm=r, count=1,
                            source=str(h.get("source") or ("brep" if _is_brep(t) else "mesh"))))
    return sorted(out, key=lambda o: (-o["radius_mm"], -o["count"]))[:8]


def _is_brep(t):
    """the part came with its B-rep (STEP): its mesh is knapsack's tessellation of it"""
    return getattr(t, "shape", None) is not None or Path(str(getattr(t, "source", "") or "")).suffix.lower() in (".step", ".stp")


def _sources(t):
    """the source tag of each kind of designed value (the measurement sheet names it per feature, critic R7): the
    oriented box, extents and plane distances come from the mesh (for a STEP part knapsack's tessellation, chordal
    tolerance knapsack_core.TESS_TOL), hole diameters from the B-rep cylinder (exact) or a fit on the facets (approx.)"""
    if _is_brep(t):
        try:
            import knapsack_core as pc
            tol = float(getattr(pc, "TESS_TOL", 0.05))
        except Exception:
            tol = 0.05
        mesh = f"B-rep mesh ±{tol:g} mm"
        return dict(box=mesh, ext=mesh, plane="B-rep planes, exact", brep="B-rep, exact", mesh="mesh fit, approx.")
    kind = Path(str(getattr(t, "source", "") or "")).suffix.lstrip(".").upper() or "file"
    mesh = f"{kind} mesh"
    return dict(box=mesh, ext=mesh, plane=f"{kind} mesh planes", brep="B-rep, exact", mesh=f"{kind} mesh fit, approx.")


def _datum_pairs(t):
    """[(i, j, distance mm, normal)]: parallel planar datum regions facing apart (or alike), their distance along the
    normal - the designed thickness between two datum faces"""
    try:
        regs = [(k, f) for k, (role, f) in enumerate(rb.face_role_regions(t)) if role == "datum"]
    except Exception:
        return []
    m = t.mesh
    pl = []
    for k, f in regs:
        inf = rb.region_info(m, f)
        if not inf["planar"]:
            continue
        a = m.area_faces[f]
        c = (m.triangles_center[f] * a[:, None]).sum(0) / max(a.sum(), 1e-12)
        pl.append((k, np.asarray(inf["normal_exact"], float), c))
    out = []
    for a in range(len(pl)):
        for b in range(a + 1, len(pl)):
            (i, ni, ci), (j, nj, cj) = pl[a], pl[b]
            if abs(ni @ nj) > 0.9995:
                d = abs(float((cj - ci) @ ni))
                if d > 0.05:
                    out.append((i, j, d, ni))
    return out


def part_features(job, t, cps):
    """the measurement rows of one part type: [dict(feature, key, designed (one value or one per copy), axis (one per
    copy), tol, src (where the designed value comes from, _sources), note)] - overall L / W / H of the oriented box
    along the build axis each lies on, every copy's extents along X / Y / Z (its bounding box as placed), hole
    diameters and the distances between parallel datum faces"""
    info = t.info or {}
    out = []
    dims = info.get("dims") or []
    Rs = [np.asarray(q.R, float) for q in cps]
    src = _sources(t)
    aligned = True
    for k, (lab, key) in enumerate((("Length L (largest)", "long"), ("Width W", "mid"), ("Height H (smallest)", "thin"))):
        if k >= len(dims) or _num(dims[k]) is None or f"_{key}_axis" not in info:
            continue
        v = np.asarray(info[f"_{key}_axis"], float)
        ax = [_axis_name(R @ v) for R in Rs]
        aligned &= all(len(a) == 1 for a in ax)
        out.append(dict(feature=f"{lab}, overall", key=f"dim_{'LWH'[k]}", designed=float(dims[k]), axis=ax,
                        tol=_tol(dims[k]), src=src["box"], note="oriented bounding box of the part, rounded to 0.1 mm"))
    if cps:
        bounds = [_bounds(q) for q in cps]
        for k, a in enumerate("XYZ"):
            ext = [float(hi[k] - lo[k]) for lo, hi in bounds]
            out.append(dict(feature=f"Extent along {a} (bounding box)", key=f"ext_{a}", designed=ext, axis=[a] * len(cps),
                            tol=_tol(max(ext)), src=src["ext"],
                            note="the copy's size along the build axis as placed" + (
                                "; the copies lie square to the axes: L / W / H unrounded" if aligned and out else "")))
    for h in _holes(t):
        d = 2.0 * h["radius_mm"]
        out.append(dict(feature=f"Hole diameter" + (f" (x{h['count']})" if h["count"] > 1 else ""),
                        key=f"hole_{d:.2f}", designed=d, axis=[_axis_name(R @ h["axis"]) for R in Rs], tol=_tol(d),
                        src=src["brep" if h.get("source") == "brep" else "mesh"],
                        note="axis along the build axis given" + ("; measure each hole" if h["count"] > 1 else "")))
    for i, j, dist, n in _datum_pairs(t):
        out.append(dict(feature=f"Datum faces {i + 1} to {j + 1}, distance", key=f"datum_{i + 1}_{j + 1}", designed=dist,
                        axis=[_axis_name(R @ n) for R in Rs], tol=_tol(dist), src=src["plane"],
                        note="between the two parallel datum faces"))
    return out


def _bounds(q):
    """(lo, hi) of a placed copy in the box frame: its own bounds, else from R, t and the mesh (a placement built by
    hand may carry none); the placement is left as it is"""
    lo, hi = getattr(q, "lo", None), getattr(q, "hi", None)
    if lo is None or hi is None:
        V = np.asarray(q.template.mesh.vertices, float) @ np.asarray(q.R, float).T + np.asarray(q.t, float)
        return V.min(0), V.max(0)
    return np.asarray(lo, float), np.asarray(hi, float)


LOOSEN_LABEL = {"off": "off", "auto": "when the build gains clearly", "more": "more freely"}


def _finish_text(opt):
    """one line on the optimizer's finish: the search's best layouts decoded at full resolution (the coarse decoder
    judges them on twice the voxel pitch) - which ones, their J, and those the budget cut (knapsack 6.3: the owner's
    build of 2026-12-07 16:46 kept the greedy layout after 380 s and the report could not say why)"""
    f = opt.get("finish") if isinstance(opt.get("finish"), dict) else {}
    rows0 = f.get("rows")
    rows = [r for r in (rows0 if isinstance(rows0, (list, tuple)) else []) if isinstance(r, (list, tuple)) and len(r) >= 5]
    if not rows:
        return ""
    dec = [r for r in rows if r[4] == "decoded" and _num(r[2]) is not None]
    parts = [f"#{r[0]} {_f(r[1], 1)} -> {_f(r[2], 1)} ({_f(r[3], 0)} s)" for r in dec[:4]]
    stop = [f"#{r[0]}" for r in rows if r[4] == "stopped"]
    skip = [f"#{r[0]}" for r in rows if r[4] == "skipped"]
    fail = [f"#{r[0]}" for r in rows if r[4] == "failed"]
    # knapsack 7: a 6th field 'peek <round>' - decoded during the search (OPT_EXACT_PEEK); '... coarse poses' - the decode
    # that follows the candidate's coarse layout counted (OPT_COARSE_POSE: it placed more copies or a lower J)
    peek = [r for r in rows if len(r) > 5 and str(r[5]).startswith("peek")]
    cpose = [r for r in rows if len(r) > 5 and "coarse poses" in str(r[5])]
    txt = (f"Finish: {len(dec)} of {len(rows)} best layouts of the search decoded at full resolution (coarse J -> J"
           + (f"; {len(peek)} of them during the search, every few rounds" if peek else "")
           + (f"; {len(cpose)} following their coarse layout" if cpose else "") + "): "
           + ("; ".join(parts) if parts else "none"))
    if stop:
        txt += f"; cut by the budget: {', '.join(stop)}"
    if skip:
        txt += f"; not started (budget): {', '.join(skip)}"
    if fail:
        txt += f"; lost with a failed worker: {', '.join(fail)}"
    if _num(f.get("reserve_s")) is not None:
        txt += f". Time kept for the finish: {_f(f.get('reserve_s'), 0)} s"
    return txt + "."


def _provenance_text(opt):
    """one sentence on where the optimizer's winner came from (knapsack 7, summary optimizer.provenance; research:
    measure before changing - which chain, temperature, round, move and strategy gene, including a thermal multiplier
    of 0, found it), or that the start layout was kept; when the choice by nests took a layout other than the one with
    the lowest J (provenance nest_choice), that with both J; then the replica swaps accepted per temperature pair. A
    summary without it (an older summary, or the optimizer off): ''"""
    pv = opt.get("provenance") if isinstance(opt, dict) else None
    if not isinstance(pv, dict) or pv.get("source") not in ("optimizer", "start"):
        return ""
    st = pv.get("strategy") if isinstance(pv.get("strategy"), dict) else {}
    gene = ""
    if _num(st.get("index")) is not None:
        tm = st.get("thermal")
        th = "default" if tm is None else "off" if _num(tm) == 0 else f"x{_num(tm):g}" if _num(tm) is not None else "-"
        gene = (f"strategy {int(_num(st['index']))} (floor weight x{_f(st.get('floor_weight'), 1)}, thermal {th}, "
                f"room look-ahead {'on' if (_num(st.get('room')) or 0) > 0 else 'off'})")
    lad = pv.get("ladder") if isinstance(pv.get("ladder"), (list, tuple)) else []
    nc = pv.get("nest_choice") if isinstance(pv.get("nest_choice"), dict) else {}
    nest = ""
    if None not in (_num(nc.get("nested")), _num(nc.get("J")), _num(nc.get("lowest_J"))):
        n = int(_num(nc["nested"]))
        nest = (f" - taken for its {n} cop{'y' if n == 1 else 'ies'} in large cavities, J {_f(nc['J'], 2)} against "
                f"the lowest {_f(nc['lowest_J'], 2)} of the search")
    if pv["source"] == "optimizer":
        o = pv.get("origin") if isinstance(pv.get("origin"), dict) else {}
        who = []
        if _num(o.get("chain")) is not None:
            who.append(f"chain {int(_num(o['chain'])) + 1}")
        if _num(o.get("T_rank")) is not None and lad:
            who.append(f"temperature {int(_num(o['T_rank'])) + 1} of {len(lad)} (1 = coldest)")
        rnd = _num(o.get("round"))
        when = ("" if rnd is None else f" from its start ({o.get('chain_start') or 'start solution'})" if rnd == 0
                else f" in round {int(rnd)}" + (f" by a {o['move']} move" if o.get("move") else ""))
        txt = (f"Winner: candidate #{pv.get('candidate', '-')}"
               + (f", found by {', '.join(who)}{when}" if who else when) + (f", {gene}" if gene else "") + nest)
    else:
        txt = ("Winner: the " + ("greedy layout" if pv.get("start") != "previous best" else "previous search's best")
               + (f", {gene}" if gene else "")
               + (nest or " - no candidate of the search was better at full resolution"))
    sw = [x for x in (pv.get("swaps") or []) if isinstance(x, dict) and _num(x.get("tried"))]
    if sw:
        txt += "; replica swaps accepted " + ", ".join(f"{int(_num(x.get('accepted')) or 0)}/{int(_num(x['tried']))}"
                                                     for x in sw) + " (coldest pair first)"
    return txt + "."


def _stagger_text(cfg):
    """the grouped families' levels: one plane, or bottoms staggered within a band (setting group_stagger, USER
    2026-12-07; a job packed before it: one plane)"""
    g = cfg.get("group_stagger")
    g = float(g) if isinstance(g, (int, float)) and not isinstance(g, bool) else 0.0
    return f"; grouped copies: bottoms staggered up to {g:g} mm" if g > 1.0 else "; grouped copies: one plane"


def _release(version, date):
    """'6.3 (2026-12-07)': a release number with its date, so two builds of one number tell apart"""
    return f"{version} ({date})" if date else str(version)


def _engine_text(s):
    """the release that packed the build (summary['engine']); a summary without it was packed before 6.3; the report
    may be written by a later release (a restored job), then both are named"""
    e = s.get("engine") if isinstance(s.get("engine"), dict) else None
    try:
        import knapsack_core as pc
        now = _release(getattr(pc, "__version__", "?"), getattr(pc, "__date__", None))
    except Exception:
        now = "?"
    if not e or not e.get("version"):
        return f"knapsack before 6.3 (this report: knapsack {now})"
    was = _release(e.get("version"), e.get("date"))
    return f"knapsack {was}" + ("" if was == now else f" (this report: knapsack {now})")


def _budgets_text(cfg):
    """the run-time mode, and the stage budgets set by hand (Settings optimizer_time, compact_time, cs_time: a value
    above 0 replaces the automatic budget - the app keeps them between sessions, so a long run can come from an
    old setting; the owner's build of 2026-12-07 16:46 spent 380 s optimizing and 300 s compacting for nothing)"""
    names = (("optimizer_time", "optimizer"), ("compact_time", "compaction"), ("cs_time", "cross-section"))
    own = [f"{n} {float(cfg.get(k)):g} s" for k, n in names
           if isinstance(cfg.get(k), (int, float)) and not isinstance(cfg.get(k), bool) and float(cfg.get(k)) > 0]
    mode = f"{cfg.get('run_time', 'normal')} budgets"
    return mode + ("; set by hand: " + ", ".join(own) if own else "")


def _scarcity_text(sc, cfg):
    """the Setup table's floor rule: the volume's scarcity sc (0 relaxed - 1 scarce; s is the pre-pack's height ratio,
    0.26 read as 'scarcity 0.26' looked a quarter full while the job was relaxed) and the extra height setting"""
    out = ""
    if sc.get("sc") is not None:
        v = float(sc["sc"])
        out = f"  (volume {'scarce' if v >= 0.999 else 'relaxed' if v <= 0.001 else 'partly scarce'}, sc {v:.2f})"
    x = float(cfg.get("cs_extra_height") or 0.0)
    if x > 0:
        out += f"; extra height for the cross-section pass {x:g} mm"
    return out


def _allowance_text(sc):
    """the height allowance and what it is made of: room in the box (1 - sc), spreading (SPREAD), the setting 'extra
    height for the cross-section optimizer' - the owner's build of 2026-12-07 grew 84 mm above its compact height
    allowance, 60 of them from that setting, and the report did not say so"""
    a = _f(sc.get("allowance_mm"), 1, "mm")
    parts = sc.get("allowance_parts") if isinstance(sc.get("allowance_parts"), dict) else None
    if not parts:
        return a
    bits = []
    room, spread, extra = (float(parts.get(k) or 0.0) for k in ("room", "spread", "extra"))
    if spread > room:
        bits.append(f"spreading {spread:.0f}")
    elif room > 0:
        bits.append(f"room in the box {room:.0f}")
    if extra > 0:
        bits.append(f"your extra height {extra:.0f}")
    return a + (f" ({' + '.join(bits)})" if bits else "")


def _loosen_text(s):
    """the build overview's line on loosened orientations (summary loosened, knapsack 6.1)"""
    lz = s.get("loosened") if isinstance(s.get("loosened"), dict) else None
    if not lz:
        return "-"
    mode = str(lz.get("mode", "off"))
    cps = [c for c in lz.get("copies") or [] if isinstance(c, dict)]
    if mode == "off" or not cps:
        return LOOSEN_LABEL.get(mode, mode) + ("" if mode == "off" else ", no copy")
    g = lz.get("gain") if isinstance(lz.get("gain"), dict) else {}
    bought = []
    if (g.get("height_mm") or 0) > 0.05:
        bought.append(f"build {g['height_mm']:.1f} mm lower")
    if (g.get("jumps_raw") or 0) > 1e-4:
        bought.append("smoother fused area per layer")
    return (f"{LOOSEN_LABEL.get(mode, mode)}: {len(cps)} cop{'y' if len(cps) == 1 else 'ies'}"
            + (f" ({', '.join(bought)})" if bought else "")
            + (f"; risks: {_short_list(lz.get('risks') or [], 3)}" if lz.get("risks") else ""))


def _copy_info(job, terms):
    """per placed copy (not the cage): the numbers every part section shows, by id(placement)"""
    nest = {}
    for r in (job.s.get("nesting") if isinstance(job.s.get("nesting"), list) else []):
        if isinstance(r, dict) and r.get("copy"):
            nest[str(r["copy"])] = r
    try:
        import knapsack_core as pc
        lock_of = lambda q: bool(pc.in_lock(q.template, int(getattr(q, "orient_index", 0) or 0)))
    except Exception:
        lock_of = lambda q: True
    cage_gap = max(_num(job.cfg.get("cage_gap", 3.0)) or 3.0, 3.0)
    lz = job.s.get("loosened") if isinstance(job.s.get("loosened"), dict) else {}
    loosened = {str(c.get("copy")): c for c in lz.get("copies") or [] if isinstance(c, dict)}
    out = {}
    for q in job.placed:
        t = q.template
        if job.is_cage(t):
            continue
        R = np.asarray(q.R, float)
        lo, hi = _bounds(q)
        try:
            lock = lock_of(q)
        except Exception:
            lock = True
        in_cage = bool((t.info or {}).get("in_cage"))
        req = cage_gap if in_cage else max(_num(getattr(q, "gap_req", None)) or job.gap_required(), 3.0)
        gap = _num(getattr(q, "gap", None))
        name = f"{t.name}_{q.copy}"
        loose = loosened.get(name)                                         # LOOSEN: summary loosened
        relaxed = bool(getattr(q, "turn", None) is not None or not lock) and loose is None
        try:
            pens = (float(t.penalty[int(q.orient_index)]), float(t.pen_lock))
        except Exception:
            pens = None
        out[id(q)] = dict(name=name, n=int(q.copy), lo=lo, hi=hi, c=(lo + hi) / 2, R=R, pens=pens,
                          layers=(int(math.floor(lo[2] / LAYER_MM + 1e-6)) + 1, max(int(math.ceil(hi[2] / LAYER_MM - 1e-6)), 1)),
                          euler=_euler(R), axes=_axes_text(t, R), gap=gap, req=req,
                          relaxed=relaxed, lock=lock, in_cage=in_cage, loose=loose, tilt=_tilt(R),
                          nest=nest.get(name), terms=terms.get(id(q), (None, [], True)))
    return out


def _part_views(job):
    """top and front views of the whole build, rendered once with the per-pixel copy index (recoloured per part type)"""
    if getattr(job, "_loc_cache", None) is not None:
        return job._loc_cache
    X, Y, Z = job.box
    walls = (float(job.cfg.get("wall_xy", 10.0) or 0), float(job.cfg.get("wall_z", 10.0) or 0),
             float(job.cfg.get("wall_top", job.cfg.get("wall_z", 10.0)) or 0))
    items = [(p.template.mesh, p.R, p.t, GREY_RGB) for p in job.placed]
    zc = min(Z, max((job.height or 0.0) * 1.12 + 8.0, 0.30 * X))          # front view: the used height, not the box
    out = {}
    for k, cam, vb in (("top", _Camera(90, -90), (X, Y, Z)), ("front", _Camera(0, -90), (X, Y, zc))):
        corners = np.array([[x, y, z] for x in (0, vb[0]) for y in (0, vb[1]) for z in (0, vb[2])], float)
        sx, sy, _ = cam.project(corners)
        px = np.ptp(sx) * 1.06 / (LOC_W / 25.4 * VIEW_DPI)
        t0 = time.time()
        v = render_view(items, job.box, cam, px, ss=2, walls=walls, keep=True, view_box=vb)
        v["cam"], v["time"] = cam, time.time() - t0
        v["centres"], v["visible"] = item_centres(v, len(items))
        out[k] = v
    job._loc_cache = out
    return out


def _arrow(page, x0, y0, x1, y1, label, ha="center", va="center", dx=0.0, dy=0.0):
    page.ax.annotate("", xy=(x1, y1), xytext=(x0, y0), arrowprops=dict(arrowstyle="-|>", color=ACCENT, lw=0.8,
                                                                       mutation_scale=6, shrinkA=0, shrinkB=0))
    page.text(x1 + dx, y1 + dy, label, 6.8, "bold", ACCENT, ha=ha, va=va)


def _draw_locator(page, x, y, w, h, view, colors, strong, labels, kind, caption):
    """one locator view in the rectangle: the build recoloured (this part's copies in their colour, the rest grey),
    the copy numbers at each copy, the origin with the X / Y (top) or X / Z (front) arrows. labels: [(item index,
    text)]. Returns the image rect."""
    v = dict(view, img=recolor(view, colors, strong))
    ix, iy, iw, ih = draw_view(page, x, y, w, h, v)
    # the marks go on a page-sized layer above the image (the page's own layer lies below it)
    ov = page.fig.add_axes([0, 0, 1, 1])
    ov.set_xlim(0, PAGE_W); ov.set_ylim(PAGE_H, 0); ov.set_axis_off()
    main, page.ax = page.ax, ov
    try:
        return _locator_marks(page, x, w, view, labels, kind, caption, (ix, iy, iw, ih))
    finally:
        page.ax = main


def _locator_marks(page, x, w, view, labels, kind, caption, rect):
    ix, iy, iw, ih = rect
    xa, xb, ya, yb = view["extent"]
    sc = iw / (xb - xa)
    to_page = lambda sx, sy: (ix + (sx - xa) * sc, iy + (yb - sy) * sc)
    cam = view["cam"]
    X, Y, Z = page.doc.box
    # origin and axes, just outside the box edges
    ox, oy = to_page(*cam.project(np.array([[0.0, 0.0, 0.0]]))[:2])
    ox, oy = float(ox[0]), float(oy[0])
    L = min(0.22 * iw, 20.0)
    page.ax.plot([ox], [oy], "o", ms=2.6, color=ACCENT, zorder=5)
    if kind == "top":
        _arrow(page, ox, oy + 2.2, ox + L, oy + 2.2, "X", ha="left", dx=0.8)
        _arrow(page, ox - 2.2, oy, ox - 2.2, oy - L, "Y", va="bottom", dy=-0.6)
        page.text(ox - 3.0, oy + 3.0, "0", 6.0, "normal", ACCENT, ha="right", va="top")
        fx, fy = to_page(X / 2, 0.0)
        page.text(float(fx), float(fy) + 3.6, "FRONT  (Y = 0)", 6.0, page.ty.semibold, MUTED, ha="center", va="top")
    else:
        _arrow(page, ox, oy + 2.2, ox + L, oy + 2.2, "X", ha="left", dx=0.8)
        _arrow(page, ox - 2.2, oy, ox - 2.2, oy - L, "Z", va="bottom", dy=-0.6)
        page.text(ox - 3.0, oy + 3.0, "0", 6.0, "normal", ACCENT, ha="right", va="top")
    # copy numbers: at the centre of the copy's visible pixels, else its projected box centre (hidden copy)
    placed_boxes = []
    for k, text in labels:
        c, cnt = view["centres"][k], view["visible"][k]
        hidden = not (cnt >= 12 and np.all(np.isfinite(c)))
        if hidden:
            lo, hi = _bounds(page.doc.items[k])
            c = cam.project(((lo + hi) / 2)[None, :])[:2]
            c = (float(c[0][0]), float(c[1][0]))
        px_, py_ = to_page(float(c[0]), float(c[1]))
        tw = page.ty.width(text, 6.6, "bold") + 2.0
        bh = 3.4
        free = lambda bx_, by_: (iy <= by_ and by_ + bh <= iy + ih and ix <= bx_ and bx_ + tw <= ix + iw and not any(
            bx_ < b[0] + b[2] and b[0] < bx_ + tw and by_ < b[1] + b[3] and b[1] < by_ + bh for b in placed_boxes))
        bx, by = px_ - tw / 2, py_ - bh / 2
        # a label that would cover another one moves up or down (then sideways), inside the picture, with a leader
        cands = [(0.0, 0.0)] + [(dx, sg * k * (bh + 0.4)) for k in (1, 2, 3) for dx in (0.0,) for sg in (-1, 1)] \
            + [(sg * (tw + 0.6), dy) for dy in (0.0, -(bh + 0.4), bh + 0.4) for sg in (1, -1)]
        dx, dy = next(((dx, dy) for dx, dy in cands if free(bx + dx, by + dy)), (0.0, 0.0))
        if dx or dy:
            page.ax.plot([px_, bx + dx + tw / 2], [py_, by + dy + bh / 2], color=INK, lw=0.4, zorder=5)
            page.ax.plot([px_], [py_], "o", ms=1.6, color=INK, zorder=5)
        bx, by = bx + dx, by + dy
        placed_boxes.append((bx, by, tw, bh))
        page.rect(bx, by, tw, bh, fc="white", ec=INK if not hidden else MUTED, lw=0.5, r=0.8, z=6)
        page.text(bx + tw / 2, by + bh / 2 + 0.05, text, 6.6, "bold", INK if not hidden else MUTED, ha="center",
                  va="center", zorder=7)
    if caption:
        page.text(x + w / 2, iy + ih + 4.0 + (3.0 if kind == "top" else 0.0), caption, 6.8, "normal", MUTED, ha="center")
    return ix, iy, iw, ih


def _part_rows_of(job, t, names):
    """the audit rows that concern part t: by their 'copies' list, else by the label (older rows)"""
    out = []
    for r in getattr(job, "audit_rows", None) or []:
        cp = r.get("copies")
        if isinstance(cp, (list, tuple)) and cp:
            mine = [c for c in cp if str(c) in names]
            if mine:
                out.append((r, mine))
            continue
        lab = str(r.get("part", ""))
        if lab == t.name or lab.startswith(t.name + " (") or lab.startswith(t.name + ":"):
            out.append((r, list(names)))
        else:
            mine = [x for x in re.split(r",\s*", lab) if x in names]
            if mine:
                out.append((r, mine))
    return out


def _unit_text(v):
    """a direction as '[0.00, 0.34, -0.94]' (no '-0.00')"""
    return "[" + ", ".join(f"{0.0 if abs(float(x)) < 0.005 else float(x):.2f}" for x in v) + "]"


def _copies_text(nums, all_n):
    """copy numbers as '#1-#4, #7, #8' (a run of three or more as a range); 'all' when they are all all_n copies"""
    nums = sorted(set(int(n) for n in nums))
    if all_n > 1 and len(nums) == all_n:
        return "all"
    runs = []
    for n in nums:
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    out = []
    for a, b in runs:
        out += [f"#{a}-#{b}"] if b - a >= 2 else [f"#{n}" for n in range(a, b + 1)]
    return ", ".join(out) if out else "-"


def _kv_h(ty, w, items, size, key_w):
    """the height (mm) of kv_list(page, x, y, w, items, size, key_w)"""
    lh = size * PT * 1.38
    return sum(max(1, len(ty.wrap(str(v), w - key_w, size))) * lh + 1.6 for _, v in items)


def _legend_h(doc, s, size, gap=2.5):
    """the height (mm) of a paragraph across the content width (_Page.intro)"""
    return size * PT + len(doc.ty.wrap(s, CW, size)) * size * PT * 1.38 + gap


def _legend(doc, s, size, gap=2.5):
    """a paragraph across the content width below a table, never into the footer (a table reserves its room with
    tail=_legend_h)"""
    doc.need(_legend_h(doc, s, size, gap))
    doc.cur.intro(s, size=size, gap=gap)


def _wrap_max(ty, s, width, size, n=2):
    """s wrapped to width mm in at most n lines (the last one cut with ' ...')"""
    lines = ty.wrap(s, width, size)
    if len(lines) > n:
        lines = lines[:n]
        while lines[-1] and ty.width(lines[-1] + " ...", size) > width:
            lines[-1] = lines[-1].rsplit(" ", 1)[0] if " " in lines[-1] else lines[-1][:-1]
        lines[-1] = lines[-1].rstrip(",") + " ..."
    return lines


def _part_warnings(job, t, cps, ci, unpl):
    """[(status, copy numbers, check, text)] of one part type: audit rows, print-risk terms, relaxed orientation, gaps
    close to the requirement, nesting, unplaced copies, fused-area jumps in its height range"""
    names = {ci[id(q)]["name"]: ci[id(q)]["n"] for q in cps}
    out, said = [], set()                               # said: (rule, copy) the audit rows already report
    for r, mine in _part_rows_of(job, t, names):
        st = str(r.get("status", "")).upper()
        if st not in ("FAIL", "ERROR", "WARN", "AMBIG") or str(r.get("rule")) == "ORI-lock":
            continue                                    # ORI-lock: inert for operator-oriented parts (knapsack 7)
        # the ': stair' rows of ORI-lock judge stair-stepping, not the lock (the relaxed row below stays for them)
        rk = str(r.get("rule", "")) + (":stair" if str(r.get("part", "")).endswith(": stair") else "")
        said |= {(rk, names[m]) for m in mine}
        txt = str(r.get("value") or "")
        if r.get("note"):
            txt += (" - " if txt else "") + str(r["note"])
        title = (rb.RULE_BY_ID.get(str(r.get("rule"))) or {}).get("title") or _invariant_title(str(r.get("rule")))
        if len(title) > 90:                             # a long invariant title: cut at a word, not inside one
            title = title[:90].rsplit(" ", 1)[0].rstrip(",;:-") + " ..."
        if title:
            txt = f"{title}: {txt}"
        out.append((st, [names[m] for m in mine], str(r.get("rule", "")), txt[:420]))
    # print-risk terms (the copy's own orientation; one entry per group of copies with equal terms)
    groups = {}
    for q in cps:
        pen, ex, exact = ci[id(q)]["terms"]
        for rule, term, c in ex:
            # faces: the face section and the U-FACE rows judge the roles (the graded term would contradict a PASS)
            if c >= PART_TERM_MIN and term != "faces" and (rule, ci[id(q)]["n"]) not in said:
                groups.setdefault((rule, term, round(c, 2)), []).append(ci[id(q)]["n"])
    for (rule, term, c), ns in sorted(groups.items(), key=lambda kv: -kv[0][2]):
        title = (rb.RULE_BY_ID.get(rule) or {}).get("title", term)
        iss = next((d for d in rb.ISSUES if d["rule"] == rule), None)
        what = f"{title}" + (f" - {iss['what']}" if iss else "")
        st = "WARN" if c >= 0.5 else "INFO"
        out.append((st, ns, rule or term, f"{what}. Weighted penalty {c:.2f} in this orientation"
                    + (" (one of your explicit requirements, L1)" if term in rb.L1_TERMS else "") + "."))
    for q in cps:
        d = ci[id(q)]
        if d["gap"] is not None and np.isfinite(d["gap"]) and d["gap"] < 1e5:
            m = d["gap"] - d["req"]
            if m < -0.01:
                out.append(("FAIL", [d["n"]], "C-GAP", f"Nearest part {d['gap']:.2f} mm, below the required {d['req']:g} mm."))
            elif m < GAP_CLOSE_MM and not d["in_cage"]:              # the cage packs its contents at the cage gap
                out.append(("WARN", [d["n"]], "C-GAP", f"Nearest part {d['gap']:.2f} mm: within {GAP_CLOSE_MM:g} mm of the "
                            f"required {d['req']:g} mm. Check the powder between them when unpacking."))
        if d["nest"]:
            r = d["nest"]
            out.append(("INFO", [d["n"]], "P-NEST", f"Lies in a cavity of {r.get('host', '?')}: take it out towards "
                        f"{_dir_text(r.get('direction')) if r.get('direction') is not None else '?'} before you blast or "
                        f"rinse the host."))
        if d["in_cage"]:
            out.append(("INFO", [d["n"]], "B-CAGE", f"Printed inside the small-parts cage, {d['req']:g} mm from its "
                        "neighbours (the cage gap): open the cage to take it out."))
    hosted = [r for r in (job.s.get("nesting") if isinstance(job.s.get("nesting"), list) else [])
              if isinstance(r, dict) and str(r.get("host")) in names]
    for r in hosted:
        out.append(("INFO", [names[str(r["host"])]], "P-NEST", f"Holds {r.get('copy', '?')} in a cavity: take that part "
                    f"out first."))
    for c in sorted(unpl):
        out.append(("FAIL", [int(c)], "INV-count", f"Copy #{c} was not placed: it is not in this build."))
    jumps = {}                                          # fused-area jumps in a copy's height range, per set of copies
    for v in (job.jumps or {}).get("violations") or []:
        z = _num(v.get("z_mm"))
        if z is None:
            continue
        ns = tuple(ci[id(q)]["n"] for q in cps if ci[id(q)]["lo"][2] - 0.5 <= z <= ci[id(q)]["hi"][2] + 0.5)
        if ns:
            kind = str(v.get("kind", ""))
            lab = {"1mm": "jump within 1 mm", "5mm": "change over 5 mm", "peak": "peak layer", "onset": "large start",
                   "finish": "large finish", "gap": "near-zero gap"}.get(kind, kind)
            jumps.setdefault(ns, []).append(f"z {z:.1f} mm (layer {int(z / LAYER_MM) + 1}, {lab})")
    for ns, js in jumps.items():
        out.append(("WARN", list(ns), "P-JUMPS", f"Fused-area change{'s' if len(js) > 1 else ''} inside the copy's height "
                    f"range at {_short_list(js, 8)}: possible visible lines or warpage there (P-JUMPS, the build "
                    f"report's fused-area page)."))
    merged = {}                                         # equal rows of several copies: one row with the set of copies
    for st, ns, rule, txt in out:
        merged.setdefault((st, rule, txt), []).extend(ns)
    out = [(st, sorted(set(ns)), rule, txt) for (st, rule, txt), ns in merged.items()]
    out.sort(key=lambda w: (-STATUS_RANK.get(w[0], 0), min(w[1]) if w[1] else 0))
    return out


def page_parts_cover(doc, job, entries, views):
    p = doc.page()
    p.y = 22.0
    p.text(MX, p.y + 3.0, "PART REPORTS", 7.4, doc.ty.semibold, ACCENT)
    y = p.y + 14.0
    for ln in doc.ty.wrap(job.name, CW, 24, "bold")[:2]:
        p.text(MX, y, ln, 24, "bold", INK)
        y += 9.6
    X, Y, Z = job.box
    prof = str(job.cfg.get("print_profile", "balanced")).lower()
    sub = (f"{datetime.now().strftime('%d %B %Y, %H:%M')}  ·  {job.printer()}  ·  "
           f"{rb.MATERIALS.get(str(job.cfg.get('material', 'PA12')).upper(), job.cfg.get('material', 'PA12'))}  ·  "
           f"{rb.PRINT_PROFILES.get(prof, prof)} profile")
    y = p.para(MX, y - 2.0, CW, sub, 8.6, color=MUTED)
    p.y = y + 3.0
    tw, th = (CW - 4 * 3.0) / 5, 27.0
    n_types = len(entries)
    tiles = [("Box (X × Y × Z)", f"{X:g}×{Y:g}×{Z:g}", "mm: X width, Y depth, Z up"),
             ("Used height", _f(job.height, 1, "mm") if job.placed else "-",
              f"layers 1-{int(math.ceil((job.height or 0) / LAYER_MM))} of {LAYER_MM:g} mm" if job.height else ""),
             ("Packing density", _pct(job.density), "part volume / (floor area × used height)"),
             ("Copies placed", f"{job.n_placed} / {job.n_req}", "all placed" if job.n_req and job.n_placed >= job.n_req
              and not job.unplaced else f"{len(job.unplaced)} not placed" if job.unplaced else ""),
             ("Part types", str(n_types), "one section each")]
    for i, (lab, val, sub_) in enumerate(tiles):
        tile(p, MX + i * (tw + 3.0), p.y, tw, th, lab, val, sub_)
    p.y += th + 6.0
    # the part types and where their sections start
    p.h2("Part types", "the page each section and its measurement sheet start on")
    cols = [_Col("part", "Part", 52), _Col("src", "Source file", 52, color=MUTED), _Col("n", "Copies placed / requested", 34, "right"),
            _Col("pg", "Section", 18, "right"), _Col("mpg", "Measurements", 22, "right")]
    rows = []
    for e in entries:
        rows.append(dict(part={"text": e["t"].name, "swatch": job.color_of(e["t"]), "weight": doc.ty.semibold},
                         src=Path(str(getattr(e["t"], "source", "") or "-")).name, n=f"{len(e['cps'])} / {e['req']}",
                         pg={"text": "{pg:%d}" % e["k"]}, mpg={"text": "{mpg:%d}" % e["k"]}))
    if rows:
        table(doc, cols, rows, size=7.0)
    else:
        p.note_box("No placed part in this job: there is nothing to report per part.", "INFO")
    # the coordinate frame, stated once
    doc.need(70)
    p = doc.cur
    p.h2("Coordinate frame", "the frame of every position in this report")
    tx_w = CW - 70.0 if views else CW
    y0 = p.y
    frame = (f"Origin (0, 0, 0) = the floor corner of the box at the front left, as knapsack's views show the build "
             f"unit: X along the width ({X:g} mm, left to right seen from the front), Y the depth from the front "
             f"(Y = 0 is the side the front views look at, {Y:g} mm to the back), Z up from the floor ({Z:g} mm). "
             f"This is the frame of the STEP and 3MF files of this job: each copy there is the CAD part moved by its "
             f"matrix [R | t], with no offset added, and named like the copies here (e.g. "
             f"{entries[0]['t'].name + '_1' if entries else 'bracket_1'}). Layer n is z = (n - 1) × {LAYER_MM:g} to "
             f"n × {LAYER_MM:g} mm. Positions are the copies' bounding boxes (centre, low and high end per axis), not "
             f"the CAD origin (tx, ty, tz in the report CSV). knapsack does not know how the slicer places this frame "
             f"in the printer: if it moves the build on import, the positions shift by the same offset.")
    yy = p.para(MX, y0 + 7.4 * PT, tx_w, frame, 7.4, color=INK)
    if views:
        cols_all = [job.color_of(q.template) for q in job.placed]
        _draw_locator(p, MX + CW - 66.0, y0, 66.0, 50.0, views["top"], cols_all, [True] * len(job.placed), [], "top",
                      "top view: every part in its colour")
        yy = max(yy, y0 + 58.0)
    p.y = yy + 3.0
    doc.need(30)
    p = doc.cur
    p.h2("Using this report")
    p.intro("Find a copy: every part section starts with the top and front view of the build, this part's copies in "
            "colour and numbered #1, #2, ... (the number ends the copy's name in the 3MF / STEP file: "
            f"{entries[0]['t'].name + '_3' if entries else 'bracket_3'} is #3), and a table of where each copy sits. "
            "Then the settings it was packed with (quantity, grouping, the operator's orientation), the warnings for "
            "this part, and a measurement sheet to fill in after depowdering (the same rows as the measurement CSV).",
            size=7.4, color=INK)
    if job.unplaced:
        doc.need(14)
        doc.cur.note_box(f"Not placed ({len(job.unplaced)}): {_short_list(job.unplaced, 30)}. They are not in this build.",
                         "FAIL")
    p = doc.cur
    p.closed = True
    return p


def _section_header(doc, job, e):
    t = e["t"]
    p = doc.page(t.name, f"Part {e['k'] + 1} of {e['n']}", section=t.name)
    doc.marks[f"pg:{e['k']}"] = len(doc.pages)
    info = t.info or {}
    d = info.get("dims") or []
    vol = _num(info.get("volume_cm3"))
    src = Path(str(getattr(t, "source", "") or "-")).name
    row = job.consumer_row(t)
    f = job._fname.get(id(t))
    who = (f"consumer {row.get('code')} {row.get('display')}" if row and row.get("key") is not None else "unassigned")
    if f is not None and f.recognised:
        who += f", volume {f.volume}"
    head = (f"{src}  ·  {who}  ·  {len(e['cps'])} of {e['req']} copies placed  ·  "
            + (f"{_f(d[0], 1)} × {_f(d[1], 1)} × {_f(d[2], 1)} mm (L × W × H, oriented box)" if len(d) >= 3 else "size -")
            + (f"  ·  {vol:.1f} cm³" if vol is not None else "")
            + (f"  ·  {', '.join(info.get('classes') or [])}" if info.get("classes") else ""))
    p.swatch(MX, p.y + 2.6, job.color_of(t), 3.4)
    p.y = p.para(MX + 5.0, p.y + 2.6, CW - 5.0, head, 7.6, color=INK) + 1.0
    return p


def _section_position(doc, job, e, views):
    t, cps, ci = e["t"], e["cps"], e["ci"]
    p = doc.cur
    p.h2("Position in the build", "this part's copies in colour with their numbers, the other parts grey")
    if not cps:
        p.note_box("No copy of this part was placed: it is not in this build.", "FAIL")
    elif not views:
        p.note_box("The views could not be rendered.", "INFO")
    else:
        idx = {id(q): k for k, q in enumerate(job.placed)}
        col = job.color_of(t)
        colors = [col if q.template is t else GREY_RGB for q in job.placed]
        strong = [q.template is t for q in job.placed]
        labels = [(idx[id(q)], f"#{q.copy}") for q in cps]
        asp = lambda v: (v["extent"][3] - v["extent"][2]) / (v["extent"][1] - v["extent"][0])
        h = min(70.0, max(LOC_W * asp(views["top"]), LOC_W * asp(views["front"])))
        doc.need(h + 12.0)
        p = doc.cur
        y0 = p.y + 2.0
        _draw_locator(p, MX, y0, LOC_W, h, views["top"], colors, strong, labels, "top", "top view (looking down)")
        _draw_locator(p, MX + CW - LOC_W, y0, LOC_W, h, views["front"], colors, strong, labels, "front",
                      "front view (looking from Y = 0 towards the back)")
        p.y = y0 + h + 10.0
    # where each copy is
    cols = [_Col("c", "Copy (3MF name)", 34, weight=doc.ty.semibold), _Col("cx", "Centre x", 16, "right"),
            _Col("cy", "Centre y", 16, "right"), _Col("cz", "Centre z", 16, "right"), _Col("x", "X from - to", 25, "right"),
            _Col("y", "Y from - to", 25, "right"), _Col("z", "Z from - to", 25, "right"), _Col("l", "Layers", 21, "right")]
    rows = []
    for q in cps:
        d = ci[id(q)]
        rows.append(dict(c={"text": f"#{d['n']}  {d['name']}", "swatch": job.color_of(t)}, cx=f"{d['c'][0]:.1f}",
                         cy=f"{d['c'][1]:.1f}", cz=f"{d['c'][2]:.1f}",
                         **{a: f"{d['lo'][k]:.1f} - {d['hi'][k]:.1f}" for k, a in enumerate("xyz")},
                         l=f"{d['layers'][0]} - {d['layers'][1]}"))
    for c in sorted(e["unpl"]):
        rows.append(dict(c={"text": f"#{c}  {t.name}_{c}", "color": MUTED}, cx={"text": "not placed", "status": "FAIL"},
                         _span="cx"))
    doc.need(14)
    doc.cur.text(MX, doc.cur.y + 2.6, "All values in mm in the box frame (cover page); layers of "
                 f"{LAYER_MM:g} mm counted from the floor.", 6.6, "normal", MUTED)
    doc.cur.y += 4.2
    table(doc, cols, rows, size=6.9)
    # orientation and clearance: the operator's tilt (knapsack 7 packs every part as the operator turned it)
    cols = [_Col("c", "Copy", 13, weight=doc.ty.semibold), _Col("e", "Rotation x, y, z [°]", 27, "right"),
            _Col("a", "Part axes in the build", 45), _Col("g", "Nearest part / required", 30, "right"),
            _Col("o", "Tilt", 30), _Col("n", "Nested in / cage", 33)]
    rows = []
    for q in cps:
        d = ci[id(q)]
        g = "-" if d["gap"] is None or not np.isfinite(d["gap"]) or d["gap"] >= 1e5 else f"{d['gap']:.1f}"
        # close to the requirement; the cage's contents are packed at the cage gap by design (only below it counts)
        low = g != "-" and (d["gap"] - d["req"] < -0.01 or (d["gap"] - d["req"] < GAP_CLOSE_MM and not d["in_cage"]))
        nest = []
        if d["nest"]:
            nest.append(f"in {d['nest'].get('host', '?')} (out towards {_dir_text(d['nest'].get('direction'))})")
        if d["in_cage"]:
            nest.append("in the small-parts cage")
        rows.append(dict(c=f"#{d['n']}", e="{:.1f}, {:.1f}, {:.1f}".format(*d["euler"]), a=d["axes"],
                         g={"text": f"{g} / {d['req']:g}", "color": WARN if low else INK},
                         o={"text": _tilt_short(d.get("tilt")), "color": INK},
                         n=", ".join(nest) or {"text": "-", "color": MUTED}))
    leg = ("Rotation: Euler angles x, y, z of the copy against the CAD file (the matrix R of the STEP / 3MF). "
           "Part axes: the long / mid / thin edge of the part's oriented box and the build axis it lies along. "
           "Tilt: the angle between the part's CAD +Z and the build's up axis, as the operator set it in the part "
           "dialog, and the CAD side that points up; the packer only turns the part about Z, which never changes it. "
           "Nearest part of a copy in the small-parts cage: the cage packs its contents at the cage gap.")
    doc.need(16)
    doc.cur.y += 2.0
    table(doc, cols, rows, size=6.9, tail=_legend_h(doc, leg, 6.5))
    _legend(doc, leg, 6.5)


def _section_settings(doc, job, e):
    t, cps, ci = e["t"], e["cps"], e["ci"]
    r = getattr(t, "rules", None) or {}
    prof = str(job.cfg.get("print_profile", "balanced")).lower()
    up, dn = _lims(job)
    adv = job.s.get("advice") if isinstance(job.s.get("advice"), list) else []
    cool = next((re.sub(r"^\s*cooling\s*:\s*", "", re.sub(r"\s*\[[^\]]*\]\s*$", "", str(a)), flags=re.I)
                 for a in adv if "cool" in str(a).lower()), None)
    wt = job.cfg.get("wall_top", job.cfg.get("wall_z"))
    left = [("Printer", f"{job.printer()}, box {job.box[0]:g} × {job.box[1]:g} × {job.box[2]:g} mm"),
            ("Material", rb.MATERIALS.get(str(job.cfg.get("material", "PA12")).upper(), str(job.cfg.get("material", "PA12")))),
            ("Print profile", rb.PRINT_PROFILES.get(prof, prof)),
            ("Gap (build)", f"{_f(job.gap_required(), 1)} mm, dense parts {_f(job.cfg.get('dense_gap'), 1)} mm"),
            ("Walls / floor / top", f"{_f(job.cfg.get('wall_xy'), 1)} / {_f(job.cfg.get('wall_z'), 1)} / {_f(wt, 1)} mm"),
            ("Floor rule", str(job.cfg.get("floor_mode", "auto"))),
            ("Cooling", cool or "no cooling advice for this build"),
            ("Layer", f"{LAYER_MM:g} mm (the layer numbers of this report; the printer's setting decides)")]
    try:
        grp = rb.part_grouping(t, job.sns)
    except Exception:
        grp = "-"
    reqs = sorted({round(ci[id(x)]["req"], 2) for x in cps})
    tl = ci[id(cps[0])].get("tilt") if cps else _tilt(rb.base_rotation(r) if rb.base_rotation(r) is not None else np.eye(3))
    right = [("Quantity", f"{int(getattr(t, 'qty', 0) or 0)}"),
             ("Grouping", f"{grp}" + (" (own)" if r.get("grouping") in ("grouped", "scattered") else " (build)")),
             ("Orientation", "set by the operator in the part dialog; the packer turns the part about Z only"),
             ("Tilt", " · ".join(tl["text"]) if tl else "-"),
             ("Gap requirement", ", ".join(f"{g:g}" for g in reqs) + " mm" if reqs else "-"),
             ("Stair limits", f"up {up:g}°, down {dn:g}° (HP56 p24, {job.cfg.get('material', 'PA12')} {prof})")]
    cw = (CW - 6.0) / 2
    # the heading, the column titles and the longer of the two lists on one page (never into the footer)
    doc.need(9.0 + 4.0 + max(_kv_h(doc.ty, cw, left, 7.0, 27.0), _kv_h(doc.ty, cw, right, 7.0, 27.0)) + 2.0)
    p = doc.cur
    p.h2("Settings used", "the build's settings that matter for this part, and the part's own effective values")
    y0 = p.y
    p.text(MX, y0 + 2.6, "BUILD", 6.4, doc.ty.semibold, MUTED)
    p.text(MX + cw + 6.0, y0 + 2.6, "THIS PART (effective)", 6.4, doc.ty.semibold, MUTED)
    yl = kv_list(p, MX, y0 + 4.0, cw, left, size=7.0, key_w=27.0)
    yr = kv_list(p, MX + cw + 6.0, y0 + 4.0, cw, right, size=7.0, key_w=27.0)
    p.y = max(yl, yr) + 2.0


def _section_warnings(doc, job, e):
    t, cps, ci = e["t"], e["cps"], e["ci"]
    ws = _part_warnings(job, t, cps, ci, e["unpl"])
    doc.need(24)
    p = doc.cur
    p.h2("Warnings", "what could be a problem for this part, per copy")
    if getattr(job, "audit_rows", None) is None or job.audit_how_missing:
        p.para(MX, p.y + 2.4, CW, f"The rule audit is not part of this list: {job.audit_how}.", 6.6, color=MUTED)
        p.y += 5.0
    if not ws:
        p.note_box("No warnings for this part.", "PASS", size=7.2)
        return
    cols = [_Col("s", "Severity", 16), _Col("c", "Copies", 22), _Col("r", "Check", 20, weight=doc.ty.semibold),
            _Col("w", "What", 120)]
    rows = [dict(s={"text": "", "status": st}, c=_copies_text(ns, len(cps)), r=rule, w=txt) for st, ns, rule, txt in ws]
    leg = None
    if any("Weighted penalty" in w[3] or "packer's HP penalty" in w[3] for w in ws):
        # the penalty sources on this page, said (critic R1): the build report's parts table uses the same recomputation
        rough = [ci[id(q)]["n"] for q in cps if ci[id(q)]["terms"][0] is not None and not ci[id(q)]["terms"][2]]
        leg = ("Weighted penalty: the rule-book terms (knapsack_rules.hp_penalty) recomputed on each copy's final "
               "orientation, as in the build report's parts table"
               + (f", without the cross-section term O-XSEC for {_copies_text(rough, 0)} (the report's time "
                  "budget ran out)" if rough else "")
               + ". The packer's HP penalty (hp_penalty in the report CSV / JSON) is the value the orientation "
               "lock compares.")
    table(doc, cols, rows, size=6.7, tail=_legend_h(doc, leg, 6.5) + 1.2 if leg else 0.0)
    if leg:
        doc.cur.y += 1.2
        _legend(doc, leg, 6.5)


def _section_measure(doc, job, e):
    t, cps, ci = e["t"], e["cps"], e["ci"]
    p = doc.page(f"{t.name}: measurements", f"Part {e['k'] + 1} of {e['n']}  ·  measurement sheet")
    doc.marks[f"mpg:{e['k']}"] = len(doc.pages)
    feats = e["features"]
    src = _sources(t)
    p.intro("Designed values in mm, the source of each under its name: "
            + (f"B-rep = the exact STEP geometry, {src['box']} = the STEP as knapsack tessellated it"
               if _is_brep(t) else f"{src['box']} = the triangles of the uploaded file; a mesh fit (hole diameters) is "
               "approximate") + "; L / W / H are the part's oriented box, rounded to 0.1 mm. Measure each copy after "
            "depowdering and blasting and write the value in its box; the build axis is the axis of the build unit the "
            "feature lay along (MJF shrinks differently along X, Y and Z). Tolerance: ±max(0.3 mm, 0.3 %), a knapsack "
            "default - replace it with the drawing's. Max deviation: the largest |measured - designed| of the copies.",
            size=6.8)
    if not cps:
        p.note_box("No copy of this part was placed: nothing to measure.", "INFO")
        return
    nums = [ci[id(q)]["n"] for q in cps]
    chunks = [list(range(i, min(i + MEASURE_COPIES, len(cps)))) for i in range(0, len(cps), MEASURE_COPIES)]
    sign = 18.0 + (4.0 if len(nums) > 1 else 0.0)  # the sign-off lines (and the note on the copy numbers) below
    for k, ch in enumerate(chunks):
        _measure_table(doc, job, feats, cps, ci, ch, len(chunks) > 1, keep=k > 0,
                       tail=sign if k == len(chunks) - 1 else 0.0)
    doc.need(sign)
    p = doc.cur
    for i, lab in enumerate(("Inspector", "Date", "Measuring tool", "Signature")):
        x = MX + i * (CW / 4)
        p.hline(x, x + CW / 4 - 6.0, p.y + 10.0, INK, 0.5)
        p.text(x, p.y + 13.5, lab, 6.8, "normal", MUTED)
    p.y += 17.0
    if len(nums) > 1:
        p.text(MX, p.y, f"Copies {_copies_text(nums, 0)}: the copy number is in the 3MF / STEP name ({t.name}_<n>) "
               f"and on the position views of this part's section.", 6.4, "normal", MUTED)
        p.y += 4.0


def _measure_table(doc, job, feats, cps, ci, ch, split, keep=False, tail=0.0):
    """one measurement table: feature | build axis | designed | tol | one empty box per copy | max deviation.
    keep: a further table of copies starts on a new page when it does not fit on this one but fits on one; tail: the
    room (mm) of the sign-off below the last table, which takes at least the last MEASURE_KEEP rows with it (no page
    with the sign-off alone)"""
    ty = doc.ty
    n = len(ch)
    wf, wa, wd, wt, wdev = 44.0, 15.0, 17.0, 13.0, 17.0
    wc = (CW - wf - wa - wd - wt - wdev) / max(n, 1)
    wc = min(wc, 24.0)
    total = wf + wa + wd + wt + n * wc + wdev
    rh = 7.6                                        # row height: room to write a number by hand
    rows = [(f, False) for f in feats] + [(None, True)] * BLANK_ROWS
    lay = []                                        # (feature lines, source lines, row height) per row
    for f, _ in rows:
        lines = ty.wrap(f["feature"], wf - 2.0, 7.0) if f else [""]
        src = ty.wrap(f["src"], wf - 2.0, 5.6)[:2] if f and f.get("src") else []     # where the designed value comes from
        lay.append((lines, src, max(rh, len(lines) * 7.0 * PT * 1.3 + len(src) * 5.6 * PT * 1.25 + 3.4)))
    whole = (4.6 if split else 0.0) + 3.0 + 4.8 + sum(h for _, _, h in lay) + tail
    if keep and whole <= BOTTOM - TOP - 16.5:       # fits below a continuation page's heading: kept in one piece
        doc.need(whole)
    else:
        doc.need(10 + 3 * rh)
    p = doc.cur
    if split:
        p.text(MX, p.y + 3.0, f"Copies {_copies_text([cps[i].copy for i in ch], 0)}", 7.2, ty.semibold, INK)
        p.y += 4.6

    def header():
        p_ = doc.cur
        x = MX
        heads = [("Feature", wf, "left"), ("Build axis", wa, "left"), ("Designed", wd, "right"), ("Tol ±", wt, "right")]
        heads += [(f"#{cps[i].copy}", wc, "center") for i in ch] + [("Max dev.", wdev, "right")]
        for lab, w, al in heads:
            tx = x + (w - 1.0 if al == "right" else w / 2 if al == "center" else 1.0)
            p_.text(tx, p_.y + 3.2, lab, 6.6, ty.semibold, MUTED if lab[0] != "#" else INK, ha=al)
            x += w
        p_.text(MX + wf + wa + wd + wt + n * wc / 2, p_.y - 0.6, "Measured [mm]", 6.2, "normal", MUTED, ha="center")
        p_.y += 4.8
        p_.hline(MX, MX + total, p_.y, INK, 0.5)

    doc.need(6)
    doc.cur.y += 3.0
    header()
    for r_, ((f, blank), (lines, src, h)) in enumerate(zip(rows, lay)):
        rest = len(rows) - r_
        if doc.need(h if not tail or rest > MEASURE_KEEP else sum(x[2] for x in lay[r_:]) + tail):
            header()
        p = doc.cur
        y0 = p.y
        if f:
            for j, ln in enumerate(lines):
                p.text(MX + 1.0, y0 + 3.6 + j * 7.0 * PT * 1.3, ln, 7.0, ty.semibold if j == 0 else "normal", INK)
            for j, ln in enumerate(src):
                p.text(MX + 1.0, y0 + 3.6 + len(lines) * 7.0 * PT * 1.3 + j * 5.6 * PT * 1.25 - 0.3, ln, 5.6, "normal", MUTED)
            axes = [f["axis"][i] for i in ch]
            same = len(set(f["axis"])) == 1
            p.text(MX + wf + 1.0, y0 + 3.6, axes[0] if same else "per copy", 7.0, "normal", INK if same else MUTED)
            des = f["designed"]
            if isinstance(des, list):
                vals = [des[i] for i in ch]
                same_d = max(vals) - min(vals) < 0.05
                p.text(MX + wf + wa + wd - 1.0, y0 + 3.6, f"{vals[0]:.2f}" if same_d else "per copy", 7.0,
                       ty.semibold if same_d else "normal", INK if same_d else MUTED, ha="right")
            else:
                vals, same_d = None, True
                p.text(MX + wf + wa + wd - 1.0, y0 + 3.6, f"{des:.2f}", 7.0, ty.semibold, INK, ha="right")
            p.text(MX + wf + wa + wd + wt - 1.0, y0 + 3.6, f"{f['tol']:.2f}", 7.0, "normal", INK, ha="right")
        x = MX + wf + wa + wd + wt
        for j, i in enumerate(ch):
            p.rect(x + 1.0, y0 + 1.0, wc - 2.0, h - 2.0, fc="white", ec="#9aa1ad", lw=0.5, r=0.6)
            if f:
                lab = []
                if not same:
                    lab.append(f["axis"][i])
                if vals is not None and not same_d:
                    lab.append(f"{vals[j]:.1f}")
                if lab:
                    p.text(x + 1.8, y0 + 3.0, " ".join(lab), 5.4, "normal", MUTED)
            x += wc
        p.rect(x + 1.0, y0 + 1.0, wdev - 2.0, h - 2.0, fc="#f7f8fa", ec="#c3c8d0", lw=0.5, r=0.6)
        if blank:
            p.hline(MX + 1.0, MX + wf + wa + wd + wt - 2.0, y0 + h - 1.6, "#c3c8d0", 0.4)
        p.y = y0 + h
        p.hline(MX, MX + total, p.y, LINE, 0.4)


def _part_entries(job, parts=None):
    """the part types of the report in table order (the cage left out; parts = names to include)"""
    by_t, unpl = {}, {}
    for q in job.placed:
        by_t.setdefault(id(q.template), []).append(q)
    for t, c in job.unplaced_t:
        unpl.setdefault(id(t), []).append(c)
    want = None if parts is None else {str(x) for x in parts}
    out = []
    for t in job.templates:
        if job.is_cage(t) or (want is not None and t.name not in want):
            continue
        cps = sorted(by_t.get(id(t), []), key=lambda q: q.copy)
        if not cps and not unpl.get(id(t)):
            continue
        out.append(dict(t=t, cps=cps, unpl=unpl.get(id(t), []), req=int(getattr(t, "qty", 0) or 0) or len(cps)))
    for k, e in enumerate(out):
        e["k"], e["n"] = k, len(out)
    return out


def _summary_entries(job):
    """summary-only jobs (restored from disk): the per_part list, nothing per copy"""
    pp = job.s.get("per_part")
    return [d for d in pp if isinstance(d, dict)] if isinstance(pp, list) else []


def _fill_marks(doc):
    """replace the {pg:k} / {mpg:k} placeholders of the cover's table with the page numbers"""
    for p in doc.pages[:2]:
        for txt in p.ax.texts:
            s = txt.get_text()
            m = re.fullmatch(r"\{(m?pg):(\d+)\}", s)
            if m:
                txt.set_text(str(doc.marks.get(f"{m.group(1)}:{m.group(2)}", "-")))


def _job_for_parts(summary, placed, unplaced, templates, settings, title, path, audit):
    job = _Job(summary, placed, unplaced, templates, settings, title, path)
    rows = audit if isinstance(audit, (list, tuple)) else None
    if rows is None:
        rows, how = _audit_rows(audit, summary, placed, unplaced, templates, settings)
    else:
        rows, how = [r for r in rows if isinstance(r, dict)], getattr(audit, "how", "given to the report")
    job.audit_rows, job.audit_how, job.audit_how_missing = rows, how, rows is None
    return job


def write_part_report_pdf(summary, placed, unplaced, templates, settings, path, audit=None, title=None, parts=None) -> str:
    """write the per-part report (A4 PDF) of a packed build and return its path: a cover with the part types and the
    coordinate frame, then one section per part type (position of every copy in the build, the settings used, the
    faces for special treatment judged per copy, warnings, and a measurement sheet). Same inputs as write_report_pdf;
    parts = names of the part types to include (default all). A section that fails is replaced by an ERROR note."""
    t0 = time.time()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        import knapsack_core as pc
        version = _release(getattr(pc, "__version__", "?"), getattr(pc, "__date__", None))
    except Exception:
        version = "?"
    job = _job_for_parts(summary, placed, unplaced, templates, settings, title, path, audit)
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    doc = _Doc(job.name, f"knapsack {version}  ·  rule book {rb.RULEBOOK_VERSION}  ·  generated {stamp}", label="part reports")
    doc.marks, doc.box, doc.items = {}, job.box, job.placed
    rc = {"font.family": doc.ty.family, "pdf.fonttype": doc.ty.fonttype, "axes.unicode_minus": False,
          "pdf.compression": 9, "font.size": 7.0, "axes.titlesize": 7.0, "legend.fontsize": 6.4}
    timing = {}
    with matplotlib.rc_context(rc):
        views = None
        if job.placed:
            try:
                tv = time.time()
                views = _part_views(job)
                timing["views"] = time.time() - tv
            except Exception:
                log.exception("locator views failed")
        try:
            terms = _copy_terms(job, budget_s=4.0)
        except Exception:
            log.exception("part terms failed")
            terms = {}
        entries = _part_entries(job, parts)
        try:
            ci = _copy_info(job, terms)
        except Exception:
            log.exception("copy data failed")
            ci = {}

        def section(fn, *a, name=""):
            n0 = len(doc.pages)
            try:
                fn(doc, job, *a)
            except Exception as ex:
                log.exception("part report section %s failed", name)
                if len(doc.pages) == n0:
                    doc.page(name, "Report")
                doc.need(20)
                doc.cur.note_box(f"This section could not be completed: {type(ex).__name__}: {ex}", "ERROR")

        section(page_parts_cover, entries, views, name="Cover")
        if not entries:
            section(_summary_only, name="Parts")
        for e in entries:
            e["ci"] = ci
            try:
                e["features"] = part_features(job, e["t"], e["cps"])
            except Exception:
                log.exception("features of %s", e["t"].name)
                e["features"] = []
            missing = [q for q in e["cps"] if id(q) not in ci]
            if missing:
                e["cps"] = [q for q in e["cps"] if id(q) in ci]
            section(_section_header, e, name=e["t"].name)
            section(_section_position, e, views, name=f"{e['t'].name}: position")
            section(_section_settings, e, name=f"{e['t'].name}: settings")
            section(_section_warnings, e, name=f"{e['t'].name}: warnings")
            section(_section_measure, e, name=f"{e['t'].name}: measurements")
        _fill_marks(doc)
        doc.finish()
        with PdfPages(str(path), metadata={"Title": f"knapsack part reports - {job.name}", "Author": "knapsack",
                                           "Subject": "HP Multi Jet Fusion per-part report",
                                           "Creator": f"knapsack {version} (rule book {rb.RULEBOOK_VERSION})"}) as pdf:
            for p in doc.pages:
                pdf.savefig(p.fig)
    timing["total"] = time.time() - t0
    log.info("part reports %s: %d pages in %.1f s", path, len(doc.pages), timing["total"])
    write_part_report_pdf.last_info = dict(pages=len(doc.pages), seconds=round(timing["total"], 2),
                                           views_seconds=round(timing.get("views", 0.0), 2),
                                           parts=len(entries), copies=sum(len(e["cps"]) for e in entries))
    return str(path)


def _summary_only(doc, job):
    """no placed parts: the per_part list of a summary-only job, else a note"""
    pp = _summary_entries(job)
    p = doc.page("Parts", "Parts")
    if not pp:
        p.note_box("This job has no placed parts.", "INFO")
        return
    p.intro("This report was made from the summary only (a job restored from disk): the positions, faces and "
            "measurements need the packed parts. Pack the job again to get them.")
    cols = [_Col("part", "Part", 80), _Col("n", "Copies placed / requested", 40, "right")]
    table(doc, cols, [dict(part={"text": str(d.get("name", "?")), "swatch": job.color_by_name.get(str(d.get("name")))},
                           n=f"{d.get('placed', '?')} / {d.get('requested', '?')}") for d in pp], size=7.2)


MEASURE_FIELDS = ("job", "part", "copy", "feature", "build_axis", "designed_mm", "tol_mm", "measured_mm", "deviation_mm", "note")


def measure_rows(summary, placed, unplaced, templates, settings, title=None, parts=None):
    """the rows of the measurement sheet: one per copy and feature (MEASURE_FIELDS), measured / deviation empty"""
    job = _Job(summary, placed, unplaced, templates, settings, title, "job")
    out = []
    for e in _part_entries(job, parts):
        for f in part_features(job, e["t"], e["cps"]):
            for i, q in enumerate(e["cps"]):
                des = f["designed"][i] if isinstance(f["designed"], list) else f["designed"]
                out.append(dict(job=job.name, part=e["t"].name, copy=f"{e['t'].name}_{q.copy}", feature=f["feature"],
                                build_axis=f["axis"][i], designed_mm=f"{des:.3f}", tol_mm=f"{f['tol']:.2f}", measured_mm="",
                                deviation_mm="", note="; ".join(x for x in (f"source: {f['src']}" if f.get("src") else "",
                                                                             f.get("note", "")) if x)))
    return out


def write_measure_csv(summary, placed, unplaced, templates, settings, path, title=None, parts=None) -> str:
    """<stem>_measure.csv: the measurement sheet as a table to fill in a spreadsheet (written with the part reports).
    UTF-8 with a byte-order mark: Excel opens it by double-click with the right characters (°, ±, part names), not in
    the ANSI code page; Python reads it with encoding 'utf-8-sig'"""
    import csv
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = measure_rows(summary, placed, unplaced, templates, settings, title or path.stem.replace("_measure", ""), parts)
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=list(MEASURE_FIELDS))
        w.writeheader()
        for r in rows:
            w.writerow(r)
    return str(path)


def measure_csv_path(pdf_path):
    """the measurement sheet next to a part report: <stem>_parts.pdf -> <stem>_measure.csv, else <name>_measure.csv"""
    p = Path(pdf_path)
    stem = p.stem[:-len("_parts")] if p.stem.endswith("_parts") else p.stem
    return p.with_name(stem + "_measure.csv")


# =========================================================================== entry point
def build_marks(job, rows, views):
    """the numbered issues of the build report (knapsack_report_marks): collected from the audit rows, the unplaced
    copies and the material check, anchored in the views, numbered. Returns dict(issues, views, pending, drawn)."""
    krm = _marks_mod()
    issues = krm.collect_issues(job, rows or [])
    if views:
        krm.anchor_issues(job, issues, views, im_cache=job.__dict__.setdefault("_im_cache", {}))
    krm.number_issues(issues, job.code_rank)
    return dict(issues=issues, views=views or {}, pending={}, drawn={})


def write_report_pdf(summary, placed, unplaced, templates, settings, path, audit=None, title=None, meta=None) -> str:
    """write the build report (A4 PDF, knapsack 7) and return its path. summary: the dict of knapsack_core.pack (with
    knapsack_v7.enrich_summary's keys when available; every key optional); placed: [Placement] (may be empty or None
    for a summary-only report); unplaced: [(Template, copy)] or names; templates: [Template] (the cage is added from
    the placements); settings: Settings, dict or None (then summary['settings']); audit: rows of knapsack_audit.audit,
    else it is run when importable; meta: {build_id, printer, packed_at, company, logo} (the app's report_meta(), the
    command line). Pages: overview, issues, unpacking, fused area, sorting checklists, then the technical pages."""
    t0 = time.time()
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = dict(meta or {})
    try:
        import knapsack_core as pc
        version = _release(getattr(pc, "__version__", "?"), getattr(pc, "__date__", None))
    except Exception:
        version = "?"
    bid = meta.get("build_id") or _d(summary if isinstance(summary, dict) else {}, "build", "id")
    job = _Job(summary, placed, unplaced, templates, settings, bid or title, path, by="consumer")
    job.meta = meta
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    doc = _Doc(job.name, f"knapsack {version}  ·  rule book {rb.RULEBOOK_VERSION}  ·  generated {stamp}",
               logo=logo_path(meta), company=meta.get("company"))
    rc = {"font.family": doc.ty.families, "pdf.fonttype": doc.ty.fonttype, "axes.unicode_minus": False,
          "pdf.compression": 9, "font.size": 7.0, "axes.titlesize": 7.0, "legend.fontsize": 6.4}
    timing = {}
    failed = []                                         # the steps and sections that raised (last_info['failed'])
    with matplotlib.rc_context(rc):
        views = None
        if job.placed:
            try:
                tv = time.time()
                views = _views(job)
                timing["views"] = time.time() - tv
            except Exception:
                log.exception("build views failed")
                failed.append("build views")
                views = None
        try:
            terms = _copy_terms(job)
        except Exception:
            log.exception("part terms failed")
            failed.append("part terms")
            terms = {}
        ta = time.time()
        rows, how = _audit_rows(audit, summary, placed, unplaced, templates, settings)
        timing["audit"] = time.time() - ta
        job.audit_rows = rows or []                     # the checklist takes the audit's status where it judges an item
        try:
            tm = time.time()
            marks = build_marks(job, rows, views)
            timing["marks"] = time.time() - tm
        except Exception:
            log.exception("issue markers failed")
            failed.append("issue markers")
            marks = dict(issues=[], views=views or {}, pending={}, drawn={})

        def section(fn, *a, name=""):
            n0 = len(doc.pages)
            ts = time.time()
            try:
                fn(doc, job, *a)
            except Exception as e:
                log.exception("report section %s failed", name)
                failed.append(name)
                if len(doc.pages) == n0:
                    doc.page(name, "Report")
                doc.need(20)
                doc.cur.note_box(f"This section could not be completed: {type(e).__name__}: {e}", "ERROR")
            timing[f"page {name}"] = round(time.time() - ts, 2)

        section(page_overview, views, marks, name="Overview")
        section(page_issue_list, views, marks, name="Issues")
        section(page_unpacking, marks, name="Unpacking")
        section(page_profile, marks, name="Fused area per height")
        section(page_sorting, marks, name="Sorting checklists")
        section(page_views, views, name="Build views")
        section(page_parts, terms, name="Parts")
        try:
            ti = time.time()
            issues = _part_issues(job, terms)
            timing["issues"] = time.time() - ti
        except Exception:
            log.exception("print-risk areas failed")
            failed.append("print-risk pictures")
            issues = []
        section(page_issues, issues, name="Print-risk areas")
        section(lambda d, j: page_audit(d, j, rows, how), name="Rule audit")
        section(page_rules, name="Rule hierarchy and conflicts")
        section(page_optimizer, name="Holistic layout")
        section(page_checklist, terms, name="Pre-slice checklist")
        overview_contents(doc)
        doc.finish()
        with PdfPages(str(path), metadata={"Title": f"{job.name} · build report", "Author": doc.company or "knapsack",
                                           "Subject": "HP Multi Jet Fusion build report",
                                           "Creator": f"knapsack {version} (rule book {rb.RULEBOOK_VERSION})"}) as pdf:
            for p in doc.pages:
                pdf.savefig(p.fig)
    timing["total"] = time.time() - t0
    log.info("report %s: %d pages in %.1f s (views %.1f s, markers %.1f s, part views %.1f s)", path, len(doc.pages),
             timing["total"], timing.get("views", 0.0), timing.get("marks", 0.0), timing.get("issues", 0.0))
    drawn = [n for v in marks.get("drawn", {}).values() for lst in v for n in lst]
    write_report_pdf.last_info = dict(pages=len(doc.pages), seconds=round(timing["total"], 2),
                                      views_seconds=round(timing.get("views", 0.0), 2),
                                      part_views_seconds=round(timing.get("issues", 0.0), 2),
                                      marks_seconds=round(timing.get("marks", 0.0), 2), timing=timing,
                                      log=list(doc.log), toc=list(doc.toc), issues=marks["issues"], drawn=drawn,
                                      failed=failed,
                                      drawn_by_view={k: [list(x) for x in v] for k, v in marks.get("drawn", {}).items()})
    return str(path)


def write_consumer_reports(*args, **kw):
    """the consumer reports and their zip (knapsack_report_consumer.write_consumer_reports), reachable from this module
    as well, so a caller holding the report module needs no second import"""
    import knapsack_report_consumer as krc         # lazy: the consumer module imports this one
    return krc.write_consumer_reports(*args, **kw)
