"""unit tests of the consumer table of knapsack 7 (knapsack_consumers.consumer_table, spec 3.8): order (display name,
then order number, Unassigned last), codes A ... Z, AA, hue slot k % 8 and texture tier (k // 8) % 3 (0 / 1 / 2),
uniqueness up to 24 consumers and repeats from the 25th, stability (input order, a further spelling of a name),
multi-solid templates, one name with two orders, and the palette
copy against the engine's (knapsack_core.PALETTE) and the web app's (viewer.js PALETTE_REF, style.css --parts).
Every name here is invented.

    python -m unittest discover -s test -p "test_consumers.py"        (a few seconds: the parity test loads the engine)
"""
import random
import re
import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
import knapsack_consumers as kc  # noqa: E402
import knapsack_names as kn  # noqa: E402

ENTRIES = [("lid", "pa12_hp-Ben_Beispiel-100002_O1-lid.stl"),
           ("knob_b", "/up/pa12_hp-Anna_Muster-100777_O1-knob.stl"),
           ("spacer", "spacer.stl"),
           ("knob", "pa12_hp-Anna_Muster-100001_O1-knob.stl"),
           ("clip", "pa12_hp-Chloé_Exemple-100003_O2-hinge-clip.3mf"),
           ("bracket", "pa12_hp-Dora_Probe-bracket.stl"),                    # a near-miss: Unassigned
           ("halter", "pa12_hp-Jürgen_Größe-100004_O1-Halter.step"),
           ("plate_s0", "pa12_hp-Ben_Beispiel-100002_O1-cover-plate.step"),
           ("plate_s1", "pa12_hp-Ben_Beispiel-100002_O1-cover-plate.step")]


def synthetic(n):
    """n consumers with made-up name words (two letters after 'Zz', so they are no one's name), one file each"""
    out = []
    for k in range(n):
        first = "Zz" + chr(97 + k // 26) + chr(97 + k % 26)
        out.append((f"t{k}", "pa12_hp-" + first + "_Probe-" + str(100100 + k) + "_O1-part.stl"))
    return out


class OrderTest(unittest.TestCase):
    def test_order_and_unassigned_last(self):
        rows = kc.consumer_table(ENTRIES)
        self.assertEqual([r["display"] for r in rows],
                         ["Anna Muster · 100001", "Anna Muster · 100777", "Ben Beispiel", "Chloé Exemple",
                          "Jürgen Größe", "Unassigned"])
        self.assertEqual([r["code"] for r in rows], ["A", "B", "C", "D", "E", "–"])
        self.assertEqual([r["index"] for r in rows], [0, 1, 2, 3, 4, None])
        self.assertEqual(rows[-1]["templates"], ["bracket", "spacer"])
        self.assertEqual(rows[-1]["key"], None)

    def test_order_numbers_sort_as_numbers(self):
        rows = kc.consumer_table([("a", "pa12_hp-Anna_Muster-100001_O1-x.stl"),
                                  ("b", "pa12_hp-Anna_Muster-999_O1-y.stl")])
        self.assertEqual([r["order"] for r in rows], ["999", "100001"])

    def test_case_does_not_change_the_order(self):
        rows = kc.consumer_table([("b", "pa12_hp-ben_beispiel-100002_O1-x.stl"),
                                  ("a", "pa12_hp-Anna_Muster-100001_O1-y.stl"),
                                  ("c", "pa12_hp-Chloé_Exemple-100003_O1-z.stl")])
        self.assertEqual([r["code"] + " " + r["display"] for r in rows],
                         ["A Anna Muster", "B ben beispiel", "C Chloé Exemple"])

    def test_another_spelling_moves_no_one(self):
        # a further file of a consumer written another way may change that consumer's display, but no consumer's
        # code or colour
        entries = [("a", "pa12_hp-Anna_Muster-100001_O1-knob.stl"),
                   ("b", "pa12_hp-Anna-Lena_Muster-100005_O1-clip.stl"),
                   ("c", "pa12_hp-Ben_Beispiel-100002_O1-lid.stl")]
        looks = lambda rows: {r["key"]: (r["code"], r["color"], r["texture"]) for r in rows}
        before = looks(kc.consumer_table(entries))
        for extra in ("pa12_hp-Anna-Muster-100001_O2-lid.stl", "PA12_HP-ANNA_MUSTER-100001_O3-x.stl",
                      "pa12_hp-anna lena_muster-100005_O1-y.stl"):
            with self.subTest(extra=extra):
                self.assertEqual(looks(kc.consumer_table(entries + [("d", extra)])), before)

    def test_names_without_latin_letters_sort_last(self):
        cyrillic = "Ж" * 4 + "_" + "Ы" * 4                  # synthetic letters, no one's name
        rows = kc.consumer_table([("x", f"pa12_hp-{cyrillic}-100009_O1-x.stl"),
                                  ("c", "pa12_hp-Chloé_Exemple-100003_O1-z.stl"),
                                  ("b", "pa12_hp-Ben_Beispiel-100002_O1-y.stl")])
        self.assertEqual([r["templates"] for r in rows], [["b"], ["c"], ["x"]])

    def test_stable_for_any_input_order(self):
        base = kc.consumer_table(ENTRIES + synthetic(30))
        rnd = random.Random(7)
        for _ in range(5):
            shuffled = list(ENTRIES + synthetic(30))
            rnd.shuffle(shuffled)
            self.assertEqual(kc.consumer_table(shuffled), base)

    def test_empty_and_cage(self):
        self.assertEqual(kc.consumer_table([]), [])
        self.assertEqual(kc.consumer_table([("cage", kn.CAGE_SRC)]), [])
        rows = kc.consumer_table([("cage", kn.CAGE_SRC), ("knob", "pa12_hp-Anna_Muster-100001_O1-knob.stl")])
        self.assertEqual([r["templates"] for r in rows], [["knob"]])


class CodeColourTest(unittest.TestCase):
    def test_codes(self):
        self.assertEqual([kc.consumer_code(k) for k in (0, 1, 25, 26, 27, 51, 52, 701, 702)],
                         ["A", "B", "Z", "AA", "AB", "AZ", "BA", "ZZ", "AAA"])

    def test_slot_and_texture(self):
        rows = kc.consumer_table(synthetic(60))
        self.assertEqual(len(rows), 60)
        for k, r in enumerate(rows):
            self.assertEqual(r["index"], k)
            self.assertEqual(r["code"], kc.consumer_code(k))
            self.assertEqual(r["slot"], k % 8)
            self.assertEqual(r["texture"], (k // 8) % 3)                  # the tier render_view takes: 0 / 1 / 2
            self.assertIs(type(r["texture"]), int)
            self.assertEqual(r["color"], kc.hex_color(kc.PALETTE[k % 8]))
            self.assertEqual(r["color_dark"], kc.PALETTE_DARK[k % 8])
            self.assertRegex(r["color"], r"^#[0-9a-f]{6}$")

    def test_24_unique_then_repeats(self):
        rows = kc.consumer_table(synthetic(25))
        self.assertEqual(len({r["code"] for r in rows}), 25)
        looks = [(r["color"], r["color_dark"], r["texture"]) for r in rows]
        self.assertEqual(len(set(looks[:24])), 24)
        self.assertEqual(looks[24], looks[0])
        self.assertIsNone(kc.legend_note(rows[:24]))
        self.assertEqual(kc.legend_note(rows), "More than 24 consumers: colours repeat; use the code letters.")

    def test_unassigned_row(self):
        row = kc.consumer_table([("spacer", "spacer.stl")])[0]
        self.assertEqual((row["key"], row["code"], row["slot"], row["texture"], row["color"], row["color_dark"]),
                         (None, "–", None, 0, "#9b9b9b", "#aeb4bf"))
        self.assertEqual(row["legend"], "Unassigned (no consumer in the file name)")


class GroupTest(unittest.TestCase):
    def test_multi_solid_templates_share_a_consumer(self):
        rows = kc.consumer_table(ENTRIES)
        ben = next(r for r in rows if r["key"] == "ben beispiel|100002")
        self.assertEqual(ben["templates"], ["lid", "plate_s0", "plate_s1"])
        self.assertEqual(ben["display"], "Ben Beispiel")

    def test_same_name_two_orders(self):
        rows = kc.consumer_table(ENTRIES)
        anna = [r for r in rows if r["name"] == "Anna Muster"]
        self.assertEqual([(r["key"], r["display"], r["order"], r["orders_of_name"]) for r in anna],
                         [("anna muster|100001", "Anna Muster · 100001", "100001", 2),
                          ("anna muster|100777", "Anna Muster · 100777", "100777", 2)])
        self.assertEqual(anna[0]["templates"], ["knob"])
        self.assertEqual(anna[1]["templates"], ["knob_b"])
        notes = kc.summary_notes(rows)
        self.assertEqual(notes.count("Anna Muster appears with 2 order numbers: 2 reports"), 1)

    def test_spellings(self):
        rows = kc.consumer_table([("a", "pa12_hp-anna_muster-100001_O1-x.stl"),
                                  ("b", "pa12_hp-Anna-Muster-100001_O2-y.stl"),
                                  ("c", "pa12_hp-Anna_Muster-100001_O1-z.stl")])
        self.assertEqual(len(rows), 1)
        # the display comes from the alphabetically first file name ('-' sorts before '_')
        self.assertEqual(rows[0]["display"], "Anna-Muster")
        self.assertEqual(rows[0]["also_written_as"], ["Anna Muster", "anna muster"])
        self.assertEqual(kc.summary_notes(rows), ["Anna-Muster, also written as Anna Muster, anna muster"])

    def test_rows_carry_the_contract_keys(self):
        for r in kc.consumer_table(ENTRIES):
            self.assertLessEqual({"key", "display", "code", "index", "slot", "texture", "color", "color_dark",
                                  "templates"}, set(r))


class PaletteTest(unittest.TestCase):
    def test_palette_parity(self):
        import knapsack_core as pc
        self.assertEqual(kc.PALETTE, pc.PALETTE)
        self.assertEqual(len(kc.PALETTE_DARK), len(kc.PALETTE))

    def test_web_palette_parity(self):
        js = (REPO / "web" / "viewer.js").read_text(encoding="utf-8")
        m = re.search(r"PALETTE_REF\s*=\s*\[([^\]]*)\]", js)
        if not m:
            self.skipTest("web/viewer.js has no PALETTE_REF")
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{6}", m[1]), [kc.hex_color(c) for c in kc.PALETTE])

    def test_css_palette_parity(self):
        css = (REPO / "web" / "style.css").read_text(encoding="utf-8")
        steps = {}
        for sel, body in re.findall(r"([^{}]*)\{([^{}]*)\}", css):
            m = re.search(r"--parts:\s*([^;]*);", body)
            if m and ":root" in sel:
                steps.setdefault("light" if "light" in sel else "dark", re.findall(r"#[0-9a-fA-F]{6}", m[1]))
        if set(steps) != {"light", "dark"}:
            self.skipTest("web/style.css has no --parts for both themes")
        self.assertEqual(steps["dark"], kc.PALETTE_DARK)
        self.assertEqual(steps["light"], [kc.hex_color(c) for c in kc.PALETTE])


if __name__ == "__main__":
    unittest.main()
