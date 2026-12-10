"""repository hygiene (knapsack 7, spec 7.3 step 8). The repository is public: no real consumer name may be in a
tracked file, a tracked PDF or a commit message. Every text is searched for consumer file names the way the parser
reads them - the file-name pattern of knapsack_names (NAME_BODY) without its anchors, and the near-miss patterns -
and every name found must be one of the invented names of the spec (ALLOWED). Cheap; it runs in every lane.

The texts: every tracked text file, the text of every tracked PDF (pdftotext, skipped when missing), the commit
messages of the branch, and beyond the spec the paths of the tracked files and the metadata of tracked binary files
that often carries a source file name (the 80-byte header of a binary STL, the object names and metadata of a 3MF,
the text chunks of a PNG).

Optional local denylist: when KNAPSACK_PRIVACY_DENYLIST points to a file (one string per line, '#' starts a comment
line; kept outside the repository and never committed), every listed string is searched case-insensitively in the
same texts ('_', '-' and spaces count as one separator, accents folded) and must not occur. Real names can be checked
this way without being written into the test. Failures name the file, the line and the denylist line, never the
string. This test holds nothing derived from a real name (a hash of a name is reversible by a dictionary of names).

    python -m unittest discover -s test -p "test_hygiene.py"        (a few seconds)
    KNAPSACK_PRIVACY_DENYLIST=$HOME/private/denylist.txt python -m unittest discover -s test -p "test_hygiene.py"
"""
import html
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unicodedata
import unittest
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import knapsack_names as kn  # noqa: E402

# the invented names of the spec; nothing else may appear as a consumer name ("Anna Muster-Keller": the own name
# that contains a foreign one, spec 7.3 step 7)
ALLOWED = ("Anna Muster", "Anna-Lena Muster", "Ben Beispiel", "Chloé Exemple", "Dora Probe", "Jürgen Größe",
           "O'Neil Muster", "Anna Muster-Keller")
DENYLIST_ENV = "KNAPSACK_PRIVACY_DENYLIST"



def _scan_pattern(pattern, old, new, flags=0):
    """a parser pattern for whole texts (one edit of its source, checked so a change of the parser is noticed)"""
    assert pattern.count(old) == 1, old
    return re.compile(pattern.replace(old, new), flags)


# The parser's patterns for whole texts, unanchored. A match starts only at the start of a word (the same names are
# found; a start inside a word only repeats the work). The part name of a full file name ends at its first non-space
# character, so a second file name on the same line is found too. A near-miss match is accepted as the parser
# accepts it (kn._near_miss_match); after a rejected one the search goes on inside it, as the parser tries a stem
# again after each of its first fields.
SCAN_NAME = _scan_pattern(_scan_pattern(kn.NAME_BODY, "(?P<part>.*\\S.*)", "(?P<part>.*?\\S)").pattern,
                          "(?P<material>", "(?<!\\w)(?P<material>", re.X)
SCAN_NOVOL = _scan_pattern(kn.NOVOL_RE.pattern, "(?P<material>", "(?<!\\w)(?P<material>")
SCAN_DIGIT = _scan_pattern(kn.DIGIT_RE.pattern, "(?P<material>", "(?<!\\w)(?P<material>")
SCAN_VOL = re.compile(r"-\s*\d{3,10}_[A-Za-z]{1,3}\d")          # kn.VOL_RE, also with spaces after the '-'
_CUT = re.compile(r"[\"`\t(),;<>\[\]{}=|]")          # characters that end a file name in code or prose
_CAPITAL = re.compile(r"[^\W\d_][^\W\d_]+")


def _scan(pattern, text, accept):
    """the matches of a near-miss pattern in a text that accept(m) takes; after a rejected match the search starts
    again one character further (the pattern's own word-start rule skips the rest of the word)"""
    out, pos = [], 0
    while True:
        m = pattern.search(text, pos)
        if m is None:
            return out
        if accept(m):
            out.append(m)
            pos = m.end()
        else:
            pos = m.start() + 1


def _key_words(name):
    """the words of a name as the scan compares them: letter runs of two or more letters, casefolded, as the
    parser's name hints have them ("O'Neil_Muster" -> ('neil', 'muster'))"""
    return tuple(w.casefold() for w in kn.LETTER_WORD.findall(unicodedata.normalize("NFC", name)))


def _known_material(text):
    """does one of the first fields of a file-name stem name a known material (pa12_hp, ultrasint_tpu01_basf)?"""
    return any(kn.material_family(f.strip()) for f in text.split("-")[:kn.PREFIX_FIELDS + 1] if f.strip())


def _volume_stem(text, pos, end):
    """the file-name stem around a volume number at text[pos:end]: from the material token (the word before the
    first '-' of the segment, which ends at a character such as a quote or a bracket) to the first space after the
    volume field; the extension removed. A name after the volume with a space in it is not read here."""
    line0 = text.rfind("\n", 0, pos) + 1
    line1 = text.find("\n", end)
    line1 = len(text) if line1 < 0 else line1
    left = max((m.end() for m in _CUT.finditer(text, line0, pos)), default=line0)
    right = _CUT.search(text, end, line1)
    seg = text[left:right.start() if right else line1]
    tail = re.search(r"\s", seg[end - left:])
    if tail:
        seg = seg[:end - left + tail.start()]
    first = seg.find("-")
    head = seg[:first].rstrip()
    word = re.split(r"\s", head)[-1] if head else ""
    seg = word + seg[len(head):] if head else seg
    return kn._split_name(seg)[1]


def found_names(text):
    """[(line number, kind, name)]: the consumer names in a text. A full file name ('name') always counts. A
    near-miss find counts when its material token names a known material (pa12_hp, any case: the shop's file names),
    else only when two of its words are capitalised, as names are in file names (so prose such as 'v2-engine and
    build-' is not taken for a name)."""
    text = unicodedata.normalize("NFC", text)
    starts = [0] + [m.end() for m in re.finditer(r"\n", text)]

    def line_of(pos):
        lo, hi = 0, len(starts) - 1
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if starts[mid] <= pos:
                lo = mid
            else:
                hi = mid - 1
        return lo + 1

    out, spans = [], []
    for m in SCAN_NAME.finditer(text):
        out.append((line_of(m.start()), "name", kn._display(m["consumer"])))
        spans.append(m.span())
    near = []                                              # (position, kind, name, known material)
    for m in _scan(SCAN_NOVOL, text, lambda m: kn._near_miss_match(m, False)):
        near.append((m.start(), "no volume", kn._display(m["name"]), bool(kn.material_family(m["material"]))))

    def digit_ok(m):
        g = m["name"]
        return kn._near_miss_match(m, False) and any(c.isdigit() for c in g) and bool(kn.LETTER_WORD.search(g))
    for m in _scan(SCAN_DIGIT, text, digit_ok):
        near.append((m.start(), "digits", " ".join(kn.LETTER_WORD.findall(m["name"])),
                     bool(kn.material_family(m["material"]))))
    for m in SCAN_VOL.finditer(text):
        if any(a <= m.start() < b for a, b in spans):
            continue                                       # inside a full file name: its consumer is checked
        stem = _volume_stem(text, m.start(), m.end())
        reason, hint, _ = kn._near_miss(stem)
        if reason == kn.NEAR_VOLUME and hint:
            near.append((m.start(), "volume", hint, _known_material(stem)))
    for pos, kind, name, known in near:
        if known or sum(1 for w in _CAPITAL.findall(name) if w[0].isupper()) >= 2:
            out.append((line_of(pos), kind, name))
    return out


def _allowed_forms(allow):
    """the word tuples a found name may have: a whole invented name, or its whole first or last name"""
    out = set()
    for a in allow:
        first, _, last = a.partition(" ")
        out |= {_key_words(a), _key_words(first), _key_words(last)}
    return out - {()}


def allowed(name, allow=ALLOWED):
    """a found name is fine when it is one of the invented names, or the whole first or last name of one (a name
    hint can hold only part of a name), compared by words: case, accents kept, '_', '-' and spaces alike. A short
    lower-case material piece in front ('hp-Anna Muster': a hyphen inside the material token, the documented
    ambiguity) is dropped first. Words of invented names put together otherwise ('Dora Muster') are not fine."""
    forms = _allowed_forms(allow)
    words = _key_words(name)
    if words in forms:
        return True
    piece = re.match(r"[a-z]{1,4}-", name)
    return bool(piece) and _key_words(name[piece.end():]) in forms


def masked(name):
    """a found name as the failure shows it: initials and lengths only ('A*** M*****')"""
    return " ".join(w[0] + "*" * (len(w) - 1) for w in name.split())


def _fold(text):
    s = kn.ascii_fold(unicodedata.normalize("NFC", text)).casefold()
    return re.sub(r"[\s_\-]+", " ", s)


def _plain(text):
    return re.sub(r"[\s_\-]+", " ", unicodedata.normalize("NFC", text).casefold())


def denylist_hits(text, entries):
    """[(line number, denylist line number)]: the listed strings found in a text, case-insensitively, with '_', '-'
    and whitespace runs as one space, on the plain and the ASCII-folded text"""
    out = []
    lines = text.splitlines()
    for k, entry in entries:
        variants = {v for v in (_plain(entry).strip(), _fold(entry).strip()) if v}
        for i, line in enumerate(lines, 1):
            p, f = _plain(line), _fold(line)
            if any(v in p or v in f for v in variants):
                out.append((i, k))
    return out


def read_denylist(path):
    """[(line number, string)] of a denylist file: one string per line; blank lines and '#' lines are skipped"""
    out = []
    for i, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        s = line.strip()
        if s and not s.startswith("#"):
            out.append((i, s))
    return out


def binary_text(rel, data):
    """the text a binary file carries in its metadata: the 80-byte header of a binary STL (exporters write the
    source file name there), the member names, object names and metadata of a 3MF, the text chunks of a PNG"""
    ext = rel.lower().rsplit(".", 1)[-1]
    if ext == "stl":
        return data[:80].replace(b"\0", b" ").decode("latin-1")
    out = []
    if ext == "3mf":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for info in z.infolist():
                    out.append(info.filename)
                    if info.filename.lower().endswith((".model", ".xml", ".config")):
                        xml = z.read(info).decode("utf-8", "replace")
                        out += [html.unescape(v) for v in re.findall(r'\bname="([^"]*)"', xml)]
                        out += [html.unescape(v) for v in re.findall(r"<metadata[^>]*>([^<]*)</metadata>", xml)]
        except zipfile.BadZipFile:
            pass
    elif ext == "png" and data.startswith(b"\x89PNG"):
        pos = 8
        while pos + 8 <= len(data):
            n, kind = int.from_bytes(data[pos:pos + 4], "big"), data[pos + 4:pos + 8]
            if kind in (b"tEXt", b"iTXt"):
                out.append(data[pos + 8:pos + 8 + n].replace(b"\0", b" ").decode("utf-8", "replace"))
            elif kind == b"IEND":
                break
            pos += 12 + n
    return "\n".join(out)


def _git(*args):
    return subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, check=True, timeout=120).stdout


def repository_texts():
    """[(label, text)]: every tracked text file (working tree), every tracked PDF's text (pdftotext, when present),
    the commit messages of the branch (git log of HEAD), the tracked paths and the metadata of binary files"""
    rels = [r for r in _git("ls-files", "-z").decode("utf-8", "surrogateescape").split("\0") if r]
    out = [("tracked file names", "\n".join(rels))]
    pdftotext = shutil.which("pdftotext")
    for rel in rels:
        path = REPO / rel
        if not path.is_file():
            continue
        data = path.read_bytes()
        if rel.lower().endswith(".pdf"):
            if pdftotext:
                r = subprocess.run([pdftotext, "-q", str(path), "-"], capture_output=True, timeout=120)
                out.append((f"{rel} (PDF text)", r.stdout.decode("utf-8", "replace")))
            continue
        if b"\0" in data[:8192]:
            meta = binary_text(rel, data)                  # binary (images, meshes, 3MF): its metadata only
            if meta:
                out.append((f"{rel} (metadata)", meta))
            continue
        try:
            out.append((rel, data.decode("utf-8")))
        except UnicodeDecodeError:
            out.append((rel, data.decode("latin-1")))
    # the commit messages, one text per commit so a failure names it
    log = _git("log", "--format=%H%x00%B%x01").decode("utf-8", "replace")
    for entry in log.split("\x01"):
        sha, _, body = entry.strip("\n").partition("\0")
        if sha:
            out.append((f"commit {sha[:10]}", body))
    return out


def _in_git_checkout():
    try:
        return _git("rev-parse", "--is-inside-work-tree").strip() == b"true"
    except (OSError, subprocess.SubprocessError):
        return False


class ScannerTest(unittest.TestCase):
    """the scanner itself, on the invented-name fixture of the privacy test (spec 7.3 step 1)"""
    FIXTURE = """
        files = ["pa12_hp-Anna_Muster-100001_O1-knob.stl", "pa12_hp-Ben_Beispiel-100002_O1-cover-plate.stl",
                 "pa12_hp-Chloé_Exemple-100003_O2-hinge-clip.stl", "spacer.stl"]
        near_miss = "pa12_hp-Dora_Probe-bracket.stl"
        digits: pa12_hp-Chloé_Exemple2-bracket.stl, volume: pa12_hp-O'Neil_Muster2-100006_O1-lid.stl
        lower case: pa12_hp-dora_probe-bracket.stl, hyphenated: pa12_hp-Anna-Lena_Muster-bracket.stl
        glued: pa12_hp_Ben_Beispiel-100002_O1-lid.stl, after: pa12_hp-100003_O2-Chloé_Exemple.stl
    """

    def test_every_form_is_found(self):
        got = {(kind, name) for _, kind, name in found_names(self.FIXTURE)}
        self.assertTrue({("name", "Anna Muster"), ("name", "Ben Beispiel"), ("name", "Chloé Exemple"),
                         ("no volume", "Dora Probe"), ("digits", "Chloé Exemple"), ("volume", "Neil Muster"),
                         ("no volume", "dora probe"), ("no volume", "Anna-Lena Muster"), ("volume", "Ben Beispiel"),
                         ("volume", "Chloé Exemple")} <= got, got)

    def test_lower_case_after_a_known_material(self):
        # a name outside the allowlist (synthetic letters, built here so this file does not hold it) is reported in
        # any case after a known material token; after a token that names no material only when capitalised
        other = "zzqx" + "_" + "vyyw"
        for text, found in ((f"pa12_hp-{other}-bracket.stl", True), (f"PA12_HP-{other.upper()}-bracket.stl", True),
                            (f"ultrasint_tpu01_basf-{other}2-x.stl", True), (f"pa12_hp-{other}-100001-x.stl", True),
                            (f"v2-{other}-x", False), (f"v2-{other.title()}-x", True)):
            with self.subTest(text=text):
                names = [name for _, _, name in found_names(text)]
                self.assertEqual(any(not allowed(n) for n in names), found, names)

    def test_allowlist(self):
        names = [name for _, _, name in found_names(self.FIXTURE)]
        self.assertTrue(names)
        self.assertEqual([n for n in names if not allowed(n)], [])
        # without Ben Beispiel in the allowlist his file name is reported, on its line
        short = tuple(a for a in ALLOWED if a != "Ben Beispiel")
        bad = {(line, kind, name) for line, kind, name in found_names(self.FIXTURE) if not allowed(name, short)}
        self.assertEqual(bad, {(2, "name", "Ben Beispiel"), (2, "no volume", "Ben Beispiel"),
                               (7, "volume", "Ben Beispiel")})
        self.assertEqual(masked("Ben Beispiel"), "B** B*******")

    def test_spellings_and_forms(self):
        for text in (unicodedata.normalize("NFD", "pa12_hp-Jürgen_Größe-100004_O1-Halter 2.stp"),
                     "PA12_HP-ANNA_MUSTER-100001_O1-x.stl", "pa12-hp-Anna_Muster-100001_O1-bracket.stl",
                     "beb5aadf-1-pa12_hp-Anna_Muster-100001_O1-bracket.stl", "'pa12_hp-O'Neil_Muster-100001_O1-x'"):
            with self.subTest(text=text):
                names = [name for _, _, name in found_names(text)]
                self.assertTrue(names)
                self.assertTrue(all(allowed(n) for n in names), names)
                self.assertFalse(any(allowed(n, ("Dora Probe",)) for n in names))

    def test_prose_is_not_a_name(self):
        for text in ("the 6.3-engine and build-plate", "PA12-GB on the plate, HP56-part stand-alone",
                     "v2-left_side-x", "x = a2-b_c-d", "bracket-left_side-v2.stl"):
            with self.subTest(text=text):
                self.assertEqual(found_names(text), [])

    def test_binary_metadata(self):
        stl = b"solid pa12_hp-Ben_Beispiel-100002_O1-lid.stl".ljust(80, b"\0") + b"\x01\0\0\0" + b"\0" * 50
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("3D/3dmodel.model", '<model><metadata name="Title">pa12_hp-Dora_Probe-bracket</metadata>'
                       '<resources><object id="1" name="pa12_hp-O&apos;Neil_Muster-100006_O1-lid_1"/></resources>'
                       '</model>')
        chunk = b"tEXt" + "Source\0pa12_hp-Chloé_Exemple-100003_O2-clip.stl".encode("utf-8")
        png = b"\x89PNG\r\n\x1a\n" + (len(chunk) - 4).to_bytes(4, "big") + chunk + b"\0" * 4 + b"\0\0\0\0IEND"
        got = {name for rel, data in (("x.stl", stl), ("x.3mf", buf.getvalue()), ("x.png", png))
               for _, _, name in found_names(binary_text(rel, data))}
        self.assertLessEqual({"Ben Beispiel", "Dora Probe", "O'Neil Muster", "Chloé Exemple"}, got)
        self.assertEqual(binary_text("x.3mf", b"not a zip"), "")

    def test_names_are_not_combined(self):
        # words of the invented names put together otherwise are not invented names
        for name in ("Dora Muster", "Ben Probe", "Anna Keller", "Lena Probe", "Muster Anna", "Neil Keller",
                     "Zzqx-Anna Muster", "Anna Muster Zzqx", "Lena", "Keller", "Anna Zzqx"):
            with self.subTest(name=name):
                self.assertFalse(allowed(name))
        # the invented names in any case and spelling, their whole first or last names, and the documented
        # hyphen inside the material token
        for name in ("Anna Muster-Keller", "ANNA_MUSTER", "anna-muster", "Jürgen Größe", "JÜRGEN GRÖSSE",
                     "hp-Anna Muster", "Anna-Lena", "Muster", "Muster-Keller", "Neil Muster", "O'Neil Muster"):
            with self.subTest(name=name):
                self.assertTrue(allowed(name))

    def test_denylist(self):
        entries = [(1, "Dora Probe"), (3, "Größe")]
        text = "a\nfile pa12_hp-dora_probe-x.stl\nJUERGEN GROESSE\nDora-Probe\nDoraProbe"
        self.assertEqual(denylist_hits(text, entries), [(2, 1), (4, 1), (3, 3)])
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "deny.txt"
            p.write_text("# invented test entries\n\nDora Probe\n  Größe  \n", encoding="utf-8")
            self.assertEqual(read_denylist(p), [(3, "Dora Probe"), (4, "Größe")])


@unittest.skipUnless(_in_git_checkout(), "not a git checkout (e.g. an extracted release zip)")
class RepositoryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.texts = repository_texts()

    def test_sources_are_read(self):
        labels = [label for label, _ in self.texts]
        self.assertIn("knapsack_names.py", labels)
        self.assertIn("tracked file names", labels)
        if any(label.lower().endswith((".stl", ".3mf")) for label in self.texts[0][1].splitlines()):
            self.assertTrue(any(label.endswith("(metadata)") for label in labels))
        self.assertTrue(any(label.startswith("commit ") for label in labels))
        if shutil.which("pdftotext") and any(label.endswith("(PDF text)") for label in labels):
            self.assertTrue(any(text.strip() for label, text in self.texts if label.endswith("(PDF text)")))

    def test_only_invented_names(self):
        bad = []
        for label, text in self.texts:
            for line, kind, name in found_names(text):
                if not allowed(name):
                    bad.append(f"{label}:{line}: {kind} '{masked(name)}'")
        self.assertEqual(bad, [], "consumer names outside the invented ones (shown masked): " + "; ".join(bad[:20]))

    def test_local_denylist(self):
        path = os.environ.get(DENYLIST_ENV, "").strip()
        if not path:
            self.skipTest(f"{DENYLIST_ENV} not set")
        p = Path(path).expanduser().resolve()
        self.assertTrue(p.is_file(), f"{DENYLIST_ENV} points to no file")
        self.assertFalse(p.is_relative_to(REPO), f"the denylist must be kept outside the repository ({DENYLIST_ENV})")
        entries = read_denylist(p)
        self.assertTrue(entries, "the denylist is empty")
        bad = [f"{label}:{line}: denylist line {k}" for label, text in self.texts
               for line, k in denylist_hits(text, entries)]
        self.assertEqual(bad, [], "denylisted strings found: " + "; ".join(bad[:20]))

    def test_denylist_on_the_repository(self):
        # an invented name the tests use is found; a string that occurs nowhere is not (built here, so this file
        # does not hold it)
        absent = "zq" + "xv" * 3 + " " + "qz" * 3
        hits = [(label, line, k) for label, text in self.texts
                for line, k in denylist_hits(text, [(1, "Dora Probe"), (2, absent)])]
        self.assertTrue(any(k == 1 for _, _, k in hits))
        self.assertFalse(any(k == 2 for _, _, k in hits))


if __name__ == "__main__":
    unittest.main()
