"""
knapsack_report_consumer - one PDF report per consumer of a build (knapsack 7), zipped for the operator.

    res = write_consumer_reports(summary, placed, unplaced, templates, settings, out_dir, build, audit=None,
                                 meta=None, zip_path=None)
    # {"zip": path, "files": [{"key", "display", "code", "path"}], "skipped": [{"key", "code", "display", "reason"}],
    #  "seconds": s}
    write_consumer_report_pdf(summary, placed, unplaced, templates, settings, path, consumer_key, audit=None,
                              meta=None, cache=None) -> path

A consumer is a name plus an order number from the file names (knapsack_names); files without a readable name share
one report ("Unassigned files", consumer_key None). Each report shows the consumer's own parts only - their placement,
height in the build, tilt and size, the expected surface quality per CAD side and the issues of their copies - and
nothing about the whole build (no build height, density, copy totals, other consumers, the job name or their files).

Privacy is enforced on the data path and checked on the output:
  - ConsumerJob is the only input of the page functions: the consumer's placements, templates, unplaced copies, the
    build's identity (ID, date, printer, material, profile), the box, and issues built from structured fields only.
    It has no attribute delegation to the build report's job, so a page that asks for anything else fails.
  - Issues come from per-rule English templates (CONSUMER_TEXT) filled with the consumer's own copy labels (1.2) and
    numbers only; an audit row's part, value and note (free text with other copies' names) are never read.
  - The views render the consumer's own copies only (other parts are not rasterised: they neither show nor occlude).
  - A part label or file name that holds another consumer's name or number (a file called 'Anna Muster - spare
    knob.stl' among the files without a consumer, or a named consumer's file with another name in its part name) is
    not printed: the part is shown as 'file 2' and its file name is left out (ConsumerJob, Guard.hit strict).
  - Before a page is saved, assert_private collects every string on it (texts, titles, axis and tick labels, legends,
    annotations, table cells) and the PDF metadata, and raises PrivacyError on another consumer's name, raw name,
    name key, order number, volume number, template or file name, or a near-miss file's name hint. Each string is
    checked, and the page's strings read on as one text, so a name the word wrap split over two lines is found too.
    Only the consumer's own name and numbers are allowed: a foreign string lying wholly inside one of them (the
    name Anna Muster inside the own name Anna Muster-Keller) is no hit. File names and part labels are never
    treated as own.
  - A failing consumer (any exception) gets no PDF and no zip entry; it is listed in 'skipped' with a generic reason
    and the traceback goes to the server log only. The other consumers are still written.
"""
from __future__ import annotations

import logging
import math
import re
import time
import traceback
import unicodedata
import zipfile
from datetime import datetime
from pathlib import Path

import numpy as np
import matplotlib
import matplotlib.table
import matplotlib.text
from matplotlib.backends.backend_pdf import PdfPages

import knapsack_names as kn
import knapsack_report as kr
import knapsack_rules as rb

log = logging.getLogger("knapsack.report")

MX, CW, PT = kr.MX, kr.CW, kr.PT
INK, MUTED, LINE, ACCENT = kr.INK, kr.MUTED, kr.LINE, kr.ACCENT
SHARED_DISPLAY = "Unassigned files"
SHARED_TITLE = "Parts without a consumer in the file name"
FIX, NOTE = "fix", "note"
SEV_TEXT = {FIX: "✕ to fix", NOTE: "▲ to note"}
SEV_STATUS = {FIX: "FAIL", NOTE: "WARN"}
GAP_RULES = ("C-GAP", "INV-gap", "C-DENSEGAP")
ORIENT_SHARE = {"stair", "top", "first", "last", "bleed", "thinwall", "tiger", "matsurf", "faces", "hollow"}
GREEN = {"O-STAIR": "≤ 5 %", "O-CAPIL": "≤ 10 %", "O-FIRST": "≤ 8 %", "O-LAST": "≤ 8 %", "O-BLEED": "≤ 5 %",
         "O-XSEC": "≤ 0.05", "O-RAMP": "≤ 0.50", "O-TIGER": "≤ 5 %", "O-HOLLOW": "≤ 5 %", "O-THINWALL": "≤ 25 %",
         "O-SMALL": "≤ 0"}
TEST_TEXTS = None                   # a dict: the guard's collected strings per consumer key are kept there (tests)

# per-rule English templates, filled with the consumer's own copy labels and numbers only (spec 6.6)
CONSUMER_TEXT = {
    "C-GAP": "copy {copy} is {d:.1f} mm from another part (minimum {need:.1f} mm)",
    "INV-gap": "copy {copy} is {d:.1f} mm from another part (minimum {need:.1f} mm)",
    "C-DENSEGAP": "copy {copy} is {d:.1f} mm from another part (minimum {need:.1f} mm for a dense part)",
    "P-NEST": "copy {copy} lies in a cavity of another part; it comes out along {dir} after unpacking",
    "P-NEST:host": "copy {copy} holds a smaller part in its cavity; it is removed at unpacking",
    "P-JUMPS": ("the fused area changes quickly at z = {z} mm, inside this part's height: a faint line may show on "
                "the sides at that height"),
    "P-JUMPS:many": ("the fused area changes quickly at z = {z} mm, inside this part's height: faint lines may show on "
                     "the sides at those heights"),
    "INV-count": "{n} of {req} copies could not be placed in this build",
    "O-*": "{title}: {value} (expected {expected}). {fix}",
    "*": "Check: {title}",
}


class PrivacyError(Exception):
    """a consumer report would show another consumer's data; the report is dropped (the message names no data: the
    string found stays on the exception for the server log and the tests)"""

    def __init__(self, consumer_key, string):
        super().__init__("a consumer report would show another consumer's data")
        self.consumer_key, self.string = consumer_key, string


# =========================================================================== the privacy guard
def _norm(s):
    """casefolded NFC with every run of '_', '-' and white space as one space, ’ as '"""
    s = unicodedata.normalize("NFC", str(s)).replace("’", "'").casefold()
    return re.sub(r"[_\-\s]+", " ", s).strip()


def _variants(s):
    """the forms a string is matched in: normalised, and normalised after ASCII folding (Größe -> groesse)"""
    out = {_norm(s), _norm(kn.ascii_fold(s))}
    return {v for v in out if v}


SHORT_NUMBER = 5                    # an order number of fewer digits is on every page as a measure (150.0 mm)
SEAM = "\x00"                       # stands between two strings of a page read on as one text


def _one(v):
    """the pattern of one string. A seam between two strings of a page may stand for a space of the string or lie
    between two of its characters: a name the word wrap split over two lines, or a long token the wrap broke
    inside a word, still matches."""
    sp = "[ " + SEAM + "]"
    return (SEAM + "?").join(sp if c == " " else re.escape(c) for c in v).replace(SEAM + "?" + sp + SEAM + "?", sp)


def _any(vs):
    """one pattern for any of the strings as a whole token; it matches at every start position (group 1 is the
    text found), so overlapping strings are all seen"""
    if not vs:
        return None
    return re.compile(r"(?<![^\W_])(?=(" + "|".join(_one(v) for v in vs) + r")(?![^\W_]))")


class Guard:
    """the strings one consumer's report may not show (foreign) and the consumer's own name and numbers (own). A
    foreign string is a hit wherever it stands as a whole token, unless it lies wholly inside an own string."""

    def __init__(self, key, foreign, own):
        self.key = key
        self.own = sorted({v for s in own if s for v in _variants(s)}, key=len, reverse=True)
        self.foreign = sorted({v for s in foreign if s for v in _variants(s)}, key=len, reverse=True)
        self._own = _any(self.own)
        self._strict = _any(self.foreign)
        self._page = _any([v for v in self.foreign if not (v.isdigit() and len(v) < SHORT_NUMBER)])

    def _scan(self, t, rx):
        """the foreign string found in the normalised text t, else None"""
        own = [m.span(1) for m in self._own.finditer(t)] if self._own is not None else []
        for m in rx.finditer(t):
            a, b = m.span(1)
            if not any(x <= a and b <= y for x, y in own):
                return next((v for v in self.foreign if re.fullmatch(_one(v), m.group(1))), m.group(1))
        return None

    def hit(self, text, strict=False):
        """the foreign string found in text (as a whole token, case-insensitive, NFC and ASCII-folded), else None.
        On a page an order number of fewer than SHORT_NUMBER digits counts only inside its volume number (it would
        match every measure); strict=True, for a label or a file name that is then not printed, counts it alone."""
        rx = self._strict if strict else self._page
        if not text or rx is None:
            return None
        for t in {_norm(text), _norm(kn.ascii_fold(text))}:
            v = self._scan(t, rx)
            if v is not None:
                return v
        return None

    def check(self, strings):
        """raise PrivacyError when one of the strings shows a foreign string, or when the strings read on as one
        text do (in the order given, a seam between each two)"""
        strings = [str(s) for s in strings if s]
        v = next((v for v in map(self.hit, strings) if v is not None), None)
        if v is None and len(strings) > 1 and self._page is not None:
            for fold in (str, kn.ascii_fold):
                t = SEAM.join(x for x in (_norm(fold(s)) for s in strings) if x)
                v = self._scan(t, self._page) if v is None else v
        if v is not None:
            raise PrivacyError(self.key, v)


def page_strings(fig):
    """every string on a page: texts, titles, axis labels, tick labels (the tick formatters run first), legends,
    annotations, and the cells of matplotlib tables"""
    for ax in fig.axes:
        for get in (ax.get_xticklabels, ax.get_yticklabels):
            for minor in (False, True):
                try:
                    get(minor=minor)
                except Exception:
                    pass
    out = [t.get_text() for t in fig.findobj(matplotlib.text.Text)]
    for tb in fig.findobj(matplotlib.table.Table):
        for cell in tb.get_celld().values():
            out.append(cell.get_text().get_text())
    return [s for s in out if s]


def assert_private(fig, foreign, own, key=None):
    """raise PrivacyError when a page shows a foreign string (spec 6.2): in one of its strings, or in its strings
    read on in drawing order (Guard.check). Returns the page's strings. foreign / own: lists of strings, or a Guard
    as foreign"""
    g = foreign if isinstance(foreign, Guard) else Guard(key, foreign, own)
    strings = page_strings(fig)
    g.check(strings)
    return strings


def _identity(f):
    """the personal strings of a recognised file name: display, raw name, name key, folded display, order, volume"""
    out = [f.consumer, f.consumer_raw, f.name_key, kn.ascii_fold(f.consumer or ""), f.order, f.volume]
    return [x for x in out if x]


def guard_sets(job, key):
    """(foreign, own) strings of consumer `key` (None = the shared report) over the build's templates (spec 6.2):
    foreign = every other named consumer's display, raw name, name key, folded display, order number, volume numbers,
    template and file names, plus every near-miss file's name hint (two words or more), file name and stem; own = the
    consumer's own name and numbers only. File names, template names and part labels are never own, and the shared
    report has no own strings at all: a file without a consumer may be called after a named one."""
    foreign, own = [], []
    every = list(job.templates) + [t for t, _ in job.unplaced_t if all(t is not x for x in job.templates)]
    for t in every:
        if job.is_cage(t):
            continue
        f = kn.consumer_of(t)
        if f.recognised:
            if key is not None and f.consumer_key == key:
                own += _identity(f)
            else:
                foreign += _identity(f) + [f.source, f.stem, t.name]
        elif f.near_miss:
            if len(kn._hint_words(f.name_hint)) >= 2:
                foreign.append(f.name_hint)
            foreign += [f.source, f.stem, t.name]
    for r in job.consumers:
        if r.get("key") is None:
            continue
        strs = [r.get("display"), r.get("name"), r.get("name_key"), r.get("order")] + list(r.get("also_written_as") or [])
        (own if key is not None and r.get("key") == key else foreign).extend(x for x in strs if x)
    return foreign, own


# =========================================================================== the consumer's job
def _copy_label(k, q):
    return f"{k}.{q.copy}"


class ConsumerJob:
    """everything one consumer's pages may use, built from the build report's job; no attribute delegation, so a
    page that asks for anything else fails instead of reading the whole build"""
    __slots__ = ("key", "display", "shared", "parts", "placed", "unplaced", "build", "box", "walls", "material",
                 "profile", "sns", "issues", "nested", "stair", "material_family", "_views_cache", "own_n", "req_n",
                 "guard")

    def __init__(self, job, key, cache=None):
        cache = {} if cache is None else cache
        self.key = key
        self.shared = key is None
        self.guard = Guard(key, *guard_sets(job, key))
        row = job.cons_by_key.get(key)
        self.display = (row or {}).get("display") if key is not None else SHARED_DISPLAY
        if not self.display:
            f0 = next((kn.consumer_of(t) for t in job.templates if job.consumer_key(t) == key and not job.is_cage(t)), None)
            self.display = f0.consumer if f0 is not None else SHARED_DISPLAY
        mine = lambda t: not job.is_cage(t) and job.consumer_key(t) == key and (
            key is not None or not kn.consumer_of(t).recognised)
        ts = [t for t in job.templates if mine(t)] + [t for t, _ in job.unplaced_t
                                                     if mine(t) and all(t is not x for x in job.templates)]
        ts = list({id(t): t for t in ts}.values())
        ts.sort(key=lambda t: (kn.consumer_of(t).part_label.casefold(), t.name))
        import knapsack_consumers as kc
        self.parts = []
        for k, t in enumerate(ts, 1):
            f = kn.consumer_of(t)
            cps = sorted([p for p in job.placed if p.template is t], key=lambda q: q.copy)
            unpl = sorted(c for u, c in job.unplaced_t if u is t)
            if not cps and not unpl:
                continue
            info = t.info or {}
            label, file = _safe_label(f, t, len(self.parts) + 1, self.guard), None if self.shared else f.source
            if file and self.guard.hit(file, strict=True):
                file = None                             # the consumer's own file, called after another consumer too
            self.parts.append(dict(k=len(self.parts) + 1, t=t, label=label,
                                   file=file, volume=f.volume if f.recognised else None,
                                   cps=cps, unpl=unpl, req=int(getattr(t, "qty", 0) or 0) or len(cps) + len(unpl),
                                   rgb=kc.PALETTE[len(self.parts) % len(kc.PALETTE)],
                                   dims=list(info.get("dims") or []), vol_cm3=kr._num(info.get("volume_cm3"))))
        self.placed = [q for e in self.parts for q in e["cps"]]
        self.unplaced = [(e["t"], c) for e in self.parts for c in e["unpl"]]
        self.own_n = len(self.placed)
        self.req_n = sum(e["req"] for e in self.parts)
        bi = kr._build_info(job)
        self.build = dict(id=bi["id"], packed=kr._packed_text(job), printer=bi["printer"], material=bi["material"],
                          profile=bi["profile"], version=bi["version"])
        self.box = tuple(job.box)
        self.walls = (float(job.cfg.get("wall_xy", 10.0) or 0), float(job.cfg.get("wall_z", 10.0) or 0),
                      float(job.cfg.get("wall_top", job.cfg.get("wall_z", 10.0)) or 0))
        self.material = str(job.cfg.get("material", "PA12")).upper()
        self.profile = str(job.cfg.get("print_profile", "balanced")).lower()
        self.sns = job.sns
        self.stair = rb.stair_limits(self.material, self.profile)
        self._views_cache = None
        self.nested = _own_nesting(job, self)
        self.issues = consumer_issues(job, self, cache)


def _safe_label(f, t, k, guard=None):
    """the part label a report may print: the file's part name; for an unreadable name only its safe end
    (knapsack_names part_label), numbered when nothing safe is left ('file 2') or when the label holds another
    consumer's name or number (a file without a consumer called 'Anna Muster - spare knob')"""
    lab = f.part_label or ""
    if f.near_miss and lab == kn.FILE_LABEL:
        return f"file {k}"
    if lab and guard is not None and guard.hit(lab, strict=True):
        return f"file {k}"
    return lab or f"file {k}"


def _own_nesting(job, cj):
    """the consumer's nested copies, as guest or as host, the other party anonymised: [dict(copy label, role 'guest' |
    'host', dir text, path, part k, own_other label or None)]"""
    lab = {q.name: (e["k"], _copy_label(e["k"], q)) for e in cj.parts for q in e["cps"]}
    out = []
    for r in job.s.get("nesting") or [] if isinstance(job.s.get("nesting"), list) else []:
        if not isinstance(r, dict):
            continue
        c, h = str(r.get("copy")), str(r.get("host"))
        d = r.get("direction")
        dtxt = None
        if d is not None:
            try:
                import knapsack_v7 as v7
                dtxt = v7.axis_text(d, "box")
            except Exception:
                dtxt = kr._dir_text(d)
        if c in lab:
            out.append(dict(copy=lab[c][1], k=lab[c][0], role="guest", dir=dtxt or "its way out",
                            path=kr._num(r.get("path_mm")), other=lab[h][1] if h in lab else None))
        if h in lab:
            out.append(dict(copy=lab[h][1], k=lab[h][0], role="host", dir=None, path=None,
                            other=lab[c][1] if c in lab else None))
    return out


# =========================================================================== issues (spec 6.6)
def _status_sev(st):
    return FIX if str(st).upper() in ("FAIL", "ERROR") else NOTE


def _short_src(rid):
    import knapsack_report_marks as krm
    return krm.short_source(rid)


def _terms(cache, t, R, sns):
    """the rule-book terms of the consumer's own template in pose R (cached per template and rounded R)"""
    c = cache.setdefault("terms", {})
    key = (id(t), np.round(np.asarray(R, float), 4).tobytes())
    if key not in c:
        try:
            prio = rb.part_weights(t, sns)
            c[key] = (rb.hp_penalty(t, np.asarray(R, float), prio, with_xsec=True)[1], prio)
        except Exception as e:
            log.debug("terms of a part: %s", type(e).__name__)
            c[key] = ({}, {})
    return c[key]


def _value_text(term, v):
    if v is None:
        return "-"
    return f"{100 * float(v):.1f} %" if term in ORIENT_SHARE else f"{float(v):.2f}"


def consumer_issue_text(row, ctx):
    """the consumer's issues from one audit row, from its structured fields only: rule, status, copies and pairs (the
    row's part, value and note are never read). ctx: dict(label {copy name: '1.2'}, part {copy name: part k},
    template {copy name: Template}, terms (t, R) -> (terms, prio), cache). Returns [dict(sev, k, copies, rule, text,
    source)]."""
    rid = str(row["rule"])
    st = row["status"]
    sev = _status_sev(st)
    lab, part = ctx["label"], ctx["part"]
    out = []
    if rid in GAP_RULES:
        pairs = row.get("pairs")
        for pr in pairs if isinstance(pairs, list) else []:
            if not (isinstance(pr, (list, tuple)) and len(pr) >= 4):
                continue
            for mine in (str(pr[0]), str(pr[1])):
                if mine in lab:
                    out.append(dict(sev=sev, k=part[mine], copies=[lab[mine]], rule=rid,
                                    text=CONSUMER_TEXT[rid].format(copy=lab[mine], d=float(pr[2]), need=float(pr[3])),
                                    source=_short_src(rid), gap=(mine, float(pr[2])), need=float(pr[3])))
        return out
    cps = [str(c) for c in (row.get("copies") or []) if str(c) in lab]
    if not cps:
        return out
    if rid in ("P-NEST", "P-JUMPS", "INV-count", "B-MATERIAL", "ORI-lock", "INV-box", "INV-summary"):
        return out                                  # from the structured nesting / jump / placement data instead
    by_k = {}
    for c in cps:
        by_k.setdefault(part[c], []).append(c)
    for k, cs in by_k.items():
        title = (rb.RULE_BY_ID.get(rid) or {}).get("title") or rid
        terms_of = (rb.RULE_BY_ID.get(rid) or {}).get("terms") or []
        if rid in GREEN and terms_of:                # a rule with a measured share and a green limit
            t = ctx["template"][cs[0]]
            terms, _ = ctx["terms"](t, ctx["R"][cs[0]])
            term = terms_of[0]
            iss = next((d for d in rb.ISSUES if d["rule"] == rid), None)
            text = CONSUMER_TEXT["O-*"].format(title=title, value=_value_text(term, terms.get(term)),
                                               expected=GREEN[rid],
                                               fix=(iss["fix"][:1].upper() + iss["fix"][1:] + ".") if iss else "").strip()
        else:                                       # an angle rule or an unknown id: its title only
            text = CONSUMER_TEXT["*"].format(title=title)
        out.append(dict(sev=sev, k=k, copies=[lab[c] for c in cs], rule=rid, text=text, source=_short_src(rid)))
    return out


def consumer_issues(job, cj, cache):
    """the issues of the consumer's copies (spec 6.6): audit rows through consumer_issue_text, the copies' own gaps
    (Placement.gap / gap_req), nesting as guest or host, fused-area changes inside a copy's height, unplaced copies.
    Build-level rows, the material check and rows that concern only other consumers' copies are dropped."""
    lab, part, tmpl, Rs = {}, {}, {}, {}
    for e in cj.parts:
        for q in e["cps"]:
            lab[q.name], part[q.name], tmpl[q.name], Rs[q.name] = _copy_label(e["k"], q), e["k"], q.template, q.R
    ctx = dict(label=lab, part=part, template=tmpl, R=Rs, terms=lambda t, R: _terms(cache, t, R, cj.sns))
    out, gaps = [], {}
    rank = {"C-DENSEGAP": 0, "C-GAP": 1, "INV-gap": 2}
    for r in cache.get("audit") or []:
        if not isinstance(r, dict) or str(r.get("status", "")).upper() not in ("FAIL", "ERROR", "WARN", "AMBIG"):
            continue
        for i in consumer_issue_text(_Fields(r), ctx):
            if "gap" not in i:
                out.append(i)
                continue
            c, d, need = i.pop("gap") + (i.pop("need"),)   # one gap issue per copy: the closest distance, the
            g = gaps.setdefault(c, dict(d=d, need=need, rule=i["rule"], sev=i["sev"], k=i["k"]))   # strictest minimum
            g["d"], g["need"] = min(g["d"], d), max(g["need"], need)
            g["rule"] = min(g["rule"], i["rule"], key=lambda x: rank.get(x, 9))
            g["sev"] = FIX if FIX in (g["sev"], i["sev"]) else NOTE
    for c, g in gaps.items():
        out.append(dict(sev=g["sev"], k=g["k"], copies=[lab[c]], rule=g["rule"], source=_short_src(g["rule"]),
                        text=CONSUMER_TEXT[g["rule"]].format(copy=lab[c], d=g["d"], need=g["need"])))
    cage_gap = max(kr._num(getattr(cj.sns, "cage_gap", 3.0)) or 3.0, 3.0)
    for e in cj.parts:
        for q in e["cps"]:
            d, req = kr._num(getattr(q, "gap", None)), kr._num(getattr(q, "gap_req", None))
            if d is None or req is None or d >= 1e5 or q.name in gaps:
                continue
            need = cage_gap if (q.template.info or {}).get("in_cage") else max(req, 3.0)
            if d < need - 0.01:
                out.append(dict(sev=FIX, k=e["k"], copies=[lab[q.name]], rule="C-GAP", source=_short_src("C-GAP"),
                                text=CONSUMER_TEXT["C-GAP"].format(copy=lab[q.name], d=d, need=need)))
    for n in cj.nested:
        if n["role"] == "guest":
            out.append(dict(sev=NOTE, k=n["k"], copies=[n["copy"]], rule="P-NEST", source=_short_src("P-NEST"),
                            text=CONSUMER_TEXT["P-NEST"].format(copy=n["copy"], dir=n["dir"])))
        else:
            out.append(dict(sev=NOTE, k=n["k"], copies=[n["copy"]], rule="P-NEST", source=_short_src("P-NEST"),
                            text=CONSUMER_TEXT["P-NEST:host"].format(copy=n["copy"])))
    zs = sorted(z for z in (kr._num(v.get("z_mm")) for v in (job.jumps or {}).get("violations") or []
                            if str(v.get("kind", "")).lower() in ("1mm", "5mm")) if z is not None)
    for e in cj.parts:                              # one issue per part: every height (5 mm apart) inside its copies
        said, hit = [], {}
        for z in zs:
            cps = [q for q in e["cps"] if kr._bounds(q)[0][2] + 0.5 <= z <= kr._bounds(q)[1][2] - 0.5]
            if not cps or any(abs(z - s_) <= 5.0 for s_ in said):
                continue
            said.append(z)
            hit.update({q.name: q for q in cps})
        if said:
            zt = [f"{z:.0f}" for z in said]
            ztxt = zt[0] if len(zt) == 1 else ", ".join(zt[:-1]) + " and " + zt[-1]
            out.append(dict(sev=NOTE, k=e["k"], copies=[_copy_label(e["k"], q) for q in sorted(hit.values(),
                                                                                            key=lambda q: q.copy)],
                            rule="P-JUMPS", source=_short_src("P-JUMPS"),
                            text=CONSUMER_TEXT["P-JUMPS" if len(zt) == 1 else "P-JUMPS:many"].format(z=ztxt)))
        if e["unpl"]:
            out.append(dict(sev=FIX, k=e["k"], copies=[], rule="INV-count", source="",
                            text=CONSUMER_TEXT["INV-count"].format(n=len(e["unpl"]), req=e["req"])))
    same = {}                                       # one line for the copies of a part with the same text (a rule
    for i in out:                                   # judged copy by copy: 'Check: ...' once, with all its copies)
        have = same.setdefault((i["sev"], i["k"], i["rule"], i["text"]), i)
        if have is not i:
            have["copies"] = have["copies"] + [c for c in i["copies"] if c not in have["copies"]]
    out = list(same.values())
    out.sort(key=lambda i: (i["sev"] != FIX, i["k"], i["rule"]))
    return out


class _Fields:
    """an audit row seen through its structured fields only (rule, status, copies, pairs)"""
    __slots__ = ("_r",)
    KEYS = ("rule", "status", "copies", "pairs")

    def __init__(self, r):
        self._r = r

    def __getitem__(self, k):
        if k not in self.KEYS:
            raise KeyError(k)
        return self._r[k]

    def get(self, k, default=None):
        if k not in self.KEYS:
            raise KeyError(k)
        return self._r.get(k, default)


# =========================================================================== surface quality per side (spec 6.5)
GRADES = [  # key, icon, words, source rule, level (bad / warn / ok)
    ("rough", "✕", "rough: flat overhang (thermal bleed)", "O-BLEED", "bad"),
    ("porosity", "✕", "thin vertical wall: porosity risk", "O-THINWALL", "bad"),
    ("steps", "▲", "visible layer steps", "O-STAIR", "warn"),
    ("flattop", "▲", "possible sinks / marks on the flat top", "O-CAPIL", "warn"),
    ("flatstart", "▲", "flat first layers: may warp slightly", "O-FIRST", "warn"),
    ("material", "▲", "material surface", "O-MATSURF", "warn"),
    ("tiger", "▲", "possible tiger stripes", "O-TIGER", "warn"),
    ("detail", "▲", "fine detail facing up: may be less crisp", "O-SMALL", "warn"),
    ("smooth", "✓", "smooth (down-facing)", "HP56 p24", "ok"),
    ("good", "✓", "good", "", "ok"),
]
GRADE_KEYS = [g[0] for g in GRADES]
MATERIAL_WORDS = {"TPU": "large horizontal area: porous, weaker surface (TPU)",
                  "PA12W": "down-facing flat area: rougher, darker (PA12W)",
                  "PA12FR": "flat top: capillarity marks (PA12FR)"}
GRADE_RGB = {"bad": "#e34948", "warn": "#eda100", "smooth": "#1baf7a", "good": "#d9dce1"}
SIDES = ("+X", "−X", "+Y", "−Y", "+Z", "−Z")


def face_grades(t, R, settings, cache=None):
    """the grade index (into GRADES) of every face of t in pose R (spec 6.5, the precedence top-down)"""
    R = np.asarray(R, float)
    c = None if cache is None else cache.setdefault("grades", {})
    key = (id(t), np.round(R, 4).tobytes())
    if c is not None and key in c:
        return c[key]
    m = t.mesh
    prio = rb.part_weights(t, settings)
    mask = rb.issue_map(t, R, settings, prio)["mask"]
    bit = lambda k: ((mask >> np.uint16(rb.ISSUE_BIT[k])) & 1).astype(bool)
    nz = np.asarray(m.face_normals, float) @ R[2]
    material = str(prio.get("_material") or getattr(settings, "material", "PA12")).upper()
    c5, s15 = math.cos(math.radians(5.0)), math.sin(math.radians(15.0))
    mat = np.zeros(len(nz), bool)
    if material == "TPU":
        mat = np.abs(nz) > c5
    elif material == "PA12W":
        mat = nz < -c5
    elif material == "PA12FR":
        mat = nz > c5
    conds = [bit("bleed"), bit("thinwall"), bit("stair"), bit("capil") & (nz > 0), bit("capil") & (nz < 0), mat,
             bit("tiger"), bit("smallup"), nz < -s15, np.ones(len(nz), bool)]
    g = np.full(len(nz), len(GRADES) - 1, int)
    for i in range(len(conds) - 1, -1, -1):
        g[conds[i]] = i
    if c is not None:
        c[key] = (g, material)
    return g, material


def _side_sources(rid, material):
    if rid == "O-MATSURF":
        return "O-MATSURF · " + ("FAM-TPU" if material == "TPU" else "HP56 p30")
    if rid.startswith("HP56"):
        return rid
    return f"{rid} · {_short_src(rid)}" if rid else "—"


def surface_sides_local(t, R, settings, cache=None):
    """the expected surface per CAD side (spec 6.5), as knapsack_rulepanel.surface_sides returns it: [dict(side,
    area_share, facing ('up' | 'down' | 'vertical'), angle_deg (from horizontal), grades {grade: share of the side},
    headline (the worst grade on >= 10 % of the side), text, sources)]"""
    g, material = face_grades(t, R, settings, cache)
    m = t.mesh
    R = np.asarray(R, float)
    n = np.asarray(m.face_normals, float)
    a = np.asarray(m.area_faces, float)
    A = max(float(a.sum()), 1e-12)
    k = np.argmax(np.abs(n), axis=1)
    sg = np.sign(n[np.arange(len(n)), k])
    out = []
    for si, name in enumerate(SIDES):
        ax_, s_ = si // 2, (1 if si % 2 == 0 else -1)
        sel = (k == ax_) & (sg == s_)
        if not sel.any():
            continue
        As = float(a[sel].sum())
        if As / A < 0.005:
            continue
        mn = (n[sel] * a[sel, None]).sum(0)
        mn = R @ (mn / max(np.linalg.norm(mn), 1e-12))
        z = float(mn[2])
        ang = math.degrees(math.acos(min(1.0, abs(z))))          # the plane's angle from horizontal
        facing = "up" if z > 0.5 else ("down" if z < -0.5 else "vertical")
        grades = {}
        for gi in np.unique(g[sel]):
            grades[GRADE_KEYS[gi]] = round(float(a[sel][g[sel] == gi].sum() / As), 4)
        head = next((key for key in GRADE_KEYS if grades.get(key, 0.0) >= 0.10), max(grades, key=grades.get))
        gi = GRADE_KEYS.index(head)
        icon, words, rid, lvl = GRADES[gi][1], GRADES[gi][2], GRADES[gi][3], GRADES[gi][4]
        if head == "material":
            words = MATERIAL_WORDS.get(material, words)
        text = f"{icon} {words}" + (f" on {100 * grades[head]:.0f} %" if lvl != "ok" else "")
        out.append(dict(side=name, area_share=round(As / A, 4), facing=facing, angle_deg=round(ang, 1), grades=grades,
                        headline=head, text=text, sources=_side_sources(rid, material) if rid else "—"))
    return out


def _panel():
    """knapsack_rulepanel when it is there and has surface_sides (it owns the definition, spec 6.5), else None"""
    try:
        import knapsack_rulepanel as krp
    except ImportError:
        return None
    return krp if hasattr(krp, "surface_sides") else None


def face_rgb(t, R, settings, cache=None):
    """the colour of every face by its expected-surface grade, from the rule panel's face_grades and GRADES colours
    when the module has them (so the pictures agree with its surface_sides table), else from face_grades here"""
    krp = _panel()
    if krp is not None and hasattr(krp, "face_grades") and hasattr(krp, "GRADES"):
        try:
            g = np.asarray(krp.face_grades(t, np.asarray(R, float), settings), int)
            return np.asarray([kr._rgb(gr.get("color", "#d9dce1")) for gr in krp.GRADES], float)[g]
        except Exception as e:
            log.debug("rule panel face grades: %s", type(e).__name__)
    g, _ = face_grades(t, R, settings, cache)
    rgb = [kr._rgb(GRADE_RGB[gr[0]] if gr[0] in ("smooth", "good") else GRADE_RGB[gr[4]]) for gr in GRADES]
    return np.asarray(rgb, float)[g]


def surface_sides(t, R, settings, cache=None):
    """knapsack_rulepanel.surface_sides when the rule panel module is there (it owns the definition), else the same
    table computed here (surface_sides_local)"""
    c = None if cache is None else cache.setdefault("sides", {})
    key = (id(t), np.round(np.asarray(R, float), 4).tobytes())
    if c is not None and key in c:
        return c[key]
    res, krp = None, _panel()
    if krp is not None:
        try:
            res = krp.surface_sides(t, np.asarray(R, float), settings)
        except Exception as e:
            log.debug("rule panel surface_sides: %s", type(e).__name__)
            res = None
    if not res:
        res = surface_sides_local(t, R, settings, cache)
    if c is not None:
        c[key] = res
    return res


# =========================================================================== pages
def _src_text(src):
    """the sources of a side (a string, or a list from the rule panel) as one cell"""
    if isinstance(src, (list, tuple)):
        return "; ".join(str(x) for x in src) or "—"
    return str(src or "—")


def _facing_text(sd):
    a = float(sd.get("angle_deg") or 0.0)
    f = sd.get("facing")
    if f in ("up", "down"):
        return f + (", flat" if a < 0.5 else f", tilted {a:.0f}°")
    return "vertical" if a > 89.5 else f"vertical, {a:.0f}° from horizontal"


def _tilt_line(R):
    tl = kr._tilt(R)
    if not tl:
        return "-"
    return kr._tilt_short(tl)


def page_cover(doc, cj):
    p = doc.page()
    doc.log.append("Consumer report")
    p.y = 22.0
    p.text(MX, p.y + 3.0, "CONSUMER REPORT", 7.4, doc.ty.semibold, ACCENT)
    lw = doc.draw_logo(p, kr.PAGE_W - MX, 20.0, kr.LOGO_COVER_H, align="right")
    name = SHARED_TITLE if cj.shared else cj.display
    y = p.y + 14.0
    for ln in doc.ty.wrap(name, CW - (lw + 6.0 if lw else 0.0), 24 if not cj.shared else 18, "bold")[:2]:
        p.text(MX, y, ln, 24 if not cj.shared else 18, "bold", INK)
        y += 9.6
    b = cj.build
    y = p.para(MX, y - 2.0, CW, f"Build {b['id']}  ·  packed {b['packed']}", 8.6, color=INK)
    y = p.para(MX, y + 0.4, CW, f"Printer {b['printer']}  ·  Material {b['material']}  ·  Print profile {b['profile']}",
               8.2, color=MUTED)
    vols = sorted({e["volume"] for e in cj.parts if e["volume"]})
    if vols:
        y = p.para(MX, y + 0.4, CW, "Volume no. " + ", ".join(vols), 8.2, color=MUTED)
    p.y = y + 4.0
    n_fix = sum(1 for i in cj.issues if i["sev"] == FIX)
    n_note = sum(1 for i in cj.issues if i["sev"] == NOTE)
    tw, th = (CW - 2 * 3.0) / 3, 24.0
    tiles = [("Part types", str(len(cj.parts)), None, None, None),
             ("Copies in this build", f"{cj.own_n} of {cj.req_n}",
              "PASS" if cj.own_n >= cj.req_n else "FAIL", "all built" if cj.own_n >= cj.req_n else "some missing", None),
             ("Issues", f"✕ {n_fix}   ▲ {n_note}", "FAIL" if n_fix else ("WARN" if n_note else "PASS"),
              "to fix · to note", "details per part and on the last page")]
    for i, (lab, val, st, stt, sub) in enumerate(tiles):
        kr.tile(p, MX + i * (tw + 3.0), p.y, tw, th, lab, val, sub, st, stt)
    p.y += th + 6.0
    p.h2("YOUR PARTS" if not cj.shared else "THE PARTS")
    doc.cont = ("Your parts" if not cj.shared else "The parts", "Consumer report")
    # the parts list with a picture per part
    heads = [("#", 0.0), ("Picture", 6.0), ("Part" + (" · file" if not cj.shared else ""), 24.0), ("Vol. no.", 96.0),
             ("Qty built / ordered", 118.0), ("Size L×W×H mm", 141.0), ("Tilt", 162.0)]
    for lab, x in heads:
        p.text(MX + x, p.y + 3.0, lab, 6.4, doc.ty.semibold, MUTED)
    p.y += 4.6
    p.hline(MX, MX + CW, p.y, INK, 0.5)
    for e in cj.parts:
        rh = 15.0
        if doc.need(rh):
            pass
        p = doc.cur
        y0 = p.y
        p.text(MX, y0 + 5.0, str(e["k"]), 8.4, "bold", INK)
        if e["cps"]:
            try:
                v = kr.part_thumb(e["t"], e["cps"][0].R, e["rgb"], 0, size=12.0)
                kr.draw_view(p, MX + 6.0, y0 + 1.2, 13.0, 12.6, v)
            except Exception:
                log.exception("consumer report picture")
        p.text(MX + 24.0, y0 + 5.0, e["label"], 8.0, "bold", INK)
        if e["file"]:
            fl = doc.ty.wrap(e["file"], 70.0, 6.2)
            p.text(MX + 24.0, y0 + 8.6, fl[0] + (" ..." if len(fl) > 1 else ""), 6.2, "normal", MUTED)
        p.text(MX + 96.0, y0 + 5.0, e["volume"] or "—", 7.4, "normal", INK)
        p.text(MX + 118.0, y0 + 5.0, f"{len(e['cps'])} / {e['req']}", 7.4, "normal", INK if not e["unpl"] else kr.FAIL)
        d = e["dims"]
        p.text(MX + 141.0, y0 + 5.0, " × ".join(f"{float(x):.0f}" for x in d[:3]) if len(d) >= 3 else "-", 7.4,
               "normal", INK)
        tl = kr._tilt(e["cps"][0].R if e["cps"] else (rb.base_rotation(e["t"].rules) if rb.base_rotation(e["t"].rules)
                                                      is not None else np.eye(3)))
        if tl:
            p.text(MX + 162.0, y0 + 5.0, f"{tl['tilt_deg']:.1f}°", 7.4, "normal", INK)
            p.text(MX + 162.0, y0 + 8.6, kr._tilt_short(tl).split(" · ", 1)[-1], 6.0, "normal", MUTED)
        p.y = y0 + rh
        p.hline(MX, MX + CW, p.y, LINE, 0.4)
    miss = [e for e in cj.parts if e["unpl"]]
    if miss:
        doc.need(10)
        doc.cur.note_box("Not in this build: " + "; ".join(f"{e['label']} — {len(e['unpl'])} of {e['req']} copies could "
                                                         "not be placed" for e in miss) + ".", "FAIL", size=7.2)
    doc.need(16)
    doc.cur.intro("How to read this report: positions are mm from the front-left corner of the build floor (x to the "
                  "right, y to the back, z up). Tilt is the angle between your part's CAD +Z axis and the printer's up "
                  "axis. Copy 1.2 is copy 2 of part 1.", size=7.0, color=INK)
    p = doc.cur
    p.closed = True


def _render(cj, key):
    """iso, top and front views of the consumer's own copies only (other parts are not rasterised), per-pixel ids
    kept for the copy labels; the front view keeps the box height (no crop, no used-height line)"""
    if cj._views_cache is None:
        cj._views_cache = {}
    if key in cj._views_cache:
        return cj._views_cache[key]
    items, rgbs = [], {}
    for e in cj.parts:
        for q in e["cps"]:
            items.append((q.template.mesh, q.R, q.t, e["rgb"]))
    X, Y, Z = cj.box
    cam, w_mm, h_mm = {"iso": (kr._Camera(24, -55), CW, 118.0), "top": (kr._Camera(90, -90), 86.0, 78.0),
                       "front": (kr._Camera(0, -90), 86.0, 78.0)}[key]
    corners = np.array([[x, y, z] for x in (0, X) for y in (0, Y) for z in (0, Z)], float)
    sx, sy, _ = cam.project(corners)
    px = max(np.ptp(sx) * 1.06 / (w_mm / 25.4 * kr.VIEW_DPI), np.ptp(sy) * 1.06 / (h_mm / 25.4 * kr.VIEW_DPI))
    v = kr.render_view(items, cj.box, cam, px, ss=2, walls=cj.walls, keep=True)
    v["cam"] = cam
    v["centres"], v["visible"] = kr.item_centres(v, len(items))
    cj._views_cache[key] = v
    return v


def _labels(p, view, rect, labels, size=6.4):
    """copy labels (text) at the centre of each copy's visible pixels (else its projected box centre), moved off each
    other with a leader (the part report's labeller). A label takes the first place that hides no copy by more than
    half: on its copy when the copy is large enough, else beside it, with a leader to a dot on the copy."""
    ix, iy, iw, ih = rect
    xa, xb, ya, yb = view["extent"]
    sc = iw / (xb - xa)
    to_page = lambda sx, sy: (ix + (sx - xa) * sc, iy + (yb - sy) * sc)
    import knapsack_report_marks as krm
    ov = krm.overlay(p)
    boxes = []
    cid, ps, vis = view["cid"], view["px"] / view["ss"], np.maximum(np.asarray(view["visible"], float), 1.0)
    bh = 3.4

    def hides(bx_, by_):
        """the largest share of a copy's visible pixels under a label box at (bx_, by_)"""
        c0, c1 = int((bx_ - ix) / sc / ps), int(math.ceil((bx_ + tw - ix) / sc / ps))
        r0, r1 = int((by_ - iy) / sc / ps), int(math.ceil((by_ + bh - iy) / sc / ps))
        sub = cid[max(r0, 0):max(r1, 0), max(c0, 0):max(c1, 0)]
        ks = sub[sub >= 0]
        if not len(ks):
            return 0.0
        n = np.bincount(ks, minlength=len(vis))[:len(vis)]
        return float((n / vis).max())

    for (k, text, q) in labels:
        c, cnt = view["centres"][k], view["visible"][k]
        hidden = not (cnt >= 12 and np.all(np.isfinite(c)))
        if hidden:
            lo, hi = kr._bounds(q)
            cc = view["cam"].project(((lo + hi) / 2)[None, :])[:2]
            c = (float(cc[0][0]), float(cc[1][0]))
        px_, py_ = to_page(float(c[0]), float(c[1]))
        tw = p.ty.width(text, size, "bold") + 2.0
        free = lambda bx_, by_: (iy <= by_ and by_ + bh <= iy + ih and ix <= bx_ and bx_ + tw <= ix + iw and not any(
            bx_ < b[0] + b[2] and b[0] < bx_ + tw and by_ < b[1] + b[3] and b[1] < by_ + bh for b in boxes))
        bx, by = px_ - tw / 2, py_ - bh / 2
        cands = [(0.0, 0.0)] + [(0.0, sg * (kk * (bh + 0.4) + 1.0)) for kk in (1, 2, 3) for sg in (-1, 1)] \
            + [(sg * (tw + 1.6), dy) for dy in (0.0, -(bh + 0.4), bh + 0.4) for sg in (1, -1)] \
            + [(sg * (tw + 1.6), sy * 2 * (bh + 0.4)) for sy in (-1, 1) for sg in (1, -1)]
        ok = [(dx, dy) for dx, dy in cands if free(bx + dx, by + dy)]
        dx, dy = next(((dx, dy) for dx, dy in ok if hides(bx + dx, by + dy) <= 0.5), ok[0] if ok else (0.0, 0.0))
        if dx or dy:
            ov.plot([px_, bx + dx + tw / 2], [py_, by + dy + bh / 2], color=INK, lw=0.4, zorder=5)
            ov.plot([px_], [py_], "o", ms=1.6, color=INK, zorder=5)
        bx, by = bx + dx, by + dy
        boxes.append((bx, by, tw, bh))
        from matplotlib.patches import FancyBboxPatch
        ov.add_patch(FancyBboxPatch((bx, by), tw, bh, boxstyle="round,pad=0,rounding_size=0.8", fc="white",
                                    ec=INK if not hidden else MUTED, lw=0.5, zorder=6))
        ov.text(bx + tw / 2, by + bh / 2 + 0.05, text, fontsize=size, fontweight="bold",
                color=INK if not hidden else MUTED, ha="center", va="center", zorder=7, fontfamily=p.ty.families)


def page_views(doc, cj):
    p = doc.page("Your parts in the build" if not cj.shared else "The parts in the build", "Placement", flow=0.0)
    p.intro("Only these parts are shown, each part type in its own colour; the box of the printer and its wall "
            "clearances are outlined. Labels: part number . copy number (as in the tables).", size=7.0)
    if not cj.placed:
        p.note_box("No copy of these parts was placed in this build.", "FAIL")
        return
    labels = []
    k = 0
    for e in cj.parts:
        for q in e["cps"]:
            labels.append((k, _copy_label(e["k"], q), q))
            k += 1
    v = _render(cj, "iso")
    rect = kr.draw_view(p, MX, p.y, CW, 112.0, v)
    _labels(p, v, rect, labels)
    p.text(MX + CW / 2, rect[1] + rect[3] + 3.4, "isometric (front right)", 6.6, "normal", MUTED, ha="center")
    p.y = rect[1] + rect[3] + 7.0
    doc.need(88.0)
    p = doc.cur
    y0 = p.y
    for i, (key, cap) in enumerate((("top", "top (looking down; front at the bottom)"),
                                    ("front", "front (looking from the front; z up)"))):
        v = _render(cj, key)
        rect = kr.draw_view(p, MX + i * (CW - 86.0), y0, 86.0, 76.0, v)
        _labels(p, v, rect, labels, size=6.0)
        p.text(MX + i * (CW - 86.0) + 43.0, y0 + 79.5, cap, 6.6, "normal", MUTED, ha="center")
    p.y = y0 + 84.0
    # legend: part number, colour, part name
    x, y = MX, p.y + 2.0
    for e in cj.parts:
        lab = f"{e['k']}  {e['label']}"
        w = doc.ty.width(lab, 7.0) + 9.0
        if x + w > MX + CW:
            x, y = MX, y + 4.6
        p.swatch(x, y, e["rgb"])
        p.text(x + 3.8, y, lab, 7.0, "normal", INK)
        x += w
    p.y = y + 4.0


def page_part(doc, cj, e, cache):
    t = e["t"]
    doc.need(70.0)
    p = doc.cur
    if p.y > kr.TOP + 20.0:                             # a part section above on this page: a rule between them
        p.y += 4.0
        p.hline(MX, MX + CW, p.y, INK, 0.6)
        p.y += 2.0
    doc.log.append(e["label"])
    doc.cont = (e["label"], "Part")
    y0 = p.y
    p.swatch(MX, y0 + 6.0, e["rgb"], 3.4)
    p.text(MX + 5.0, y0 + 6.0, f"{e['k']}  {e['label']}", 12.0, "bold", INK)
    right = (f"{e['file']}  ·  vol. {e['volume']}" if e["file"] else (f"vol. {e['volume']}" if e["volume"] else ""))
    if right:
        rl = doc.ty.wrap(right, 100.0, 6.6)
        p.text(MX + CW, y0 + 6.0, rl[0] + (" ..." if len(rl) > 1 else ""), 6.6, "normal", MUTED, ha="right")
    d = e["dims"]
    sub = ("own size " + " × ".join(f"{float(x):.0f}" for x in d[:3]) + " mm" if len(d) >= 3 else "own size -") + \
        (f"  ·  {e['vol_cm3']:.1f} cm³" if e["vol_cm3"] is not None else "") + \
        f"  ·  {len(e['cps'])} cop{'y' if len(e['cps']) == 1 else 'ies'}"
    p.text(MX + 5.0, y0 + 10.6, sub, 7.2, "normal", INK)
    p.y = y0 + 13.5
    nest_note = {}
    for n in cj.nested:
        if n["k"] == e["k"]:
            nest_note.setdefault(n["copy"], []).append("lies in a cavity of another part" if n["role"] == "guest"
                                                       else "holds a smaller part")
    cols = [kr._Col("c", "Copy", 12, weight=doc.ty.semibold), kr._Col("xy", "Centre x, y (mm)", 26, "right"),
            kr._Col("z", "Height in build (mm)", 28, "right"), kr._Col("s", "Size as printed X × Y × Z", 36, "right"),
            kr._Col("t", "Tilt", 34), kr._Col("n", "Note", 42)]
    rows = []
    for q in e["cps"]:
        lo, hi = kr._bounds(q)
        c = (lo + hi) / 2
        sz = hi - lo
        rows.append(dict(c=_copy_label(e["k"], q), xy=f"{c[0]:.1f}, {c[1]:.1f}", z=f"{lo[2]:.1f} – {hi[2]:.1f}",
                         s=f"{sz[0]:.0f} × {sz[1]:.0f} × {sz[2]:.1f}", t=_tilt_line(q.R),
                         n={"text": "; ".join(nest_note.get(_copy_label(e["k"], q), [])) or "", "color": INK}))
    for c in e["unpl"]:
        rows.append(dict(c={"text": f"{e['k']}.{c}", "color": MUTED}, xy={"text": "not placed in this build",
                                                                            "status": "FAIL"}, _span="xy"))
    kr.table(doc, cols, rows, size=6.9)
    if e["cps"]:
        _surface(doc, cj, e, cache)
    # issues of this part
    mine = [i for i in cj.issues if i["k"] == e["k"]]
    doc.need(14.0)
    p = doc.cur
    p.text(MX, p.y + 4.5, "ISSUES FOR THIS PART", 7.4, doc.ty.semibold, MUTED)
    p.y += 6.5
    if not mine:
        p.text(MX + 2.0, p.y + 3.0, "✓ No issues.", 7.4, "normal", kr.OK)
        p.y += 5.5
    for i in mine:
        _issue_line(doc, i)


def _issue_line(doc, i, with_part=None):
    ty = doc.ty
    head = SEV_TEXT[i["sev"]]
    txt = (with_part + "  ·  " if with_part else "") + i["text"]
    lines = ty.wrap(txt, CW - 38.0 - 26.0, 7.2)
    h = len(lines) * 7.2 * PT * 1.38 + 1.6
    doc.need(h)
    p = doc.cur
    p.text(MX + 2.0, p.y + 3.0, head, 7.0, ty.semibold, kr.FAIL if i["sev"] == FIX else kr.WARN)
    p.text(MX + 20.0, p.y + 3.0, i["rule"], 6.6, ty.semibold, MUTED)
    for j, ln in enumerate(lines):
        p.text(MX + 38.0, p.y + 3.0 + j * 7.2 * PT * 1.38, ln, 7.2, "normal", INK)
    if i.get("source"):
        p.text(MX + CW, p.y + 3.0, i["source"], 6.2, "normal", MUTED, ha="right")
    p.y += h


def _surface(doc, cj, e, cache):
    q = e["cps"][0]
    t = q.template
    try:
        sides = surface_sides(t, q.R, cj.sns, cache)
        rgb = face_rgb(t, q.R, cj.sns, cache)
    except Exception:
        log.exception("surface quality of a part")
        return
    vw, vh = 33.0, 30.0
    tw = CW - 2 * vw - 4.0                              # the table's width; the two pictures right of it
    cols = [kr._Col("s", "CAD side", 12, weight=doc.ty.semibold), kr._Col("f", "Faces in the build", 25),
            kr._Col("a", "Area", 10, "right"), kr._Col("e", "Expected surface", 41), kr._Col("w", "Why", 0.0)]
    cols[-1].w = tw - sum(c.w for c in cols[:-1])
    rows = [dict(s=sd["side"], f=_facing_text(sd), a=f"{100 * float(sd['area_share']):.0f} %",
                 e={"text": sd["text"], "color": kr.FAIL if sd["text"].startswith("✕") else
                    (kr.WARN if sd["text"].startswith("▲") else INK)},
                 w={"text": _src_text(sd.get("sources")), "color": MUTED}) for sd in sides]
    h_tab = 4.6 + len(rows) * (6.8 * PT * 1.36 * 2 + 2.7)
    doc.need(max(vh + 14.0, h_tab + 10.0))
    p = doc.cur
    p.text(MX, p.y + 4.5, "SURFACE QUALITY", 7.4, doc.ty.semibold, MUTED)
    p.text(MX + tw, p.y + 4.5, "per CAD side of the part, in its tilt", 6.4, "normal", MUTED, ha="right")
    y0 = p.y + 6.5
    try:
        views = kr._issue_views(t.mesh, q.R, rgb)
        for i, k in enumerate(("above", "below")):
            x = MX + tw + 4.0 + i * (vw + 0.0)
            p.rect(x, y0, vw - 1.0, vh, fc="white", ec=LINE, lw=0.5, r=1.2)
            kr.draw_view(p, x + 0.8, y0 + 0.8, vw - 2.6, vh - 1.6, views[k])
            p.text(x + vw / 2, y0 + vh + 3.0, f"from {k}", 6.2, "normal", MUTED, ha="center")
    except Exception:
        log.exception("surface quality pictures")
    # legend under the pictures: icon and word, colour never alone
    lx, ly = MX + tw + 4.0, y0 + vh + 6.6
    for lab, key in (("✓ smooth", "smooth"), ("✓ good", "good"), ("▲ note", "warn"), ("✕ check", "bad")):
        p.swatch(lx, ly, kr._rgb(GRADE_RGB[key]), 2.4)
        p.text(lx + 3.2, ly, lab, 6.0, "normal", INK)
        lx += doc.ty.width(lab, 6.0) + 6.4
    p.y = y0
    # the table in the left part of the width
    ty = doc.ty
    x0 = MX
    xs = [x0]
    for c in cols:
        xs.append(xs[-1] + c.w)
    for c, x in zip(cols, xs):
        p.text(x + (c.w - 1.0 if c.align == "right" else 0.6), p.y + 3.0, c.label, 6.0, ty.semibold, MUTED,
               ha="right" if c.align == "right" else "left")
    p.y += 4.4
    p.hline(x0, x0 + tw, p.y, INK, 0.5)
    for r in rows:
        cells = []
        n = 1
        for c in cols:
            v = r[c.key]
            txt = v["text"] if isinstance(v, dict) else str(v)
            lines = ty.wrap(txt, max(c.w - 1.6, 4.0), 6.6)
            n = max(n, len(lines))
            cells.append((c, v, lines))
        h = n * 6.6 * PT * 1.36 + 2.2
        for (c, v, lines), x in zip(cells, xs):
            col = v.get("color", INK) if isinstance(v, dict) else INK
            for j, ln in enumerate(lines):
                p.text(x + (c.w - 1.0 if c.align == "right" else 0.6), p.y + 2.8 + j * 6.6 * PT * 1.36, ln, 6.6,
                       ty.semibold if c.key == "s" else "normal", col, ha="right" if c.align == "right" else "left")
        p.y += h
        p.hline(x0, x0 + tw, p.y, LINE, 0.4)
    p.y = max(p.y, y0 + vh + 9.0) + 2.0


def page_issues(doc, cj):
    p = doc.page("Issues for your parts" if not cj.shared else "Issues for these parts", "Summary", flow=70.0)
    if not cj.issues:
        p.note_box("Nothing to fix: no issue was found for these parts in this build.", "PASS")
    else:
        p.intro("All issues of these parts, the ones to fix first. Copy 1.2 is copy 2 of part 1; the source is the "
                "guide page the rule comes from.", size=7.0)
        labels = {e["k"]: f"{e['k']} {e['label']}" for e in cj.parts}
        for i in cj.issues:
            _issue_line(doc, i, with_part=labels.get(i["k"]) + (f" (copies {', '.join(i['copies'])})"
                                                                if len(i["copies"]) > 1 else
                                                                (f" (copy {i['copies'][0]})" if i["copies"] else "")))
    doc.need(10.0)
    doc.cur.intro(("Generated for " + cj.display + " only. It shows no other orders.") if not cj.shared else
                  "Generated for the parts without a consumer in the file name only. It shows no other orders.",
                  size=7.0, color=MUTED)


# =========================================================================== writers
def _version():
    try:
        import knapsack_core as pc
        return str(pc.__version__)
    except Exception:
        return "?"


def _metadata(build, display, company):
    return {"Title": f"{build} · {display}", "Author": company or "knapsack", "Subject": "Consumer report",
            "Creator": f"knapsack {_version()}", "Keywords": ""}


def write_consumer_report_pdf(summary, placed, unplaced, templates, settings, path, consumer_key, audit=None, meta=None,
                              cache=None, _job=None) -> str:
    """write one consumer's report (A4 PDF) and return its path. consumer_key: the knapsack_names consumer_key, None
    for the shared report of the files without a readable name. cache: shared across the consumers of one export
    (per-template entries only: issue maps, pictures, surface sides, rule terms; the audit rows as an input). Raises
    PrivacyError when a page or the metadata would show another consumer's data; nothing is written then."""
    meta = dict(meta or {})
    cache = {} if cache is None else cache
    job = _job or kr._Job(summary, placed, unplaced, templates, settings, meta.get("build_id"), path, by="parts")
    job.meta = meta
    if "audit" not in cache:
        rows, _ = kr._audit_rows(audit, summary, placed, unplaced, templates, settings)
        cache["audit"] = rows or []
    path = Path(path)
    cj = ConsumerJob(job, consumer_key, cache)
    guard = cj.guard
    company = str(meta.get("company") or "").strip()
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    doc = kr._Doc(cj.build["id"], (f"Prepared by {company}  ·  " if company else "") +
                  f"knapsack {cj.build['version']}  ·  generated {stamp}", label="consumer report",
                  logo=kr.logo_path(meta), company=company)
    rc = {"font.family": doc.ty.families, "pdf.fonttype": doc.ty.fonttype, "axes.unicode_minus": False,
          "pdf.compression": 9, "font.size": 7.0, "axes.titlesize": 7.0, "legend.fontsize": 6.4}
    md = _metadata(cj.build["id"], cj.display, company)
    with matplotlib.rc_context(rc):
        page_cover(doc, cj)
        page_views(doc, cj)
        first = True
        for e in cj.parts:
            if first:
                doc.page("Your parts one by one" if not cj.shared else "The parts one by one", "Parts")
                first = False
            page_part(doc, cj, e, cache)
        page_issues(doc, cj)
        doc.finish()
        texts = []
        for pg in doc.pages:                        # the guard, on every page right before it is saved
            texts.append(assert_private(pg.fig, guard, None, consumer_key))
        guard.check([str(v) for v in md.values()])
        if isinstance(TEST_TEXTS, dict):
            TEST_TEXTS[consumer_key] = dict(pages=texts, metadata=md)
        tmp = path.with_name(path.name + ".part")
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with PdfPages(str(tmp), metadata=md) as pdf:
                for pg in doc.pages:
                    pdf.savefig(pg.fig)
            tmp.replace(path)
        finally:
            if tmp.exists():
                tmp.unlink()
    write_consumer_report_pdf.last_info = dict(pages=len(doc.pages), log=list(doc.log), issues=len(cj.issues))
    return str(path)


SKIP_PRIVACY = "stopped: it would show another consumer's data (a bug, see the server log)"
SKIP_PRIVACY_WORD = ("stopped by the privacy check: a word or number on its pages is also another consumer's one-word "
                     "name or order number (see the server log)")
SKIP_ERROR = "could not be written (see the server log)"
SKIP_EMPTY = "no copy placed"


def skip_reason(e):
    """the operator's reason for a report the guard stopped: a one-word foreign string (a consumer called by one
    common word, a number) is the likely cause of a false alarm, so the reason says so; it never names the data"""
    return SKIP_PRIVACY_WORD if " " not in str(getattr(e, "string", " ")) else SKIP_PRIVACY


def write_consumer_reports(summary, placed, unplaced, templates, settings, out_dir, build, audit=None, meta=None,
                           zip_path=None) -> dict:
    """one PDF per consumer of the build (knapsack_consumers table order, the shared report of the unassigned files
    last), named <build>_<consumer>.pdf (knapsack_names.consumer_pdf_names: ASCII, collisions get the order number),
    written into out_dir and zipped flat into zip_path (default <out_dir>.zip). A consumer with no copy placed gets
    no report; a consumer whose report fails (any exception, PrivacyError included) gets none either: both are
    listed in 'skipped' with a generic reason, the traceback goes to the log. Returns {zip, files, skipped,
    seconds}."""
    t0 = time.time()
    meta = dict(meta or {})
    build = str(build or meta.get("build_id") or _d_build(summary) or "build")
    meta.setdefault("build_id", build)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    zip_path = Path(zip_path) if zip_path else out_dir.with_suffix(".zip")
    job = kr._Job(summary, placed, unplaced, templates, settings, build, out_dir, by="parts")
    job.meta = meta
    rows, _ = kr._audit_rows(audit, summary, placed, unplaced, templates, settings)
    cache = dict(audit=rows or [])
    names = kn.consumer_pdf_names(build, job.consumers)
    files, skipped = [], []
    for r in job.consumers:
        key = r.get("key")
        disp = r.get("display") if key is not None else SHARED_DISPLAY
        entry = dict(key=key, code=r.get("code"), display=disp)
        path = out_dir / names[key]
        if path.exists():
            path.unlink()                           # a report of an earlier export never stands in for this one
        has = any(job.consumer_key(p.template) == key and not job.is_cage(p.template) for p in job.placed)
        if not has:
            skipped.append(dict(entry, reason=SKIP_EMPTY))
            continue
        try:
            write_consumer_report_pdf(summary, placed, unplaced, templates, settings, path, key, audit=rows, meta=meta,
                                      cache=cache, _job=job)
            files.append(dict(entry, path=str(path)))
        except PrivacyError as e:
            log.error("consumer report %s stopped by the privacy guard:\n%s", r.get("code"), traceback.format_exc())
            skipped.append(dict(entry, reason=skip_reason(e)))
        except Exception:
            log.error("consumer report %s failed:\n%s", r.get("code"), traceback.format_exc())
            skipped.append(dict(entry, reason=SKIP_ERROR))
        if any(s["key"] == key for s in skipped) and path.exists():
            path.unlink()
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            z.write(f["path"], arcname=Path(f["path"]).name)
    return dict(zip=str(zip_path), files=files, skipped=skipped, seconds=round(time.time() - t0, 2))


def _d_build(summary):
    b = summary.get("build") if isinstance(summary, dict) else None
    return b.get("id") if isinstance(b, dict) else None
