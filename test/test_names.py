"""unit tests of the file-name parser of knapsack 7 (knapsack_names): the table of recognised and unrecognised names
(spec 4.6), extra text before the material, the near-miss detector (reasons, name hints, part labels), NFC / NFD,
the timing of the linear patterns, material family and check, ASCII folding and zip entry names, grouping of
spellings and of one name with two order numbers, the build-ID privacy check, and consumer_of (memoised by t.source,
independent of t.info, the cage). Every name here is invented.

    python -m unittest discover -s test -p "test_names.py"        (a few seconds: the consumer_of tests load the engine)
"""
import dataclasses
import itertools
import sys
import time
import types
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import knapsack_names as kn  # noqa: E402
import knapsack_consumers as kc  # noqa: E402

ANY = object()        # a column the spec table leaves open ("—")

# input, recognised, material, consumer, key (name_key|order), volume, part, ext   (spec 4.6)
RECOGNISED = [
    ("ultrasint_tpu01_basf-Ben_Beispiel-100002_O1-phone-case-17_original.stl",
     "ultrasint_tpu01_basf", "Ben Beispiel", "ben beispiel|100002", "100002_O1", "phone-case-17_original", "stl"),
    ("pa12_hp-Anna_Muster-100001_O1-bracket.stl",
     "pa12_hp", "Anna Muster", "anna muster|100001", "100001_O1", "bracket", "stl"),
    ("PA12_HP-anna_muster-100001_o1-Bracket.STEP",
     "PA12_HP", "anna muster", "anna muster|100001", "100001_o1", "Bracket", "step"),
    ("pa12_hp-Anna-Lena_Muster-100005_O2-clip-left-v2.3mf",
     "pa12_hp", "Anna-Lena Muster", "anna lena muster|100005", "100005_O2", "clip-left-v2", "3mf"),
    ("pa12_hp-Jürgen_Größe-100004_O1-Halter 2.stp",
     "pa12_hp", "Jürgen Größe", "jürgen grösse|100004", "100004_O1", "Halter 2", "stp"),
    ("pa12_hp-Anna Muster-100004_O10-cover plate.stl",
     "pa12_hp", "Anna Muster", "anna muster|100004", "100004_O10", "cover plate", "stl"),
    ("pa12_hp-Anna_Muster-100001_O1-123.stl", ANY, "Anna Muster", ANY, "100001_O1", "123", "stl"),
    ("pa12_hp-Anna_Muster-100001_O1-bracket-100009_O2-x.stl",
     ANY, "Anna Muster", ANY, "100001_O1", "bracket-100009_O2-x", "stl"),
    ("pa12_hp-O'Neil_Muster-100001_O1-bracket.stl",
     ANY, "O'Neil Muster", "o'neil muster|100001", ANY, "bracket", "stl"),
    ("pa12_hp-Anna_Muster-100001_O1-bracket", ANY, ANY, ANY, ANY, "bracket", ""),
    ("pa12_hp-Anna_Muster-100001_O1-bracket.stl.stl", ANY, ANY, ANY, ANY, "bracket.stl", "stl"),
    ("beb5aadf-1-pa12_hp-Anna_Muster-100001_O1-bracket.stl",
     "pa12_hp", "Anna Muster", "anna muster|100001", "100001_O1", "bracket", "stl"),
    # the documented ambiguity: a hyphen inside the material token
    ("pa12-hp-Anna_Muster-100001_O1-bracket.stl", "pa12", "hp-Anna Muster", ANY, ANY, ANY, ANY),
]

# plain Unassigned: no consumer, no near-miss, part = part_label = the stem
PLAIN = [("bracket.stl", "bracket", "stl"), ("bracket-left_side-v2.stl", "bracket-left_side-v2", "stl"),
         ("pa12.stl", "pa12", "stl"), ("spacer.stl", "spacer", "stl")]

# near-misses: input, reasons allowed, name_hint, part_label (ANY: not fixed by the spec)
NEAR = [
    ("pa12_hp-Anna_Muster-bracket.stl", {kn.NEAR_NO_VOLUME}, "Anna Muster", "bracket"),
    ("pa12_hp-Anna_Muster-100001-bracket.stl", {kn.NEAR_NO_VOLUME}, "Anna Muster", "bracket"),
    ("pa12_hp-Anna_Muster-100001_O1-.stl", {kn.NEAR_VOLUME}, "Anna Muster", "file 1"),
    ("pa12_hp-Anna_Muster2-100001_O1-bracket.stl", {kn.NEAR_VOLUME}, "Anna Muster", "bracket"),
    ("pa12_hp-Anna_Muster2-bracket.stl", {kn.NEAR_DIGITS}, "Anna Muster", "bracket"),
    ("beb5aadf-1-pa12_hp-Anna_Muster-bracket.stl", {kn.NEAR_NO_VOLUME, kn.NEAR_VOLUME}, "Anna Muster", "bracket"),
    ("a-b-c-d-pa12_hp-Anna_Muster-100001_O1-bracket.stl", set(kn.NEAR_MISS_REASONS), "Anna Muster", ANY),
    ("pa12_hp-Anna_Muster-bracket_holder_left_side_version.stl", {kn.NEAR_NO_VOLUME}, "Anna Muster", ANY),
    ("beb5aadf-1-pa12_hp-Anna_Muster2-bracket.stl", {kn.NEAR_DIGITS}, "Anna Muster", "bracket"),
    ("pa12_hp-Anna_Muster-100001_O1.stl", {kn.NEAR_VOLUME}, "Anna Muster", "file 1"),
    # widenings of the spec's patterns (knapsack_names, near-miss detector): a hyphenated first name, a name in
    # capitals joined by '-', a material token without a digit, spaces around the '-'
    ("pa12_hp-Anna-Lena_Muster-bracket.stl", {kn.NEAR_NO_VOLUME}, "Anna-Lena Muster", "bracket"),
    ("pa12_hp-Anna-Lena_Muster-100001-bracket.stl", {kn.NEAR_NO_VOLUME}, "Anna-Lena Muster", "bracket"),
    ("pa12_hp-ANNA-MUSTER-clip.stl", {kn.NEAR_NO_VOLUME}, "ANNA-MUSTER", "clip"),
    ("pa12_hp-Anna-Lena_Muster2-bracket.stl", {kn.NEAR_DIGITS}, "Anna Lena Muster", "bracket"),
    ("tpu-Anna_Muster-bracket.stl", {kn.NEAR_NO_VOLUME}, "Anna Muster", "bracket"),
    ("pa12_hp - Anna_Muster - bracket.stl", {kn.NEAR_NO_VOLUME}, "Anna Muster", "bracket"),
    ("pa12_hp - Anna_Muster - 100001_O1 - bracket.stl", {kn.NEAR_VOLUME}, "Anna Muster", "bracket"),
    ("pa12_hp-100001-O1-Anna-Lena_Muster-bracket.stl", {kn.NEAR_NO_VOLUME}, "Anna-Lena Muster", "bracket"),
    # the name after the volume number: the fields are out of order, so the label is not trusted
    ("pa12_hp-100001_O1-Anna_Muster.stl", {kn.NEAR_VOLUME}, "Anna Muster", "file 1"),
    ("pa12_hp-100001_O1-Anna_Muster-bracket.stl", {kn.NEAR_VOLUME}, "Anna Muster", "file 1"),
    ("pa12_hp-100001_O1-bracket-Anna_Muster.stl", {kn.NEAR_VOLUME}, "Anna Muster", "file 1"),
    ("pa12_hp_100001_O1_Anna_Muster.stl", {kn.NEAR_VOLUME}, "Anna Muster", "file 1"),
    # '_' instead of '-' somewhere: glued to the material, between the volume and the part, everywhere
    ("pa12_hp_Anna_Muster-100001_O1-bracket.stl", {kn.NEAR_VOLUME}, "Anna Muster", "bracket"),
    ("ultrasint_tpu01_basf_Ben_Beispiel_100002_O1_lid.stl", {kn.NEAR_VOLUME}, "Ben Beispiel", "lid"),
    ("pa12_hp_anna_muster_100001_O1_x.stl", {kn.NEAR_VOLUME}, "anna muster", "x"),
    ("pa12_hp-Anna_Muster-100001_O1_bracket.stl", {kn.NEAR_VOLUME}, "Anna Muster", "bracket"),
    ("pa12_hp-Anna_Muster-100001_O1 bracket.stl", {kn.NEAR_VOLUME}, "Anna Muster", "bracket"),
    ("pa12_hp-Anna_Muster-100001_O1.bracket.stl", {kn.NEAR_VOLUME}, "Anna Muster", "bracket"),
    # extra text before something that is not a known material is not taken as a prefix
    ("PA 12-Anna-Lena_Muster-100005_O2-clip.stl", {kn.NEAR_VOLUME}, "Anna Lena Muster", "clip"),
    ("pa12_hp-Anna2-Muster-100005_O1-clip.stl", {kn.NEAR_VOLUME}, "Anna Muster", "clip"),
]

# names without a consumer that the widenings of the detector must leave plain (part_label = the stem)
PLAIN_TOO = ["2026-12-bracket_holder-v3.stl", "M8_nut.stl", "lid-v2.3mf", "M8-hex-nut-v2.stl", "M8-hex-nut_x-v2.stl",
             "pa12_hp-bracket-left-side.stl", "pa12_hp-bracket-v2-left.stl", "pa12_hp_2024_v2.stl",
             "PA12_HP_bracket_2024_v2.stl", "Part2 - left side - final.stl", "x9-hex_nut.stl"]

TIMING = ["pa12_hp-" + "a" * 200 + "-1", "pa12_hp-" + "a_" * 100 + "-1", "pa12_hp-" + "a." * 100 + "-1",
          "pa12_hp-" + "a-" * 100 + "1", "pa12_hp-" + "a " * 100 + "-1",
          "pa12_hp-Anna_Muster-bracket_holder_left_side_version.stl",
          # further crafted inputs for the extra-prefix and near-miss passes
          "a1-" * 80, "pa12_hp-" + "a1_" * 80 + "-x", "-" * 250, "pa12_hp-Anna_Muster-" + "1_" * 110,
          "x-" * 3 + "pa12_hp-" + "a-" * 100 + "1", "pa12_hp-" + "Anna_" * 45 + "1-x", "1-" * 120]


def mean_ms(name, n=10):
    t0 = time.perf_counter()
    for _ in range(n):
        kn.parse_file_name(name)
    return (time.perf_counter() - t0) / n * 1000.0


class TableTest(unittest.TestCase):
    def test_recognised(self):
        for name, material, consumer, key, volume, part, ext in RECOGNISED:
            with self.subTest(name=name):
                f = kn.parse_file_name(name)
                self.assertTrue(f.recognised)
                self.assertIsNone(f.near_miss)
                self.assertIsNone(f.name_hint)
                for got, want in ((f.material_token, material), (f.consumer, consumer), (f.consumer_key, key),
                                  (f.volume, volume), (f.part, part), (f.ext, ext)):
                    if want is not ANY:
                        self.assertEqual(got, want)
                self.assertEqual(f.part_label, f.part)
                self.assertEqual(f.consumer_key, f"{f.name_key}|{f.order}")
                self.assertEqual(f.volume, f"{f.order}_{f.position}")
                self.assertEqual(f.source, name)

    def test_fields_of_one_name(self):
        f = kn.parse_file_name("pa12_hp-Anna_Muster-100001_O1-bracket.stl")
        self.assertEqual((f.stem, f.consumer_raw, f.name_key, f.order, f.position, f.prefix),
                         ("pa12_hp-Anna_Muster-100001_O1-bracket", "Anna_Muster", "anna muster", "100001", "O1", None))
        self.assertTrue(dataclasses.is_dataclass(f))
        with self.assertRaises(dataclasses.FrozenInstanceError):
            f.consumer = "Ben Beispiel"

    def test_nfd_reads_as_nfc(self):
        nfc = "pa12_hp-Jürgen_Größe-100004_O1-Halter.stp"
        nfd = unicodedata.normalize("NFD", nfc)
        self.assertNotEqual(nfc, nfd)
        a, b = kn.parse_file_name(nfc), kn.parse_file_name(nfd)
        self.assertTrue(b.recognised)
        self.assertEqual(b.consumer, "Jürgen Größe")
        self.assertEqual(b.consumer, unicodedata.normalize("NFC", b.consumer))
        self.assertEqual(b.consumer_key, a.consumer_key)
        self.assertEqual(b.part, "Halter")
        self.assertEqual(b.source, nfc)

    def test_basename_and_whitespace(self):
        for name in ("/uploads/x/pa12_hp-Anna_Muster-100001_O1-bracket.stl",
                     "C:\\Users\\shop\\pa12_hp-Anna_Muster-100001_O1-bracket.stl",
                     "  pa12_hp-Anna_Muster-100001_O1-bracket.stl \n"):
            f = kn.parse_file_name(name)
            self.assertEqual(f.source, "pa12_hp-Anna_Muster-100001_O1-bracket.stl")
            self.assertEqual(f.consumer_key, "anna muster|100001")

    def test_empty_stem(self):
        for name in (".stl", "dir/", "pa12_hp-Anna_Muster-100001_O1-bracket/", "   .STL", ""):
            with self.subTest(name=name):
                f = kn.parse_file_name(name)
                self.assertFalse(f.recognised)
                self.assertEqual(f.part_label, "file 1")

    def test_unknown_extension_stays_in_the_stem(self):
        f = kn.parse_file_name("pa12_hp-Anna_Muster-100001_O1-bracket.txt")
        self.assertTrue(f.recognised)
        self.assertEqual((f.part, f.ext), ("bracket.txt", ""))

    def test_plain_unassigned(self):
        for name, stem, ext in PLAIN:
            with self.subTest(name=name):
                f = kn.parse_file_name(name)
                self.assertFalse(f.recognised)
                self.assertIsNone(f.consumer_key)
                self.assertIsNone(f.consumer)
                self.assertIsNone(f.near_miss)
                self.assertIsNone(f.name_hint)
                self.assertEqual((f.part, f.part_label, f.ext), (stem, stem, ext))

    def test_not_recognised(self):
        # spec 4.3: no fields, no volume, an order without a position, digits in the name, an empty part
        for name in ("bracket.stl", "pa12_hp-Anna_Muster-bracket.stl", "pa12_hp-Anna_Muster-100001-bracket.stl",
                     "pa12_hp-Anna_Muster2-100001_O1-bracket.stl", "pa12_hp-Anna_Muster-100001_O1-.stl",
                     "pa12_hp-Anna_Muster-100001_O1-   .stl", "pa12_hp--100001_O1-bracket.stl",
                     "pa12_hp-Anna_Muster-12_O1-bracket.stl", "pa12_hp-Anna_Muster-100001_O-bracket.stl"):
            with self.subTest(name=name):
                self.assertFalse(kn.parse_file_name(name).recognised)


class PrefixTest(unittest.TestCase):
    def test_extra_text_before_the_material(self):
        f = kn.parse_file_name("beb5aadf-1-pa12_hp-Anna_Muster-100001_O1-bracket.stl")
        self.assertTrue(f.recognised)
        self.assertEqual(f.prefix, "beb5aadf-1")
        self.assertEqual((f.material_token, f.consumer, f.consumer_key, f.volume, f.part, f.ext),
                         ("pa12_hp", "Anna Muster", "anna muster|100001", "100001_O1", "bracket", "stl"))
        self.assertIsNone(f.near_miss)

    def test_one_to_three_fields(self):
        for prefix in ("x", "x-y", "x-y-z"):
            with self.subTest(prefix=prefix):
                f = kn.parse_file_name(f"{prefix}-pa12_hp-Anna_Muster-100001_O1-bracket.stl")
                self.assertTrue(f.recognised)
                self.assertEqual(f.prefix, prefix)
                self.assertEqual(f.consumer_key, "anna muster|100001")

    def test_four_fields_are_too_many(self):
        f = kn.parse_file_name("a-b-c-d-pa12_hp-Anna_Muster-100001_O1-bracket.stl")
        self.assertFalse(f.recognised)
        self.assertIsNone(f.prefix)
        self.assertIsNotNone(f.near_miss)
        self.assertEqual(f.name_hint, "Anna Muster")

    def test_a_full_match_needs_no_prefix(self):
        self.assertIsNone(kn.parse_file_name("pa12_hp-Anna_Muster-100001_O1-bracket.stl").prefix)
        self.assertIsNone(kn.parse_file_name("pa12-hp-Anna_Muster-100001_O1-bracket.stl").prefix)

    def test_the_rest_must_start_with_a_known_material(self):
        # a hyphenated first name is never read as the material after a prefix: near-miss, not a wrong consumer
        for name in ("PA 12-Anna-Lena_Muster-100005_O2-clip.stl", "pa12_hp-Anna2-Muster-100005_O1-clip.stl"):
            with self.subTest(name=name):
                f = kn.parse_file_name(name)
                self.assertFalse(f.recognised)
                self.assertIsNone(f.prefix)
                self.assertEqual(f.near_miss, kn.NEAR_VOLUME)
        f = kn.parse_file_name("copy-ultrasint_tpu01_basf-Ben_Beispiel-100002_O1-lid.stl")
        self.assertEqual((f.recognised, f.prefix, f.consumer_key), (True, "copy", "ben beispiel|100002"))

    def test_leading_hyphen(self):
        f = kn.parse_file_name("-pa12_hp-Anna_Muster-100001_O1-bracket.stl")
        self.assertTrue(f.recognised)
        self.assertEqual(f.prefix, "-")                                  # a chip with text, never an empty one

    def test_prefix_and_another_defect_stays_a_near_miss(self):
        f = kn.parse_file_name("beb5aadf-1-pa12_hp-Anna_Muster-bracket.stl")
        self.assertFalse(f.recognised)
        self.assertIsNone(f.prefix)
        self.assertEqual(f.name_hint, "Anna Muster")
        self.assertEqual(f.part_label, "bracket")


class NearMissTest(unittest.TestCase):
    def test_cases(self):
        for name, reasons, hint, label in NEAR:
            with self.subTest(name=name):
                f = kn.parse_file_name(name)
                self.assertFalse(f.recognised)
                self.assertIsNone(f.consumer_key)
                self.assertIn(f.near_miss, reasons)
                self.assertEqual(f.name_hint, hint)
                if label is not ANY:
                    self.assertEqual(f.part_label, label)
                self.assertEqual(f.part, f.stem)

    def test_every_reason_once(self):
        got = {kn.parse_file_name(name).near_miss for name, *_ in NEAR}
        self.assertEqual(got, set(kn.NEAR_MISS_REASONS))

    def test_label_never_holds_the_hint(self):
        names = [n for n, *_ in NEAR] + ["pa12_hp-Anna_Muster-Anna_Muster.stl", "pa12_hp-Anna_Muster-x-Muster.stl",
                                         "pa12_hp-Anna_Muster2-100001_O1-anna.stl"]
        for name in names:
            with self.subTest(name=name):
                f = kn.parse_file_name(name)
                if not f.near_miss:
                    continue
                self.assertTrue(f.name_hint)
                for w in kn.LETTER_WORD.findall(f.name_hint):
                    self.assertNotIn(w.casefold(), f.part_label.casefold())
                self.assertNotIn(f.stem, f.part_label)

    def test_label_holds_no_name_and_no_number(self):
        # every order of name, volume number and part after the material, joined by '-', ' - ' or '_': unless the
        # name is the last field (open question, spec 4.3) the file is a near-miss whose label holds neither a word
        # of the name nor the order or volume number
        names = ["Anna_Muster", "Anna-Lena_Muster", "anna_muster", "Anna_Muster2", "O'Neil_Muster", "ANNA_MUSTER"]
        for name, part, sep, material in itertools.product(names, ["bracket", "cover_plate", "Halter 2"],
                                                           ["-", " - ", "_"], ["pa12_hp", "ultrasint_tpu01_basf"]):
            for fields in itertools.permutations([name, "100001_O1", part]):
                stem = sep.join((material,) + fields)
                f = kn.parse_file_name(stem + ".stl")
                if f.recognised or fields[-1] == name:
                    continue
                with self.subTest(stem=stem):
                    self.assertIsNotNone(f.near_miss)
                    label = f.part_label.casefold()
                    for w in ("anna", "lena", "muster", "neil", "100001", "o1"):
                        self.assertNotIn(w, label)

    def test_label_without_the_order_or_volume(self):
        for name in ("pa12_hp-Anna_Muster-100001_O1_bracket.stl", "pa12_hp-Anna_Muster-100001_O1 bracket.stl",
                     "pa12_hp-Anna_Muster-100001_O1.bracket.stl", "pa12_hp-Anna_Muster-100001_bracket.stl"):
            with self.subTest(name=name):
                f = kn.parse_file_name(name)
                self.assertIsNotNone(f.near_miss)
                self.assertEqual(f.part_label, "bracket")
        for name in ("pa12_hp-Anna_Muster-bracket_100001_O1_x.stl", "pa12_hp-Anna_Muster2-100001_O1.stl",
                     "pa12_hp-Anna_Muster-100001_O1.stl"):
            with self.subTest(name=name):
                self.assertEqual(kn.parse_file_name(name).part_label, "file 1")

    def test_label_that_may_be_the_name(self):
        # no name of two words was found where names stand, or the label itself is shaped like a name
        for name in ("pa12_hp-Muster2_x-100001_O1-bracket.stl", "pa12_hp-Anna_Muster-100001-Ben_Beispiel.stl",
                     "pa12_hp-Anna_Muster-100001-Ben_Beispiel2.stl", "x-100001_O1-bracket.stl"):
            with self.subTest(name=name):
                f = kn.parse_file_name(name)
                self.assertIsNotNone(f.near_miss)
                self.assertEqual(f.part_label, "file 1")

    def test_label_is_never_a_bare_volume_number(self):
        f = kn.parse_file_name("pa12_hp-Anna_Muster2-100001_O1.stl")
        self.assertEqual(f.near_miss, kn.NEAR_VOLUME)
        self.assertEqual(f.part_label, "file 1")

    def test_plain_names_have_no_hint(self):
        for name in [p[0] for p in PLAIN] + PLAIN_TOO:
            with self.subTest(name=name):
                f = kn.parse_file_name(name)
                self.assertIsNone(f.near_miss)
                self.assertIsNone(f.name_hint)
                self.assertEqual(f.part_label, f.stem)


class TimingTest(unittest.TestCase):
    def test_linear_time(self):
        for s in TIMING:
            for name in (s, s + ".stl"):
                with self.subTest(name=name[:40], length=len(name)):
                    self.assertLessEqual(len(name), kn.MAX_NAME)
                    self.assertLess(mean_ms(name), 5.0)

    def test_bracket_holder_name(self):
        name = "pa12_hp-Anna_Muster-bracket_holder_left_side_version.stl"
        self.assertLess(mean_ms(name), 5.0)
        f = kn.parse_file_name(name)
        self.assertEqual((f.recognised, f.near_miss, f.name_hint), (False, kn.NEAR_NO_VOLUME, "Anna Muster"))

    def test_too_long_runs_no_pattern(self):
        class NoRegex:
            def __getattr__(self, name):
                raise AssertionError("a pattern ran on a name longer than 255 characters")
        name = "pa12_hp-Anna_Muster-100001_O1-" + "b" * 266 + ".stl"
        self.assertEqual(len(name), 300)
        with mock.patch.multiple(kn, NAME_RE=NoRegex(), VOL_RE=NoRegex(), NOVOL_RE=NoRegex(), DIGIT_RE=NoRegex()):
            f = kn.parse_file_name(name)
        self.assertFalse(f.recognised)
        self.assertIsNone(f.consumer_key)
        self.assertIsNone(f.near_miss)
        self.assertEqual(f.part_label, "file 1")                      # no part of an over-long name is printed
        self.assertEqual(f.part, f.stem)
        self.assertLess(mean_ms(name), 5.0)

    def test_255_characters_are_read(self):
        head = "pa12_hp-Anna_Muster-100001_O1-"
        for n, recognised in ((254, True), (255, True), (256, False)):
            name = head + "b" * (n - len(head) - len(".stl")) + ".stl"
            self.assertEqual(len(name), n)
            with self.subTest(length=n):
                f = kn.parse_file_name(name)
                self.assertEqual(f.recognised, recognised)
                self.assertEqual(f.consumer_key, "anna muster|100001" if recognised else None)
        # NFD is longer than NFC: the cap counts the NFC name
        head = "pa12_hp-Jürgen_Größe-100004_O1-"
        name = unicodedata.normalize("NFD", head + "b" * (255 - len(head) - len(".stl")) + ".stl")
        self.assertGreater(len(name), 255)
        self.assertTrue(kn.parse_file_name(name).recognised)


class MaterialTest(unittest.TestCase):
    def test_family(self):
        for token, family in (("pa12_hp", "PA12"), ("pa12s_hp", "PA12S"), ("pa12_w", "PA12W"),
                              ("pa12gb_hp", "PA12GB"), ("pa12_fr", "PA12FR"), ("ultrasint_tpu01_basf", "TPU"),
                              ("ultrasint_pa11_basf", "PA11"), ("ultrasint_pp_basf", "PP"), ("shopping_x", None),
                              (None, None), ("PA12_HP", "PA12"), ("pa12_white", "PA12W"), ("", None)):
            with self.subTest(token=token):
                self.assertEqual(kn.material_family(token), family)

    def test_check(self):
        self.assertEqual(kn.material_check("pa12_hp", "PA12")["status"], "ok")
        c = kn.material_check("ultrasint_tpu01_basf", "PA12")
        self.assertEqual(c, {"status": "mismatch", "family": "TPU",
                             "text": 'File material TPU (token "ultrasint_tpu01_basf"); this build is PA12.'})
        self.assertEqual(kn.material_check("foo", "PA12")["status"], "unknown")
        self.assertEqual(kn.material_check("ultrasint_tpu01_basf", "PA12", mode="off")["status"], "off")
        self.assertEqual(kn.material_check("ultrasint_tpu01_basf", "TPU")["status"], "ok")
        self.assertEqual(kn.material_check("pa12s_hp", "PA12")["status"], "mismatch")
        # PA11 and PP always mismatch: knapsack has no profile for them
        self.assertEqual(kn.material_check("ultrasint_pa11_basf", "PA11")["status"], "mismatch")
        self.assertEqual(kn.material_check("ultrasint_pp_basf", "PP")["status"], "mismatch")


class FileNameTest(unittest.TestCase):
    def test_fold(self):
        self.assertEqual(kn.ascii_fold("Jürgen Größe"), "Juergen Groesse")
        self.assertEqual(kn.ascii_fold("ÄÖÜ äöü ß"), "AeOeUe aeoeue ss")
        self.assertEqual(kn.ascii_fold("Chloé Exemple"), "Chloe Exemple")
        self.assertEqual(kn.ascii_fold(unicodedata.normalize("NFD", "Jürgen")), "Juergen")
        self.assertTrue(kn.ascii_fold("Anna Muster · 100001").isascii())

    def test_safe_file_part(self):
        self.assertEqual(kn.safe_file_part("Jürgen Größe"), "Juergen_Groesse")
        self.assertEqual(kn.safe_file_part("O'Neil Muster"), "O_Neil_Muster")
        self.assertEqual(kn.safe_file_part("Anna Muster · 100001"), "Anna_Muster_100001")
        self.assertEqual(kn.safe_file_part("._x__y._"), "x_y")
        self.assertEqual(len(kn.safe_file_part("A" * 200)), 60)
        self.assertEqual(kn.safe_file_part("a b", maxlen=2), "a")

    def test_consumer_pdf_name(self):
        self.assertEqual(kn.consumer_pdf_name("build_1", "Jürgen Größe"), "build_1_Juergen_Groesse.pdf")
        self.assertEqual(kn.consumer_pdf_name("build_1", "Chloé Exemple"), "build_1_Chloe_Exemple.pdf")
        self.assertEqual(kn.consumer_pdf_name("build_1", None), "build_1_unassigned.pdf")
        self.assertEqual(kn.consumer_pdf_name("bäu_1", "Anna Muster"), "baeu_1_Anna_Muster.pdf")
        long = kn.consumer_pdf_name("build_1", "Anna " + "Muster" * 40)
        self.assertEqual(long, "build_1_" + kn.safe_file_part("Anna " + "Muster" * 40) + ".pdf")
        self.assertEqual(len(long), len("build_1_") + 60 + len(".pdf"))
        for name in ("build_1", "Jürgen Größe", "Anna Muster · 100777"):
            self.assertTrue(kn.consumer_pdf_name(name, name).isascii())

    def test_collisions_append_the_order(self):
        rows = [{"key": "juergen groesse|100008", "display": "Juergen Groesse", "order": "100008"},
                {"key": "jürgen grösse|100004", "display": "Jürgen Größe", "order": "100004"},
                {"key": None, "display": "Unassigned", "order": None}]
        names = kn.consumer_pdf_names("build_1", rows)
        self.assertEqual(names, {"juergen groesse|100008": "build_1_Juergen_Groesse_100008.pdf",
                                 "jürgen grösse|100004": "build_1_Juergen_Groesse_100004.pdf",
                                 None: "build_1_unassigned.pdf"})
        # the same order number too: then _2
        rows[0] = {"key": "juergen groesse|100004", "display": "Juergen Groesse", "order": "100004"}
        names = kn.consumer_pdf_names("build_1", rows)
        self.assertEqual(sorted(names.values()), ["build_1_Juergen_Groesse_100004.pdf",
                                                  "build_1_Juergen_Groesse_100004_2.pdf", "build_1_unassigned.pdf"])
        # case-insensitive file systems: a consumer called "Unassigned" does not take the shared report's name
        names = kn.consumer_pdf_names("b", [{"key": None, "display": "Unassigned", "order": None},
                                            {"key": "unassigned|100009", "display": "Unassigned", "order": "100009"}])
        self.assertEqual(names, {None: "b_unassigned.pdf", "unassigned|100009": "b_Unassigned_100009.pdf"})

    def test_names_without_latin_letters(self):
        self.assertEqual(kn.consumer_pdf_name("b", "Ж" * 4 + " " + "Ы" * 4), "b_consumer.pdf")    # synthetic letters
        self.assertEqual(kn.consumer_pdf_name("", "Anna Muster"), "build_Anna_Muster.pdf")


class GroupingTest(unittest.TestCase):
    SPELLINGS = ["pa12_hp-Anna_Muster-100001_O1-knob.stl", "pa12_hp-anna_muster-100001_O1-lid.stl",
                 "pa12_hp-Anna Muster-100001_O2-cover plate.stl", "pa12_hp-ANNA-MUSTER-100001_O1-clip.stl",
                 "PA12_HP-ANNA_MUSTER-100001_O3-hinge.stl"]

    def test_five_spellings_are_one_consumer(self):
        keys = {kn.parse_file_name(n).consumer_key for n in self.SPELLINGS}
        self.assertEqual(keys, {"anna muster|100001"})
        rows = kc.consumer_table([(f"t{i}", n) for i, n in enumerate(self.SPELLINGS)])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["display"], "Anna Muster")          # from the alphabetically first file name
        self.assertEqual(rows[0]["templates"], ["t0", "t1", "t2", "t3", "t4"])
        self.assertEqual(rows[0]["also_written_as"], ["ANNA MUSTER", "anna muster", "ANNA-MUSTER"])

    def test_same_name_two_orders(self):
        names = ["pa12_hp-Anna_Muster-100777_O1-lid.stl", "pa12_hp-Anna_Muster-100001_O1-knob.stl",
                 "pa12_hp-Ben_Beispiel-100002_O1-clip.stl"]
        keys = [kn.parse_file_name(n).consumer_key for n in names]
        self.assertEqual(keys, ["anna muster|100777", "anna muster|100001", "ben beispiel|100002"])
        rows = kc.consumer_table([(n, n) for n in names])
        self.assertEqual([r["display"] for r in rows],
                         ["Anna Muster · 100001", "Anna Muster · 100777", "Ben Beispiel"])
        self.assertEqual([r["code"] for r in rows], ["A", "B", "C"])
        zips = kn.consumer_pdf_names("build_20261210_1432", rows)
        self.assertEqual(zips, {"anna muster|100001": "build_20261210_1432_Anna_Muster_100001.pdf",
                                "anna muster|100777": "build_20261210_1432_Anna_Muster_100777.pdf",
                                "ben beispiel|100002": "build_20261210_1432_Ben_Beispiel.pdf"})
        self.assertIn("Anna Muster appears with 2 order numbers: 2 reports", kc.summary_notes(rows))


class BuildIdTest(unittest.TestCase):
    FILES = ["pa12_hp-Anna_Muster-100001_O1-knob.stl", "pa12_hp-Ben_Beispiel-100002_O1-cover-plate.stl",
             "spacer.stl"]

    def test_cases(self):
        self.assertIsNone(kn.build_id_problem("build_20261210_1432", self.FILES))
        self.assertEqual(kn.build_id_problem("anna_test", self.FILES), kn.BUILD_ID_MESSAGE)
        self.assertEqual(kn.build_id_problem("build_100001", self.FILES), kn.BUILD_ID_MESSAGE)
        self.assertIsNone(kn.build_id_problem("annual_run", self.FILES))          # token match, not substring
        self.assertIsNone(kn.build_id_problem("muster-2", self.FILES[1:]))
        self.assertEqual(kn.build_id_problem("muster-2", ["pa12_hp-Dora_Probe-bracket.stl",
                                                          "pa12_hp-Anna_Muster-bracket.stl"]), kn.BUILD_ID_MESSAGE)

    def test_tokens(self):
        self.assertEqual(kn.build_id_problem("Beispiel2026", self.FILES), kn.BUILD_ID_MESSAGE)   # letter / digit
        self.assertEqual(kn.build_id_problem("run.BEN.1", self.FILES), kn.BUILD_ID_MESSAGE)
        self.assertIsNone(kn.build_id_problem("benchmark_1", self.FILES))
        self.assertIsNone(kn.build_id_problem("build_10000", self.FILES))
        self.assertIsNone(kn.build_id_problem("", self.FILES))
        self.assertIsNone(kn.build_id_problem("anna_test", []))

    def test_folded_names(self):
        files = ["pa12_hp-Jürgen_Größe-100004_O1-Halter.stl", "pa12_hp-O'Neil_Muster-100006_O1-x.stl"]
        for bid in ("juergen_1", "jurgen_1", "groesse-2", "GROSSE.3", "oneil_4", "neil_5"):
            with self.subTest(build_id=bid):
                self.assertEqual(kn.build_id_problem(bid, files), kn.BUILD_ID_MESSAGE)
        self.assertIsNone(kn.build_id_problem("ju_1", files))                 # words of 3 letters or more only

    def test_near_miss_orders_and_names(self):
        # an order written without a position, and a name glued to the material, still count
        self.assertEqual(kn.build_id_problem("build_100001", ["pa12_hp-Anna_Muster-100001-bracket.stl"]),
                         kn.BUILD_ID_MESSAGE)
        self.assertEqual(kn.build_id_problem("build_100001", ["pa12_hp-Anna_Muster2-100001_O1-bracket.stl"]),
                         kn.BUILD_ID_MESSAGE)
        self.assertEqual(kn.build_id_problem("muster_1", ["pa12_hp_Anna_Muster-100001_O1-bracket.stl"]),
                         kn.BUILD_ID_MESSAGE)
        self.assertEqual(kn.build_id_problem("lena_1", ["pa12_hp-Anna-Lena_Muster-bracket.stl"]),
                         kn.BUILD_ID_MESSAGE)
        # digits of the part name (the last field) are not an order
        self.assertIsNone(kn.build_id_problem("build_2024", ["pa12_hp-Anna_Muster-bracket_2024.stl"]))
        self.assertIsNone(kn.build_id_problem("build_100001", ["bracket-100001.stl"]))     # not a near-miss

    def test_one_word_hint_is_not_used(self):
        # a near-miss hint of one word could be any part name; only hints of two or more words count
        f = kn.parse_file_name("pa12_hp-Muster2_x-100001_O1-bracket.stl")
        self.assertEqual(f.near_miss, kn.NEAR_VOLUME)
        self.assertEqual(f.name_hint, "Muster")
        self.assertIsNone(kn.build_id_problem("muster-2", [f.source]))


class ConsumerOfTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import knapsack_core as pc
        import trimesh
        cls.pc, cls.trimesh = pc, trimesh

    def template(self, source, name="knob"):
        return self.pc.Template(name=name, source=source, mesh=self.trimesh.creation.box((30.0, 20.0, 10.0)), qty=2,
                                uid=name)

    def test_cage_source_agrees_with_the_engine(self):
        self.assertEqual(kn.CAGE_SRC, self.pc.CAGE_SRC)

    def test_cage_is_not_a_consumer(self):
        f = kn.consumer_of(types.SimpleNamespace(source=self.pc.CAGE_SRC, info={}))
        self.assertFalse(f.recognised)
        self.assertIsNone(f.consumer_key)
        self.assertIsNone(f.near_miss)

    def test_memoised_by_source(self):
        src = "/work/uploads/pa12_hp-Chloé_Exemple-100003_O2-hinge-clip.stl"
        with mock.patch.object(kn, "parse_file_name", wraps=kn.parse_file_name) as spy:
            a = kn.consumer_of(types.SimpleNamespace(source=src, name="hinge-clip", info={}))
            b = kn.consumer_of(types.SimpleNamespace(source=src, name="hinge-clip_2", info={"x": 1}))
        self.assertIs(a, b)
        self.assertEqual(spy.call_count, 1)
        self.assertEqual(spy.call_args[0][0], "pa12_hp-Chloé_Exemple-100003_O2-hinge-clip.stl")
        self.assertEqual(a.consumer_key, "chloé exemple|100003")

    def test_never_reads_info(self):
        class NoInfo:
            source = "pa12_hp-Ben_Beispiel-100002_O1-cover-plate.stl"

            @property
            def info(self):
                raise AssertionError("consumer_of read t.info")
        self.assertEqual(kn.consumer_of(NoInfo()).consumer_key, "ben beispiel|100002")

    def test_survives_analyze_and_copies(self):
        pc = self.pc
        t = self.template("/tmp/up/pa12_hp-Anna_Muster-100001_O1-knob.stl")
        before = kn.consumer_of(t)
        pc.analyze(t)
        self.assertEqual(kn.consumer_of(t), before)
        info = t.info
        pc.reclassify(t, pc.Settings(dense_wall=12.0, thin_wall_mm=1.5))    # other thresholds: analyze runs again
        self.assertIsNot(t.info, info)                                   # analyze replaced t.info ...
        self.assertEqual(kn.consumer_of(t), before)                       # ... and the consumer is still there
        self.assertEqual(kn.consumer_of(dataclasses.replace(t, name="knob_2")), before)
        self.assertEqual(kn.consumer_of(pc.clone_template(t)), before)
        self.assertEqual(before.consumer_key, "anna muster|100001")

    def test_multi_solid_templates_share_the_consumer(self):
        src = "pa12_hp-Ben_Beispiel-100002_O1-cover-plate.step"
        a, b = self.template(src, "cover-plate_s0"), self.template(src, "cover-plate_s1")
        self.assertEqual(kn.consumer_of(a).consumer_key, kn.consumer_of(b).consumer_key)


if __name__ == "__main__":
    unittest.main()
