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

# near-miss detector (spec 4.3, widened in _near_miss_match): a material token, then name-like words. The name groups
# are lazy, so they end at the first '-' after two words: a hyphen joins the first two words ("Anna-Lena_Muster",
# "ANNA-MUSTER") but the part name after the name is not swallowed.
MAT = r"[^\W_]+(?:_[^\W_]+)*"                                                  # a material token, as in NAME_RE
VOL_RE = re.compile(r"-\d{3,10}_[A-Za-z]{1,3}\d{1,4}")                        # a volume number somewhere in the stem
VOL_GLUED_RE = re.compile(r"[_\s]\d{3,10}_[A-Za-z]{1,3}\d{1,4}")               # the same after '_' or a space
NOVOL_RE = re.compile(rf"(?P<material>{MAT})-(?P<name>{W}(?:[_\- ]{W})+?)-")    # two or more name words, no volume
DIGIT_RE = re.compile(rf"(?P<material>{MAT})-(?P<name>[^\W_]+(?:[_\- ][^\W_]+)+?)-")  # name words with digits
LETTER_WORD = re.compile(r"[^\W\d_]{2,}")                                       # a word of two or more letters
NAME_SHAPED = re.compile(rf"{W}(?:[_ ]{W}){{1,3}}")                             # two to four name words, no digits
LEADING_VOLUME = re.compile(r"\d{3,10}(?:_[A-Za-z]{1,3}\d{1,4})?(?:[\s_.]+|$)")  # "100001_O1_" before a part label
VOLUME_IN = re.compile(r"\d{3,10}_[A-Za-z]{1,3}\d")
FILE_LABEL = "file 1"            # the part label when nothing safe is left; callers listing several number them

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
    part_label: str             # what reports may show: part; for a near-miss only the text after the last "-" when
                                # that is safe, else "file 1" (_near_miss_label); the stem for other unread names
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
    if len(base) > MAX_NAME:
        # not a real file name: Unassigned without running a pattern, and no part of it is printed
        return _unrecognised(base, stem, ext, None, None, FILE_LABEL)
    m, prefix = NAME_RE.match(stem), None
    if m is None:
        # extra text before the material (chat attachments, download tools: "beb5aadf-1-pa12_hp-..."): drop the
        # first one, two, then three '-' fields and match the rest; the first match wins. The rest must start with
        # a known material token, so a hyphenated first name is never read as one ("x-Anna-Lena_Muster-...").
        for i in _hyphens(stem, PREFIX_FIELDS):
            m = NAME_RE.match(stem[i + 1:])
            if m is not None and material_family(m["material"]) is not None:
                prefix = stem[:i] or "-"
                break
            m = None
    if m is None:
        reason, hint, label = _near_miss(stem)
        return _unrecognised(base, stem, ext, reason, hint, label if reason else (stem if stem.strip() else FILE_LABEL))
    raw = m["consumer"]
    display = _display(raw)
    key = _name_key(display)
    order, position = m["order"], m["position"]
    part = m["part"].strip()
    return FileName(base, stem, ext, True, m["material"], raw, display, key, f"{key}|{order}", f"{order}_{position}",
                    order, position, part, part, None, None, prefix)


def _unrecognised(base, stem, ext, reason, hint, label) -> FileName:
    return FileName(base, stem, ext, False, None, None, None, None, None, None, None, None, stem, label, reason, hint,
                    None)


def _hyphens(stem: str, n: int) -> list[int]:
    """the positions of the first n hyphens of stem"""
    out, i = [], stem.find("-")
    while i >= 0 and len(out) < n:
        out.append(i)
        i = stem.find("-", i + 1)
    return out


# =========================================================================== near-miss detector
# The three tests of spec 4.3, in that order, with these widenings. They only add near-misses: a stem the spec's
# patterns flag stays a near-miss, and for the spec's cases the reason and hint are the same (a stem with garbled
# fields can get another reason or a better hint):
#   - a name whose first two words are joined by '-' ("Anna-Lena_Muster", "ANNA-MUSTER"), after a known material
#     token only, and joined by '-' alone only when both words are capitalised, so "M8-hex-nut-v2" and
#     "pa12_hp-bracket-left-side" stay plain part names;
#   - a material token without a digit that names a known material ("tpu", "pp");
#   - the fields after a known material in the first field: any token may stand before the name there (misplaced
#     numbers: "pa12_hp-100001-O1-Anna_Muster-bracket");
#   - the name words of a volume near-miss are also looked for glued to the material ("pa12_hp_Anna_Muster-...") and
#     after the volume number ("pa12_hp-100001_O1-Anna_Muster");
#   - last, after the three tests: a volume number after '_' or a space, in a stem that starts with a known material
#     ("pa12_hp_Anna_Muster_100001_O1_bracket"); the part label is then the text after the volume number;
#   - spaces around the '-' between the fields after a known material ("pa12_hp - Anna_Muster - bracket").
# The last two count only when they find a name of two or more words, so "pa12_hp_2024_v2" stays a plain part name.
# The part label is the text after the last '-' only when it is safe to print in the shared report (_near_miss_label).

def _material_like(token: str) -> bool:
    """a material token after extra leading text must look like one: a word that starts with a letter and contains a
    digit (pa12, tpu01). Keeps a date or a counter in front of a plain part name from reading as a near-miss."""
    return any(w[:1].isalpha() and any(c.isdigit() for c in w) for w in token.split("_"))


def _near_miss_match(m, prefixed: bool, head_known: bool = False) -> bool:
    """is a NOVOL_RE / DIGIT_RE match a material token followed by a name? The token must contain a digit (after
    extra leading text: a word with a letter and a digit) or name a known material family. When the stem's first
    field names a known material (head_known), the fields skipped before a later start are misplaced numbers
    ("pa12_hp-100001-O1-Anna_Muster-bracket"), so any token counts there. A name with a '-' in it (the spec's
    patterns join only with '_' or ' ') counts only after a known material and with two letter words, and joined by
    '-' alone only with both words capitalised, so "M8-hex-nut-v2", "2026-12-bracket_holder-v3",
    "pa12_hp-bracket-v2-left" and "pa12_hp-bracket-left-side" stay plain part names."""
    known = material_family(m["material"]) is not None or (prefixed and head_known)
    if not (known or (_material_like(m["material"]) if prefixed else any(c.isdigit() for c in m["material"]))):
        return False
    name = m["name"]
    if "-" not in name:
        return True
    words = LETTER_WORD.findall(name)
    if not known or len(words) < 2:
        return False
    return "_" in name or " " in name or all(w[:1].isupper() for w in words[:2])


def _detect_form(stem: str) -> str:
    """the stem the detector reads: spaces around the '-' between the fields dropped when one of the first fields
    names a known material ("pa12_hp - Anna_Muster - 100001_O1 - bracket")"""
    if "-" not in stem or not re.search(r"\s-|-\s", stem):
        return stem
    fields = [f.strip() for f in stem.split("-")]
    if any(material_family(f) for f in fields[:PREFIX_FIELDS + 1] if f and " " not in f):
        return "-".join(fields)
    return stem


def _starts(stem: str) -> list[int]:
    """where a near-miss test may start: the stem, then the stem without its first one, two, three fields"""
    return [0] + [i + 1 for i in _hyphens(stem, PREFIX_FIELDS)]


def _near_miss(stem: str) -> tuple[str | None, str | None, str | None]:
    """(reason, name_hint, part_label) for an unrecognised stem that looks like a consumer file name, else
    (None, None, None). The stem with the spaces around its '-' dropped first, when that finds a name of two or
    more words."""
    s = _detect_form(stem)
    if s != stem:
        found = _near_miss_in(s)
        if len(_hint_words(found[1])) >= 2:
            return found
    return _near_miss_in(stem)


def _near_miss_in(s: str) -> tuple[str | None, str | None, str | None]:
    v = VOL_RE.search(s)
    if v:
        hint, before = _volume_hint(s, v.start(), v.end())
        return NEAR_VOLUME, hint, _near_miss_label(s.rsplit("-", 1)[-1], hint, before)
    head_known = material_family(s.split("-", 1)[0]) is not None
    for start in _starts(s):
        m = NOVOL_RE.match(s, start)
        if m and _near_miss_match(m, start > 0, head_known):
            hint = _display(m["name"])
            return NEAR_NO_VOLUME, hint, _near_miss_label(s.rsplit("-", 1)[-1], hint)
    for start in _starts(s):
        m = DIGIT_RE.match(s, start)
        if m and _near_miss_match(m, start > 0, head_known):
            g = m["name"]
            if any(c.isdigit() for c in g) and LETTER_WORD.search(g):
                hint = " ".join(LETTER_WORD.findall(g))
                return NEAR_DIGITS, hint, _near_miss_label(s.rsplit("-", 1)[-1], hint)
    v = VOL_GLUED_RE.search(s)
    if v and _known_material(s):
        hint, before = _volume_hint(s, v.start(), v.end())
        if len(_hint_words(hint)) >= 2:
            rest = s[v.end():]
            return NEAR_VOLUME, hint, _near_miss_label(rest.rsplit("-", 1)[-1], hint, before)
    return None, None, None


def _known_material(stem: str) -> bool:
    """does one of the first fields of a stem (the material, or the field after extra leading text) name a known
    material family?"""
    return any(material_family(f.strip()) for f in stem.split("-")[:PREFIX_FIELDS + 1] if f.strip())


def _after_material(field: str) -> list[str]:
    """the letter words of a field, without a material token glued to its front with '_' ("pa12_hp_Anna_Muster" ->
    Anna, Muster: the material up to its last word that names a material family by itself (pa12, tpu01), then one
    lower-case material word before a capitalised name, or two-letter ones in one case such as 'hp'). A field
    without one gives all its letter words ("Anna_Muster2" -> Anna, Muster)."""
    words = [w for w in re.split(r"[_ ]+", field.strip()) if w]
    k = max((i for i, w in enumerate(words) if material_family(w)), default=-1)
    rest = [x for w in words[k + 1:] for x in LETTER_WORD.findall(w)]
    if k >= 0:
        caps = [i for i, w in enumerate(rest) if w[:1].isupper()]
        if caps and caps[0] <= 1:                         # one material word ("hp", "basf") before a capitalised name
            rest = rest[caps[0]:]
        while rest and len(rest[0]) == 2 and (rest[0].islower() or rest[0].isupper()):     # "hp", "HP", "fr"
            rest = rest[1:]
    return rest


def _volume_hint(stem: str, start: int, end: int) -> tuple[str | None, bool]:
    """(the name words, found before the volume number) of a stem with a volume number at stem[start:end] (from the
    '-', '_' or space before it). In this order, the first with two or more words wins, else the first with one word
    (spec: "the letter words between the first '-' and that match"), else None:
      - between the first '-' and the volume number, after the last field that names a known material (extra text
        before the material: "beb5aadf-1-pa12_hp-Anna_Muster2-..."), else after the last field with a digit (the
        field right before the volume excepted: 'Anna_Muster2' is itself that field) unless the first field names
        a known material (then a digit is a typo in the name: a hyphenated first name with a digit keeps both
        parts), and without a material glued to the name ("x-pa12_hp_Anna_Muster-...");
      - glued to the material in the first field ("pa12_hp_Anna_Muster-100001_O1-...");
      - the first field after the volume number made of two to four name words ("pa12_hp-100001_O1-Anna_Muster").
    A name found only after the volume number, or a second name-like field after it, means the fields are out of
    order, so the part label cannot be trusted either (_near_miss_label)."""
    first = stem.find("-")
    found = []
    if 0 <= first < start:
        fields = stem[first + 1:start].split("-")
        cut = max((k for k, f in enumerate(fields) if material_family(f)), default=-1)
        if cut < 0 and not material_family(stem[:first]):
            cut = max((k for k, f in enumerate(fields[:-1]) if any(c.isdigit() for c in f)), default=-1)
        found.append([x for f in fields[cut + 1:] for x in _after_material(f)])
    else:
        found.append([])
    head = stem[:first] if 0 <= first < start else stem[:start]
    glued = _after_material(head) if material_family(head) else []
    found.append(glued if len(glued) >= 2 else [])
    rest = stem[end:].split("-")
    after = [f for f in [rest[0].lstrip("_ .")] + rest[1:] if _name_shaped(f)]
    found.append(LETTER_WORD.findall(after[0]) if after else [])
    k = next((i for i, w in enumerate(found) if len(w) >= 2), None)
    if k is None:
        k = 0 if found[0] else None
    return (" ".join(found[k]), k < 2 and not after) if k is not None else (None, False)


def _name_shaped(text: str) -> bool:
    """two to four name words, digits aside ("Anna_Muster", "Anna_Muster2", also "cover_plate")"""
    return NAME_SHAPED.fullmatch(re.sub(r"\d+", "", text).strip(" _.")) is not None


def _hint_words(text: str | None) -> set[str]:
    """the words of a name hint, casefolded: letter runs of two or more ("Anna-Lena" is two words)"""
    return {w.casefold() for w in LETTER_WORD.findall(text or "")}


def _near_miss_label(text: str, hint: str | None, trusted: bool = True) -> str:
    """the part label of a near-miss (spec 4.3) from the text after the last '-' of the stem (after the volume number
    for a stem without '-'), without an order or volume number in front ("100001_O1_bracket" -> "bracket").
    FILE_LABEL instead when that could still hold the person's name or number: nothing is left; no name of two or
    more words was found where names stand (before the volume number), so the label itself may be the name; the
    label shares a word with the name; it holds a volume number; or it is shaped like a name (two to four letter
    words, digits aside: "Anna_Muster", "Anna_Muster2", also "cover_plate"). The shared report never prints the
    file name or stem."""
    label = text.strip(" _.")
    lead = LEADING_VOLUME.match(label)
    if lead:
        label = label[lead.end():].strip(" _.")
    words = _hint_words(hint)
    if (not label or not trusted or len(words) < 2 or VOLUME_IN.search(label) or _name_shaped(label)
            or words & _hint_words(label)):
        return FILE_LABEL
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


def _near_miss_orders(stem: str) -> set[str]:
    """the order numbers a near-miss stem may hold: the order of any volume number ("100001_O1"), and every run of
    3-10 digits in the fields between the first and the last ("pa12_hp-Anna_Muster-100001-bracket"); the first field
    is the material, the last the part name"""
    out = set(re.findall(r"(?<!\d)(\d{3,10})_[A-Za-z]{1,3}\d", stem))
    for f in stem.split("-")[1:-1]:
        out |= set(re.findall(r"(?<!\d)\d{3,10}(?!\d)", f))
    return out


def build_id_problem(build_id: str, file_names: list[str]) -> str | None:
    """None when the build ID is fine, else the message for the operator. The build ID goes into every consumer's
    report and zip entry name, so it may not contain, as a whole token, a name word (3 letters or more) of any
    consumer in the job (near-miss name hints of two or more words included) or any order number in the job (those
    of near-miss files included).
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
        elif f.near_miss:
            if len(_hint_words(f.name_hint)) >= 2:
                words |= _name_words(f.name_hint)
            orders |= {_number(o) for o in _near_miss_orders(f.stem)}
    if tokens & words or {_number(t) for t in tokens if t.isdigit()} & orders:
        return BUILD_ID_MESSAGE
    return None
