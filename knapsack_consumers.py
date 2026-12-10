"""
knapsack_consumers - the consumer table of a job (knapsack 7): which consumers there are, in which order, and the
code letter, colour and texture each one is shown with in the app's 3D view, the legends, the reports and the
sorting checklists. The browser never computes codes or colours itself; it reads these rows (GET /api/consumers in
the Parts step, summary.consumers in the Result).

    import knapsack_consumers as kc
    rows = kc.consumer_table([(t.name, Path(t.source).name) for t in templates if t.source != CAGE_SRC])
    rows[0]   # {"key": "anna muster|100001", "display": "Anna Muster", "code": "A", "index": 0, "slot": 0,
              #  "texture": 0, "color": "#2a78d6", "color_dark": "#3987e5", "templates": [...], ...}

A consumer is one consumer_key = (name, order) of knapsack_names. Consumers are ordered by name (the name part of
the key, casefolded, accents folded: the same for every spelling of the name, so another spelling of one consumer
never moves the others), then by order number; Unassigned (files without a readable name) is always the last row.
Consumer k (0-based) gets
  - the code A ... Z, then AA, AB, ... (unique at any count);
  - the hue slot k % 8 of the 8-colour part palette (light steps; the navy theme's dark steps of style.css --parts);
  - the texture tier (k // 8) % 3: 0 none, 1 45 degree stripes, 2 135 degree stripes (TEXTURE_NAMES), as
    render_view(item_textures=...) and the browser take it.
So 24 consumers get a unique hue and texture; above 24 the colours repeat (REPEAT_NOTE). Colour never carries
identity alone (the palette fails the all-pairs colour-blind check), so the code is shown next to every swatch.

Standard library only: the palette is a copy of knapsack_core.PALETTE (test_consumers checks they agree), so this
module does not pull in the engine.
"""
from __future__ import annotations

from pathlib import PurePath

import knapsack_names as kn

# knapsack_core.PALETTE (the dataviz categorical palette, light steps), copied; test_palette_parity checks it
PALETTE = [(0.165, 0.471, 0.839), (0.922, 0.408, 0.204), (0.106, 0.686, 0.478), (0.929, 0.631, 0.000), (0.910, 0.482, 0.643), (0.000, 0.514, 0.000), (0.384, 0.314, 0.839), (0.890, 0.286, 0.282)]
# the same slots as the navy (dark) theme shows them: style.css --parts of the navy block
PALETTE_DARK = ["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#008300", "#9085e9", "#e66767"]
TEXTURE_NAMES = ("none", "45", "135")   # texture tier (k // 8) % 3: 0 none, 1 45 degree stripes, 2 135 degree stripes
TIERS = len(TEXTURE_NAMES)
SLOTS = len(PALETTE)
UNIQUE = SLOTS * TIERS                  # 24 consumers get a unique colour and texture

UNASSIGNED_CODE = "–"
UNASSIGNED_DISPLAY = "Unassigned"
UNASSIGNED_LEGEND = "Unassigned (no consumer in the file name)"
UNASSIGNED_COLOR, UNASSIGNED_COLOR_DARK = "#9b9b9b", "#aeb4bf"     # the --consumer-none tokens (light, navy)
REPEAT_NOTE = "More than 24 consumers: colours repeat; use the code letters."
ORDER_SEP = " · "                      # "Anna Muster · 100001" when one name comes with several order numbers


def hex_color(rgb) -> str:
    """'#rrggbb' of an RGB triple in 0..1 (rounded, as web/viewer.js PALETTE_REF writes the palette)"""
    return "#" + "".join(f"{max(0, min(255, round(c * 255))):02x}" for c in rgb)


def consumer_code(k: int) -> str:
    """the code letters of consumer k (0-based): A ... Z, AA, AB, ... AZ, BA, ..."""
    s, n = "", int(k) + 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _order_key(order: str):
    return (int(order), order) if order.isdigit() else (float("inf"), order)


def _file_sort(name: str):
    return (name.casefold(), name)


def consumer_table(entries) -> list[dict]:
    """the consumer rows of a job. entries = [(template_key, source_file_name)] (a path is taken by its file name);
    the cage (knapsack_names.CAGE_SRC) is excluded by callers and skipped here too. Rows:

      key            consumer_key "anna muster|100001" (None for Unassigned)
      display        "Anna Muster", or "Anna Muster · 100001" when that name comes with several order numbers
      name, name_key, order  the name without the order, its key part ("anna muster") and the order number
      code           "A" ... (Unassigned "–");  index: k (None for Unassigned)
      slot           k % 8 (None for Unassigned);  texture: the tier 0 | 1 | 2 (0 for Unassigned)
      color          light hex of the slot;  color_dark: the navy theme's step
      templates      the template keys of this consumer, sorted
      also_written_as  other spellings of the name in the file names (the display is taken from the alphabetically
                     first file name);  orders_of_name: how many order numbers the name comes with (2 -> 2 reports)

    The same entries in any order give the same table."""
    groups, unassigned = {}, set()
    for template_key, source in entries:
        if source == kn.CAGE_SRC:
            continue
        f = kn.parse_file_name(PurePath(str(source)).name if source else "")
        if f.recognised:
            g = groups.setdefault(f.consumer_key, {"files": [], "templates": set()})
            g["files"].append(f)
            g["templates"].add(template_key)
        else:
            unassigned.add(template_key)
    named = []
    for key, g in groups.items():
        files = sorted(g["files"], key=lambda f: _file_sort(f.source))
        first = files[0]
        spellings = sorted({f.consumer for f in files} - {first.consumer}, key=lambda s: (s.casefold(), s))
        named.append({"key": key, "name": first.consumer, "name_key": first.name_key, "order": first.order,
                      "templates": sorted(g["templates"], key=lambda k: (str(k), repr(k))),
                      "also_written_as": spellings})
    orders = {}
    for r in named:
        orders[r["name_key"]] = orders.get(r["name_key"], 0) + 1
    # by the name part of the key, not the display: the display is one spelling, and a further file of a consumer
    # written another way must not change any other consumer's code or colour. Accents folded first, so Émile sorts
    # near Emil; a name in a script that folds to nothing sorts by its own letters, after the Latin names.
    named.sort(key=lambda r: (kn.ascii_fold(r["name_key"]).strip() or "\uffff", r["name_key"], _order_key(r["order"]),
                              r["key"]))
    rows = []
    for k, r in enumerate(named):
        n = orders[r["name_key"]]
        rows.append({"key": r["key"],
                     "display": f"{r['name']}{ORDER_SEP}{r['order']}" if n > 1 else r["name"],
                     "name": r["name"], "name_key": r["name_key"], "order": r["order"],
                     "code": consumer_code(k), "index": k, "slot": k % SLOTS,
                     "texture": (k // SLOTS) % TIERS,
                     "color": hex_color(PALETTE[k % SLOTS]), "color_dark": PALETTE_DARK[k % SLOTS],
                     "templates": r["templates"], "also_written_as": r["also_written_as"], "orders_of_name": n})
    if unassigned:
        rows.append({"key": None, "display": UNASSIGNED_DISPLAY, "name": None, "name_key": None, "order": None,
                     "code": UNASSIGNED_CODE, "index": None, "slot": None, "texture": 0,
                     "color": UNASSIGNED_COLOR, "color_dark": UNASSIGNED_COLOR_DARK,
                     "templates": sorted(unassigned, key=lambda k: (str(k), repr(k))), "also_written_as": [],
                     "orders_of_name": 0, "legend": UNASSIGNED_LEGEND})
    return rows


def legend_note(rows) -> str | None:
    """REPEAT_NOTE when the table has more than 24 named consumers (their colours repeat), else None"""
    return REPEAT_NOTE if sum(1 for r in rows if r.get("key") is not None) > UNIQUE else None


def summary_notes(rows) -> list[str]:
    """the notes of the Parts step's consumer summary: other spellings of a name ("Anna Muster, also written as
    anna muster") and a name with several order numbers ("Anna Muster appears with 2 order numbers: 2 reports")"""
    out, said = [], set()
    for r in rows:
        if r.get("key") is None:
            continue
        if r.get("also_written_as"):
            out.append(f"{r['display']}, also written as " + ", ".join(r["also_written_as"]))
        n = r.get("orders_of_name") or 1
        nk = r.get("name_key")
        if n > 1 and nk not in said:
            said.add(nk)
            out.append(f"{r['name']} appears with {n} order numbers: {n} reports")
    return out
