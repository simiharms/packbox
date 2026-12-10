"""
knapsack_names - consumer, order and part from a file name (knapsack 7).

The shop's files are named <material>-<First>_<Last>-<order>_<position>-<part>.<ext>, for example (invented)

    pa12_hp-Anna_Muster-100001_O1-bracket.stl
        material token pa12_hp, consumer Anna Muster, volume number 100001_O1 (order 100001, position O1), part bracket

    import knapsack_names as kn
    f = kn.parse_file_name("pa12_hp-Anna_Muster-100001_O1-bracket.stl")
    f.consumer, f.consumer_key, f.volume, f.part          # 'Anna Muster', 'anna muster|100001', '100001_O1', 'bracket'
    kn.consumer_of(t)                                    # the same for a template, from t.source (memoised)

A consumer is a name plus an order number (consumer_key "anna muster|100001"), so two people with the same name never
share a report. A file whose name cannot be read goes to Unassigned (the shared report). Some unreadable names still
carry a person's name; the near-miss detector flags them, gives the name words (name_hint) to the privacy checks and a
part label without the name (part_label), so the shared report never prints them.

Every pattern here runs in linear time: each repetition has a mandatory separator (no nested optional repetition), a
name longer than 255 characters is not matched at all, and the extra-prefix and near-miss passes add at most a
fixed number of further linear matches. parse_file_name runs on every upload and every /api/parts request.

The consumer is never stored in t.info: analyze() replaces t.info whenever the class thresholds change, and the
consumer would be lost. Every reader calls consumer_of(t), which parses Path(t.source).name; t.source survives
dataclasses.replace, clone_template and pack's renames.

Standard library only (no knapsack_core import), so the app, the reports and the tests can use it without the engine.
"""
from __future__ import annotations

import functools, re, unicodedata
from dataclasses import dataclass
from pathlib import PurePath

CAGE_SRC = "(generated cage)"    # knapsack_core.CAGE_SRC, the small-parts cage template (test_names checks they agree)
EXTS = ("stl", "step", "stp", "3mf", "obj", "ply")
MAX_NAME = 255                   # a longer basename cannot be a real file name: Unassigned without running a pattern
PREFIX_FIELDS = 3                # at most this many '-' separated fields of extra text before the material (rev. 3)

# =========================================================================== patterns
# a name word: letters, with inner ' ’ . (O'Neil, St.); [^\W\d_] is any Unicode letter
W = r"[^\W\d_]+(?:['’.][^\W\d_]+)*\.?"
# the body of the file-name pattern (re.X); NAME_RE anchors it, the hygiene test searches it unanchored
NAME_BODY = rf"""
    (?P<material>[^\W_]+(?:_[^\W_]+)*)                     # material token: letter/digit words joined by '_' (no '-')
    -(?P<consumer>{W}(?:[_\- ]{W})*)                       # name words joined by '_', '-' or ' '
    -(?P<order>\d{{3,10}})                                 # order: 3-10 digits
    _(?P<position>[A-Za-z]{{1,3}}\d{{1,4}})                # position: 1-3 letters + 1-4 digits ("O1", "O12", "P3")
    -(?P<part>.*\S.*)                                      # part name: anything with one non-space character
"""
NAME_RE = re.compile(f"^{NAME_BODY}$", re.X)

# near-miss detector (spec 4.3): a material token that contains a digit, then name-like words
MAT_D = r"(?=[^-]*\d)[^\W_]+(?:_[^\W_]+)*"
VOL_RE = re.compile(r"-\d{3,10}_[A-Za-z]{1,3}\d")                          # a volume number somewhere in the stem
NOVOL_RE = re.compile(rf"(?P<material>{MAT_D})-(?P<name>{W}(?:[_ ]{W})+)-")      # two or more name words, no volume
DIGIT_RE = re.compile(rf"(?P<material>{MAT_D})-(?P<name>[^\W_]+(?:[_ ][^\W_]+)+)-")  # name words with digits
LETTER_WORD = re.compile(r"[^\W\d_]{2,}")                                      # a word of two or more letters
VOLUME_LIKE = re.compile(r"\d{3,10}(?:_[A-Za-z]{1,3}\d{1,4})?")

NEAR_VOLUME = "the fields around the volume number could not be read"
NEAR_NO_VOLUME = "no volume number"
NEAR_DIGITS = "digits in the name"
NEAR_MISS_REASONS = (NEAR_VOLUME, NEAR_NO_VOLUME, NEAR_DIGITS)     # tried in this order; the first hit wins

BUILD_ID_MESSAGE = ("The build ID contains a consumer's name or order number; it would appear in every consumer's "
                    "report. Please choose another.")


@dataclass(frozen=True)
class FileName:
    source: str                 # the file name as uploaded (basename, NFC)
    stem: str
    ext: str                    # lower case without the dot: "stl" | "step" | "stp" | "3mf" | "obj" | "ply" | ""
    recognised: bool
    material_token: str | None  # "pa12_hp"
    consumer_raw: str | None    # "Anna_Muster" (as in the file)
    consumer: str | None        # display: "Anna Muster"
    name_key: str | None        # the name part of the key: "anna muster"
    consumer_key: str | None    # grouping key: "anna muster|100001" (name and order)
    volume: str | None          # "100001_O1" (the owner's "volume number": the field before the part name)
    order: str | None           # "100001" (provisional name, open question Q2)
    position: str | None        # "O1" (provisional name, open question Q2)
    part: str                   # "bracket"; for an unrecognised name: the stem
    part_label: str             # what reports may show: part; for a near-miss only the text after the last "-"
    near_miss: str | None       # None, or why a name-like file could not be read (NEAR_MISS_REASONS)
    name_hint: str | None       # for a near-miss: the name-like words found ("Anna Muster"), for the privacy guard only
    prefix: str | None = None   # extra text before the material that was ignored ("beb5aadf-1"), else None


# =========================================================================== parsing
def _split_name(name) -> tuple[str, str, str]:
    """(basename, stem, ext): NFC, stripped, the basename after the last / or \\, one known extension removed"""
    text = unicodedata.normalize("NFC", "" if name is None else str(name)).strip()
    base = re.split(r"[/\\]", text)[-1]
    stem, dot, ext = base.rpartition(".")
    if dot and ext.lower() in EXTS:
        return base, stem, ext.lower()
    return base, base, ""


def _display(raw: str) -> str:
    """the display form of a name: '_' -> space, runs of spaces collapsed, hyphens kept"""
    return re.sub(r" +", " ", raw.replace("_", " ")).strip()


def _name_key(display: str) -> str:
    """the name part of the grouping key: casefolded, '-', '_' and whitespace runs -> one space, ’ -> '"""
    return re.sub(r"[\-_\s]+", " ", display.casefold()).replace("’", "'").strip()


def parse_file_name(name: str) -> FileName:
    """the fields of a file name (spec 4.2). Not recognised -> consumer fields None, part = the stem, and the
    near-miss detector decides near_miss / name_hint / part_label."""
    base, stem, ext = _split_name(name)
    m, prefix = None, None
    if len(base) <= MAX_NAME:
        m = NAME_RE.match(stem)
        if m is None:
            # extra text before the material (chat attachments, download tools: "beb5aadf-1-pa12_hp-..."): drop the
            # first one, two, then three '-' fields and match the rest; the first match wins
            for i in _hyphens(stem, PREFIX_FIELDS):
                m = NAME_RE.match(stem[i + 1:])
                if m is not None:
                    prefix = stem[:i]
                    break
    if m is None:
        reason, hint = _near_miss(stem) if len(base) <= MAX_NAME else (None, None)
        label = _near_miss_label(stem, hint) if reason else stem
        return FileName(base, stem, ext, False, None, None, None, None, None, None, None, None, stem, label, reason,
                        hint, None)
    raw = m["consumer"]
    display = _display(raw)
    key = _name_key(display)
    order, position = m["order"], m["position"]
    part = m["part"].strip()
    return FileName(base, stem, ext, True, m["material"], raw, display, key, f"{key}|{order}", f"{order}_{position}",
                    order, position, part, part, None, None, prefix)


def _hyphens(stem: str, n: int) -> list[int]:
    """the positions of the first n hyphens of stem"""
    out, i = [], stem.find("-")
    while i >= 0 and len(out) < n:
        out.append(i)
        i = stem.find("-", i + 1)
    return out


# =========================================================================== near-miss detector
def _material_like(token: str) -> bool:
    """a material token after extra leading text must look like one: a word that starts with a letter and contains a
    digit (pa12, tpu01). Keeps a date or a counter in front of a plain part name from reading as a near-miss."""
    return any(w[:1].isalpha() and any(c.isdigit() for c in w) for w in token.split("_"))


def _starts(stem: str) -> list[int]:
    """where a near-miss test may start: the stem, then the stem without its first one, two, three fields"""
    return [0] + [i + 1 for i in _hyphens(stem, PREFIX_FIELDS)]


def _near_miss(stem: str) -> tuple[str | None, str | None]:
    """(reason, name_hint) for an unrecognised stem that looks like a consumer file name, else (None, None)"""
    v = VOL_RE.search(stem)
    if v:
        return NEAR_VOLUME, _volume_hint(stem, v.start())
    for s in _starts(stem):
        m = NOVOL_RE.match(stem[s:])
        if m and (s == 0 or _material_like(m["material"])):
            return NEAR_NO_VOLUME, _display(m["name"])
    for s in _starts(stem):
        m = DIGIT_RE.match(stem[s:])
        if m and (s == 0 or _material_like(m["material"])):
            g = m["name"]
            if any(c.isdigit() for c in g) and LETTER_WORD.search(g):
                return NEAR_DIGITS, " ".join(LETTER_WORD.findall(g))
    return None, None


def _volume_hint(stem: str, end: int) -> str | None:
    """the letter words between the first '-' and the volume number. With extra text before the material (or a
    hyphen inside it) the name starts after the last field that contains a digit, the last field excepted (a name
    with a digit, 'Anna_Muster2', is itself the last field)."""
    first = stem.find("-")
    if first < 0 or first >= end:
        return None
    fields = stem[first + 1:end].split("-")
    cut = max((k for k, f in enumerate(fields[:-1]) if any(c.isdigit() for c in f)), default=-1)
    words = LETTER_WORD.findall(" ".join(fields[cut + 1:]))
    return " ".join(words) or None


def _near_miss_label(stem: str, hint: str | None) -> str:
    """the part label of a near-miss: the text after the last '-' of the stem, or 'file 1' when that is empty, holds
    one of the name words or is a bare order / volume number. The shared report never prints the file name or stem.
    Callers that list several 'file <k>' parts number them."""
    label = stem.rsplit("-", 1)[-1].strip()
    if not label or VOLUME_LIKE.fullmatch(label):
        return "file 1"
    if hint:
        words = {w.casefold() for w in LETTER_WORD.findall(hint)}
        if words & {w.casefold() for w in LETTER_WORD.findall(label)}:
            return "file 1"
    return label


# =========================================================================== templates
def consumer_of(t) -> FileName:
    """parse_file_name(Path(t.source).name), memoised by t.source. Never reads t.info (analyze replaces it). The
    cage (t.source == CAGE_SRC) gives recognised=False; callers exclude it from every consumer filter."""
    return _consumer_of_source(str(getattr(t, "source", None) or ""))


@functools.lru_cache(maxsize=4096)
def _consumer_of_source(source: str) -> FileName:
    if source == CAGE_SRC:
        return parse_file_name(CAGE_SRC)
    return parse_file_name(PurePath(source).name if source else "")


# =========================================================================== material (spec 4.5)
def material_family(token: str | None) -> str | None:
    """the material family a file-name token names: TPU, PA11, PP, PA12 / PA12S / PA12W / PA12GB / PA12FR, or None.
    Word based ('_' separated), so 'pp' inside another word never matches."""
    if not token:
        return None
    words = [w for w in str(token).lower().split("_") if w]
    if any(w.startswith("tpu") for w in words):
        return "TPU"
    if any(w.startswith("pa11") for w in words):
        return "PA11"
    if "pp" in words:
        return "PP"
    for i, w in enumerate(words):
        if w.startswith("pa12"):
            head, tail = w[4:], words[i + 1:]
            if "fr" in head or "fr" in tail:
                return "PA12FR"
            if "gb" in head or "glass" in head or "gb" in tail or "glass" in tail:
                return "PA12GB"
            if head.startswith("s") or "s" in tail:
                return "PA12S"
            if head.startswith("w") or "w" in tail or "white" in tail:
                return "PA12W"
            return "PA12"
    return None


def material_check(token, build_material, mode="warn") -> dict:
    """{"status": "ok" | "mismatch" | "unknown" | "off", "family", "text"}: the file's material against the build's
    (Settings.material). PA11 and PP always mismatch (knapsack has no profile for them). mode "off" checks nothing.
    The text is set for a mismatch only."""
    family = material_family(token)
    if mode == "off":
        return {"status": "off", "family": family, "text": ""}
    build = re.sub(r"\s+", "", str(build_material or "")).upper()
    if family is None or not build:
        return {"status": "unknown", "family": family, "text": ""}
    if family == build and family not in ("PA11", "PP"):
        return {"status": "ok", "family": family, "text": ""}
    return {"status": "mismatch", "family": family,
            "text": f'File material {family} (token "{token}"); this build is {build}.'}


# =========================================================================== folding and file names
_FOLD = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss", "ẞ": "SS",
                       # letters NFKD does not take apart
                       "æ": "ae", "Æ": "Ae", "œ": "oe", "Œ": "Oe", "ø": "o", "Ø": "O", "ł": "l", "Ł": "L",
                       "đ": "d", "Đ": "D", "ð": "d", "Ð": "D", "þ": "th", "Þ": "Th", "ı": "i",
                       "’": "'", "‘": "'"})


def ascii_fold(text: str) -> str:
    """ASCII form of a text: ä -> ae, ö -> oe, ü -> ue, Ä -> Ae, Ö -> Oe, Ü -> Ue, ß -> ss (and a few letters
    NFKD keeps whole: ø -> o, æ -> ae, ł -> l), then NFKD with the accents stripped; anything else non-ASCII is
    dropped.
    'Jürgen Größe' -> 'Juergen Groesse', 'Chloé' -> 'Chloe'."""
    s = unicodedata.normalize("NFC", str(text)).translate(_FOLD)
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    return s.encode("ascii", "ignore").decode("ascii")


def safe_file_part(text: str, maxlen: int = 60) -> str:
    """a piece of a file name that every system and unzip tool takes: ascii_fold, spaces -> '_', every run of other
    characters than A-Z a-z 0-9 . - -> '_', no leading or trailing '.' or '_', at most maxlen characters"""
    s = re.sub(r"[^A-Za-z0-9.\-]+", "_", ascii_fold(text).replace(" ", "_")).strip("._")
    return s[:maxlen].strip("._")


def consumer_pdf_name(build: str, consumer: str | None) -> str:
    """'<build>_<consumer>.pdf', or '<build>_unassigned.pdf' for consumer None; both parts through safe_file_part
    (ASCII only). A consumer that folds to nothing (a name in a non-Latin script) becomes 'consumer'."""
    b = safe_file_part(build) or "build"
    if consumer is None or not str(consumer).strip():
        return f"{b}_unassigned.pdf"
    return f"{b}_{safe_file_part(consumer) or 'consumer'}.pdf"


def consumer_pdf_names(build: str, rows) -> dict:
    """{key: zip entry name} for consumer table rows (dicts with key, display and order; key None = Unassigned).
    A collision (compared case-insensitively, as macOS and Windows file systems do) appends the order number:
    '..._Anna_Muster_100777.pdf'; '_2', '_3' only if that still collides. Unassigned keeps '<build>_unassigned.pdf'."""
    rows = list(rows)
    base = {}
    for r in rows:
        name = consumer_pdf_name(build, r.get("display") if r.get("key") is not None else None)
        base[r.get("key")] = name[:-len(".pdf")]
    seen = {}
    for s in base.values():
        seen[s.casefold()] = seen.get(s.casefold(), 0) + 1
    stem = {}
    for r in rows:
        key, s = r.get("key"), base[r.get("key")]
        order = safe_file_part(str(r.get("order") or ""))
        if key is not None and seen[s.casefold()] > 1 and order and not s.endswith("_" + order):
            s = f"{s}_{order}"
        stem[key] = s
    out, taken = {}, set()
    for r in sorted(rows, key=lambda r: r.get("key") is not None):        # Unassigned first: its name is fixed
        key = r.get("key")
        s, n = stem[key], 2
        cand = s
        while cand.casefold() in taken:
            cand, n = f"{s}_{n}", n + 1
        taken.add(cand.casefold())
        out[key] = cand + ".pdf"
    return out


# =========================================================================== build ID privacy check (spec 3.7)
def _id_tokens(text: str) -> set[str]:
    """the tokens of a build ID: split at '_', '.', '-' (any non-letter, non-digit) and at letter / digit
    boundaries, ASCII-folded and casefolded"""
    return set(re.findall(r"[a-z]+|\d+", ascii_fold(text).casefold()))


def _name_words(text: str) -> set[str]:
    """the words of a name a build ID must not contain: 3 letters or more, ASCII-folded both ways (Jürgen ->
    juergen and jurgen), with and without the inner apostrophe (O'Neil -> oneil, neil)"""
    out = set()
    for w in re.split(r"[\s_\-]+", unicodedata.normalize("NFC", text)):
        plain = "".join(c for c in unicodedata.normalize("NFKD", w.replace("ß", "ss"))
                        if not unicodedata.combining(c))
        for v in {ascii_fold(w).casefold(), ascii_fold(plain).casefold()}:
            for x in [re.sub(r"['.]", "", v)] + re.findall(r"[a-z]+", v):
                if len(x) >= 3 and x.isalpha():
                    out.add(x)
    return out


def _number(s: str) -> str:
    return s.lstrip("0") or "0"


def build_id_problem(build_id: str, file_names: list[str]) -> str | None:
    """None when the build ID is fine, else the message for the operator. The build ID goes into every consumer's
    report and zip entry name, so it may not contain, as a whole token, a name word (3 letters or more) of any
    consumer in the job (near-miss name hints of two or more words included) or any order number in the job.
    Token match, not substring: 'annual_run' is fine next to Anna."""
    tokens = _id_tokens(build_id or "")
    if not tokens:
        return None
    words, orders = set(), set()
    for n in file_names or ():
        f = parse_file_name(n)
        if f.recognised:
            words |= _name_words(f.consumer)
            orders.add(_number(f.order))
        elif f.near_miss and f.name_hint and len(f.name_hint.split()) >= 2:
            words |= _name_words(f.name_hint)
    if tokens & words or {_number(t) for t in tokens if t.isdigit()} & orders:
        return BUILD_ID_MESSAGE
    return None
